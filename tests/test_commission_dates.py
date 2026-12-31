import ast
import importlib
import sys
import types
import unittest
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from flask import Flask
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import event
from sqlalchemy.exc import OperationalError


class CommissionDateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = SQLAlchemy()
        cls.app = Flask(__name__)
        cls.app.config.update(SQLALCHEMY_DATABASE_URI="sqlite://", TESTING=True)
        cls.db.init_app(cls.app)
        cls.package_name = "_commission_dates_test_app"
        source_directory = Path(__file__).resolve().parents[1] / "app"
        package = types.ModuleType(cls.package_name)
        package.__path__ = [str(source_directory)]
        extensions = types.ModuleType(cls.package_name + ".extensions")
        extensions.db = cls.db
        cls.modules = {cls.package_name: package, extensions.__name__: extensions}
        source_names = ("wowiport", "erp_sync", "commission_workflow_service")
        for source_name in source_names:
            source = ast.parse((source_directory / (source_name + ".py")).read_text())
            for node in ast.walk(source):
                if not isinstance(node, ast.ImportFrom) or node.level != 1:
                    continue
                if node.module in {"models", "extensions", "utils", *source_names}:
                    continue
                module_name = cls.package_name + "." + node.module
                module = cls.modules.setdefault(module_name, types.ModuleType(module_name))
                for item in node.names:
                    setattr(module, item.name, Mock())
        cls.modules[cls.package_name + ".settings"].settings.get.return_value = False
        module_patch = patch.dict(sys.modules, cls.modules)
        module_patch.start()
        cls.addClassCleanup(module_patch.stop)
        cls.models = importlib.import_module(cls.package_name + ".models")
        sys.modules["app.models"] = cls.models
        cls.wowiport = importlib.import_module(cls.package_name + ".wowiport")
        cls.outbox = importlib.import_module(cls.package_name + ".erp_sync")
        cls.workflow = importlib.import_module(cls.package_name + ".commission_workflow_service")
        cls.tables = [model.__table__ for model in (
            cls.models.User, cls.models.ExternalCraftsman, cls.models.Commission,
            cls.models.CommissionPosition, cls.models.ErpOutboxOperation, cls.models.WebhookEvent,
        )]

    def setUp(self):
        context = self.app.app_context()
        context.push()
        self.addCleanup(context.pop)
        self.addCleanup(self.db.session.remove)
        self.db.metadata.drop_all(self.db.engine, tables=self.tables)
        self.db.metadata.create_all(self.db.engine, tables=self.tables)
        self.now = datetime(2026, 11, 12, 12, tzinfo=timezone.utc)
        self.previous_date = datetime(2026, 11, 5, 10, tzinfo=timezone.utc)
        self.user = self.models.User(email="dates@example.invalid", display_name="Testbenutzer")
        self.db.session.add(self.user)
        self.db.session.commit()

    def commission(self, **values):
        defaults = {
            "erp_id": 100, "erp_idnum": "A-100", "status_id": 7,
            "status_code": "Accepted", "local_status": "in_progress",
            "status_changed_at": self.previous_date,
        }
        defaults.update(values)
        commission = self.models.Commission(**defaults)
        self.db.session.add(commission)
        self.db.session.commit()
        return commission

    def synchronize(self, **values):
        payload = {
            "Id": 100, "IdNum": "A-100", "RecordingDate": "2026-10-01",
            "CommissionStatus": {"Id": 7, "Code": "Accepted"},
            "AcceptanceDate": "2026-11-05",
        }
        payload.update(values)
        with patch.object(self.wowiport, "utc_now", return_value=self.now):
            commission = self.wowiport.upsert_commission(payload)
            self.db.session.commit()
        return commission

    def assert_status_date(self, commission, expected):
        actual = commission.status_changed_at
        self.assertEqual(actual.replace(tzinfo=timezone.utc) if actual else None, expected)

    def execute_and_finish(self, operation_id, service):
        result = self.outbox.execute_outbox_operation(operation_id, service)
        self.outbox.finish_outbox_operation(operation_id, result, service=service)

    def creation_batch(self):
        pending = self.commission(erp_id=None, erp_idnum=None, local_status="recorded", status_id=None, status_code=None)
        next_commission = self.commission(
            erp_id=200, erp_idnum="A-200", status_id=12, status_code="WaitForCraftsmanFeedback", craftsman_erp_id=101,
        )
        creation = self.outbox.enqueue_erp_operation(pending, self.models.ErpOperationType.CREATE_COMMISSION, "create-conflict")
        following = self.outbox.enqueue_erp_operation(next_commission, self.models.ErpOperationType.ACCEPT_COMMISSION, "after-conflict")
        self.db.session.commit()
        service = Mock()
        service.create_commission_waiting_for_acceptance.return_value = types.SimpleNamespace(
            data={"Id": 52151, "IdNum": "01-2026-10826-03"},
        )
        return pending, creation, following, service

    def assert_creation_failed_and_worker_continued(self, pending, creation, following):
        self.assertTrue(self.db.session.is_active)
        self.assertIsNone(pending.erp_id)
        self.assertEqual(pending.local_status, "recorded")
        self.assertEqual(pending.erp_sync_state, "failed")
        self.assertEqual(creation.state, "failed")
        self.assertIsNone(creation.locked_at)
        self.assertNotIn("This Session's transaction has been rolled back", creation.last_error)
        self.assertEqual(following.state, "succeeded")

    def test_creation_identity_conflict_preserves_both_orders_and_continues_the_outbox(self):
        existing = self.commission(erp_id=52151, title="Bereits zugeordneter Auftrag")
        pending, creation, following, service = self.creation_batch()
        with patch.object(self.outbox, "WowiportService", return_value=service), patch.object(self.outbox, "audit"):
            with patch.object(self.outbox, "sync_commission_documents") as documents:
                with self.assertLogs(self.app.logger, level="WARNING"):
                    self.assertEqual(self.outbox.process_outbox_batch(2), 2)
        self.assert_creation_failed_and_worker_continued(pending, creation, following)
        self.assertEqual(creation.payload["retry_mode"], "manual")
        self.assertEqual(creation.payload["execution_result"]["data"]["erp_id"], 52151)
        self.assertIn("Wowiport-ID 52151", creation.last_error)
        self.assertIn(f"lokalen Auftrag {existing.id}", creation.last_error)
        self.assertEqual(existing.erp_id, 52151)
        self.assertEqual(existing.title, "Bereits zugeordneter Auftrag")
        documents.assert_not_called()
        service.mark_commission_accepted.assert_called_once_with(200)

    def test_identity_conflict_during_flush_keeps_the_original_error_and_skips_documents(self):
        pending, creation, following, service = self.creation_batch()
        session = self.db.session()
        injected = False

        def inject_conflict(session, flush_context, instances):
            nonlocal injected
            if not injected and pending.erp_id == 52151:
                injected = True
                session.add(self.models.Commission(erp_id=52151))

        event.listen(session, "before_flush", inject_conflict)
        self.addCleanup(event.remove, session, "before_flush", inject_conflict)
        with patch.object(self.outbox, "WowiportService", return_value=service), patch.object(self.outbox, "audit"):
            with patch.object(self.outbox, "sync_commission_documents") as documents:
                with self.assertLogs(self.app.logger, level="ERROR"):
                    self.assertEqual(self.outbox.process_outbox_batch(2), 2)
        self.assertTrue(injected)
        self.assert_creation_failed_and_worker_continued(pending, creation, following)
        self.assertIn("UNIQUE constraint failed", creation.last_error)
        self.assertIsNone(self.models.Commission.query.filter_by(erp_id=52151).one_or_none())
        documents.assert_not_called()

    def test_document_flush_failure_rolls_back_before_continuing_the_outbox(self):
        pending, creation, following, service = self.creation_batch()

        def fail_documents(**kwargs):
            self.db.session.add(self.models.Commission(erp_id=52151))
            self.db.session.flush()

        with patch.object(self.outbox, "WowiportService", return_value=service), patch.object(self.outbox, "audit"):
            with patch.object(self.outbox, "sync_commission_documents", side_effect=fail_documents):
                with self.assertLogs(self.app.logger, level="ERROR"):
                    self.assertEqual(self.outbox.process_outbox_batch(2), 2)
        self.assert_creation_failed_and_worker_continued(pending, creation, following)
        self.assertIn("UNIQUE constraint failed", creation.last_error)
        self.assertIsNone(pending.document_sync_error)

    def test_document_api_failure_and_retry_of_the_same_identity_keep_the_order_link(self):
        pending, creation, following, service = self.creation_batch()
        pending.erp_id = 52151
        pending.erp_idnum = "01-2026-10826-03"
        self.db.session.commit()
        with patch.object(self.outbox, "WowiportService", return_value=service), patch.object(self.outbox, "audit"):
            with patch.object(self.outbox, "sync_commission_documents", side_effect=RuntimeError("Dokumentabruf fehlgeschlagen")):
                with self.assertLogs(self.app.logger, level="ERROR"):
                    self.assertEqual(self.outbox.process_outbox_batch(2), 2)
        self.assertEqual(creation.state, "succeeded")
        self.assertEqual(following.state, "succeeded")
        self.assertEqual(pending.erp_id, 52151)
        self.assertEqual(pending.local_status, "waiting_for_acceptance")
        self.assertEqual(pending.document_sync_error, "Dokumentabruf fehlgeschlagen")
        self.assertIsNotNone(pending.document_sync_failed_at)
        self.assertTrue(self.db.session.is_active)

    def test_context_and_location_database_errors_reach_the_transaction_owner(self):
        commission = self.commission()
        error = OperationalError("UPDATE wowi_use_unit", {}, Exception(1205, "Lock wait timeout exceeded"))
        service = Mock()
        service.get_commission_context.side_effect = error
        with self.assertRaises(OperationalError) as raised:
            self.wowiport.refresh_commission_context_safely(commission, service, 100, None)
        self.assertIs(raised.exception, error)
        location = self.modules[self.package_name + ".location_sync"]
        with patch.object(location, "sync_wowi_use_unit", side_effect=error):
            with self.assertRaises(OperationalError) as raised:
                self.wowiport.apply_commission_context(commission, {"use_unit_id": 3003})
        self.assertIs(raised.exception, error)
        service.get_commission_context.side_effect = None
        service.get_commission_context.return_value = {"use_unit_id": 3003}
        with patch.object(location, "sync_wowi_use_unit", side_effect=error):
            with self.assertRaises(OperationalError) as raised:
                self.wowiport.refresh_commission_context_safely(commission, service, 100, None)
        self.assertIs(raised.exception, error)

    def test_document_api_failure_keeps_the_order_and_records_the_error(self):
        commission = self.commission()
        commission.title = "Geänderter Auftrag"
        with patch.object(self.wowiport, "sync_commission_documents", side_effect=RuntimeError("Dokumentabruf fehlgeschlagen")):
            with self.assertLogs(self.app.logger, level="ERROR"):
                self.wowiport.sync_commission_documents_safely(commission, Mock())
        self.db.session.commit()
        self.assertEqual(commission.title, "Geänderter Auftrag")
        self.assertEqual(commission.document_sync_error, "Dokumentabruf fehlgeschlagen")
        self.assertIsNotNone(commission.document_sync_failed_at)

    def test_document_database_failure_requeues_the_webhook_without_a_rollback_followup_error(self):
        commission = self.commission(title="Vorheriger Auftrag")
        commission_id = commission.id
        failed_event = self.models.WebhookEvent(entity_type="Commission", entity_id=100, action="Updated", payload={})
        next_event = self.models.WebhookEvent(entity_type="Commission", entity_id=200, action="Updated", payload={})
        self.db.session.add_all([failed_event, next_event])
        self.db.session.commit()
        failed_event_id, next_event_id = failed_event.id, next_event.id
        error = OperationalError("UPDATE commission", {}, Exception(1205, "Lock wait timeout exceeded"))

        def fail_update(connection, cursor, statement, parameters, context, executemany):
            if statement.lstrip().upper().startswith("UPDATE COMMISSION "):
                raise error

        def sync_documents(**kwargs):
            commission.title = "Nicht abgeschlossene Änderung"
            self.db.session.flush()

        def sync_commission(erp_id):
            if erp_id == 100:
                self.wowiport.sync_commission_documents_safely(commission, Mock())
            return commission

        event.listen(self.db.engine, "before_cursor_execute", fail_update)
        self.addCleanup(event.remove, self.db.engine, "before_cursor_execute", fail_update)
        with patch.object(self.wowiport, "sync_commission_documents", side_effect=sync_documents):
            with patch.object(self.outbox, "sync_commission_from_erp", side_effect=sync_commission), patch.object(self.outbox, "audit"):
                with self.assertLogs(self.app.logger, level="ERROR") as logged:
                    self.assertEqual(self.outbox.process_webhook_batch(2), 2)
        self.assertNotIn("PendingRollbackError", "\n".join(logged.output))
        failed_event = self.db.session.get(self.models.WebhookEvent, failed_event_id)
        self.assertFalse(failed_event.processed)
        self.assertIsNone(failed_event.processing_at)
        self.assertIsNotNone(failed_event.next_attempt_at)
        self.assertIn("1205", failed_event.message)
        self.assertIn("Lock wait timeout", failed_event.message)
        self.assertTrue(self.db.session.get(self.models.WebhookEvent, next_event_id).processed)
        self.assertEqual(self.db.session.get(self.models.Commission, commission_id).title, "Vorheriger Auftrag")

    def test_import_uses_the_date_for_the_current_erp_status(self):
        for status_id, status_code, date_field in (
            (12, "WaitForCraftsmanFeedback", "PlacingDate"),
            (7, "Accepted", "AcceptanceDate"),
            (9, "Done", "CompletionDate"),
            (11, "AwaitInvoice", "CompletionDate"),
        ):
            with self.subTest(status=status_code):
                commission = self.synchronize(**{
                    "Id": status_id,
                    "CommissionStatus": {"Id": status_id, "Code": status_code},
                    date_field: "2026-11-06",
                })
                self.assert_status_date(commission, datetime(2026, 11, 6, tzinfo=timezone.utc))
                self.assertEqual(commission.recording_date.date().isoformat(), "2026-10-01")

    def test_synchronizing_unchanged_status_preserves_the_original_timestamp(self):
        commission = self.commission()
        self.synchronize(Description="Geänderter Auftragstext")
        self.assert_status_date(commission, self.previous_date)
        self.assertEqual(commission.synced_at.replace(tzinfo=timezone.utc), self.now)

    def test_legacy_status_date_is_filled_from_erp_without_inventing_a_date(self):
        commission = self.commission(status_changed_at=None)
        self.synchronize()
        self.assert_status_date(commission, datetime(2026, 11, 5, tzinfo=timezone.utc))
        unknown = self.synchronize(Id=200, CommissionStatus={"Id": 10, "Code": "Canceled"})
        self.assertIsNone(unknown.status_changed_at)

    def test_changed_status_uses_erp_date_or_the_time_the_change_is_observed(self):
        commission = self.commission()
        self.synchronize(CommissionStatus={"Id": 9, "Code": "Done"}, CompletionDate="2026-11-10")
        self.assert_status_date(commission, datetime(2026, 11, 10, tzinfo=timezone.utc))
        self.synchronize(CommissionStatus={"Id": 10, "Code": "Canceled"})
        self.assert_status_date(commission, self.now)

    def test_unchanged_single_and_regular_sync_fill_missing_historical_dates(self):
        payload = types.SimpleNamespace(
            id_=100, id_num="A-100", recording_date=datetime(2026, 10, 1),
            acceptance_date=datetime(2026, 11, 5),
            commission_status=types.SimpleNamespace(id_=7, code="Accepted"),
            commission_type=types.SimpleNamespace(id_=1),
            craftsman=types.SimpleNamespace(id_=101),
        )
        signature = self.wowiport._commission_sync_signature(payload)
        commission = self.commission(status_changed_at=None, raw_payload={"sync_signature": signature})
        service = Mock()
        service.get_commission.return_value = payload
        for mode in ("single", "regular"):
            with self.subTest(mode=mode):
                commission.status_changed_at = None
                self.db.session.commit()
                with patch.object(self.wowiport, "WowiportService", return_value=service):
                    with patch.object(self.wowiport, "configured_commission_type_ids", return_value={1}):
                        with patch.object(self.wowiport, "configured_commission_status_ids", return_value={7}):
                            if mode == "single":
                                self.assertIs(self.wowiport.sync_commission_from_erp(100), commission)
                            else:
                                result = self.wowiport.sync_commission_payload_from_erp(
                                    payload, {7}, {1}, datetime(2026, 1, 1), datetime(2027, 1, 1),
                                    "recording_date", {101}, service,
                                )
                                self.assertEqual(result, "unchanged")
                self.db.session.commit()
                self.assert_status_date(commission, datetime(2026, 11, 5, tzinfo=timezone.utc))

    def test_pending_and_failed_local_changes_keep_their_timestamp_during_sync(self):
        commission = self.commission()
        for state in ("pending", "failed"):
            with self.subTest(state=state):
                commission.erp_sync_state = state
                self.db.session.commit()
                self.synchronize(CommissionStatus={"Id": 12, "Code": "WaitForCraftsmanFeedback"})
                self.assert_status_date(commission, self.previous_date)
                self.assertEqual(commission.local_status, "in_progress")

    def test_equivalent_erp_snapshots_do_not_repeat_high_priority_pushes_or_emails(self):
        self.user.craftsman_erp_id = 101
        self.db.session.commit()
        payload = {
            "Id": 100, "IdNum": "A-100", "RecordingDate": "2026-10-01T10:00:00Z",
            "CommissionStatus": {"Id": 7, "Code": "Accepted"}, "CommissionType": {"Id": 1},
            "Craftsman": {"Id": 101}, "CommissionItems": [
                {"Id": 501, "PositionNumber": 1, "CommissionText": "Heizung reparieren", "Units": 1},
                {"Id": 502, "PositionNumber": 2, "CommissionText": "Thermostat prüfen", "Units": 2},
            ],
        }
        commission = self.wowiport.upsert_commission(payload, sync_signature=self.wowiport._commission_sync_signature(payload))
        commission.is_high_priority = True
        self.db.session.commit()
        service = Mock()
        push = Mock()
        email = self.modules[self.package_name + ".workflow_notifications"].enqueue_priority_notification
        email.reset_mock()
        with ExitStack() as stack:
            stack.enter_context(patch.object(self.wowiport, "WowiportService", return_value=service))
            stack.enter_context(patch.object(self.wowiport, "configured_commission_type_ids", return_value={1}))
            stack.enter_context(patch.object(self.wowiport, "configured_commission_status_ids", return_value={7}))
            stack.enter_context(patch.object(self.wowiport, "sync_commission_priority", return_value=False))
            stack.enter_context(patch.object(self.wowiport, "enqueue_commission_push", push))
            stack.enter_context(patch.object(self.wowiport, "refresh_commission_context_safely"))
            stack.enter_context(patch.object(self.wowiport, "sync_commission_documents_safely"))
            for mode in ("single", "regular"):
                for recording_date, items in (
                    ("2026-10-01T12:00:00+02:00", list(reversed(payload["CommissionItems"]))),
                    ("2026-10-01T10:00:00.000+00:00", payload["CommissionItems"]),
                ):
                    equivalent = {**payload, "RecordingDate": recording_date, "CommissionItems": items}
                    service.get_commission.return_value = equivalent
                    if mode == "single":
                        self.wowiport.sync_commission_from_erp(100)
                    else:
                        self.wowiport.sync_commission_payload_from_erp(
                            types.SimpleNamespace(**equivalent, recording_date=recording_date),
                            {7}, {1}, datetime(2026, 1, 1), datetime(2027, 1, 1),
                            "recording_date", {101}, service,
                        )
                    self.db.session.commit()
            push.assert_not_called()
            email.assert_not_called()
            changed = {**payload, "ContactPersonOnSite": "Neue Ansprechperson"}
            service.get_commission.return_value = changed
            self.wowiport.sync_commission_from_erp(100)
            self.db.session.commit()
            push.assert_called_once()
            email.assert_called_once()
            self.assertEqual(push.call_args.kwargs["event_type"], self.models.PushEventType.CHANGED_COMMISSION)
            self.wowiport.sync_commission_from_erp(100)
            push.assert_called_once()
            email.assert_called_once()

    def test_real_priority_assignment_and_content_changes_still_notify(self):
        commission = self.commission(user=self.user, is_high_priority=True, craftsman_erp_id=101,
                                     raw_payload={"sync_signature": "before"})
        baseline = self.wowiport._commission_notification_signature(commission)
        push = Mock()
        email = self.modules[self.package_name + ".workflow_notifications"].enqueue_priority_notification
        with patch.object(self.wowiport, "enqueue_commission_push", push):
            for change in ("priority", "assignment", "content", "position"):
                with self.subTest(change=change):
                    commission.raw_payload = {"sync_signature": "after"}
                    commission.contact_person = None
                    commission.positions.clear()
                    if change == "content":
                        commission.contact_person = "Neue Ansprechperson"
                    if change == "position":
                        commission.positions.append(self.models.CommissionPosition(position_index=0, commission_text="Neue Position"))
                    push.reset_mock()
                    email.reset_mock()
                    self.wowiport.enqueue_synced_commission_push(
                        commission, True, None if change == "assignment" else self.user.id, False, "before",
                        priority_raised=change == "priority", previous_notification_signature=baseline,
                    )
                    push.assert_called_once()
                    email.assert_called_once()

    def test_acceptance_records_the_local_change_and_erp_confirmation_preserves_it(self):
        commission = self.commission(
            local_status="waiting_for_acceptance", status_id=12, status_code="WaitForCraftsmanFeedback", craftsman_erp_id=101,
        )
        with patch.object(self.workflow, "utc_now", return_value=self.now):
            self.workflow.accept_commission(commission, user=self.user)
        self.db.session.commit()
        self.assert_status_date(commission, self.now)
        operation = self.models.ErpOutboxOperation.query.one()
        self.assertEqual(self.outbox.claim_outbox_operation(), operation.id)
        later = datetime(2026, 11, 13, 12, tzinfo=timezone.utc)
        with patch.object(self.outbox, "utc_now", return_value=later):
            self.execute_and_finish(operation.id, Mock())
        self.assertEqual(commission.status_id, 7)
        self.assert_status_date(commission, self.now)

    def test_rejection_and_completion_record_the_status_change(self):
        commission = self.commission(local_status="waiting_for_acceptance")
        with patch.object(self.workflow, "utc_now", return_value=self.now):
            self.workflow.reject_commission(commission, "Kein Zugang", user=self.user)
        self.db.session.commit()
        self.assert_status_date(commission, self.now)
        for completed, tenant_charge, status in (
            (False, False, "completion_review"),
            (True, False, "done"),
            (True, True, "tenant_charge_review"),
        ):
            with self.subTest(status=status):
                commission.local_status = "in_progress"
                commission.rejected_at = None
                commission.status_changed_at = self.previous_date
                self.db.session.commit()
                with patch.object(self.workflow, "utc_now", return_value=self.now):
                    self.workflow.complete_commission(
                        commission, completed=completed, reason="Testabschluss", tenant_charge=tenant_charge,
                        enforce_material_confirmation=False, user=self.user,
                    )
                self.db.session.commit()
                self.assertEqual(commission.local_status, status)
                self.assert_status_date(commission, self.now)

    def test_charge_type_defaults_to_invoice_review_and_respects_an_explicit_opt_out(self):
        settings = self.modules[self.package_name + ".settings"].settings
        with patch.object(settings, "get", return_value=[101]):
            for erp_id, explicit, expected in ((101, None, "tenant_charge_review"), (102, False, "done")):
                with self.subTest(tenant_charge=explicit):
                    commission = self.commission(erp_id=erp_id, commission_type_erp_id=101)
                    self.workflow.complete_commission(
                        commission, completed=True, reason="", tenant_charge=explicit,
                        enforce_material_confirmation=False, user=self.user,
                    )
                    self.db.session.commit()
                    self.assertEqual(commission.local_status, expected)
                    self.assertEqual(commission.tenant_charge_requested, explicit is None)

    def test_incomplete_completion_does_not_enqueue_a_cancellation_or_change_erp_state(self):
        for state in ("synced", "pending", "failed"):
            with self.subTest(state=state):
                commission = self.commission(erp_id={"synced": 301, "pending": 302, "failed": 303}[state], erp_sync_state=state)
                with patch.object(self.workflow, "enqueue_erp_operation") as enqueue:
                    self.workflow.complete_commission(commission, completed=False, reason="Kein Zugang", user=self.user)
                self.db.session.commit()
                enqueue.assert_not_called()
                self.assertEqual(commission.erp_sync_state, state)
                self.assertEqual(commission.status_id, 7)
                self.assertTrue(commission.needs_completion_review)
                self.assertIsNone(commission.completed_at)

    def test_incomplete_review_survives_erp_sync_and_a_pending_acceptance(self):
        commission = self.commission(craftsman_erp_id=101)
        self.workflow.complete_commission(commission, completed=False, reason="Ersatzteil fehlt", user=self.user)
        self.db.session.commit()
        self.synchronize(Description="Aktualisierter Auftrag", Craftsman={"Id": 101})
        self.assertTrue(commission.needs_completion_review)
        operation = self.models.ErpOutboxOperation(
            commission=commission, operation_type="accept_commission", idempotency_key="late-acceptance",
        )
        self.db.session.add(operation)
        self.db.session.commit()
        self.assertEqual(self.outbox.claim_outbox_operation(), operation.id)
        service = Mock()
        service.read_commission_status.return_value = 7
        self.execute_and_finish(operation.id, service)
        service.mark_commission_accepted.assert_not_called()
        self.assertTrue(commission.needs_completion_review)

    def test_legacy_cancellation_is_finished_without_canceling_the_order(self):
        commission = self.commission(
            local_status="completion_review", completion_successful=False,
            completion_submitted_at=self.now, completion_reason="Ersatzteil fehlt",
        )
        operation = self.models.ErpOutboxOperation(
            commission=commission, operation_type="cancel_commission", idempotency_key="legacy-cancel",
        )
        self.db.session.add(operation)
        self.db.session.commit()
        service = Mock()
        self.outbox.execute_outbox_operation(operation.id, service)
        self.db.session.commit()
        service.mark_commission_canceled.assert_not_called()
        self.assertEqual(commission.status_id, 7)
        self.assertTrue(commission.needs_completion_review)

    def test_a_real_erp_status_change_can_resolve_the_incomplete_review(self):
        commission = self.commission(
            local_status="completion_review", completion_successful=False, completion_submitted_at=self.now,
        )
        self.synchronize(CommissionStatus={"Id": 9, "Code": "Done"}, CompletionDate="2026-11-12")
        self.assertEqual(commission.local_status, "done")

    def test_refusing_an_unaccepted_order_keeps_its_separate_erp_operation(self):
        commission = self.commission(local_status="waiting_for_acceptance", status_id=12, craftsman_erp_id=101)
        self.workflow.reject_commission(commission, "Nicht zuständig", user=self.user)
        self.db.session.commit()
        operation = self.models.ErpOutboxOperation.query.one()
        self.assertEqual(operation.operation_type, "refuse_commission")
        service = Mock()
        self.assertEqual(self.outbox.claim_outbox_operation(), operation.id)
        self.execute_and_finish(operation.id, service)
        service.mark_commission_canceled.assert_called_once_with(commission.erp_id)
        self.assertTrue(commission.requires_office_review)
        self.assertEqual(commission.display_local_status, "rejected")

    def test_late_acceptance_preserves_completion_until_the_ordered_erp_steps_finish(self):
        commission = self.commission(
            local_status="done", status_id=12, status_code="WaitForCraftsmanFeedback", craftsman_erp_id=101,
            completion_successful=True, completion_submitted_at=self.now, completed_at=self.now,
            completion_reason="Erledigt", status_changed_at=self.now,
        )
        accepted = self.outbox.enqueue_erp_operation(commission, self.models.ErpOperationType.ACCEPT_COMMISSION, "accept-before-complete")
        completed = self.outbox.enqueue_erp_operation(commission, self.models.ErpOperationType.COMPLETE_COMMISSION, "complete-after-accept")
        self.db.session.commit()
        self.assertEqual(self.outbox.claim_outbox_operation(), accepted.id)
        self.assertIsNone(self.outbox.claim_outbox_operation())
        service = Mock()
        self.execute_and_finish(accepted.id, service)
        self.assertEqual(commission.local_status, "done")
        self.assertEqual(commission.completion_reason, "Erledigt")
        self.assertEqual(commission.completed_at.replace(tzinfo=timezone.utc), self.now)
        self.assert_status_date(commission, self.now)
        self.assertEqual(commission.erp_sync_state, "pending")
        self.synchronize(CommissionStatus={"Id": 7, "Code": "Accepted"}, Craftsman={"Id": 101})
        self.assertEqual(commission.local_status, "done")
        self.assertEqual(self.outbox.claim_outbox_operation(), completed.id)
        self.execute_and_finish(completed.id, service)
        self.assertEqual((commission.local_status, commission.status_id, commission.erp_sync_state), ("done", 9, "synced"))
        late = self.outbox.enqueue_erp_operation(commission, self.models.ErpOperationType.ACCEPT_COMMISSION, "obsolete-accept")
        self.db.session.commit()
        self.assertEqual(self.outbox.claim_outbox_operation(), late.id)
        service.read_commission_status.return_value = 9
        self.execute_and_finish(late.id, service)
        self.assertEqual(late.state, "succeeded")
        self.assertEqual((commission.local_status, commission.status_id), ("done", 9))
        service.mark_commission_accepted.assert_called_once_with(commission.erp_id)
        service.mark_commission_done.assert_called_once_with(commission.erp_id)
        other = self.commission(erp_id=200, craftsman_erp_id=101)
        stale = self.outbox.enqueue_erp_operation(other, self.models.ErpOperationType.ACCEPT_COMMISSION, "failed-obsolete-accept")
        stale.state = "failed"
        stale.available_at = self.outbox.utc_now() + timedelta(hours=1)
        self.workflow.cancel_commission(other, user=self.user)
        self.db.session.commit()
        cancellation = self.models.ErpOutboxOperation.query.filter_by(commission_id=other.id, operation_type="cancel_commission_from_office").one()
        self.assertEqual(self.outbox.claim_outbox_operation(), cancellation.id)
        service.read_commission_status.return_value = 7
        self.execute_and_finish(cancellation.id, service)
        self.assertEqual((other.local_status, other.erp_sync_state), ("canceled", "synced"))

    def test_office_cancellation_sends_the_real_erp_status_and_preserves_the_local_history(self):
        commission = self.commission(
            local_status="completion_review", completion_successful=False, craftsman_erp_id=101,
            completion_submitted_at=self.previous_date, completion_reason="Ersatzteil fehlt",
        )
        with patch.object(self.workflow, "utc_now", return_value=self.now):
            self.workflow.cancel_commission(commission, user=self.user)
        self.db.session.commit()
        operation = self.models.ErpOutboxOperation.query.one()
        self.assertEqual(operation.operation_type, "cancel_commission_from_office")
        self.assertEqual(commission.display_local_status, "canceled")
        self.assertFalse(commission.is_actionable)
        self.assertFalse(commission.requires_office_review)
        self.assertIsNone(commission.rejected_at)
        self.assertEqual(commission.completion_reason, "Ersatzteil fehlt")
        self.assertEqual(commission.status_id, 7)
        self.assertEqual(commission.erp_sync_state, "pending")
        self.assertEqual(self.outbox.claim_outbox_operation(), operation.id)
        service = object.__new__(self.wowiport.WowiportService)
        service.read_commission_status = Mock(return_value=7)
        service.mark_commission_canceled = Mock()
        self.execute_and_finish(operation.id, service)
        service.read_commission_status.assert_called_once_with(erp_id=100, erp_idnum="A-100", craftsman_erp_id=101)
        service.mark_commission_canceled.assert_called_once_with(commission.erp_id)
        self.assertEqual(commission.status_id, 10)
        self.assertEqual(commission.status_code, "Canceled")
        self.assertEqual(commission.erp_sync_state, "synced")
        self.assert_status_date(commission, self.now)

        self.wowiport.mark_commission_deleted(commission.erp_id)
        self.db.session.commit()
        for status_id, status_code in ((10, "Canceled"), (7, "Accepted")):
            self.synchronize(CommissionStatus={"Id": status_id, "Code": status_code})
            self.assertEqual(commission.display_local_status, "canceled")
            self.assertEqual(commission.status_id, 10)
            self.assertIsNone(commission.deleted_at)
            self.assert_status_date(commission, self.now)

    def test_wowiport_cancellation_ends_active_orders_and_incomplete_work(self):
        for index, (local_status, sync_state, review_resolved) in enumerate((
            ("in_progress", "synced", False),
            ("in_progress", "pending", False),
            ("in_progress", "failed", False),
            ("completion_review", "synced", False),
            ("completion_review", "synced", True),
        )):
            with self.subTest(local_status=local_status, sync_state=sync_state, review_resolved=review_resolved):
                commission = self.commission(
                    erp_id=200 + index, local_status=local_status, erp_sync_state=sync_state,
                    completion_successful=False, completion_reason="Ersatzteil fehlt",
                    completion_submitted_at=self.previous_date,
                    review_resolved_at=self.previous_date if review_resolved else None,
                )
                self.synchronize(Id=commission.erp_id, CommissionStatus={"Id": 10, "Code": "Canceled"})
                self.assertEqual(commission.display_local_status, "canceled")
                self.assertEqual(commission.erp_sync_state, "synced")
                self.assertFalse(commission.is_actionable)
                self.assertFalse(commission.requires_office_review)
                self.assertIsNone(commission.deleted_at)
                self.assertEqual(commission.completion_reason, "Ersatzteil fehlt")
                self.assert_status_date(commission, self.now)
        self.assertEqual(self.models.ErpOutboxOperation.query.count(), 0)

    def test_wowiport_cancellation_prevents_a_pending_acceptance_from_reopening_the_order(self):
        commission = self.commission(local_status="waiting_for_acceptance", status_id=12)
        operation = self.outbox.enqueue_erp_operation(
            commission, self.models.ErpOperationType.ACCEPT_COMMISSION, "pending-acceptance",
        )
        self.db.session.commit()
        self.synchronize(CommissionStatus={"Id": 10, "Code": "Canceled"})
        service = Mock()
        self.outbox.execute_outbox_operation(operation.id, service)
        service.mark_commission_accepted.assert_not_called()
        self.assertEqual(commission.display_local_status, "canceled")

    def test_single_and_regular_sync_recognize_cancellations_outside_the_visible_statuses(self):
        payload = types.SimpleNamespace(
            id_=100, id_num="A-100", recording_date=datetime(2026, 10, 1),
            commission_status=types.SimpleNamespace(id_=10, code="Canceled"),
            commission_type=types.SimpleNamespace(id_=1), craftsman=types.SimpleNamespace(id_=101),
        )
        signature = self.wowiport._commission_sync_signature(payload)
        commission = self.commission()
        service = Mock()
        service.get_commission.return_value = payload
        for mode in ("single", "regular"):
            for local_status, status_id, rejected in (
                ("in_progress", 7, False), ("deleted", 7, False),
                ("completion_review", 10, False), ("completion_review", 10, True),
            ):
                with self.subTest(mode=mode, local_status=local_status, rejected=rejected), ExitStack() as stack:
                    commission.local_status = local_status
                    commission.status_id = status_id
                    commission.status_code = "Canceled" if status_id == 10 else "Accepted"
                    commission.deleted_at = self.previous_date if local_status == "deleted" else None
                    commission.rejected_at = self.previous_date if rejected else None
                    commission.raw_payload = {"sync_signature": signature if status_id == 10 else "previous"}
                    self.db.session.commit()
                    stack.enter_context(patch.object(self.wowiport, "WowiportService", return_value=service))
                    stack.enter_context(patch.object(self.wowiport, "configured_commission_type_ids", return_value={1}))
                    stack.enter_context(patch.object(self.wowiport, "configured_commission_status_ids", return_value={7}))
                    for name in ("refresh_commission_context_safely", "sync_commission_documents_safely", "sync_commission_priority", "enqueue_synced_commission_push"):
                        stack.enter_context(patch.object(self.wowiport, name))
                    if mode == "single":
                        self.assertIs(self.wowiport.sync_commission_from_erp(100), commission)
                    else:
                        result = self.wowiport.sync_commission_payload_from_erp(
                            payload, {7}, {1}, datetime(2026, 1, 1), datetime(2027, 1, 1),
                            "recording_date", {101}, service,
                        )
                        self.assertIn(result, {"synced", "unchanged"})
                    self.assertEqual(commission.display_local_status, "rejected" if rejected else "canceled")
                    self.assertEqual(commission.requires_office_review, rejected)
                    self.assertFalse(commission.is_actionable)
                    self.assertIsNone(commission.deleted_at)
        self.assertEqual(self.models.ErpOutboxOperation.query.count(), 0)

    def test_regular_sync_fetches_cancellations_and_recovers_orders_previously_marked_deleted(self):
        self.user.craftsman_erp_id = 101
        commission = self.commission(
            local_status="deleted", deleted_at=self.previous_date,
            craftsman_erp_id=101, recording_date=self.now,
        )
        missing = self.commission(erp_id=300, craftsman_erp_id=101, recording_date=self.now)
        payloads = [types.SimpleNamespace(
            id_=erp_id, id_num=f"A-{erp_id}", recording_date=datetime(2026, 10, 1),
            commission_status=types.SimpleNamespace(id_=10, code="Canceled"),
            commission_type=types.SimpleNamespace(id_=1), craftsman=types.SimpleNamespace(id_=101),
        ) for erp_id in (100, 200)]
        service = Mock()
        service.get_commissions_for_regular_sync.side_effect = lambda **values: payloads if values["status_id"] == 10 else []
        with ExitStack() as stack:
            stack.enter_context(patch.object(self.wowiport, "WowiportService", return_value=service))
            stack.enter_context(patch.object(self.wowiport, "configured_commission_type_ids", return_value={1}))
            stack.enter_context(patch.object(self.wowiport, "configured_commission_status_ids", return_value={7}))
            stack.enter_context(patch.object(self.wowiport, "current_business_year_range", return_value=(datetime(2026, 1, 1), datetime(2027, 1, 1))))
            for name in ("refresh_commission_context_safely", "sync_commission_documents_safely", "sync_commission_priority", "enqueue_synced_commission_push"):
                stack.enter_context(patch.object(self.wowiport, name))
            result = self.wowiport.sync_commissions_from_wowiport_regular()
        self.assertEqual({call.kwargs["status_id"] for call in service.get_commissions_for_regular_sync.call_args_list}, {7, 10})
        self.assertEqual(result["synced"], 1)
        self.assertEqual(result["ignored_status"], 1)
        self.assertEqual(result["deleted_marked"], 1)
        self.assertEqual(commission.display_local_status, "canceled")
        self.assertIsNone(commission.deleted_at)
        self.assertEqual(missing.display_local_status, "deleted")
        self.assertIsNotNone(missing.deleted_at)
        self.assertEqual(self.models.Commission.query.count(), 2)
        self.assertEqual(self.models.ErpOutboxOperation.query.count(), 0)

    def test_office_cancellation_waits_for_work_in_flight_and_skips_obsolete_acceptance(self):
        commission = self.commission()
        previous = self.outbox.enqueue_erp_operation(commission, self.models.ErpOperationType.ACCEPT_COMMISSION, "in-flight")
        self.db.session.commit()
        self.assertEqual(self.outbox.claim_outbox_operation(), previous.id)
        self.workflow.cancel_commission(commission, user=self.user)
        self.db.session.commit()
        cancellation = self.models.ErpOutboxOperation.query.filter_by(operation_type="cancel_commission_from_office").one()
        self.assertIsNone(self.outbox.claim_outbox_operation())
        service = Mock()
        self.execute_and_finish(previous.id, service)
        service.mark_commission_accepted.assert_not_called()
        self.assertEqual(commission.erp_sync_state, "pending")
        self.assertEqual(self.outbox.claim_outbox_operation(), cancellation.id)

    def test_a_failed_office_cancellation_can_retry_after_wowiport_applied_it(self):
        commission = self.commission(
            craftsman_erp_id=101, recording_date=self.now,
        )
        self.workflow.cancel_commission(commission, user=self.user)
        self.db.session.commit()
        operation_id = self.outbox.claim_outbox_operation()
        service = object.__new__(self.wowiport.WowiportService)
        service.read_commission_status = Mock(side_effect=[7, 10])
        service.mark_commission_canceled = Mock(side_effect=TimeoutError("Zeitüberschreitung"))
        with self.assertRaises(TimeoutError) as failure:
            self.outbox.execute_outbox_operation(operation_id, service)
        self.outbox.fail_outbox_operation(operation_id, failure.exception)
        self.assertEqual(commission.erp_sync_state, "failed")
        self.assertEqual(commission.display_local_status, "canceled")
        self.assertEqual(commission.status_id, 7)
        self.assertFalse(commission.requires_office_review)

        result = {"deleted_marked": 0}
        self.wowiport.mark_missing_regular_sync_commissions_deleted(
            datetime(2026, 11, 1, tzinfo=timezone.utc), datetime(2026, 12, 1, tzinfo=timezone.utc),
            "recording_date", {101}, {7}, set(), result,
        )
        self.assertEqual(result["deleted_marked"], 0)
        self.assertIsNone(commission.deleted_at)
        operation = self.db.session.get(self.models.ErpOutboxOperation, operation_id)
        operation.available_at = self.models.utc_now()
        self.db.session.commit()
        self.assertEqual(self.outbox.claim_outbox_operation(), operation_id)
        self.execute_and_finish(operation_id, service)
        service.mark_commission_canceled.assert_called_once_with(commission.erp_id)
        self.assertEqual(commission.status_id, 10)
        self.assertEqual(commission.erp_sync_state, "synced")

    def test_office_cancellation_does_not_overwrite_a_completed_erp_order(self):
        commission = self.commission(craftsman_erp_id=101)
        self.workflow.cancel_commission(commission, user=self.user)
        self.db.session.commit()
        operation_id = self.outbox.claim_outbox_operation()
        service = object.__new__(self.wowiport.WowiportService)
        service.mark_commission_canceled = Mock()
        for status_id in (9, 11):
            with self.subTest(status_id=status_id):
                service.read_commission_status = Mock(return_value=status_id)
                with self.assertRaisesRegex(RuntimeError, "in Wowiport bereits abgeschlossen"):
                    self.outbox.execute_outbox_operation(operation_id, service)
        service.mark_commission_canceled.assert_not_called()

    def test_repeated_deletion_does_not_move_the_status_date(self):
        commission = self.commission()
        with patch.object(self.wowiport, "utc_now", return_value=self.now):
            self.wowiport.mark_commission_deleted(commission.erp_id)
        self.db.session.commit()
        with patch.object(self.wowiport, "utc_now", return_value=datetime(2026, 11, 13, tzinfo=timezone.utc)):
            self.wowiport.mark_commission_deleted(commission.erp_id)
        self.db.session.commit()
        self.assert_status_date(commission, self.now)

    def test_rejection_survives_erp_deletion_and_later_status_changes(self):
        commission = self.commission(local_status="waiting_for_acceptance")
        self.workflow.reject_commission(commission, "Nicht zuständig", user=self.user)
        commission.erp_sync_state = "synced"
        self.db.session.commit()
        self.wowiport.mark_commission_deleted(commission.erp_id)
        self.db.session.commit()
        self.assertEqual(commission.local_status, "completion_review")
        self.assertIsNone(commission.deleted_at)
        self.assertEqual(commission.display_local_status, "rejected")
        self.synchronize(CommissionStatus={"Id": 10, "Code": "Canceled"})
        self.assertTrue(commission.requires_office_review)
        commission.review_resolved_at = self.now
        commission.review_resolution = "acknowledged"
        self.db.session.commit()
        self.synchronize(CommissionStatus={"Id": 7, "Code": "Accepted"})
        self.assertEqual(commission.local_status, "completion_review")
        self.assertFalse(commission.requires_office_review)
        self.assertFalse(commission.is_actionable)

    def test_regular_sync_does_not_delete_a_missing_rejected_order(self):
        commission = self.commission(local_status="waiting_for_acceptance", craftsman_erp_id=101, recording_date=self.now)
        self.workflow.reject_commission(commission, "Nicht zuständig", user=self.user)
        self.db.session.commit()
        result = {"deleted_marked": 0}
        self.wowiport.mark_missing_regular_sync_commissions_deleted(
            datetime(2026, 11, 1, tzinfo=timezone.utc), datetime(2026, 12, 1, tzinfo=timezone.utc),
            "recording_date", {101}, {7}, set(), result,
        )
        self.db.session.commit()
        self.assertEqual(result["deleted_marked"], 0)
        self.assertIsNone(commission.deleted_at)
        self.assertTrue(commission.requires_office_review)


if __name__ == "__main__":
    unittest.main()

