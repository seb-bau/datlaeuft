from datetime import timedelta
import re
import unittest
from unittest.mock import patch

import test_playgrounds as fixtures

from app.extensions import db
from app.models import (
    AuditLog,
    CraftActivity,
    Playground,
    PlaygroundEquipmentProfile,
    SafetyInspectionGroup,
    SafetyInspectionJob,
    TimeTaskTemplate,
    WowiCommissionType,
    WowiDepartment,
)


class PlaygroundBulkTests(unittest.TestCase):
    component = fixtures.PlaygroundTests.component
    equipment = fixtures.PlaygroundTests.equipment
    web = fixtures.PlaygroundTests.web
    path = "/admin/safety-inspections/playgrounds/plans/bulk"

    def setUp(self):
        fixtures.PlaygroundTests.setUp(self)
        self.other = Playground(
            name=self.playground.name,
            economic_unit_erp_id=self.unit.erp_id,
            created_by_user_id=self.manager.id,
        )
        self.inactive = Playground(
            name="Inaktiv",
            active=False,
            economic_unit_erp_id=self.unit.erp_id,
            created_by_user_id=self.manager.id,
        )
        db.session.add_all([self.other, self.inactive])
        db.session.commit()
        self.data = {"scope": "all", "kinds": ["visual", "annual"]}
        for kind in self.data["kinds"]:
            self.data.update(
                {
                    kind + "_template_id": str(self.base.id),
                    kind + "_schedule_id": str(self.group.schedule_id),
                    kind + "_fallback_user_id": str(self.manager.id),
                    kind + "_first_period_start": self.today.isoformat(),
                }
            )
        self.data["visual_automatic_archive"] = "yes"
        self.data["annual_due_at_period_start"] = "yes"

    def preview(self):
        response = self.web().post(self.path, data=self.data)
        self.assertEqual(response.status_code, 200, response.data)
        text = response.get_data(as_text=True)
        self.data.update(
            action="save", preview_token=re.search('name="preview_token" value="([^"]+)"', text)[1]
        )
        return text

    def test_type_setting_allows_annual_plan_without_profile_only_for_that_kind(self):
        device = self.equipment("A")
        self.equipment_type.requires_annual_inspection = False
        db.session.commit()
        self.assertTrue(device.requires_inspection("visual"))
        self.assertTrue(device.requires_inspection("operational"))
        self.assertFalse(device.requires_inspection("annual"))
        self.data.update(scope="selected", playground_ids=[str(self.playground.id)], kinds=["annual"])
        self.preview()
        self.assertEqual(self.web().post(self.path, data=self.data).status_code, 302)
        job = SafetyInspectionJob.query.one()
        self.assertEqual(job.scope_data["equipment"], [])
        self.assertEqual([row.equipment_id for row in job.results], [None])

    def test_exempt_equipment_needs_no_annual_profile_in_preview_or_generation(self):
        self.equipment("A", requires_annual_inspection=False)
        db.session.commit()
        self.data.update(scope="selected", playground_ids=[str(self.playground.id)], kinds=["annual"])
        self.preview()
        self.assertEqual(self.web().post(self.path, data=self.data).status_code, 302)
        job = SafetyInspectionJob.query.one()
        self.assertEqual(job.group.inspection_kind, "annual")
        self.assertEqual(job.scope_data["equipment"], [])
        self.assertEqual([row.equipment_id for row in job.results], [None])

    def test_bulk_plans_assign_an_inspector_without_craftsman_id(self):
        self.data.update(
            scope="selected", playground_ids=[str(self.other.id)], kinds=["visual"],
            visual_fallback_user_id=str(self.reader.id),
        )
        self.assertIn(self.reader.display_name, self.preview())
        self.assertEqual(self.web().post(self.path, data=self.data).status_code, 302)
        job = SafetyInspectionJob.query.one()
        self.assertEqual(job.group.fallback_user_id, self.reader.id)
        self.assertEqual(job.assigned_user_id, self.reader.id)

    def test_preview_skip_blocked_existing_and_inactive_then_repeat(self):
        self.equipment("A")
        self.group.active = False
        db.session.commit()
        text = self.preview()
        self.assertIn("2 neue Prüfpläne", text)
        self.assertIn("Deaktiviert", text)
        self.assertIn("Testgerät", text)
        self.assertIn("Blockiert", text)
        self.assertNotIn(">Inaktiv", text)
        self.assertEqual(SafetyInspectionGroup.query.count(), 1)
        self.assertEqual(SafetyInspectionJob.query.count(), 0)
        self.assertEqual(self.web().post(self.path, data=self.data).status_code, 302)
        self.assertEqual(SafetyInspectionGroup.query.count(), 3)
        self.assertEqual(SafetyInspectionJob.query.count(), 2)
        self.assertEqual(AuditLog.query.filter_by(action="playground.plan_saved").count(), 2)
        self.assertFalse(self.group.active)
        plans = {plan.inspection_kind: plan for plan in self.other.plans}
        self.assertTrue(plans["visual"].automatic_archive)
        self.assertFalse(plans["annual"].automatic_archive)
        self.assertTrue(plans["annual"].due_at_period_start)
        self.assertEqual(self.web().post(self.path, data=self.data).status_code, 409)
        self.assertEqual(SafetyInspectionGroup.query.count(), 3)
        self.data.pop("action")
        result = self.web().post(self.path, data=self.data)
        self.assertNotIn(b'name="preview_token"', result.data)

    def test_selected_future_and_changed_input(self):
        self.data.update(scope="selected", playground_ids=[str(self.other.id)], kinds=["annual"])
        self.data["annual_first_period_start"] = (self.today + timedelta(days=14)).isoformat()
        self.assertIn("0 sofort", self.preview())
        changed = dict(self.data, annual_automatic_archive="yes")
        self.assertEqual(self.web().post(self.path, data=changed).status_code, 409)
        self.assertEqual(self.web().post(self.path, data=self.data).status_code, 302)
        self.assertEqual(SafetyInspectionJob.query.count(), 0)
        self.assertEqual(len(self.other.plans), 1)
        self.assertEqual(len(self.playground.plans), 1)

    def test_corrective_orders_and_department_with_fallback(self):
        commission = WowiCommissionType(erp_id=33, code="REP")
        department = WowiDepartment(erp_id=42, name="Technik")
        craft = CraftActivity(name="Montage")
        task = TimeTaskTemplate(
            code="P", title="Reparatur", craft_activity=craft, erp_service_catalogue_id=50
        )
        db.session.add_all([commission, department, craft, task])
        db.session.commit()
        self.data.update(
            scope="selected",
            playground_ids=[str(self.other.id)],
            kinds=["annual"],
            annual_department_id=str(department.id),
            annual_corrective_commission_type_erp_id="33",
            annual_corrective_craft_activity_id=str(craft.id),
        )
        invalid = self.web().post(self.path, data=self.data).get_data(as_text=True)
        self.assertIn("Vorgaben für Mängelaufträge vollständig", invalid)
        self.assertNotIn('name="preview_token"', invalid)
        self.data["annual_corrective_task_template_id"] = str(task.id)
        self.preview()
        self.assertEqual(self.web().post(self.path, data=self.data).status_code, 302)
        (group,) = self.other.plans
        self.assertTrue(group.corrective_orders_enabled)
        self.assertEqual(group.corrective_commission_type_erp_id, 33)
        self.assertEqual(group.department_id, department.id)
        self.assertEqual(group.jobs[0].assigned_user_id, self.manager.id)

    def test_changed_device_component_requires_fresh_preview(self):
        self.equipment("A")
        profile = PlaygroundEquipmentProfile(
            equipment_type=self.equipment_type, inspection_kind="annual", template=self.device
        )
        db.session.add(profile)
        db.session.commit()
        self.data.update(scope="selected", playground_ids=[str(self.playground.id)], kinds=["annual"])
        self.preview()
        profile.template = self.component("Neuer Baustein", "Andere Prüfpunkte")
        db.session.commit()
        self.assertEqual(self.web().post(self.path, data=self.data).status_code, 409)
        self.assertEqual(SafetyInspectionGroup.query.count(), 1)
        self.assertEqual(SafetyInspectionJob.query.count(), 0)

    def test_rollback_on_generation_error(self):
        self.preview()
        with patch(
            "app.playground_bulk.generate_playground_inspections",
            side_effect=[{"errors": 0, "created": 1}, {"errors": 1}],
        ):
            self.assertEqual(self.web().post(self.path, data=self.data).status_code, 409)
        self.assertEqual(SafetyInspectionGroup.query.count(), 1)
        self.assertEqual(AuditLog.query.filter_by(action="playground.plan_saved").count(), 0)

    def test_access_and_invalid_requests(self):
        self.assertEqual(self.web().get(self.path).status_code, 200)
        self.assertEqual(self.web(self.reader).get(self.path).status_code, 403)
        self.assertEqual(self.web(self.reader).post(self.path, data=self.data).status_code, 403)
        for override in (
            {"scope": "selected"},
            {"kinds": []},
            {"scope": "selected", "playground_ids": [str(self.inactive.id)]},
            {"visual_schedule_id": ""},
            {"kinds": ["unknown"]},
        ):
            self.assertEqual(self.web().post(self.path, data={**self.data, **override}).status_code, 400)
        self.assertEqual(self.web().post(self.path, data=dict(self.data, action="save")).status_code, 409)
        self.assertEqual(SafetyInspectionGroup.query.count(), 1)
