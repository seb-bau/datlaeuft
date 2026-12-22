import unittest

from lxml import html

import test_safety_inspection_times as fixtures
from app.extensions import db
from app.models import (
    BlacklistEntry,
    SafetyInspectionJob,
    User,
    UserJurisdictionPersonMapping,
    WowiDepartment,
    WowiEconomicUnit,
)
from app.object_directory import resolve_department_assignment
from app.safety_inspection_service import reconcile_safety_inspection_assignments


class SafetyInspectionAssignmentTests(unittest.TestCase):
    web_client = fixtures.SafetyInspectionTimeTests.web_client
    auth = fixtures.SafetyInspectionTimeTests.auth

    def setUp(self):
        fixtures.SafetyInspectionTimeTests.setUp(self)
        self.manager = self.web_client(self.manager_id)
        with self.app.app_context():
            inspector = User(email="inspector@example.invalid", display_name="Prüfdienst")
            db.session.add(inspector)
            db.session.commit()
            self.inspector_id = inspector.id

    def test_active_user_without_craftsman_id_can_complete_assigned_job(self):
        page = html.fromstring(self.manager.get(self.job_url).data)
        options = page.xpath('//select[@name="user_id"]/option/@value')
        self.assertIn(str(self.inspector_id), options)
        self.assertIn(str(self.craftsman_id), options)
        path = self.job_url + "/assign"
        data = {"user_id": self.inspector_id}
        self.assertEqual(self.web_client(self.inspector_id).post(path, data=data).status_code, 403)
        self.assertEqual(self.manager.post(path, data=data).status_code, 302)
        headers = self.auth(self.inspector_id)
        self.assertTrue(self.client.get(self.api_url, headers=headers).json["item"]["can_edit"])
        response = self.client.post(self.api_url + "/complete", headers=headers, json={})
        self.assertEqual(response.status_code, 200, response.json)
        self.manager.post(path, data={"user_id": self.craftsman_id})
        with self.app.app_context():
            job = db.session.get(SafetyInspectionJob, self.job_id)
            self.assertEqual(job.assigned_user_id, self.inspector_id)
            self.assertEqual(job.assignment_source, "manual")
            self.assertEqual(job.completed_by.id, self.inspector_id)
            self.assertEqual(job.time_entry.user_id, self.inspector_id)

    def test_inactive_and_blocked_users_are_hidden_and_rejected(self):
        with self.app.app_context():
            db.session.get(User, self.inspector_id).is_active_flag = False
            db.session.add(BlacklistEntry(
                target_type="user", target_id=self.foreman_id, name_snapshot="Vorarbeiter",
            ))
            db.session.commit()
        page = html.fromstring(self.manager.get(self.job_url).data)
        options = page.xpath('//select[@name="user_id"]/option/@value')
        for user_id in (self.inspector_id, self.foreman_id, 999999):
            with self.subTest(user_id=user_id):
                self.assertNotIn(str(user_id), options)
                self.manager.post(self.job_url + "/assign", data={"user_id": user_id})
                with self.app.app_context():
                    self.assertEqual(db.session.get(SafetyInspectionJob, self.job_id).assigned_user_id, self.craftsman_id)

    def test_department_assignment_waives_craftsman_id_only_for_inspections(self):
        with self.app.app_context():
            job = db.session.get(SafetyInspectionJob, self.job_id)
            department = WowiDepartment(erp_id=50, name="Kontrolle")
            unit = WowiEconomicUnit(
                erp_id=job.economic_unit_erp_id, universal_responsibility=True,
                universal_responsible_official_erp_id=60, universal_responsible_person_erp_id=70,
            )
            db.session.add_all([unit, department])
            job.department = job.group.department = department
            job.group.fallback_user_id = self.foreman_id
            inspector = db.session.get(User, self.inspector_id)
            inspector.person_erp_id = 70

            def check_assignment(expected_id, source):
                job.assigned_user = None
                db.session.flush()
                self.assertEqual(reconcile_safety_inspection_assignments()["assigned"], 1)
                self.assertEqual(job.assigned_user.id, expected_id)
                self.assertEqual(job.assignment_source, source)

            check_assignment(self.inspector_id, "jurisdiction")
            with self.assertRaisesRegex(ValueError, "Handwerker"):
                resolve_department_assignment(unit, department)
            db.session.get(User, self.craftsman_id).person_erp_id = 70
            check_assignment(self.foreman_id, "fallback")
            self.assertEqual(resolve_department_assignment(unit, department).user.id, self.craftsman_id)
            db.session.add(UserJurisdictionPersonMapping(
                user_id=self.inspector_id, jurisdiction_person_erp_id=70,
            ))
            check_assignment(self.inspector_id, "jurisdiction")
            with self.assertRaisesRegex(ValueError, "Handwerker"):
                resolve_department_assignment(unit, department)
            inspector.is_active_flag = False
            check_assignment(self.foreman_id, "fallback")
