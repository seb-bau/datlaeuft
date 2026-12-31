from datetime import datetime, timedelta, timezone
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from flask_jwt_extended import create_access_token
from sqlalchemy import create_engine, text

from app import models
from app.dashboard import sync_problem_count
from app.document_sync import sync_commission_documents
from app.extensions import db
from app.health_rules import CHANNELS
from app.mobile_sync_reports import report_entry
import test_dashboard_navigation as fixtures


class SyncHealthTests(unittest.TestCase):
    get = fixtures.DashboardNavigationTests.get
    login = fixtures.DashboardNavigationTests.login
    now = datetime(2026, 4, 10, 12, 0, tzinfo=timezone.utc)
    start = now - timedelta(days=20)
    old = start - timedelta(seconds=1)

    def setUp(self):
        fixtures.DashboardNavigationTests.setUp(self)
        self.app.config["JWT_SECRET_KEY"] = "sync-health-tests-at-least-thirty-two-bytes"
        self.enterContext(self.app.app_context())
        db.session.get(models.User, self.foreman_id).is_admin = True
        db.session.add(models.HealthHeartbeat(name="worker", last_seen_at=self.now))
        db.session.commit()
        self.enterContext(patch("app.health.valid_bearer_token", return_value=True))
        for module in ("admin", "health", "dashboard", "mobile_sync"):
            self.enterContext(patch(f"app.{module}.utc_now", return_value=self.now))

    def metrics(self):
        response = self.client.get("/health")
        self.assertEqual(response.status_code, 200)
        metrics = response.json
        sensor = self.client.get("/health/prtg").json["prtg"]
        self.assertEqual(
            {item["channel"]: item["value"] for item in sensor["result"]},
            {label: metrics[key] for key, label in CHANNELS},
        )
        return metrics

    def test_mobile_entries_expire_individually_without_a_new_upload(self):
        def report(user, device, reported, items):
            entries = [
                report_entry({
                    "module": "commissions", "title": title,
                    "created_at": timestamp.isoformat() if timestamp else None,
                })
                for title, timestamp in items
            ]
            return models.MobileSyncReport(
                user_id=user, device_id=device, reported_at=reported, app_version="1",
                app_build="1", entries=entries, total_entries=len(entries),
            )

        boundary = self.start.astimezone(timezone(timedelta(hours=2)))
        db.session.add_all([
            report(self.worker_id, "mixed", self.now, [
                ("Alte Meldung", self.old), ("An der Grenze", boundary),
                ("Ohne Datum", None), ("Zukünftig", self.now + timedelta(days=2)),
            ]),
            report(self.worker_id, "second", self.start, [("Zweites Gerät", self.start)]),
            report(self.foreman_id, "stale", self.now, [("Erneut übertragen", self.old)]),
            report(self.foreman_id, "offline", self.old, [("Altes Gerät", self.old)]),
        ])
        db.session.commit()
        page, context = self.get("/admin/sync-health")
        self.assertEqual(self.metrics()["mobile_sync_users"], 1)
        self.assertEqual(context["health"]["mobile_sync_users"], 1)
        self.assertEqual(len(list(context["mobile_sync_users"])[0]["devices"]), 2)
        for text in ("An der Grenze", "Zweites Gerät", "letzten 20 Tage"):
            self.assertIn(text, page.text_content())
        for text in ("Alte Meldung", "Erneut übertragen", "Ohne Datum", "Zukünftig", "Altes Gerät", "von 4 Einträgen"):
            self.assertNotIn(text, page.text_content())
        later = self.now + timedelta(seconds=1)
        with patch("app.health.utc_now", return_value=later), patch("app.admin.utc_now", return_value=later):
            self.assertEqual(self.metrics()["mobile_sync_users"], 0)
            self.assertIn("Keine Synchronisierungsprobleme gemeldet.", self.get("/admin/sync-health")[0].text_content())
        self.assertEqual(models.MobileSyncReport.query.count(), 4)

    def test_queue_counts_oldest_ages_and_admin_filters_use_the_same_interval(self):
        for index, timestamp in enumerate((self.old, self.start), 1):
            db.session.add_all([
                models.Commission(id=index, code=f"Auftrag-{index}", synced_at=self.now,
                                  erp_sync_state="failed", erp_sync_message=f"Fehler-{index}"),
                models.ErpOutboxOperation(commission_id=index, state="failed", operation_type="complete_commission",
                                          created_at=timestamp, idempotency_key=str(index)),
                models.WebhookEvent(received_at=timestamp, message=f"Webhook-{index}", payload={}, attempt_count=1),
                models.CommissionTenantNotification(commission_id=index, state="failed", available_at=timestamp),
                models.TicketMirror(id=index, erp_id=index, subject=f"Ticket-{index}", ai_state="failed", updated_at=self.now),
                models.TicketAiJob(ticket_id=index, attempt_count=3, available_at=timestamp),
                models.MobileSyncConflict(user_id=self.worker_id, operation_id=f"conflict-{index}", method="POST",
                                          path="/api/commissions", base_path="/api/commissions", details={},
                                          first_seen_at=self.old, last_seen_at=timestamp),
            ])
        db.session.add_all([
            models.Commission(code="Gelöscht", synced_at=self.now, deleted_at=self.now, erp_sync_state="failed"),
            models.Commission(code="Gemischt", synced_at=self.old, erp_sync_state="failed",
                              erp_sync_message="Alter ERP-Fehler", media_sync_error="Alter Medienfehler",
                              media_synced_at=self.old, document_sync_error="Aktueller Dokumentfehler",
                              document_synced_at=self.old, document_sync_failed_at=self.start),
        ])
        db.session.commit()
        page, context = self.get("/admin/sync-health?tenant_state=failed&ai_state=failed&conflict_state=unconfirmed")
        metrics = self.metrics()
        for key in ("erp_failed", "webhooks_unprocessed", "webhooks_failed", "ticket_ai_failed",
                    "tenant_mail_failed", "commissions_failed", "documents_failed"):
            self.assertEqual(metrics[key], 1, key)
            self.assertEqual(context["health"][key], 1, key)
        self.assertEqual(metrics["synchronizations_failed"], 2)
        self.assertEqual(metrics["media_failed"], 0)
        self.assertEqual(metrics["erp_oldest_seconds"], 20 * 86400)
        self.assertEqual(metrics["webhooks_oldest_seconds"], 20 * 86400)
        self.assertEqual(sync_problem_count(), 5)
        for section in ("ticket_ai_sync", "tenant_sync", "mobile_sync_conflicts"):
            self.assertEqual(context[section]["pagination"].total, 1)
        for section in ("ticket_ai_sync", "tenant_sync"):
            self.assertEqual(sum(value for _, value in context[section]["summary"]), 1)
        for prefix in ("Auftrag-", "Webhook-", "Ticket-", "conflict-", "Fehler-"):
            self.assertIn(prefix + "2", page.text_content())
            self.assertNotIn(prefix + "1", page.text_content())
        self.assertIn("Aktueller Dokumentfehler", page.text_content())
        self.assertNotIn("Alter ERP-Fehler", page.text_content())
        self.assertNotIn("Alter Medienfehler", page.text_content())

    def test_document_failures_use_the_attempt_instead_of_the_previous_success(self):
        commission = models.Commission(erp_id=50, document_synced_at=self.old, synced_at=self.old)
        db.session.add(commission)
        db.session.commit()
        service = Mock()
        service.get_commission_ticket_rows.return_value = []
        service.get_document_rows.side_effect = RuntimeError("Fehler")
        with patch("app.document_sync.utc_now", return_value=self.now):
            sync_commission_documents(commission=commission, service=service, force=True)
        db.session.commit()
        self.assertEqual(self.metrics()["documents_failed"], 1)
        self.assertEqual(commission.document_synced_at.replace(tzinfo=timezone.utc), self.old)
        service.get_document_rows.side_effect = None
        service.get_document_rows.return_value = []
        sync_commission_documents(commission=commission, service=service, force=True)
        db.session.commit()
        self.assertIsNone(commission.document_sync_failed_at)
        self.assertEqual(self.metrics()["documents_failed"], 0)

    def test_health_only_counts_recent_delivery_and_archive_problems(self):
        for index, timestamp in enumerate((self.old, self.start), 1):
            db.session.add_all([
                models.DmsDocument(id=str(index), document_type="test", entity_type="commission", entity_id=index,
                                   filename="file", storage_name="file", sha256="hash", context={}, status="failed",
                                   available_at=self.now, created_at=timestamp),
                models.PushDelivery(batch_id=str(index), device_id=1, user_id=self.worker_id, device_token="test",
                                    event_type="test", title="Test", body="Test", payload={}, state="failed", created_at=timestamp),
                models.CommissionCompletionNotification(commission_id=index, state="failed", available_at=timestamp),
                models.ExternalCommissionAssignmentMail(commission_id=index, external_craftsman_id=1,
                                                         assignment_version=1, state="failed", created_at=timestamp),
                models.ProcessInfoDelivery(process_info_id=str(index), version=1, commission_id=index,
                                           recipient_key="test", recipient_email="test@example.invalid", recipient_name="Test",
                                           channel="email", destination_key="test", state="failed", available_at=timestamp),
                models.ProcessInfoThread(process_erp_id=index, last_error="Fehler", updated_at=timestamp),
                models.SafetyInspectionProtocol(job_id=index, version_number=1, document_filename="file",
                                                document_sha256="hash", created_by_user_id=self.worker_id,
                                                dms_archive_status="failed", dms_archive_attempted_at=timestamp),
            ])
        db.session.commit()
        metrics = self.metrics()
        for key in ("dms_failed", "documents_in_queue", "dms_upload_errors", "push_failed", "completion_mail_failed",
                    "external_mail_failed", "process_delivery_failed", "process_sync_failed", "safety_archive_failed"):
            self.assertEqual(metrics[key], 1, key)
        self.assertEqual(metrics["dms_oldest_seconds"], 20 * 86400)

    def test_old_problems_expire_but_a_missing_worker_still_triggers_an_alarm(self):
        db.session.add(models.WebhookEvent(payload={}, received_at=self.old, message="Fehler"))
        db.session.commit()
        metrics = self.metrics()
        self.assertEqual(metrics["webhooks_oldest_seconds"], 0)
        self.assertEqual(metrics["status_code"], 0)
        db.session.get(models.HealthHeartbeat, "worker").last_seen_at = self.old
        db.session.commit()
        metrics = self.metrics()
        self.assertEqual(metrics["worker_age_seconds"], 20 * 86400 + 1)
        self.assertEqual(metrics["status_code"], 2)
        self.assertEqual(self.client.get("/health/live").json["prtg"]["text"], metrics["status_message"])

    def test_mobile_delivery_issues_are_filtered_without_changing_retry_data(self):
        db.session.add(models.Commission(id=1, user_id=self.worker_id))
        for index, timestamp in enumerate((self.old, self.start), 1):
            db.session.add_all([
                models.MobileSyncDelivery(id=f"mobile-{index}", user_id=self.worker_id, kind="status", payload={},
                                          state="expired", created_at=timestamp, error="Test"),
                models.ErpOutboxOperation(id=index, commission_id=1, operation_type="complete_commission",
                                          idempotency_key=str(index), state="failed", created_at=timestamp),
                models.ProcessInfo(id=str(index), sender_user_id=self.worker_id, process_erp_id=index,
                                   direction="craftsman", body="Test", erp_body="Test", state="failed", created_at=timestamp),
            ])
        db.session.commit()
        token = create_access_token(identity=str(self.worker_id))
        response = self.client.get("/api/mobile/delivery-issues", headers={"Authorization": "Bearer " + token})
        self.assertEqual({item["id"] for item in response.json["items"]}, {"mobile-2", "erp:2", "info:2"})
        self.assertEqual(models.MobileSyncDelivery.query.count(), 2)
        self.assertEqual(models.ErpOutboxOperation.query.count(), 2)
        self.assertEqual(models.ProcessInfo.query.count(), 2)


class SyncHealthMigrationTests(unittest.TestCase):
    def test_existing_document_errors_survive_upgrade_and_downgrade(self):
        scripts = ScriptDirectory(str(Path(__file__).resolve().parents[1] / "migrations"))
        migration = scripts.get_revision("2abeb89e30d6").module
        self.assertEqual(len(scripts.get_heads()), 1)
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        with engine.begin() as connection, Operations.context(MigrationContext.configure(connection)):
            connection.execute(text("CREATE TABLE commission (id INTEGER PRIMARY KEY, document_sync_error TEXT)"))
            connection.execute(text("INSERT INTO commission VALUES (1, 'Fehler')"))
            migration.upgrade()
            self.assertEqual(connection.execute(text(
                "SELECT document_sync_error, document_sync_failed_at FROM commission"
            )).one(), ("Fehler", None))
            migration.downgrade()
            self.assertEqual(connection.execute(text("SELECT * FROM commission")).one(), (1, "Fehler"))
