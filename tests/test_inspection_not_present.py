from datetime import date, datetime, timedelta, timezone
import json
import unittest
from uuid import uuid4

import test_safety_inspection_times as fixtures

from app.extensions import db
from app.models import (
    AuditLog, SafetyInspectionJob, SafetyInspectionTemplate, SafetyInspectionTemplateItem,
    User, WowiEconomicUnit,
)
from app.safety_inspection_service import (
    SafetyInspectionObjectContext, create_safety_inspection_job, create_safety_inspection_revision,
    create_safety_inspection_template, validate_safety_inspection_results,
)
from app.safety_inspection_template_transfer import export_template_file, import_template_file


class InspectionNotPresentTests(unittest.TestCase):
    setUp = fixtures.SafetyInspectionTimeTests.setUp
    auth = fixtures.SafetyInspectionTimeTests.auth
    web_client = fixtures.SafetyInspectionTimeTests.web_client

    def test_plan_and_point_settings_survive_revisions_and_reject_invalid_values(self):
        manager = self.web_client(self.manager_id)
        with self.app.app_context():
            template = db.session.get(SafetyInspectionTemplate, self.template_id)
            self.assertTrue(template.allow_not_present)
            category_id = template.category_id
        response = manager.post("/admin/safety-inspections/templates/new", data={
            "name": "Eingänge", "category_id": category_id, "allow_not_present": "no",
        })
        self.assertEqual(response.status_code, 302)
        with self.app.app_context():
            template = SafetyInspectionTemplate.query.filter_by(name="Eingänge").one()
            self.assertFalse(template.allow_not_present)
            template_id = template.id
        path = f"/admin/safety-inspections/templates/{template_id}"
        rows = [{"title": "Eingang"}, {"title": "Handlauf", "allow_not_present": True},
                {"title": "Geländer", "allow_not_present": False}]
        data = {"name": "Eingänge", "active": "on", "items_json": json.dumps(rows),
                "initial_allow_not_present": "yes", "allow_not_present": "yes"}
        self.assertEqual(manager.post(path, data=data).status_code, 302)
        response = manager.post(path, data={**data, "allow_not_present": "invalid"})
        self.assertIn("gültige Vorgabe", response.text)
        invalid = [{"title": "Eingang", "allow_not_present": "invalid"}]
        response = manager.post(path, data={**data, "initial_allow_not_present": "no", "items_json": json.dumps(invalid)})
        self.assertIn("Ja oder Nein", response.text)
        with self.app.app_context():
            template = db.session.get(SafetyInspectionTemplate, template_id)
            self.assertFalse(template.allow_not_present)
            template.versions[0].status = "published"
            version = create_safety_inspection_revision(template, db.session.get(User, self.manager_id))
            self.assertEqual([item.allow_not_present for item in version.items], [None, True, False])
            self.assertEqual([item.effective_allow_not_present for item in version.items], [False, True, False])
            template.allow_not_present = True
            self.assertEqual([item.effective_allow_not_present for item in version.items], [True, True, False])

    def test_bulk_and_published_changes_are_authorized_audited_and_keep_exceptions(self):
        manager = self.web_client(self.manager_id)
        path = "/admin/safety-inspections/templates/bulk"
        single = self.template_url + "/not-present"
        with self.app.app_context():
            user = db.session.get(User, self.manager_id)
            other, _ = create_safety_inspection_template("Zweiter Plan", None, None, user)
            untouched, _ = create_safety_inspection_template("Dritter Plan", None, None, user)
            template = db.session.get(SafetyInspectionTemplate, self.template_id)
            template.versions[0].items.append(SafetyInspectionTemplateItem(
                title="Handlauf", position_index=1, allow_not_present=True,
            ))
            other_id, untouched_id = other.id, untouched.id
            db.session.commit()
        data = {"template_ids": [str(self.template_id), str(other_id)], "allow_not_present": "no"}
        worker = self.web_client(self.craftsman_id)
        self.assertEqual(worker.post(single, data=data).status_code, 403)
        self.assertEqual(worker.post(path, data=data).status_code, 403)
        self.assertEqual(manager.post(path, data={**data, "allow_not_present": "invalid", "requires_duration": "yes"}).status_code, 400)
        self.assertEqual(manager.post(path, data=data).status_code, 302)
        with self.app.app_context():
            template = db.session.get(SafetyInspectionTemplate, self.template_id)
            self.assertFalse(template.requires_duration)
            self.assertEqual([item.effective_allow_not_present for item in template.versions[0].items], [False, True])
            self.assertFalse(db.session.get(SafetyInspectionTemplate, other_id).allow_not_present)
            self.assertTrue(db.session.get(SafetyInspectionTemplate, untouched_id).allow_not_present)
            self.assertTrue(db.session.get(SafetyInspectionJob, self.job_id).results[0].allow_not_present)
            self.assertEqual(AuditLog.query.filter_by(action="safety_inspection.template_bulk_updated").count(), 2)
        self.assertEqual(manager.post(single, data={"allow_not_present": "yes"}).status_code, 302)
        with self.app.app_context():
            template = db.session.get(SafetyInspectionTemplate, self.template_id)
            self.assertTrue(template.allow_not_present)
            self.assertEqual([version.status for version in template.versions], ["published"])
            self.assertEqual(AuditLog.query.filter_by(action="safety_inspection.template_not_present_updated").count(), 1)

    def test_generated_rules_are_enforced_online_offline_and_at_completion(self):
        with self.app.app_context():
            original = db.session.get(SafetyInspectionJob, self.job_id)
            group = original.group
            group.fallback_user = original.assigned_user
            version = original.template_version
            version.template.allow_not_present = False
            version.items.append(SafetyInspectionTemplateItem(title="Zaun", position_index=1, allow_not_present=True))
            unit = WowiEconomicUnit(erp_id=8, id_num="0008", name="Testanlage")
            db.session.add(unit)
            context = SafetyInspectionObjectContext("economic_unit", 8, unit, None, None, "Weg 8", None, None, None, "0008")
            today = date.today()
            job, created = create_safety_inspection_job(group, version, context, today, today, today, today, today + timedelta(days=1))
            self.assertTrue(created)
            path = f"/api/safety-inspections/{job.id}"
            version.template.allow_not_present = True
            db.session.commit()
        headers = self.auth(self.craftsman_id)
        details = self.client.get(path, headers=headers).json["item"]
        blocked, allowed = details["results"]
        self.assertFalse(blocked["allow_not_present"])
        self.assertTrue(allowed["allow_not_present"])
        data = {"state": "not_present", "note": "Kein Zaun vorhanden", "version": blocked["version"]}
        direct = self.client.patch(path + f"/results/{blocked['id']}", json=data, headers=headers)
        operation = {**data, "job_id": details["id"], "operation_id": str(uuid4()), "kind": "result",
                     "result_id": blocked["id"], "occurred_at": datetime.now(timezone.utc).isoformat()}
        offline = self.client.post(path + "/offline-operations", json=operation, headers=headers)
        for response in (direct, offline):
            self.assertEqual(response.status_code, 409, response.json)
            self.assertIn("nicht zulässig", response.json["message"])
        response = self.client.patch(path + f"/results/{allowed['id']}", json=data, headers=headers)
        self.assertEqual(response.status_code, 200, response.json)
        with self.app.app_context():
            first, second = db.session.get(SafetyInspectionJob, details["id"]).results
            self.assertEqual(first.state, "not_checked")
            self.assertEqual(second.state, "not_present")
            first.state, first.note = "not_present", "Begründung"
            with self.assertRaisesRegex(ValueError, "nicht zulässig"):
                validate_safety_inspection_results([first])
            second.note = None
            with self.assertRaisesRegex(ValueError, "begründet"):
                validate_safety_inspection_results([second])

    def test_files_distinguish_plan_default_from_explicit_choices(self):
        rows = [{"title": "Standard"}, {"title": "Ja", "allow_not_present": True},
                {"title": "Nein", "allow_not_present": False}]
        for extension in ("csv", "xlsx"):
            content, _ = export_template_file(extension, {"name": "Test", "allow_not_present": False}, rows)
            parsed = import_template_file("test." + extension, content)
            self.assertFalse(parsed["plan"]["allow_not_present"])
            self.assertEqual([item["allow_not_present"] for item in parsed["items"]], [None, True, False])
        legacy = import_template_file("alt.csv", b"Typ;Bezeichnung\nPlan;Test\nPruefpunkt;Eingang")
        self.assertIsNone(legacy["plan"]["allow_not_present"])
        self.assertIsNone(legacy["items"][0]["allow_not_present"])
