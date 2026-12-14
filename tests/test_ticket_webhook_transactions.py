import importlib
import os
import sys
import tempfile
import types
import unittest
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path
from threading import Barrier
from time import monotonic
from unittest.mock import Mock, patch

from flask import Flask
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import event, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, aliased, joinedload, selectinload


class TicketWebhookTransactionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory()
        cls.database_url = os.environ.get(
            "DATLAEUFT_TEST_DATABASE_URL",
            "sqlite:///" + str(Path(cls.directory.name) / "tickets.sqlite"),
        )
        database_url = make_url(cls.database_url)
        if database_url.get_backend_name() != "sqlite" and not (
            database_url.database or ""
        ).startswith("datlaeuft_test_"):
            raise ValueError("Für diese Tests ist eine eigene Testdatenbank erforderlich.")
        cls.db = SQLAlchemy()
        cls.app = Flask(__name__)
        cls.app.config["SQLALCHEMY_DATABASE_URI"] = cls.database_url
        cls.db.init_app(cls.app)
        cls.package_name = "_ticket_webhook_test_app"
        package = types.ModuleType(cls.package_name)
        package.__path__ = [str(Path(__file__).resolve().parents[1] / "app")]
        cls.settings = Mock()
        setting_names = (
            "OPENAI_ENABLED", "OPENAI_API_KEY", "OPENAI_MODEL",
            "OPENAI_TIMEOUT_SECONDS", "TICKET_AI_PREFETCH_ENABLED",
        )
        dependencies = {
            "extensions": {"db": cls.db, "jwt": Mock()},
            "settings": {
                "settings": cls.settings,
                "SettingKeys": types.SimpleNamespace(**{
                    name: name for name in setting_names
                }),
            },
            "wowiport": {
                "WowiportService": Mock(), "ERP_OPERATION_STATUS": {}, "CommissionStatusConflict": RuntimeError,
                "mark_commission_deleted": Mock(), "sync_commission_from_erp": Mock(),
            },
            "external_craftsman_service": {
                "available_external_craftsmen": Mock(),
                "process_external_assignment_mail_batch": Mock(),
            },
            "object_directory": {"commission_service_positions": Mock()},
            "workflow_notifications": {"process_workflow_notification_batch": Mock()},
            "openai_service": {
                "TICKET_ANALYSIS_PROMPT_VERSION": "test",
                "analyze_ticket_content": Mock(),
            },
            "document_sync": {"sync_commission_documents": Mock()},
            "push_service": {
                "enqueue_commission_push": Mock(), "process_push_batch": Mock(),
                "requeue_stale_push_deliveries": Mock(),
            },
            "process_info_service": {
                "process_process_info_work": Mock(), "sync_process_infos": Mock(),
            },
            "tenant_notifications": {"process_tenant_notification_batch": Mock()},
            "tenant_sms_notifications": {"process_tenant_sms_notification_batch": Mock()},
            "completion_notifications": {"process_completion_notification_batch": Mock()},
            "dms_service": {"process_dms_batch": Mock()},
        }
        cls.modules = {cls.package_name: package}
        for name, attributes in dependencies.items():
            module = types.ModuleType(cls.package_name + "." + name)
            module.__dict__.update(attributes)
            cls.modules[module.__name__] = module
        cls.module_patch = patch.dict(sys.modules, cls.modules)
        cls.module_patch.start()
        cls.addClassCleanup(cls.module_patch.stop)
        cls.addClassCleanup(cls.directory.cleanup)
        cls.models = importlib.import_module(cls.package_name + ".models")
        cls.ticket_service = importlib.import_module(cls.package_name + ".ticket_service")
        cls.ai_service = importlib.import_module(cls.package_name + ".ticket_ai_service")
        cls.blacklist = importlib.import_module(cls.package_name + ".blacklist")
        cls.blacklist.init_blacklist(cls.app)
        cls.addClassCleanup(event.remove, Session, "do_orm_execute", cls.blacklist.apply_blacklist_filter)
        for event_name in ("after_flush", "after_commit", "after_rollback"):
            cls.addClassCleanup(event.remove, Session, event_name, cls.blacklist.clear_blacklist_cache)
        sys.modules["app"] = package
        sys.modules["app.models"] = cls.models
        cls.erp_sync = importlib.import_module(cls.package_name + ".erp_sync")
        cls.tables = [model.__table__ for model in (
            cls.models.TicketMirror, cls.models.TicketAiJob,
            cls.models.WebhookEvent, cls.models.AuditLog,
            cls.models.CommissionTicketLink,
            cls.models.BlacklistEntry,
            cls.models.User, cls.models.ExternalCraftsman,
            cls.models.WowiResponsibleOfficial, cls.models.WowiEconomicUnit,
            cls.models.WowiEconomicUnitJurisdiction,
        )]

    def setUp(self):
        self.context = self.app.app_context()
        self.context.push()
        self.addCleanup(self.context.pop)
        self.addCleanup(self.db.session.remove)
        with self.db.engine.begin() as connection:
            if connection.dialect.name in {"mysql", "mariadb"}:
                connection.execute(text("SET FOREIGN_KEY_CHECKS=0"))
            self.db.metadata.drop_all(connection, tables=self.tables)
            self.db.metadata.create_all(connection, tables=self.tables)
            if connection.dialect.name in {"mysql", "mariadb"}:
                connection.execute(text("SET FOREIGN_KEY_CHECKS=1"))
        self.settings.get.side_effect = {
            "OPENAI_ENABLED": True, "OPENAI_API_KEY": "test-key",
            "OPENAI_MODEL": "test-model", "OPENAI_TIMEOUT_SECONDS": 30,
            "TICKET_AI_PREFETCH_ENABLED": True,
        }.get
        self.row = {
            "Id": 12318, "Subject": "Wasserhahn", "Content": "Wasserhahn tropft",
            "TimeReceived": "2026-11-09T17:16:57Z", "Comments": [],
            "Status": {"Id": 1, "Code": "Open"},
            "Priority": {"Id": 1, "Code": "Normal"},
        }
        self.service = Mock()
        self.service.get_ticket_rows.return_value = [self.row]
        self.service.get_priority_ticket_rows.return_value = []
        self.service_patch = patch.object(
            self.erp_sync, "WowiportService", return_value=self.service,
        )
        self.service_patch.start()
        self.addCleanup(self.service_patch.stop)
        ticket = self.models.TicketMirror(
            erp_id=12318, subject=self.row["Subject"],
            source_signature=self.ticket_service.ticket_signature(self.row),
            state=self.models.TicketMirrorState.NEW.value,
            ai_state=self.models.TicketAiState.PROCESSING.value,
        )
        event = self.models.WebhookEvent(
            entity_type="Ticket", entity_id=12318, action="Updated", payload={},
        )
        self.db.session.add_all([ticket, event])
        self.db.session.flush()
        self.ticket_id, self.event_id = ticket.id, event.id
        self.db.session.commit()
        self.db.session.remove()

    def complete_ai(self):
        with self.app.app_context(), Session(self.db.engine) as writer:
            if writer.bind.dialect.name in {"mysql", "mariadb"}:
                writer.execute(text("SET SESSION innodb_lock_wait_timeout=1"))
            ticket = writer.get(self.models.TicketMirror, self.ticket_id)
            ticket.ai_state = self.models.TicketAiState.READY.value
            ticket.ai_title = "KI-Ergebnis erhalten"
            writer.commit()

    def test_ai_completion_during_api_request_does_not_fail_webhook(self):
        def fetch_rows(**kwargs):
            self.complete_ai()
            return [self.row]

        self.service.get_ticket_rows.side_effect = fetch_rows
        self.assertEqual(self.erp_sync.process_webhook_batch(1), 1)
        event = self.db.session.get(self.models.WebhookEvent, self.event_id)
        ticket = self.db.session.get(self.models.TicketMirror, self.ticket_id)
        self.assertTrue(event.processed, event.message)
        self.assertEqual(event.attempt_count, 1)
        self.assertEqual(ticket.ai_state, self.models.TicketAiState.READY.value)
        self.assertEqual(ticket.ai_title, "KI-Ergebnis erhalten")

    def test_webhook_claim_starts_fresh_after_an_earlier_read(self):
        if self.db.engine.dialect.name not in {"mysql", "mariadb"}:
            self.skipTest("Dieser Test benötigt InnoDB-Snapshot-Isolation.")
        self.db.session.execute(select(self.models.TicketMirror.id)).all()
        with self.db.engine.begin() as writer:
            writer.execute(
                self.db.update(self.models.WebhookEvent.__table__)
                .where(self.models.WebhookEvent.id == self.event_id)
                .values(action="Created")
            )
        self.assertEqual(self.erp_sync.claim_webhook_event(), self.event_id)
        self.assertFalse(self.db.session().in_transaction())
        webhook = self.db.session.get(self.models.WebhookEvent, self.event_id)
        self.assertEqual(webhook.action, "Created")
        self.assertEqual(webhook.attempt_count, 1)

    def test_webhook_claim_retries_conflicts_without_duplicate_processing(self):
        commit = self.db.session.commit
        for error_code in (1020, 1205, 1213):
            with self.subTest(error_code=error_code):
                webhook = self.db.session.get(self.models.WebhookEvent, self.event_id)
                webhook.processed = False
                webhook.processing_at = None
                webhook.attempt_count = 0
                self.db.session.commit()
                failed = False
                previous_reads = self.service.get_ticket_rows.call_count

                def conflicting_commit():
                    nonlocal failed
                    if not failed:
                        failed = True
                        self.db.session.flush()
                        raise OperationalError("UPDATE webhook_event", {}, Exception(error_code, "Konflikt"))
                    return commit()

                with patch.object(self.db.session, "commit", side_effect=conflicting_commit), self.assertLogs(self.app.logger, level="WARNING"):
                    self.assertEqual(self.erp_sync.process_webhook_batch(1), 1)
                webhook = self.db.session.get(self.models.WebhookEvent, self.event_id)
                self.assertTrue(webhook.processed, webhook.message)
                self.assertIsNone(webhook.processing_at)
                self.assertEqual(webhook.attempt_count, 1)
                self.assertEqual(self.service.get_ticket_rows.call_count, previous_reads + 1)

    def test_webhook_claim_limits_retries_and_preserves_unclaimed_events(self):
        conflict = OperationalError("SELECT webhook_event", {}, Exception(1020, "Konflikt"))
        with patch.object(self.erp_sync, "_claim_webhook_event", side_effect=conflict) as claim:
            with self.assertLogs(self.app.logger, level="WARNING"), self.assertRaises(OperationalError):
                self.erp_sync.claim_webhook_event()
        self.assertEqual(claim.call_count, 3)
        webhook = self.db.session.get(self.models.WebhookEvent, self.event_id)
        self.assertFalse(webhook.processed)
        self.assertIsNone(webhook.processing_at)
        self.assertEqual(webhook.attempt_count, 0)

    def test_webhook_claim_does_not_retry_unrelated_database_errors(self):
        error = OperationalError("SELECT webhook_event", {}, Exception(1146, "Tabelle fehlt"))
        with patch.object(self.erp_sync, "_claim_webhook_event", side_effect=error) as claim:
            with self.assertRaises(OperationalError):
                self.erp_sync.claim_webhook_event()
        self.assertEqual(claim.call_count, 1)

    def test_empty_webhook_claim_leaves_no_open_transaction(self):
        webhook = self.db.session.get(self.models.WebhookEvent, self.event_id)
        webhook.processed = True
        self.db.session.commit()
        self.assertIsNone(self.erp_sync.claim_webhook_event())
        self.assertFalse(self.db.session().in_transaction())

    def test_changed_source_invalidates_concurrently_completed_analysis(self):
        self.settings.get.side_effect = lambda name: False

        def fetch_rows(**kwargs):
            self.complete_ai()
            row = deepcopy(self.row)
            row["Content"] = "Wasserhahn undicht, zusätzlich Wasserschaden"
            return [row]

        self.service.get_ticket_rows.side_effect = fetch_rows
        self.erp_sync.process_webhook_batch(1)
        ticket = self.db.session.get(self.models.TicketMirror, self.ticket_id)
        event = self.db.session.get(self.models.WebhookEvent, self.event_id)
        self.assertTrue(event.processed, event.message)
        self.assertEqual(ticket.ai_state, self.models.TicketAiState.STALE.value)
        self.assertIn("Wasserschaden", ticket.content_excerpt)

    def test_ticket_lock_is_released_before_priority_api_request(self):
        def fetch_priorities(**kwargs):
            self.complete_ai()
            return []

        self.service.get_priority_ticket_rows.side_effect = fetch_priorities
        self.erp_sync.process_webhook_batch(1)
        event = self.db.session.get(self.models.WebhookEvent, self.event_id)
        self.assertTrue(event.processed, event.message)
        self.service.get_priority_ticket_rows.assert_called_once()

    def test_ai_claim_starts_fresh_after_reading_configuration(self):
        self.db.session.add(self.models.TicketAiJob(
            ticket_id=self.ticket_id, source_signature="test", automatic=True,
        ))
        self.db.session.commit()
        get_setting = self.settings.get.side_effect

        def load_setting(name):
            if name == "OPENAI_TIMEOUT_SECONDS":
                self.db.session.get(self.models.WebhookEvent, self.event_id)
                self.complete_ai()
            return get_setting(name)

        self.settings.get.side_effect = load_setting
        claim = self.ai_service.claim_ticket_ai()
        self.assertIsNotNone(claim)
        self.assertEqual(claim.ticket_id, self.ticket_id)
        ticket = self.db.session.get(self.models.TicketMirror, self.ticket_id)
        self.assertEqual(ticket.ai_state, self.models.TicketAiState.PROCESSING.value)

    def test_concurrent_claims_and_requeues_do_not_raise_database_conflicts(self):
        if self.db.engine.dialect.name not in {"mysql", "mariadb"}:
            self.skipTest("Dieser Test benötigt InnoDB-Zeilensperren.")
        tickets = [self.db.session.get(self.models.TicketMirror, self.ticket_id)]
        for index in range(15):
            ticket = self.models.TicketMirror(
                erp_id=20000 + index, subject="Parallel verarbeiten",
                source_signature=f"source-{index}",
                state=self.models.TicketMirrorState.NEW.value,
                ai_state=self.models.TicketAiState.QUEUED.value,
            )
            self.db.session.add(ticket)
            tickets.append(ticket)
        self.db.session.flush()
        ticket_ids = [ticket.id for ticket in tickets]
        for ticket in tickets:
            self.db.session.add(self.models.TicketAiJob(
                ticket_id=ticket.id, source_signature=ticket.source_signature,
            ))
        self.db.session.commit()
        self.db.session.remove()
        barrier = Barrier(3)
        deadline = monotonic() + 4

        def exercise_queue(publish):
            actions = 0
            failures = []
            with self.app.app_context():
                try:
                    self.db.session.execute(text("SET SESSION innodb_lock_wait_timeout=1"))
                    barrier.wait(timeout=10)
                    while monotonic() < deadline:
                        try:
                            if publish:
                                self.db.session.rollback()
                                ticket = (
                                    self.models.TicketMirror.query
                                    .filter_by(id=ticket_ids[actions % len(ticket_ids)])
                                    .populate_existing().with_for_update().one()
                                )
                                ticket.source_signature = f"changed-{actions}"
                                self.ai_service.enqueue_ticket_ai(ticket)
                                self.db.session.commit()
                            else:
                                claim = self.ai_service.claim_ticket_ai()
                                if claim is not None:
                                    self.ai_service.settle_ticket_ai(
                                        claim, self.ai_service.TicketAiChanged(),
                                    )
                            actions += 1
                        except OperationalError as error:
                            self.db.session.rollback()
                            failures.append((error.orig.args[0], str(error.orig)))
                finally:
                    self.db.session.remove()
            return actions, failures

        with ThreadPoolExecutor(max_workers=3) as executor:
            futures = [executor.submit(exercise_queue, role) for role in (True, False, False)]
            results = [future.result(timeout=20) for future in futures]
        failures = [failure for _, errors in results for failure in errors]
        counts = dict(Counter(code for code, _ in failures))
        self.assertTrue(all(actions > 0 for actions, _ in results))
        self.assertEqual(len(failures), 0, f"Datenbankkonflikte: {counts}; {failures[:3]}")

    def test_queue_change_after_blacklist_read_does_not_abort_claim(self):
        if self.db.engine.dialect.name not in {"mysql", "mariadb"}:
            self.skipTest("Dieser Test benötigt InnoDB-Snapshot-Isolation.")
        self.db.session.add(self.models.TicketAiJob(
            ticket_id=self.ticket_id, source_signature="initial",
        ))
        self.db.session.commit()
        load_ids = self.blacklist.blacklist_ids
        changed = False

        def concurrent_change(target_type):
            nonlocal changed
            blocked = load_ids(target_type)
            if not changed:
                changed = True
                with self.db.engine.begin() as writer:
                    writer.execute(
                        self.db.update(self.models.TicketAiJob.__table__)
                        .where(self.models.TicketAiJob.ticket_id == self.ticket_id)
                        .values(revision=2)
                    )
            return blocked

        with patch.object(self.blacklist, "blacklist_ids", side_effect=concurrent_change):
            claim = self.ai_service.claim_ticket_ai()
        self.assertIsNotNone(claim)
        self.assertEqual(claim.ticket_id, self.ticket_id)

    def seed_blacklisted_user(self):
        allowed = self.models.User(email="allowed@example.test", display_name="Freigegeben")
        blocked = self.models.User(email="blocked@example.test", display_name="Gesperrt")
        self.db.session.add_all([allowed, blocked])
        self.db.session.flush()
        allowed_id, blocked_id = allowed.id, blocked.id
        self.db.session.add(self.models.BlacklistEntry(
            target_type="user", target_id=blocked_id, name_snapshot="Gesperrt",
        ))
        ticket = self.db.session.get(self.models.TicketMirror, self.ticket_id)
        ticket.ai_assigned_user_id = blocked_id
        self.db.session.commit()
        return allowed_id, blocked_id

    def test_ticket_lock_does_not_load_blacklist_data(self):
        with patch.object(self.blacklist, "blacklist_ids", side_effect=AssertionError("Zusätzliche Leseabfrage")):
            ticket = (
                self.models.TicketMirror.query.filter_by(id=self.ticket_id)
                .with_for_update().one()
            )
            self.assertEqual(ticket.id, self.ticket_id)

    def test_blacklist_still_filters_users_aliases_joins_and_subqueries(self):
        allowed_id, _ = self.seed_blacklisted_user()
        user_alias = aliased(self.models.User)
        queries = [
            (select(self.models.User.id), [allowed_id]),
            (select(user_alias.id), [allowed_id]),
            (
                select(self.models.TicketMirror.id).join(
                    self.models.User,
                    self.models.TicketMirror.ai_assigned_user_id == self.models.User.id,
                ), [],
            ),
            (
                select(self.models.TicketMirror.id).where(
                    self.models.TicketMirror.ai_assigned_user_id.in_(select(self.models.User.id)),
                ), [],
            ),
        ]
        for query, expected in queries:
            with self.subTest(query=str(query)):
                self.db.session.rollback()
                self.assertEqual(list(self.db.session.scalars(query)), expected)

    def test_blacklist_still_filters_selectin_and_lazy_relationships(self):
        self.seed_blacklisted_user()
        for loader in (None, selectinload):
            with self.subTest(loader=loader):
                self.db.session.remove()
                query = select(self.models.TicketMirror).filter_by(id=self.ticket_id)
                if loader is not None:
                    query = query.options(loader(self.models.TicketMirror.ai_assigned_user))
                ticket = self.db.session.scalars(query).one()
                self.assertIsNone(ticket.ai_assigned_user)

    def test_joined_relationship_keeps_existing_blacklist_hook(self):
        self.seed_blacklisted_user()
        self.db.session.remove()
        with patch.object(self.blacklist, "blacklist_ids", wraps=self.blacklist.blacklist_ids) as load_ids:
            self.db.session.scalars(
                select(self.models.TicketMirror).options(
                    joinedload(self.models.TicketMirror.ai_assigned_user),
                )
            ).one()
        self.assertTrue(load_ids.called)

    def test_explicit_blacklist_bypass_is_preserved(self):
        allowed_id, blocked_id = self.seed_blacklisted_user()
        with self.blacklist.include_blacklisted():
            ids = list(self.db.session.scalars(select(self.models.User.id).order_by(self.models.User.id)))
        self.assertEqual(ids, [allowed_id, blocked_id])

    def test_new_ticket_and_ai_job_are_saved_together(self):
        ticket = self.db.session.get(self.models.TicketMirror, self.ticket_id)
        self.db.session.delete(ticket)
        self.db.session.commit()
        self.erp_sync.process_webhook_batch(1)
        ticket = self.models.TicketMirror.query.filter_by(erp_id=12318).one()
        job = self.db.session.get(self.models.TicketAiJob, ticket.id)
        event = self.db.session.get(self.models.WebhookEvent, self.event_id)
        self.assertTrue(event.processed, event.message)
        self.assertEqual(ticket.ai_state, self.models.TicketAiState.QUEUED.value)
        self.assertIsNotNone(job)
        self.assertEqual(job.source_signature, ticket.source_signature)

    def test_deleted_ticket_is_processed_without_ticket_api_request(self):
        event = self.db.session.get(self.models.WebhookEvent, self.event_id)
        event.action = "Deleted"
        self.db.session.commit()
        self.erp_sync.process_webhook_batch(1)
        event = self.db.session.get(self.models.WebhookEvent, self.event_id)
        ticket = self.db.session.get(self.models.TicketMirror, self.ticket_id)
        self.assertTrue(event.processed, event.message)
        self.assertIsNotNone(ticket.deleted_at)
        self.service.get_ticket_rows.assert_not_called()
        self.service.get_priority_ticket_rows.assert_not_called()

    def test_priority_failure_keeps_mirror_and_retries_unprocessed_event(self):
        row = deepcopy(self.row)
        row["Subject"] = "Aktualisierter Betreff"
        self.service.get_ticket_rows.return_value = [row]
        self.service.get_priority_ticket_rows.side_effect = RuntimeError("API nicht erreichbar")
        with self.assertLogs(self.app.logger, level="ERROR"):
            self.erp_sync.process_webhook_batch(1)
        event = self.db.session.get(self.models.WebhookEvent, self.event_id)
        ticket = self.db.session.get(self.models.TicketMirror, self.ticket_id)
        job = self.db.session.get(self.models.TicketAiJob, self.ticket_id)
        self.assertFalse(event.processed)
        self.assertIsNotNone(event.next_attempt_at)
        self.assertEqual(ticket.subject, "Aktualisierter Betreff")
        revision = job.revision
        event.next_attempt_at = self.models.utc_now()
        self.db.session.commit()
        self.service.get_priority_ticket_rows.side_effect = None
        self.erp_sync.process_webhook_batch(1)
        self.assertTrue(self.db.session.get(self.models.WebhookEvent, self.event_id).processed)
        self.assertEqual(self.db.session.get(self.models.TicketAiJob, self.ticket_id).revision, revision)

    def test_api_failure_does_not_change_ticket(self):
        self.service.get_ticket_rows.side_effect = RuntimeError("API nicht erreichbar")
        with self.assertLogs(self.app.logger, level="ERROR"):
            self.erp_sync.process_webhook_batch(1)
        event = self.db.session.get(self.models.WebhookEvent, self.event_id)
        ticket = self.db.session.get(self.models.TicketMirror, self.ticket_id)
        self.assertFalse(event.processed)
        self.assertEqual(ticket.ai_state, self.models.TicketAiState.PROCESSING.value)
        self.assertEqual(ticket.subject, "Wasserhahn")
        self.assertEqual(self.models.AuditLog.query.count(), 0)


if __name__ == "__main__":
    unittest.main()
