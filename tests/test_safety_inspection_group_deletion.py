from datetime import timedelta
import unittest
from unittest.mock import patch
from uuid import uuid4

from lxml import html
from sqlalchemy import event
from sqlalchemy.exc import OperationalError

import test_safety_inspection_times as fixtures

from app.extensions import db
from app.models import (
    AuditLog, Playground, PushDelivery, PushDevice, SafetyInspectionDefect,
    SafetyInspectionGroup, SafetyInspectionGroupTarget, SafetyInspectionJob,
    SafetyInspectionPhoto, SafetyInspectionProtocol, SafetyInspectionResult,
    SafetyInspectionSchedule, SafetyInspectionTemplate, TimeEntry, User, utc_now,
)
from app.safety_inspection_reset import reset_unprocessed_safety_inspection_jobs


class SafetyInspectionGroupDeletionTests(unittest.TestCase):
    web_client = fixtures.SafetyInspectionTimeTests.web_client

    def setUp(self):
        fixtures.SafetyInspectionTimeTests.setUp(self)
        with self.app.app_context():
            db.session.connection().exec_driver_sql("PRAGMA foreign_keys=ON")
            self.assertEqual(db.session.connection().exec_driver_sql("PRAGMA foreign_keys").scalar(), 1)
            job = db.session.get(SafetyInspectionJob, self.job_id)
            job.results[0].state = "not_checked"
            self.group_id = job.group_id
            self.schedule_id = job.group.schedule_id
            self.result_id = job.results[0].id
            db.session.commit()
        self.path = f"/admin/safety-inspections/groups/{self.group_id}/delete"
        self.manager = self.web_client(self.manager_id)

    def another_job(self, *, status="planned"):
        original = db.session.get(SafetyInspectionJob, self.job_id)
        template_item = original.results[0].template_item
        job = SafetyInspectionJob(
            group=original.group, template_version=original.template_version, assigned_user=original.assigned_user,
            status=status, period_key="other-period", period_start=original.period_start + timedelta(days=1),
            period_end=original.period_end + timedelta(days=1), due_from=original.due_from, due_to=original.due_to,
            warning_on=original.warning_on, missed_on=original.missed_on,
            object_level="economic_unit", object_erp_id=8, economic_unit_erp_id=8,
        )
        job.results.append(SafetyInspectionResult(
            template_item=template_item,
            item_key=str(uuid4()), item_title="Zweiter Prüfpunkt", position_index=0,
        ))
        db.session.add(job)
        return job

    def assert_group_preserved(self):
        with self.app.app_context():
            self.assertIsNotNone(db.session.get(SafetyInspectionGroup, self.group_id))
            self.assertIsNotNone(db.session.get(SafetyInspectionJob, self.job_id))
            self.assertIsNotNone(db.session.get(SafetyInspectionResult, self.result_id))
            self.assertEqual(AuditLog.query.filter_by(action="safety_inspection.group_deleted").count(), 0)
            self.assertEqual(AuditLog.query.filter_by(action="safety_inspection.job_reset").count(), 0)

    def test_empty_group_is_deleted_with_its_targets_and_preserves_shared_settings(self):
        with self.app.app_context():
            group = db.session.get(SafetyInspectionGroup, self.group_id)
            group.targets.append(SafetyInspectionGroupTarget(object_type="economic_unit", object_erp_id=7))
            db.session.delete(db.session.get(SafetyInspectionJob, self.job_id))
            other = SafetyInspectionGroup(
                name="Andere Prüfgruppe", template=group.template, schedule=group.schedule,
                created_by=group.created_by, object_level=group.object_level, first_period_start=group.first_period_start,
            )
            db.session.add(other)
            db.session.commit()
            other_id = other.id
        response = self.manager.post(self.path)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.location, "/admin/safety-inspections/groups")
        with self.app.app_context():
            self.assertIsNone(db.session.get(SafetyInspectionGroup, self.group_id))
            self.assertEqual(SafetyInspectionGroupTarget.query.count(), 0)
            self.assertIsNotNone(db.session.get(SafetyInspectionTemplate, self.template_id))
            self.assertIsNotNone(db.session.get(SafetyInspectionSchedule, self.schedule_id))
            self.assertEqual(db.session.get(SafetyInspectionGroup, other_id).template_id, self.template_id)
            log = AuditLog.query.filter_by(action="safety_inspection.group_deleted").one()
            self.assertEqual((log.actor_user_id, log.entity_id), (self.manager_id, str(self.group_id)))
            self.assertEqual(log.metadata_json["removed_job_count"], 0)
            self.assertEqual(log.metadata_json["removed_target_count"], 1)

    def test_untouched_jobs_results_and_pending_notifications_are_removed_together(self):
        with self.app.app_context():
            self.another_job()
            device = PushDevice(user_id=self.craftsman_id, installation_id=str(uuid4()), device_token="test-device")
            db.session.add(device)
            db.session.flush()
            for state in ("pending", "processing", "succeeded"):
                db.session.add(PushDelivery(
                    batch_id=str(uuid4()), device=device, user_id=self.craftsman_id,
                    safety_inspection_job_id=self.job_id, device_token=device.device_token,
                    event_type="safety_inspection_assigned", title="Prüfung", body="Test", payload={},
                    state=state, locked_at=utc_now() if state == "processing" else None,
                ))
            db.session.commit()
        response = self.manager.post(self.path, follow_redirects=True)
        self.assertEqual(response.status_code, 200)
        self.assertIn("2 unbearbeitete Prüfaufträge wurden entfernt", response.text)
        with self.app.app_context():
            self.assertIsNone(db.session.get(SafetyInspectionGroup, self.group_id))
            self.assertEqual(SafetyInspectionJob.query.count(), 0)
            self.assertEqual(SafetyInspectionResult.query.count(), 0)
            deliveries = PushDelivery.query.order_by(PushDelivery.id).all()
            self.assertEqual([item.state for item in deliveries], ["discarded", "discarded", "succeeded"])
            self.assertTrue(all(item.safety_inspection_job_id is None for item in deliveries))
            self.assertTrue(all(item.locked_at is None for item in deliveries))
            self.assertEqual(AuditLog.query.filter_by(action="safety_inspection.job_reset").count(), 2)
            self.assertEqual(AuditLog.query.filter_by(action="safety_inspection.group_deleted").one().metadata_json["removed_job_count"], 2)

    def test_expired_but_untouched_test_jobs_can_be_deleted(self):
        with self.app.app_context():
            job = db.session.get(SafetyInspectionJob, self.job_id)
            job.status = "missed"
            job.missed_at = utc_now()
            db.session.commit()
        self.assertEqual(self.manager.post(self.path).status_code, 302)
        with self.app.app_context():
            self.assertIsNone(db.session.get(SafetyInspectionGroup, self.group_id))
            self.assertIsNone(db.session.get(SafetyInspectionJob, self.job_id))

    def test_normal_reset_keeps_expired_jobs(self):
        with self.app.app_context():
            job = db.session.get(SafetyInspectionJob, self.job_id)
            job.status = "missed"
            job.missed_at = utc_now()
            db.session.commit()
            self.assertEqual(reset_unprocessed_safety_inspection_jobs(job.group, db.session.get(User, self.manager_id)), 0)
            db.session.commit()
        self.assert_group_preserved()

    def test_a_protected_job_rolls_back_removal_of_every_other_job(self):
        with self.app.app_context():
            other = self.another_job(status="completed")
            db.session.commit()
            other_id = other.id
        response = self.manager.post(self.path, follow_redirects=True)
        self.assertIn("kann nicht gelöscht werden", response.text)
        self.assert_group_preserved()
        with self.app.app_context():
            self.assertIsNotNone(db.session.get(SafetyInspectionJob, other_id))
            self.assertEqual(SafetyInspectionResult.query.count(), 2)

    def test_result_changes_prevent_deletion_even_if_the_job_is_still_planned(self):
        changes = (
            ("state", "no_defect", "not_checked"), ("version", 2, 1), ("note", "Hinweis", None),
            ("immediate_action", "Abgesperrt", None), ("checked_at", utc_now(), None),
            ("checked_by_user_id", self.craftsman_id, None),
        )
        for field, value, original in changes:
            with self.subTest(field=field):
                with self.app.app_context():
                    setattr(db.session.get(SafetyInspectionResult, self.result_id), field, value)
                    db.session.commit()
                self.assertEqual(self.manager.post(self.path).status_code, 302)
                self.assert_group_preserved()
                with self.app.app_context():
                    setattr(db.session.get(SafetyInspectionResult, self.result_id), field, original)
                    db.session.commit()

    def test_job_status_visits_notes_and_durations_prevent_deletion(self):
        changes = (
            ("status", "in_progress", "planned"), ("status", "completed", "planned"),
            ("status", "canceled", "planned"), ("started_at", utc_now(), None),
            ("overall_note", "Notiz", None), ("visit_data", {"visits": []}, None),
            ("duration_minutes", 10, None), ("time_surcharge_minutes", 5, None),
        )
        for field, value, original in changes:
            with self.subTest(field=field, value=value):
                with self.app.app_context():
                    setattr(db.session.get(SafetyInspectionJob, self.job_id), field, value)
                    db.session.commit()
                self.assertEqual(self.manager.post(self.path).status_code, 302)
                self.assert_group_preserved()
                with self.app.app_context():
                    setattr(db.session.get(SafetyInspectionJob, self.job_id), field, original)
                    db.session.commit()

    def test_photos_defects_protocols_and_time_entries_are_preserved(self):
        for kind in ("photo", "defect", "protocol", "time_entry"):
            with self.subTest(kind=kind):
                with self.app.app_context():
                    protocol = None
                    if kind == "photo":
                        evidence = SafetyInspectionPhoto(
                            result_id=self.result_id, uploaded_by_user_id=self.craftsman_id,
                            original_filename="foto.jpg", storage_name="foto.jpg", thumbnail_storage_name="klein.jpg",
                            size_bytes=1, content_sha256="a" * 64,
                        )
                    elif kind == "defect":
                        evidence = SafetyInspectionDefect(
                            job_id=self.job_id, result_id=self.result_id, severity="info", description="Testmangel",
                        )
                    else:
                        protocol = SafetyInspectionProtocol(
                            job_id=self.job_id, version_number=1, document_filename="protokoll.pdf",
                            document_sha256="a" * 64, created_by_user_id=self.craftsman_id,
                        )
                        evidence = protocol
                        if kind == "time_entry":
                            evidence = TimeEntry(
                                safety_inspection_job_id=self.job_id, safety_inspection_protocol=protocol,
                                user_id=self.craftsman_id, minutes=10,
                            )
                    db.session.add(evidence)
                    db.session.commit()
                    evidence_id = evidence.id
                    evidence_type = type(evidence)
                    protocol_id = protocol.id if protocol is not None else None
                self.assertEqual(self.manager.post(self.path).status_code, 302)
                self.assert_group_preserved()
                with self.app.app_context():
                    evidence = db.session.get(evidence_type, evidence_id)
                    self.assertIsNotNone(evidence)
                    db.session.delete(evidence)
                    db.session.flush()
                    if kind == "time_entry":
                        db.session.delete(db.session.get(SafetyInspectionProtocol, protocol_id))
                    db.session.commit()

    def test_commit_failure_rolls_back_group_jobs_results_and_audit(self):
        error = OperationalError("COMMIT", {}, Exception(1205, "Datenbankkonflikt"))
        with patch.object(db.session, "commit", side_effect=error):
            with patch.object(self.app.logger, "exception") as log:
                response = self.manager.post(self.path)
        self.assertEqual(response.status_code, 302)
        log.assert_called_once()
        self.assert_group_preserved()

    def test_a_reference_added_during_deletion_rolls_back_the_entire_action(self):
        with self.app.app_context():
            session = db.session()
            inserted = []

            def reference_added(session, flush_context, instances):
                if not inserted and any(isinstance(item, SafetyInspectionGroup) for item in session.deleted):
                    inserted.append(True)
                    session.add(SafetyInspectionGroupTarget(
                        group_id=self.group_id, object_type="economic_unit", object_erp_id=99,
                    ))

            event.listen(session, "before_flush", reference_added)
            try:
                response = self.manager.post(self.path)
            finally:
                event.remove(session, "before_flush", reference_added)
            self.assertTrue(inserted)
            self.assertEqual(response.status_code, 302)
            self.assertEqual(SafetyInspectionGroupTarget.query.count(), 0)
        self.assert_group_preserved()

    def test_linked_jobs_are_not_detached_by_deleting_their_group(self):
        with self.app.app_context():
            other = self.another_job()
            other.parent_job_id = self.job_id
            db.session.commit()
            other_id = other.id
        self.assertEqual(self.manager.post(self.path).status_code, 302)
        self.assert_group_preserved()
        with self.app.app_context():
            self.assertEqual(db.session.get(SafetyInspectionJob, other_id).parent_job_id, self.job_id)

    def test_only_authorized_post_requests_can_delete_a_group(self):
        self.assertEqual(self.manager.get(self.path).status_code, 405)
        for user_id in (self.craftsman_id, self.foreman_id):
            self.assertEqual(self.web_client(user_id).post(self.path).status_code, 403)
        self.assertEqual(self.app.test_client().post(self.path).status_code, 302)
        self.assert_group_preserved()
        with self.app.app_context():
            user = db.session.get(User, self.foreman_id)
            user.can_manage_safety_inspections = True
            db.session.commit()
        self.assertEqual(self.web_client(self.foreman_id).post(self.path).status_code, 302)
        with self.app.app_context():
            self.assertIsNone(db.session.get(SafetyInspectionGroup, self.group_id))

    def test_csrf_is_required_and_delete_forms_do_not_submit_the_editor(self):
        self.app.config["WTF_CSRF_ENABLED"] = True
        self.assertEqual(self.manager.post(self.path).status_code, 400)
        page = html.fromstring(self.manager.get(f"/admin/safety-inspections/groups/{self.group_id}").data)
        form = page.get_element_by_id("deleteGroupForm")
        self.assertEqual(form.get("action"), self.path)
        self.assertEqual(form.get("method"), "post")
        self.assertIn("confirm(", form.get("onsubmit"))
        self.assertEqual([item.get("name") for item in form.xpath('.//input')], ["csrf_token"])
        self.assertTrue(page.xpath('//button[@form="deleteGroupForm"]'))
        token = form.xpath('.//input[@name="csrf_token"]/@value')[0]
        self.assertEqual(self.manager.post(self.path, data={"csrf_token": token}).status_code, 302)
        self.assertEqual(self.manager.post(self.path, data={"csrf_token": token}).status_code, 404)

    def test_group_list_shows_the_delete_action_and_unknown_groups_return_404(self):
        page = html.fromstring(self.manager.get("/admin/safety-inspections/groups").data)
        forms = page.xpath('//form[@action=$path]', path=self.path)
        self.assertEqual(len(forms), 1)
        self.assertIn("confirm(", forms[0].get("onsubmit"))
        self.assertEqual(self.manager.post("/admin/safety-inspections/groups/999999/delete").status_code, 404)
        self.assert_group_preserved()

    def test_playground_plans_are_not_deleted_through_the_group_action(self):
        with self.app.app_context():
            playground = Playground(name="Testspielplatz", economic_unit_erp_id=7, created_by_user_id=self.manager_id)
            db.session.get(SafetyInspectionGroup, self.group_id).playground = playground
            db.session.commit()
        response = self.manager.post(self.path, follow_redirects=True)
        self.assertIn("Spielplatz-Prüfpläne können hier nicht gelöscht werden", response.text)
        self.assert_group_preserved()
