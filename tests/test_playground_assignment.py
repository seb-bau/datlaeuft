from copy import deepcopy
from datetime import timedelta
import re
import unittest
from unittest.mock import patch
from uuid import uuid4

import test_playgrounds as fixtures
from flask import g

from app.extensions import db
from app.models import (
    AuditLog,
    BlacklistEntry,
    Playground,
    SafetyInspectionGroup,
    SafetyInspectionJob,
    SafetyInspectionPhoto,
    User,
    WowiDepartment,
    WowiEconomicUnitJurisdiction,
    utc_now,
)
from app.playground_service import create_playground_job, generate_playground_inspections


class PlaygroundAssignmentTests(unittest.TestCase):
    component = fixtures.PlaygroundTests.component
    equipment = fixtures.PlaygroundTests.equipment
    generate = fixtures.PlaygroundTests.generate
    auth = fixtures.PlaygroundTests.auth
    web = fixtures.PlaygroundTests.web

    def setUp(self):
        fixtures.PlaygroundTests.setUp(self)
        self.inspector = User(
            email="inspector@example.invalid", display_name="Neuer Prüfer",
            craftsman_erp_id=18,
        )
        self.successor = User(
            email="successor@example.invalid", display_name="Spätere Vertretung",
            craftsman_erp_id=19,
        )
        db.session.add_all([self.inspector, self.successor])
        db.session.commit()
        self.path = "/admin/safety-inspections/playgrounds/assign"

    def plan(self, playground=None, kind="visual", active=True):
        playground = playground or Playground(
            name="Weiterer Spielplatz " + uuid4().hex,
            economic_unit_erp_id=self.unit.erp_id,
            created_by_user_id=self.manager.id,
        )
        group = SafetyInspectionGroup(
            name="Weiterer Prüfplan " + uuid4().hex,
            playground=playground, inspection_kind=kind, object_level="playground",
            template=self.base, schedule=self.group.schedule, fallback_user=self.manager,
            created_by=self.manager, first_period_start=self.today, active=active,
        )
        db.session.add(group)
        db.session.commit()
        return group

    def job(self, period, **fields):
        start = self.today + timedelta(weeks=period)
        job = create_playground_job(self.group, start, start + timedelta(days=6), start, **fields)
        db.session.commit()
        return job

    def assign(self, client=None, **fields):
        data = {
            "scope": "selected", "playground_ids": [str(self.playground.id)],
            "inspector_id": str(self.inspector.id), "inspection_kind": "all",
            "include_open_jobs": "yes", "reason": "Personalwechsel",
            **fields,
        }
        return (client or self.web()).post(self.path, data=data)

    def test_manager_can_open_the_form_and_reviewers_cannot_assign(self):
        response = self.web().get("/admin/safety-inspections/playgrounds")
        self.assertIn(self.path.encode(), response.data)
        response = self.web().get(self.path)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertIn("Prüfer jetzt zuweisen".encode(), response.data)
        self.assertIn(self.playground.name.encode(), response.data)
        reader = self.web(self.reader)
        self.assertEqual(reader.get(self.path).status_code, 403)
        self.assertEqual(self.assign(client=reader).status_code, 403)
        self.assertNotIn(self.path.encode(), reader.get("/admin/safety-inspections/playgrounds").data)
        g.pop("_login_user", None)
        anonymous = self.app.test_client()
        self.assertEqual(anonymous.get(self.path).status_code, 302)
        self.assertEqual(self.assign(client=anonymous).status_code, 302)
        self.assertEqual(self.group.fallback_user_id, self.manager.id)
        self.reader.can_manage_safety_inspections = True
        db.session.commit()
        self.assertEqual(self.assign(client=self.web(self.reader)).status_code, 302)
        self.assertEqual(self.group.fallback_user_id, self.inspector.id)

    def test_csrf_protects_the_bulk_write(self):
        self.app.config["WTF_CSRF_ENABLED"] = True
        self.assertEqual(self.assign().status_code, 400)
        self.assertEqual(self.group.fallback_user_id, self.manager.id)

    def test_selected_playgrounds_and_inspection_kind_limit_the_change(self):
        second, excluded = self.plan(), self.plan()
        annual = self.plan(self.playground, kind="annual")
        response = self.assign(
            playground_ids=[str(self.playground.id), str(second.playground_id)],
            inspection_kind="visual",
        )
        self.assertEqual(response.status_code, 302, response.data)
        self.assertEqual(self.group.fallback_user_id, self.inspector.id)
        self.assertEqual(second.fallback_user_id, self.inspector.id)
        self.assertEqual(annual.fallback_user_id, self.manager.id)
        self.assertEqual(excluded.fallback_user_id, self.manager.id)
        self.assertEqual(SafetyInspectionJob.query.count(), 0)
        self.assertEqual(generate_playground_inspections(self.today)["errors"], 0)
        db.session.commit()
        assigned = {job.group_id: job.assigned_user_id for job in SafetyInspectionJob.query.all()}
        self.assertEqual(assigned, {
            self.group.id: self.inspector.id, second.id: self.inspector.id,
            annual.id: self.manager.id, excluded.id: self.manager.id,
        })

    def test_all_scope_updates_existing_plans_including_inactive_ones(self):
        second = self.plan()
        annual = self.plan(self.playground, kind="annual", active=False)
        second.playground.active = False
        ordinary = SafetyInspectionGroup(
            name="Allgemeiner Prüfplan", object_level="economic_unit",
            template=self.base, schedule=self.group.schedule, fallback_user=self.manager,
            created_by=self.manager, first_period_start=self.today,
        )
        db.session.add(ordinary)
        empty = Playground(
            name="Ohne Prüfpläne", economic_unit_erp_id=self.unit.erp_id,
            created_by_user_id=self.manager.id,
        )
        db.session.add(empty)
        db.session.commit()
        response = self.assign(scope="all", playground_ids=[])
        self.assertEqual(response.status_code, 302, response.data)
        for group in (self.group, second, annual):
            self.assertEqual(group.fallback_user_id, self.inspector.id)
        self.assertEqual(ordinary.fallback_user_id, self.manager.id)
        self.assertFalse(annual.active)
        self.assertFalse(second.playground.active)
        self.assertEqual(empty.plans, [])
        self.assertEqual(SafetyInspectionGroup.query.count(), 4)

    def test_transfer_preserves_job_and_result_identity_and_records_the_change(self):
        self.equipment("A")
        job = self.generate()
        department = WowiDepartment(erp_id=31, name="Bisherige Abteilung", active=True)
        jurisdiction = WowiEconomicUnitJurisdiction(
            erp_id=32, economic_unit=self.unit, department_type_erp_id=31,
        )
        db.session.add_all([department, jurisdiction])
        self.group.department = job.department = department
        job.jurisdiction = jurisdiction
        job.responsible_official_erp_id = 33
        job.assignment_source = "jurisdiction"
        job.assignment_error = "Alte Zuständigkeit"
        db.session.commit()
        snapshot = (
            job.id, job.public_id, job.scope_version, deepcopy(job.scope_data),
            job.period_start, job.period_end, job.due_from, job.due_to,
            [(item.id, item.state, item.version) for item in job.results],
        )
        with patch("app.playground_assignment.enqueue_safety_inspection_push") as enqueue:
            self.assertEqual(self.assign().status_code, 302)
            enqueue.assert_called_once()
            self.assertEqual(enqueue.call_args.args[0].assigned_user_id, self.inspector.id)
            self.assertEqual(enqueue.call_args.args[1].value, "changed_safety_inspection")
        self.assertEqual(job.assigned_user_id, self.inspector.id)
        self.assertEqual(job.assignment_source, "manual")
        self.assertIsNone(self.group.department_id)
        self.assertIsNone(job.department_id)
        self.assertIsNone(job.jurisdiction_id)
        self.assertIsNone(job.responsible_official_erp_id)
        self.assertIsNone(job.assignment_error)
        self.assertEqual(snapshot, (
            job.id, job.public_id, job.scope_version, job.scope_data,
            job.period_start, job.period_end, job.due_from, job.due_to,
            [(item.id, item.state, item.version) for item in job.results],
        ))
        event = AuditLog.query.filter_by(action="playground.inspector_assigned").one()
        self.assertEqual(event.actor_user_id, self.manager.id)
        self.assertEqual(event.entity_id, str(self.playground.id))
        self.assertEqual(event.metadata_json["reason"], "Personalwechsel")
        self.assertEqual(event.metadata_json["plans"], [{
            "plan_id": self.group.id, "previous_user_id": self.manager.id,
            "previous_department_id": department.id,
        }])
        self.assertEqual(event.metadata_json["job_ids"], [job.id])
        with patch("app.playground_assignment.enqueue_safety_inspection_push") as enqueue:
            self.assertEqual(self.assign().status_code, 302)
            enqueue.assert_not_called()
        self.assertEqual(AuditLog.query.filter_by(action="playground.inspector_assigned").count(), 1)
        self.assertEqual(AuditLog.query.filter_by(action="safety_inspection.job_assigned").count(), 1)

    def test_started_prepared_completed_and_partly_recorded_jobs_keep_their_inspector(self):
        completed = self.generate()
        completed.results[0].state = "no_defect"
        db.session.commit()
        response = self.client.post(
            f"/api/safety-inspections/{completed.id}/complete", headers=self.auth(),
            json={"scope_version": 1},
        )
        self.assertEqual(response.status_code, 200, response.json)
        digest = completed.protocols[0].document_sha256
        pending = self.job(1)
        prepared = self.job(2)
        prepared.scope_locked_at = utc_now()
        started = self.job(3)
        started.status, started.started_at = "in_progress", utc_now()
        visited = self.job(4)
        visited.visit_data = {"note": "Heute nicht zugänglich"}
        photographed = self.job(5)
        photo = SafetyInspectionPhoto(
            result=photographed.results[0], uploaded_by_user_id=self.manager.id,
            original_filename="Nachweis.jpg", storage_name="test-original.jpg",
            thumbnail_storage_name="test-thumbnail.jpg", size_bytes=123, content_sha256="0" * 64,
        )
        db.session.add(photo)
        noted = self.job(6)
        noted.results[0].note = "Bereits erfasster Befund"
        missed = self.job(7)
        missed.status = "missed"
        canceled = self.job(8)
        canceled.status = "canceled"
        supplement = self.job(0, parent=completed, scope_key="test-supplement")
        db.session.commit()
        response = self.assign()
        self.assertEqual(response.status_code, 302, response.data)
        self.assertEqual(pending.assigned_user_id, self.inspector.id)
        self.assertEqual(supplement.assigned_user_id, self.inspector.id)
        for job in (completed, prepared, started, visited, photographed, noted, missed, canceled):
            self.assertEqual(job.assigned_user_id, self.manager.id)
        self.assertEqual(completed.protocols[0].document_sha256, digest)
        self.assertEqual(noted.results[0].note, "Bereits erfasster Befund")
        self.assertEqual(photographed.results[0].photos[0].id, photo.id)

    def test_a_later_switch_applies_to_future_periods_and_can_take_over_pending_jobs(self):
        original = self.generate()
        db.session.commit()
        self.assertEqual(self.assign(include_open_jobs="").status_code, 302)
        self.assertEqual(original.assigned_user_id, self.manager.id)
        self.assertEqual(generate_playground_inspections(self.today + timedelta(weeks=1))["errors"], 0)
        db.session.commit()
        next_job = SafetyInspectionJob.query.filter_by(period_start=self.today + timedelta(weeks=1)).one()
        self.assertEqual(next_job.assigned_user_id, self.inspector.id)
        self.assertEqual(self.assign(inspector_id=str(self.successor.id)).status_code, 302)
        self.assertEqual(original.assigned_user_id, self.successor.id)
        self.assertEqual(next_job.assigned_user_id, self.successor.id)
        self.assertEqual(generate_playground_inspections(self.today + timedelta(weeks=2))["errors"], 0)
        db.session.commit()
        self.assertTrue(all(job.assigned_user_id == self.successor.id for job in SafetyInspectionJob.query.all()))

    def test_invalid_requests_leave_the_whole_selection_unchanged(self):
        inactive = User(
            email="inactive@example.invalid", display_name="Inaktiv",
            craftsman_erp_id=20, is_active_flag=False,
        )
        blocked = User(
            email="blocked@example.invalid", display_name="Gesperrt", craftsman_erp_id=21,
        )
        db.session.add_all([inactive, blocked])
        db.session.flush()
        db.session.add(BlacklistEntry(
            target_type="user", target_id=blocked.id, name_snapshot=blocked.display_name,
        ))
        db.session.commit()
        response = self.web().get(self.path)
        select = re.search(r'<select[^>]*id="inspector_id"[^>]*>(.*?)</select>', response.get_data(as_text=True), re.DOTALL)
        self.assertEqual(
            set(re.findall(r'<option value="(\d+)"', select.group(1))),
            {str(self.manager.id), str(self.inspector.id), str(self.successor.id)},
        )
        for fields in (
            {"scope": "invalid"}, {"inspection_kind": "invalid"},
            {"playground_ids": []}, {"playground_ids": ["invalid"]},
            {"playground_ids": [str(self.playground.id), "999999"]},
            {"playground_ids": [str(2**32)]}, {"inspector_id": ""},
            {"inspector_id": str(inactive.id)}, {"inspector_id": str(blocked.id)},
            {"inspector_id": str(self.reader.id)}, {"inspector_id": "999999"},
            {"reason": "x" * 2001},
        ):
            with self.subTest(fields=fields):
                response = self.assign(**fields)
                self.assertEqual(response.status_code, 400, response.data)
                self.assertEqual(self.group.fallback_user_id, self.manager.id)
                self.assertEqual(AuditLog.query.filter_by(action="playground.inspector_assigned").count(), 0)
        self.assertIn('value="selected" checked', response.get_data(as_text=True))
        self.assertIn(f'value="{self.playground.id}" checked', response.get_data(as_text=True))

    def test_an_empty_selection_of_plans_is_reported(self):
        response = self.assign(inspection_kind="annual")
        self.assertEqual(response.status_code, 400)
        self.assertIn("keine Spielplatz-Prüfpläne".encode(), response.data)
        self.assertEqual(self.group.fallback_user_id, self.manager.id)

    def test_an_error_rolls_back_all_plan_and_job_changes(self):
        first = self.generate()
        second = self.job(1)
        with patch(
            "app.playground_assignment.enqueue_safety_inspection_push",
            side_effect=[None, ValueError("Testabbruch")],
        ):
            response = self.assign()
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.group.fallback_user_id, self.manager.id)
        self.assertEqual(first.assigned_user_id, self.manager.id)
        self.assertEqual(second.assigned_user_id, self.manager.id)
        self.assertEqual(AuditLog.query.filter_by(action="safety_inspection.job_assigned").count(), 0)
        self.assertEqual(AuditLog.query.filter_by(action="playground.inspector_assigned").count(), 0)

    def test_only_the_new_inspector_can_edit_a_transferred_job(self):
        self.group.fallback_user = self.inspector
        job = self.generate()
        db.session.commit()
        self.assertEqual(self.assign(inspector_id=str(self.successor.id)).status_code, 302)
        response = self.client.post(
            f"/api/safety-inspections/{job.id}/offline-operations", headers=self.auth(self.inspector),
            json={"operation_id": str(uuid4()), "job_id": job.id, "kind": "result",
                  "result_id": job.results[0].id, "state": "no_defect", "version": 1},
        )
        self.assertEqual(response.status_code, 403)
        response = self.client.post(
            f"/api/safety-inspections/{job.id}/offline-operations", headers=self.auth(self.successor),
            json={"operation_id": str(uuid4()), "job_id": job.id, "kind": "result",
                  "result_id": job.results[0].id, "state": "no_defect", "version": 1},
        )
        self.assertEqual(response.status_code, 200, response.json)
        self.assertEqual(job.results[0].checked_by_user_id, self.successor.id)
