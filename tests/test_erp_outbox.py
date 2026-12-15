from contextlib import contextmanager
from datetime import timedelta
import os
import unittest
from unittest.mock import Mock, call, patch

from flask import Flask
from pymysql.err import OperationalError as DriverError
from sqlalchemy import event, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError
from wowipy.exceptions import WowiPyException

from app import erp_sync
from app.commission_workflow_service import accept_commission, cancel_commission, complete_commission, reject_commission
from app.extensions import db
from app.models import (
    AuditLog, BlacklistEntry, Commission, CommissionAttachment, CommissionPhoto,
    ErpOperationType, ErpOutboxOperation, User, utc_now,
)
from app.wowiport import WowiportService
from app.wowiport_client import WowiportClient


class ErpOutboxTests(unittest.TestCase):
    def setUp(self):
        database = os.environ.get("DATLAEUFT_TEST_DATABASE_URL", "sqlite://")
        url = make_url(database)
        if url.get_backend_name() != "sqlite" and not (url.database or "").startswith("datlaeuft_test_"):
            self.fail("Für diese Tests ist eine eigene Testdatenbank erforderlich.")
        self.app = Flask(__name__)
        self.app.config.update(TESTING=True, SQLALCHEMY_DATABASE_URI=database)
        db.init_app(self.app)
        context = self.app.app_context()
        context.push()
        self.addCleanup(context.pop)
        self.addCleanup(db.engine.dispose)
        self.addCleanup(self.reset_tables, False)
        self.reset_tables(True)
        self.user = User(id=1, email="worker@example.invalid", display_name="Test", craftsman_erp_id=501)
        self.order = Commission(
            id=1, erp_id=1234, erp_idnum="A-1234", user=self.user, craftsman_erp_id=501,
            status_id=12, status_code="WaitForCraftsmanFeedback", local_status="waiting_for_acceptance",
        )
        db.session.add(self.order)
        db.session.commit()
        self.adapter = Mock()
        service = WowiportService.__new__(WowiportService)
        service.client = WowiportClient.__new__(WowiportClient)
        service.client._rest_adapter = self.adapter
        self.service = service
        self.enterContext(patch.object(erp_sync, "WowiportService", return_value=service))
        self.enterContext(patch("app.commission_workflow_service.sync_offer_from_commission"))
        self.enterContext(patch("app.work_report_document.commission_work_report_entries"))
        self.report = self.enterContext(patch("app.work_report_document.create_work_report_pdf"))
        self.enterContext(patch.object(self.app.logger, "exception"))
        self.enterContext(patch.object(self.app.logger, "warning"))

    def reset_tables(self, create):
        db.session.remove()
        tables = [model.__table__ for model in (
            User, Commission, CommissionPhoto, CommissionAttachment, ErpOutboxOperation, AuditLog, BlacklistEntry,
        )]
        with db.engine.begin() as connection:
            if connection.dialect.name in {"mysql", "mariadb"}:
                connection.execute(text("SET FOREIGN_KEY_CHECKS=0"))
            try:
                db.metadata.drop_all(connection, tables=tables)
                if create:
                    db.metadata.create_all(connection, tables=tables)
            finally:
                if connection.dialect.name in {"mysql", "mariadb"}:
                    connection.execute(text("SET FOREIGN_KEY_CHECKS=1"))

    def remote(self, status_id, **changes):
        row = {"Id": 1234, "IdNum": "A-1234", "Craftsman": {"Id": 501}, "CommissionStatus": {"Id": status_id}}
        self.adapter.get.return_value.data = [{**row, **changes}]

    def accept(self):
        accept_commission(self.order, user=self.user)
        db.session.commit()
        return ErpOutboxOperation.query.one()

    def complete(self, *, charge=False):
        with self.app.app_context():
            order = db.session.get(Commission, 1)
            complete_commission(
                order, user=order.user, completed=True, tenant_charge=charge,
                reason="", enforce_material_confirmation=False,
            )
            db.session.commit()

    def retry(self, operation, *, legacy=False):
        operation.state = "failed"
        operation.attempt_count = 5
        operation.available_at = utc_now() - timedelta(seconds=1)
        operation.last_error = "OPENWOWI hat die Wiederholung abgelehnt."
        if legacy:
            operation.payload = {key: value for key, value in operation.payload.items() if key != "status_target"}
        db.session.commit()

    def put(self, step):
        return call(endpoint=f"CommissioningEdit/Commission/1234/{step}", data={})

    def upload(self, *, photo=False):
        document_type = CommissionPhoto if photo else CommissionAttachment
        index = ErpOutboxOperation.query.count() + 1
        document = document_type(
            commission_id=1, original_filename=f"datei-{index}", storage_name=f"datei-{index}",
            size_bytes=1, content_sha256="a" * 64,
            **({"thumbnail_storage_name": f"vorschau-{index}"} if photo else {}),
        )
        db.session.add(document)
        db.session.flush()
        operation = erp_sync.enqueue_erp_operation(
            db.session.get(Commission, 1),
            ErpOperationType.UPLOAD_COMMISSION_PHOTO if photo else ErpOperationType.UPLOAD_COMMISSION_ATTACHMENT,
            f"upload-{index}", {"photo_id" if photo else "attachment_id": document.id},
        )
        db.session.commit()
        return operation, document

    def creation(self):
        order = db.session.get(Commission, 1)
        order.erp_id = None
        order.erp_idnum = None
        order.status_id = None
        order.status_code = None
        order.local_status = "recorded"
        operation = erp_sync.enqueue_erp_operation(order, ErpOperationType.CREATE_COMMISSION, "create")
        db.session.commit()
        self.enterContext(patch.object(self.service, "resolve_commission_reference_ids"))
        create = self.enterContext(patch.object(
            self.service, "create_commission_waiting_for_acceptance", return_value=Mock(data={"Id": 4321, "IdNum": "A-4321"}),
        ))
        self.enterContext(patch.object(erp_sync, "sync_commission_documents", return_value={}))
        return operation, create

    @contextmanager
    def commit_conflicts(self, operation_id, *, failures=1, error_code=1020, checkpoint=False):
        session = db.session()
        commit = session.commit
        attempts = []

        def commit_with_conflict():
            operation = session.get(ErpOutboxOperation, operation_id)
            matches = operation.state == "succeeded" or (
                checkpoint and operation.state == "processing" and "execution_result" in operation.payload
            )
            if matches:
                attempts.append(True)
                if len(attempts) <= failures:
                    raise OperationalError("COMMIT", {}, DriverError(error_code, "Datenbankkonflikt"))
            commit()

        with patch.object(session, "commit", side_effect=commit_with_conflict):
            yield attempts

    def test_creation_result_and_resolved_references_survive_a_local_commit_conflict(self):
        operation, create = self.creation()
        operation_id = operation.id

        def created(commission):
            commission.building_erp_id = 88
            commission.crafts_process_erp_id = 99
            commission.raw_payload = {"initial_process_description": {"process_erp_id": 99, "body": "Reparatur"}}
            db.session.flush()
            return Mock(data=[{"Id": 4321, "IdNum": "A-4321"}])

        create.side_effect = created
        with self.commit_conflicts(operation_id) as attempts:
            self.assertEqual(erp_sync.process_outbox_batch(1), 1)
        self.assertEqual(len(attempts), 2)
        self.assertEqual((operation.state, operation.attempt_count), ("succeeded", 1))
        self.assertEqual((self.order.erp_id, self.order.erp_idnum), (4321, "A-4321"))
        self.assertEqual((self.order.building_erp_id, self.order.crafts_process_erp_id), (88, 99))
        self.assertEqual(self.order.raw_payload["initial_process_description"]["process_erp_id"], 99)
        self.assertEqual((self.order.local_status, self.order.erp_sync_state), ("waiting_for_acceptance", "synced"))
        create.assert_called_once()
        self.service.resolve_commission_reference_ids.assert_called_once()
        self.assertEqual(AuditLog.query.filter_by(action="erp.outbox.succeeded").count(), 1)

    def test_upload_results_survive_transient_local_conflicts_without_another_upload(self):
        for photo in (True, False):
            for error_code in (1020, 1205, 1213):
                with self.subTest(photo=photo, error_code=error_code):
                    operation, document = self.upload(photo=photo)
                    method = "upload_commission_photo" if photo else "upload_commission_attachment"
                    with patch.object(self.service, method, return_value={"Id": operation.id, "FileGuid": f"file-{operation.id}"}) as upload:
                        with self.commit_conflicts(operation.id, error_code=error_code) as attempts:
                            self.assertEqual(erp_sync.process_outbox_batch(1), 1)
                    self.assertEqual(len(attempts), 2)
                    self.assertEqual((operation.state, operation.attempt_count), ("succeeded", 1))
                    self.assertEqual(document.erp_sync_state, "synced")
                    self.assertEqual(document.external_id, f"Commission:file-{operation.id}" if photo else str(operation.id))
                    if not photo:
                        self.assertEqual(document.external_file_guid, f"file-{operation.id}")
                    upload.assert_called_once()

    def test_remaining_status_query_conflict_does_not_repeat_the_upload_or_lose_the_failed_status(self):
        operation, document = self.upload()
        failed = erp_sync.enqueue_erp_operation(self.order, ErpOperationType.COMPLETE_COMMISSION, "failed-status")
        failed.state = "failed"
        failed.payload = {**failed.payload, "retry_mode": "manual"}
        failed.last_error = "Status muss geprüft werden."
        db.session.commit()
        attempts = []

        def conflict(connection, cursor, statement, parameters, context, executemany):
            if "ORDER BY erp_outbox_operation.state =" in statement:
                attempts.append(True)
                if len(attempts) == 1:
                    raise OperationalError(statement, parameters, DriverError(1020, "Record has changed"))

        event.listen(db.engine, "before_cursor_execute", conflict)
        try:
            with patch.object(self.service, "upload_commission_attachment", return_value={"Id": 77}) as upload:
                self.assertEqual(erp_sync.process_outbox_batch(1), 1)
        finally:
            event.remove(db.engine, "before_cursor_execute", conflict)
        self.assertEqual(len(attempts), 2)
        self.assertEqual((operation.state, document.external_id, document.erp_sync_state), ("succeeded", "77", "synced"))
        self.assertEqual((self.order.erp_sync_state, self.order.erp_sync_message), ("failed", failed.last_error))
        self.assertEqual(AuditLog.query.filter_by(action="erp.outbox.succeeded").count(), 1)
        upload.assert_called_once()

    def test_saved_creation_result_resumes_after_exhausted_retries_and_a_session_restart(self):
        operation, create = self.creation()
        operation_id = operation.id
        with self.commit_conflicts(operation_id, failures=3) as attempts:
            self.assertEqual(erp_sync.process_outbox_batch(1), 1)
        self.assertEqual(len(attempts), 3)
        self.assertEqual(operation.state, "failed")
        self.assertIsNone(self.order.erp_id)
        self.assertEqual(operation.payload["execution_result"]["data"]["erp_id"], 4321)
        operation.available_at = utc_now() - timedelta(seconds=1)
        db.session.commit()
        db.session.remove()
        self.assertEqual(erp_sync.process_outbox_batch(1), 1)
        operation = db.session.get(ErpOutboxOperation, operation_id)
        order = db.session.get(Commission, 1)
        self.assertEqual((operation.state, operation.attempt_count, order.erp_id), ("succeeded", 2, 4321))
        create.assert_called_once()
        self.assertEqual(AuditLog.query.filter_by(action="erp.outbox.succeeded").count(), 1)

    def test_upload_receipts_survive_exhausted_finish_and_checkpoint_retries(self):
        for checkpoint in (False, True):
            for photo in (True, False):
                with self.subTest(checkpoint=checkpoint, photo=photo):
                    operation, document = self.upload(photo=photo)
                    operation_id, document_id = operation.id, document.id
                    receipt_id = operation_id + 77
                    method = "upload_commission_photo" if photo else "upload_commission_attachment"
                    with patch.object(self.service, method, return_value={"Id": receipt_id, "FileGuid": f"file-{receipt_id}"}) as upload:
                        with self.commit_conflicts(operation_id, failures=3, checkpoint=checkpoint) as attempts:
                            self.assertEqual(erp_sync.process_outbox_batch(1), 1)
                        self.assertEqual(len(attempts), 3)
                        self.assertEqual(operation.state, "failed")
                        self.assertIn("execution_result", operation.payload)
                        operation.available_at = utc_now() - timedelta(seconds=1)
                        db.session.commit()
                        db.session.remove()
                        self.assertEqual(erp_sync.process_outbox_batch(1), 1)
                    operation = db.session.get(ErpOutboxOperation, operation_id)
                    document = db.session.get(CommissionPhoto if photo else CommissionAttachment, document_id)
                    self.assertEqual((operation.state, operation.attempt_count, document.erp_sync_state), ("succeeded", 2, "synced"))
                    self.assertEqual(document.external_id, f"Commission:file-{receipt_id}" if photo else str(receipt_id))
                    upload.assert_called_once()

    def test_saved_creation_result_preserves_a_newer_status_received_before_recovery(self):
        operation, create = self.creation()
        with self.commit_conflicts(operation.id, failures=3):
            self.assertEqual(erp_sync.process_outbox_batch(1), 1)
        self.order.erp_id = 4321
        self.order.erp_idnum = "A-4321"
        self.order.status_id = 7
        self.order.status_code = "Accepted"
        self.order.local_status = "in_progress"
        self.order.status_changed_at = utc_now() - timedelta(minutes=5)
        operation.available_at = utc_now() - timedelta(seconds=1)
        db.session.commit()
        status_changed_at = self.order.status_changed_at
        self.assertEqual(erp_sync.process_outbox_batch(1), 1)
        self.assertEqual(operation.state, "succeeded")
        self.assertEqual((self.order.status_id, self.order.status_code, self.order.local_status), (7, "Accepted", "in_progress"))
        self.assertEqual(self.order.status_changed_at.replace(tzinfo=status_changed_at.tzinfo), status_changed_at)
        create.assert_called_once()

    def test_creation_recovery_preserves_new_sync_metadata_without_recreating_the_order(self):
        operation, create = self.creation()
        operation_id = operation.id

        def created(commission):
            commission.crafts_process_erp_id = 99
            commission.raw_payload = {
                "initial_process_description": {"process_erp_id": 99, "body": "Reparatur"},
            }
            db.session.commit()
            return Mock(data={"Id": 4321, "IdNum": "A-4321"})

        create.side_effect = created
        with self.commit_conflicts(operation.id, failures=3):
            self.assertEqual(erp_sync.process_outbox_batch(1), 1)
        self.order.erp_id = 4321
        self.order.erp_idnum = "A-4321"
        self.order.status_id = 7
        self.order.status_code = "Accepted"
        self.order.local_status = "in_progress"
        self.order.raw_payload = {
            **self.order.raw_payload, "sync_signature": "new-signature", "push_sync_status": [7, "Accepted"],
        }
        operation.available_at = utc_now() - timedelta(seconds=1)
        db.session.commit()
        db.session.remove()
        self.assertEqual(erp_sync.process_outbox_batch(1), 1)
        operation = db.session.get(ErpOutboxOperation, operation_id)
        order = db.session.get(Commission, 1)
        self.assertEqual((operation.state, operation.attempt_count, order.status_id), ("succeeded", 2, 7))
        self.assertEqual(order.raw_payload, {
            "initial_process_description": {"process_erp_id": 99, "body": "Reparatur"},
            "sync_signature": "new-signature", "push_sync_status": [7, "Accepted"],
        })
        create.assert_called_once()

    def test_creation_recovery_requires_review_when_the_same_payload_field_was_changed(self):
        operation, create = self.creation()

        def created(commission):
            commission.raw_payload = {"initial_process_description": {"process_erp_id": 99, "body": "Reparatur"}}
            db.session.commit()
            return Mock(data={"Id": 4321, "IdNum": "A-4321"})

        create.side_effect = created
        with self.commit_conflicts(operation.id, failures=3):
            self.assertEqual(erp_sync.process_outbox_batch(1), 1)
        changed = {"initial_process_description": {"process_erp_id": 99, "body": "Geänderter Auftrag"}}
        self.order.raw_payload = changed
        operation.available_at = utc_now() - timedelta(seconds=1)
        db.session.commit()
        self.assertEqual(erp_sync.process_outbox_batch(1), 1)
        self.assertEqual((operation.state, operation.payload["retry_mode"]), ("failed", "manual"))
        self.assertEqual(self.order.raw_payload, changed)
        self.assertIn("execution_result", operation.payload)
        create.assert_called_once()

    def test_legacy_failed_uploads_reuse_remote_documents_even_without_a_saved_receipt(self):
        for photo in (True, False):
            with self.subTest(photo=photo):
                operation, document = self.upload(photo=photo)
                operation.state = "failed"
                operation.attempt_count = 1
                db.session.commit()
                row = {"Id": 77, "FileGuid": "remote-77", "ExternalDocumentId": document.external_document_id}
                path_function = "commission_photo_path" if photo else "commission_attachment_path"
                with patch.object(self.service, "get_document_rows", return_value=[row]) as read:
                    with patch(f"app.wowiport.{path_function}") as path:
                        self.assertEqual(erp_sync.process_outbox_batch(1), 1)
                self.assertEqual((operation.state, document.erp_sync_state), ("succeeded", "synced"))
                self.assertEqual(document.external_id, "Commission:remote-77" if photo else "77")
                read.assert_called_once_with("Commission", 1234)
                path.return_value.is_file.assert_not_called()
                self.adapter.post.assert_not_called()

    def test_nontransient_finish_errors_keep_the_result_without_immediate_retries(self):
        operation, create = self.creation()
        with self.commit_conflicts(operation.id, error_code=1146) as attempts:
            self.assertEqual(erp_sync.process_outbox_batch(1), 1)
        self.assertEqual(len(attempts), 1)
        self.assertEqual(operation.state, "failed")
        self.assertIn("1146", operation.last_error)
        self.assertEqual(operation.payload["execution_result"]["data"]["erp_id"], 4321)
        create.assert_called_once()

    def test_stale_finisher_cannot_replace_the_result_or_state_of_a_newer_claim(self):
        operation, document = self.upload()
        self.assertEqual(erp_sync.claim_outbox_operation(), operation.id)
        with patch.object(self.service, "upload_commission_attachment", return_value={"Id": 77}):
            result = erp_sync.execute_outbox_operation(operation.id, self.service)
        operation.attempt_count += 1
        operation.payload = {**operation.payload, "execution_result": {"newer": True}}
        db.session.commit()
        erp_sync.finish_outbox_operation(operation.id, result, service=self.service)
        erp_sync.fail_outbox_operation(operation.id, RuntimeError("Alter Versuch"), result)
        self.assertEqual((operation.state, operation.attempt_count), ("processing", 2))
        self.assertEqual(operation.payload["execution_result"], {"newer": True})
        self.assertIsNone(document.external_id)
        self.assertEqual(AuditLog.query.count(), 0)

    def test_changed_upload_target_requires_review_and_keeps_the_receipt_for_manual_retry(self):
        operation, document = self.upload()

        def uploaded(commission, attachment):
            with self.app.app_context():
                order = db.session.get(Commission, 1)
                order.craftsman_erp_id = 999
                db.session.commit()
            return {"Id": 77, "FileGuid": "file-77"}

        with patch.object(self.service, "upload_commission_attachment", side_effect=uploaded) as upload:
            self.assertEqual(erp_sync.process_outbox_batch(1), 1)
            self.assertEqual((operation.state, operation.payload["retry_mode"]), ("failed", "manual"))
            self.assertEqual(self.order.craftsman_erp_id, 999)
            self.assertIsNone(document.external_id)
            operation.state = "pending"
            operation.available_at = utc_now() - timedelta(seconds=1)
            self.order.craftsman_erp_id = 501
            db.session.commit()
            self.assertEqual(erp_sync.process_outbox_batch(1), 1)
        self.assertEqual((operation.state, document.external_id), ("succeeded", "77"))
        upload.assert_called_once()

    def test_claim_starts_fresh_and_only_retries_transient_database_conflicts(self):
        operation = self.accept()
        self.assertTrue(db.session().in_transaction())
        claim = erp_sync._claim_outbox_operation
        attempts = []

        def claim_with_conflict():
            self.assertFalse(db.session().in_transaction())
            attempts.append(True)
            if len(attempts) == 1:
                db.session.get(Commission, 1)
                raise OperationalError("SELECT ... FOR UPDATE", {}, DriverError(1020, "Record has changed"))
            return claim()

        with patch.object(erp_sync, "_claim_outbox_operation", side_effect=claim_with_conflict):
            self.assertEqual(erp_sync.claim_outbox_operation(), operation.id)
        self.assertEqual((len(attempts), operation.attempt_count), (2, 1))
        for error_code, expected in ((1213, 3), (1146, 1)):
            error = OperationalError("SELECT ... FOR UPDATE", {}, DriverError(error_code, "Fehler"))
            with patch.object(erp_sync, "_claim_outbox_operation", side_effect=error) as failed:
                with self.assertRaises(OperationalError):
                    erp_sync.claim_outbox_operation()
            self.assertEqual(failed.call_count, expected)
        self.assertFalse(self.adapter.mock_calls)

    def test_completion_during_acceptance_and_snapshot_conflict_only_repeat_the_local_commit(self):
        operation = self.accept()
        self.adapter.put.side_effect = lambda **kwargs: self.complete()
        session = db.session()
        commit = session.commit
        attempts = []

        def commit_with_conflict():
            if self.adapter.put.called:
                attempts.append(True)
                if len(attempts) == 1:
                    raise OperationalError("SELECT ... FOR UPDATE", {}, DriverError(1020, "Record has changed"))
            commit()

        with patch.object(session, "commit", side_effect=commit_with_conflict):
            self.assertEqual(erp_sync.process_outbox_batch(1), 1)
        self.assertEqual(len(attempts), 2)
        self.assertEqual((operation.state, operation.attempt_count), ("succeeded", 1))
        self.assertEqual((self.order.local_status, self.order.status_id, self.order.erp_sync_state), ("done", 7, "pending"))
        self.assertTrue(self.order.completion_successful)
        self.assertEqual(self.order.status_changed_at, self.order.completed_at)
        self.adapter.put.side_effect = None
        self.assertEqual(erp_sync.process_outbox_batch(3), 1)
        self.assertEqual(self.adapter.put.call_args_list, [self.put("Accepted"), self.put("Done")])
        self.adapter.get.assert_not_called()
        self.assertEqual((self.order.status_id, self.order.erp_sync_state), (9, "synced"))
        self.assertEqual(AuditLog.query.filter_by(action="erp.outbox.succeeded").count(), 2)
        self.report.assert_called_once()

    def test_old_failed_acceptance_is_reconciled_and_unblocks_queued_completion(self):
        operation = self.accept()
        self.complete()
        self.retry(operation, legacy=True)
        self.remote(7)
        self.assertEqual(erp_sync.process_outbox_batch(1), 1)
        self.assertEqual((operation.state, operation.attempt_count, operation.last_error), ("succeeded", 6, None))
        self.assertIsNone(operation.locked_at)
        self.assertEqual(self.order.erp_sync_state, "pending")
        self.assertEqual(self.order.local_status, "done")
        self.assertIsNone(self.order.erp_sync_message)
        self.assertEqual(AuditLog.query.filter_by(action="erp.outbox.succeeded").one().metadata_json["reconciled_status_id"], 7)
        self.adapter.put.assert_not_called()
        self.assertTrue(self.adapter.get.call_args.kwargs["force_refresh"])
        self.assertEqual(self.adapter.get.call_args.kwargs["ep_params"]["id"], 1234)
        self.assertEqual(erp_sync.process_outbox_batch(2), 1)
        self.assertEqual(self.adapter.put.call_args_list, [self.put("Done")])
        self.assertEqual((self.order.status_id, self.order.erp_sync_state), (9, "synced"))

    def test_exhausted_database_retries_are_recovered_on_next_worker_run(self):
        operation = self.accept()
        conflict = OperationalError("UPDATE commission", {}, DriverError(1020, "Record has changed"))
        with patch.object(erp_sync, "_apply_commission_status", side_effect=conflict) as apply:
            self.assertEqual(erp_sync.process_outbox_batch(2), 1)
        self.assertEqual(apply.call_count, 3)
        self.assertEqual(operation.state, "failed")
        operation.available_at = utc_now() - timedelta(seconds=1)
        db.session.commit()
        self.remote(7)
        self.assertEqual(erp_sync.process_outbox_batch(2), 1)
        self.assertEqual(operation.state, "succeeded")
        self.assertEqual(self.adapter.put.call_args_list, [self.put("Accepted")])

    def test_first_write_error_is_success_only_if_the_remote_target_is_confirmed(self):
        operation = self.accept()
        self.adapter.put.side_effect = WowiPyException("Status 400")
        self.remote(12)
        self.assertEqual(erp_sync.process_outbox_batch(2), 1)
        self.assertEqual((operation.state, operation.last_error), ("failed", "Status 400"))
        self.retry(operation)
        self.adapter.get.side_effect = [self.adapter.get.return_value, Mock(data=[
            {"id": 1234, "idNum": "A-1234", "craftsman": {"id": 501}, "commissionStatus": {"id": 7}},
        ])]
        self.assertEqual(erp_sync.process_outbox_batch(2), 1)
        self.assertEqual(operation.state, "succeeded")
        self.assertEqual(self.adapter.put.call_count, 2)

    def test_unavailable_or_incomplete_read_never_triggers_a_blind_write(self):
        operation = self.accept()
        self.adapter.get.side_effect = [WowiPyException("Zeitlimit"), Mock(data=[]), Mock(data=[{"Id": 1234}])]
        for _ in range(3):
            self.retry(operation)
            self.assertEqual(erp_sync.process_outbox_batch(2), 1)
            self.assertEqual(operation.state, "failed")
            self.assertNotIn("retry_mode", operation.payload)
        self.adapter.put.assert_not_called()

    def test_conflicts_wait_for_manual_review_and_do_not_release_the_next_step(self):
        operation = self.accept()
        self.complete()
        for changes in ({"Id": 99}, {"IdNum": "B-1234"}, {"Craftsman": {"Id": 999}}, {"CommissionStatus": {"Id": 10}}):
            self.remote(7, **changes)
            operation.state = "pending"
            operation.available_at = utc_now() - timedelta(seconds=1)
            operation.attempt_count = 2
            db.session.commit()
            self.assertEqual(erp_sync.process_outbox_batch(3), 1)
            self.assertEqual(operation.payload["retry_mode"], "manual")
            self.assertEqual((operation.state, self.order.erp_sync_state), ("failed", "failed"))
            self.assertEqual(self.order.local_status, "done")
            operation.available_at = utc_now() - timedelta(seconds=1)
            db.session.commit()
            self.assertIsNone(erp_sync.claim_outbox_operation())
        self.adapter.put.assert_not_called()
        self.remote(7)
        operation.state = "pending"
        db.session.commit()
        self.assertEqual(erp_sync.process_outbox_batch(3), 2)
        self.assertNotIn("retry_mode", operation.payload)
        self.assertEqual(self.adapter.put.call_args_list, [self.put("Done")])

    def test_reassignment_since_enqueue_cannot_confirm_or_send_the_old_operation(self):
        operation = self.accept()
        self.order.craftsman_erp_id = 502
        self.retry(operation)
        self.assertEqual(erp_sync.process_outbox_batch(1), 1)
        self.assertEqual(operation.payload["retry_mode"], "manual")
        self.assertFalse(self.adapter.mock_calls)

    def test_assignment_changed_during_the_request_is_not_overwritten(self):
        operation = self.accept()

        def reassign(**kwargs):
            with self.app.app_context():
                order = db.session.get(Commission, 1)
                order.craftsman_erp_id = 502
                order.local_status = "waiting_for_acceptance"
                db.session.commit()

        self.adapter.put.side_effect = reassign
        self.assertEqual(erp_sync.process_outbox_batch(1), 1)
        self.assertEqual((self.order.craftsman_erp_id, self.order.local_status), (502, "waiting_for_acceptance"))
        self.assertEqual((self.order.status_id, operation.state), (12, "failed"))
        self.assertEqual(operation.payload["retry_mode"], "manual")
        self.assertEqual(self.adapter.put.call_count, 1)

    def test_lagging_acceptance_is_checked_again_before_sending_completion(self):
        self.accept()
        self.complete()
        self.assertEqual(erp_sync.process_outbox_batch(1), 1)
        operation = ErpOutboxOperation.query.filter_by(operation_type="complete_commission").one()
        self.retry(operation)
        self.remote(12)
        self.assertEqual(erp_sync.process_outbox_batch(2), 1)
        self.assertNotIn("retry_mode", operation.payload)
        self.assertEqual(operation.state, "failed")
        self.assertEqual(self.adapter.put.call_args_list, [self.put("Accepted")])
        self.remote(7)
        operation.available_at = utc_now() - timedelta(seconds=1)
        db.session.commit()
        self.assertEqual(erp_sync.process_outbox_batch(2), 1)
        self.assertEqual(self.adapter.put.call_args_list, [self.put("Accepted"), self.put("Done")])
        self.assertEqual((operation.state, self.order.status_id), ("succeeded", 9))

    def test_cached_acceptance_is_verified_even_on_the_first_attempt(self):
        operation = self.accept()
        self.order.status_id = 7
        db.session.commit()
        self.remote(7)
        self.assertEqual(erp_sync.process_outbox_batch(1), 1)
        self.assertEqual(operation.state, "succeeded")
        self.adapter.get.assert_called_once()
        self.adapter.put.assert_not_called()

    def test_await_invoice_and_invoice_completion_recognize_their_own_targets(self):
        self.accept()
        self.complete(charge=True)
        self.assertEqual(erp_sync.process_outbox_batch(1), 1)
        self.assertEqual(self.order.local_status, "tenant_charge_review")
        operation = ErpOutboxOperation.query.filter_by(operation_type="await_invoice").one()
        self.retry(operation)
        self.remote(11)
        self.assertEqual(erp_sync.process_outbox_batch(1), 1)
        self.assertEqual((self.order.local_status, self.order.status_id), ("tenant_charge_review", 11))
        invoice_operation = erp_sync.enqueue_erp_operation(
            self.order, ErpOperationType.COMPLETE_COMMISSION, "invoice:3:commission:1:done", {"invoice_id": 3},
        )
        self.retry(invoice_operation)
        self.remote(9)
        self.assertEqual(erp_sync.process_outbox_batch(1), 1)
        self.assertEqual((self.order.local_status, self.order.status_id, self.order.erp_sync_state), ("done", 9, "synced"))
        self.assertEqual(self.adapter.put.call_args_list, [self.put("Accepted")])

    def test_office_cancellation_always_checks_the_current_status(self):
        cancel_commission(self.order, user=self.user)
        db.session.commit()
        self.remote(10)
        self.assertEqual(erp_sync.process_outbox_batch(1), 1)
        self.assertEqual((self.order.local_status, self.order.status_id, self.order.erp_sync_state), ("canceled", 10, "synced"))
        self.adapter.put.assert_not_called()

    def test_already_refused_commission_keeps_its_review_and_reason(self):
        reject_commission(self.order, "Anderes Gewerk", user=self.user)
        db.session.commit()
        self.retry(ErpOutboxOperation.query.one())
        self.remote(10)
        self.assertEqual(erp_sync.process_outbox_batch(1), 1)
        self.assertEqual((self.order.local_status, self.order.status_id), ("completion_review", 10))
        self.assertEqual(self.order.completion_reason, "Anderes Gewerk")
        self.adapter.put.assert_not_called()
