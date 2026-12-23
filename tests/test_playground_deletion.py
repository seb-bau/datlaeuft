import unittest
from datetime import datetime, timedelta
from io import BytesIO
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import test_playground_rebuild as fixtures
from lxml import html
from PIL import Image
from sqlalchemy.exc import IntegrityError

from app.extensions import db
from app.models import (
    AuditLog, Commission, DmsDocument, PlaygroundEquipment, PushDelivery, PushDevice,
    SafetyInspectionDefect, SafetyInspectionDefectCommission, SafetyInspectionGroup,
    SafetyInspectionJob, SafetyInspectionMobileOperation, SafetyInspectionPhoto,
    SafetyInspectionProtocol, SafetyInspectionResult, TimeEntry,
)
from app.photo_service import commission_photo_path
from app.playground_service import generate_playground_inspections, record_playground_change
from app.safety_inspection_service import update_safety_inspection_result


class PlaygroundDeletionTests(unittest.TestCase):
    component = fixtures.PlaygroundRebuildTests.component
    equipment = fixtures.PlaygroundRebuildTests.equipment
    generate = fixtures.PlaygroundRebuildTests.generate
    auth = fixtures.PlaygroundRebuildTests.auth
    web = fixtures.PlaygroundRebuildTests.web
    second_job = fixtures.PlaygroundRebuildTests.second_job

    def setUp(self):
        fixtures.PlaygroundRebuildTests.setUp(self)
        db.session.connection().exec_driver_sql("PRAGMA foreign_keys=ON")
        self.site = f"/admin/safety-inspections/playgrounds/{self.playground.id}"
        self.path = self.site + "/inspections/delete"
        self.admin = self.web()

    def preview(self, path=None):
        response = self.admin.get(path or self.path)
        self.assertEqual(response.status_code, 200)
        return html.fromstring(response.text).xpath('//input[@name="preview_token"]/@value')[0]

    def confirm(self, token, path=None, **fields):
        return self.admin.post(path or self.path, data={
            "preview_token": token, "reason": "Falsche Prüfung", "confirmed": "yes", **fields,
        })

    def test_creation_time_is_shown_in_berlin_time_independently_of_completion(self):
        job = self.generate()
        job.created_at = datetime(2026, 3, 28, 23, 55)
        job.completed_at = datetime(2026, 3, 29, 1, 5)
        job.status = "completed"
        db.session.commit()
        jobs = "/admin/safety-inspections/jobs"
        listing = self.admin.get(jobs + "?view=completed").text
        self.assertIn("Erstellt am", listing)
        self.assertIn('data-order="2026-03-28T23:55:00"', listing)
        self.assertIn("29.03.2026 00:55", listing)
        detail = self.admin.get(f"{jobs}/{job.id}").text
        self.assertIn("Vom System erstellt am", detail)
        self.assertIn("29.03.2026 00:55", detail)
        self.assertIn("29.03.2026 03:05", detail)
        self.assertIn("29.03.2026 00:55", self.admin.get(self.site).text)
        self.assertIn(self.path, self.admin.get(self.site).text)

    def test_only_admins_may_see_or_use_the_actions(self):
        job = self.generate()
        self.reader.can_manage_safety_inspections = True
        db.session.commit()
        token = self.preview()
        manager = self.web(self.reader)
        self.assertNotIn(self.path, manager.get(self.site).text)
        period = f"{self.site}/inspections/{job.id}/delete"
        self.assertNotIn(period, manager.get(f"/admin/safety-inspections/jobs/{job.id}").text)
        for path in (self.path, period):
            self.assertEqual(manager.get(path).status_code, 403)
            self.assertEqual(manager.post(path, data={"preview_token": token}).status_code, 403)
        self.assertEqual(SafetyInspectionJob.query.count(), 1)

    def test_confirmation_is_bound_to_site_scope_and_unchanged_results(self):
        job = self.generate()
        other = self.second_job()
        token = self.preview()
        self.assertEqual(self.confirm(token, confirmed="").status_code, 409)
        self.assertEqual(self.confirm(token, reason="  ").status_code, 409)
        self.assertEqual(self.confirm(token + "bad").status_code, 409)
        self.assertEqual(self.confirm(token, f"{self.site}/inspections/{job.id}/delete").status_code, 409)
        self.assertEqual(self.admin.get(f"{self.site}/inspections/{other.id}/delete").status_code, 404)
        self.assertEqual(self.confirm(token, f"/admin/safety-inspections/playgrounds/{other.playground_id}/inspections/delete").status_code, 409)
        job.results[0].state = "no_defect"
        db.session.commit()
        self.assertEqual(self.confirm(token).status_code, 409)
        self.app.config["WTF_CSRF_ENABLED"] = True
        self.assertEqual(self.confirm(token).status_code, 400)
        self.assertEqual(SafetyInspectionJob.query.count(), 2)

    def test_acknowledgement_invalidates_deletion_preview_without_changing_the_result(self):
        result = self.generate().results[0]
        update_safety_inspection_result(result, "not_present", "Fehlt", None, self.manager)
        db.session.commit()
        token = self.preview()
        response = self.admin.post(
            f"/admin/safety-inspections/not-present/{result.public_id}/acknowledge",
            data={"version": result.version},
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.confirm(token).status_code, 409)
        self.assertEqual(SafetyInspectionResult.query.one().state, "not_present")
        self.assertEqual(self.confirm(self.preview()).status_code, 302)
        self.assertEqual(SafetyInspectionResult.query.count(), 0)

    def test_full_deletion_includes_jobs_beyond_the_site_list_limit(self):
        self.group.first_period_start = self.today - timedelta(weeks=100)
        stats = generate_playground_inspections(self.today)
        db.session.commit()
        self.assertEqual(stats["created"], 101)
        response = self.admin.get(self.path)
        self.assertIn("101 Prüfaufträge", response.text)
        self.assertEqual(self.confirm(self.preview()).status_code, 302)
        self.assertEqual(SafetyInspectionJob.query.count(), 0)
        self.assertEqual(SafetyInspectionResult.query.count(), 0)
        self.assertNotIn('name="preview_token"', self.admin.get(self.path).text)

    def test_completed_inspection_and_local_files_are_deleted_and_can_be_regenerated(self):
        self.equipment("A")
        job = self.generate()
        old_id = job.id
        job.results[0].state, job.results[0].note = "defect_info", "Schraube locker"
        job.results[1].state = "no_defect"
        db.session.commit()
        image = BytesIO()
        Image.new("RGB", (20, 20)).save(image, "JPEG")
        image.seek(0)
        url = f"/api/safety-inspections/{job.id}"
        upload = self.client.post(
            f"{url}/results/{job.results[0].id}/photos", headers=self.auth(),
            data={"photo": (image, "test.jpg")},
        )
        self.assertEqual(upload.status_code, 201, upload.json)
        operation = {
            "operation_id": str(uuid4()), "job_id": old_id, "kind": "complete",
            "scope_version": job.scope_version, "duration_minutes": 17,
        }
        completion = self.client.post(url + "/offline-operations", headers=self.auth(), json=operation)
        self.assertEqual(completion.status_code, 200, completion.json)
        photo = SafetyInspectionPhoto.query.one()
        protocol = SafetyInspectionProtocol.query.one()
        document = DmsDocument.query.one()
        paths = [
            commission_photo_path(photo.storage_name), commission_photo_path(photo.thumbnail_storage_name),
            Path(self.app.instance_path, protocol.document_filename), Path(self.app.instance_path, document.storage_name),
        ]
        self.assertTrue(all(path.is_file() for path in paths))
        self.assertEqual(TimeEntry.query.one().minutes, 17)
        order = Commission(code="A-42", title="Reparatur", user_id=self.manager.id, playground_id=self.playground.id)
        db.session.add(SafetyInspectionDefectCommission(
            defect=job.defects[0], commission=order, created_by=self.manager,
        ))
        device = PushDevice(user_id=self.manager.id, installation_id=str(uuid4()), device_token="test")
        db.session.add(PushDelivery(
            batch_id=str(uuid4()), device=device, user_id=self.manager.id, safety_inspection_job_id=job.id,
            device_token="test", event_type="safety_inspection_assigned", title="Prüfung", body="Test", payload={},
        ))
        document.status = "processing"
        db.session.commit()
        self.admin = self.web()
        blocked = self.admin.get(self.path)
        self.assertEqual(blocked.status_code, 200)
        self.assertIn("Eine Archivierung läuft noch", blocked.text)
        self.assertNotIn('name="preview_token"', blocked.text)
        document.status, document.dms_document_id = "archived", "external-id"
        db.session.commit()
        token = self.preview()
        with (
            patch("app.playground_deletion.audit", side_effect=IntegrityError(None, None, Exception())),
            self.assertLogs(self.app.logger, level="ERROR"),
        ):
            self.assertEqual(self.confirm(token).status_code, 409)
        self.assertTrue(all(path.is_file() for path in paths))
        self.assertEqual(TimeEntry.query.one().minutes, 17)
        self.assertEqual(self.confirm(token).status_code, 302)
        for model in (
            SafetyInspectionJob, SafetyInspectionResult, SafetyInspectionDefect, SafetyInspectionDefectCommission,
            SafetyInspectionPhoto, SafetyInspectionProtocol, SafetyInspectionMobileOperation, TimeEntry,
            PushDelivery, DmsDocument,
        ):
            self.assertEqual(model.query.count(), 0, model.__name__)
        self.assertFalse(any(path.exists() for path in paths))
        self.assertEqual(Commission.query.one().code, "A-42")
        self.assertEqual(PlaygroundEquipment.query.count(), 1)
        self.assertEqual(SafetyInspectionGroup.query.count(), 1)
        log = AuditLog.query.filter_by(action="playground.inspections_deleted").one()
        self.assertEqual(log.actor_user_id, self.manager.id)
        self.assertEqual(log.metadata_json["reason"], "Falsche Prüfung")
        self.assertEqual(log.metadata_json["dms_document_ids"], ["external-id"])
        history = self.admin.get(self.site).text
        self.assertIn("Prüfaufträge gelöscht (1) durch Verwaltung", history)
        self.assertIn("Falsche Prüfung", history)
        fresh = self.generate()
        db.session.commit()
        self.assertNotEqual(fresh.id, old_id)
        self.assertEqual(fresh.status, "planned")
        self.assertIsNone(fresh.completed_at)
        self.assertTrue(all(row.state == "not_checked" for row in fresh.results))
        self.assertEqual(self.confirm(token).status_code, 409)
        replay = self.client.post(url + "/offline-operations", headers=self.auth(), json=operation)
        self.assertEqual(replay.status_code, 404)

    def test_period_includes_related_jobs_and_full_deletion_leaves_other_sites_untouched(self):
        first = self.generate()
        first.status = "completed"
        record_playground_change(self.playground, self.manager, "Neues Gerät", self.equipment("B"))
        db.session.commit()
        supplement = first.supplements[0]
        rebuild = self.site + "/rebuild"
        self.assertEqual(self.confirm(self.preview(rebuild), rebuild).status_code, 302)
        self.assertIsNotNone(supplement.replacement_job_id)
        other = self.second_job()
        generate_playground_inspections(self.today + timedelta(days=7), group_id=self.group.id)
        db.session.commit()
        period = f"{self.site}/inspections/{first.id}/delete"
        self.assertIn(period, self.admin.get(f"/admin/safety-inspections/jobs/{first.id}").text)
        self.assertEqual(self.confirm(self.preview(period), period).status_code, 302)
        remaining = SafetyInspectionJob.query.filter_by(playground_id=self.playground.id).one()
        self.assertEqual(remaining.period_start, self.today + timedelta(days=7))
        generate_playground_inspections(self.today, group_id=self.group.id)
        db.session.commit()
        self.assertEqual(self.confirm(self.preview()).status_code, 302)
        self.assertEqual(SafetyInspectionJob.query.one().id, other.id)
