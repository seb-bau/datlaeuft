from copy import deepcopy
import unittest

import test_playgrounds as fixtures

from app.extensions import db
from app.models import AuditLog, PlaygroundInspectionBlock, SafetyInspectionJob, utc_now
from app.playground_requirements import refresh_requirements
from app.playground_service import record_playground_change
from app.safety_inspection_service import create_safety_inspection_revision, publish_safety_inspection_version


class PlaygroundRequirementsTests(unittest.TestCase):
    setUp = fixtures.PlaygroundTests.setUp
    component = fixtures.PlaygroundTests.component
    equipment = fixtures.PlaygroundTests.equipment
    generate = fixtures.PlaygroundTests.generate
    auth = fixtures.PlaygroundTests.auth
    web = fixtures.PlaygroundTests.web
    path = "/admin/safety-inspections/playgrounds"

    def publish(self, template):
        version = create_safety_inspection_revision(template, self.manager)
        version.items[0].title = "Neue Vorgabe"
        publish_safety_inspection_version(version, self.manager)
        db.session.commit()
        return version

    def change_profiles(self, *templates):
        response = self.web().post(
            f"{self.path}/types/{self.equipment_type.id}",
            data={
                "name": self.equipment_type.name,
                "active": "on",
                "profiles_visual": [t.id for t in templates],
            },
        )
        self.assertEqual(response.status_code, 302, response.data)

    def test_web_exemption_only_removes_one_device_and_can_be_reversed(self):
        first, second = self.equipment("A"), self.equipment("B")
        job = self.generate()
        db.session.commit()
        self.assertFalse(first.inspection_exempt)
        original = [row.id for row in job.results if row.equipment_id != first.id]
        path = f"{self.path}/{self.playground.id}"
        edit = f"{path}/equipment/{first.id}"
        client = self.web()
        form = {
            "identifier": first.identifier, "name": first.name,
            "equipment_type_id": first.equipment_type_id, "status": first.status,
            "installed_on": self.today.isoformat(), "active_from": self.today.isoformat(),
            "commissioning_reference": first.commissioning_reference, "revision": first.revision,
            "inspection_exempt": "yes", "change_reason": "Ausnahme für Gerät A",
        }
        self.assertEqual(client.post(edit, data=form).status_code, 302)
        self.assertTrue(first.inspection_exempt)
        self.assertIn("Keine Prüfung erforderlich", client.get(path).text)
        self.assertIn('name="inspection_exempt"', client.get(edit).text)
        self.assertIn(self.playground.name, client.get(f"{self.path}/types/{first.equipment_type_id}").text)
        self.assertEqual([row.id for row in job.results], original)
        self.assertEqual([row.position_index for row in job.results], [0, 1])
        self.assertEqual([entry["id"] for entry in job.scope_data["equipment"]], [second.id])
        self.assertEqual(job.scope_version, 2)
        self.assertFalse(job.supplements)
        self.publish(self.device)
        self.assertEqual([row.equipment_id for row in job.results], [None, second.id])
        form.pop("inspection_exempt")
        form.update(revision=first.revision, change_reason="Wieder prüfen")
        self.assertEqual(client.post(edit, data=form).status_code, 302)
        self.assertFalse(first.inspection_exempt)
        self.assertCountEqual([row.equipment_id for row in job.results], [None, first.id, second.id])

    def test_exemption_clears_missing_profile_notice_and_keeps_general_checks(self):
        device = self.equipment("A")
        job = self.generate()
        db.session.commit()
        self.change_profiles()
        self.assertIn("fehlt", job.playground_requirements_notice)
        device.inspection_exempt = True
        record_playground_change(self.playground, self.manager, "Ausnahme", device)
        db.session.commit()
        self.assertIsNone(job.playground_requirements_notice)
        payload = self.client.get(f"/api/safety-inspections/{job.id}", headers=self.auth()).json["item"]
        self.assertEqual(payload["playground"]["equipment"], [])
        self.assertEqual([row["equipment_id"] for row in payload["results"]], [None])

    def test_missing_profiles_can_be_resolved_one_device_at_a_time(self):
        first, second = self.equipment("A"), self.equipment("B")
        job = self.generate()
        db.session.commit()
        self.change_profiles()
        first.inspection_exempt = True
        record_playground_change(self.playground, self.manager, "Ausnahme A", first)
        db.session.commit()
        self.assertIn(second.name, job.playground_requirements_notice)
        self.assertEqual([row.equipment_id for row in job.results], [None, second.id])
        second.inspection_exempt = True
        record_playground_change(self.playground, self.manager, "Ausnahme B", second)
        db.session.commit()
        self.assertIsNone(job.playground_requirements_notice)
        self.assertEqual([row.equipment_id for row in job.results], [None])

    def test_other_missing_profile_still_blocks_generation_until_resolved(self):
        first, second = self.equipment("A"), self.equipment("B")
        self.change_profiles()
        first.inspection_exempt = True
        record_playground_change(self.playground, self.manager, "Ausnahme A", first)
        db.session.commit()
        self.assertIn(second.name, self.group.last_generation_error)
        self.assertEqual(SafetyInspectionJob.query.count(), 0)
        second.inspection_exempt = True
        record_playground_change(self.playground, self.manager, "Ausnahme B", second)
        db.session.commit()
        self.assertIsNone(self.group.last_generation_error)
        self.assertEqual(SafetyInspectionJob.query.one().scope_data["equipment"], [])

    def test_exemption_preserves_prepared_job_without_creating_a_supplement(self):
        device = self.equipment("A")
        job = self.generate()
        job.scope_locked_at = utc_now()
        db.session.commit()
        result_ids = [row.id for row in job.results]
        device.inspection_exempt = True
        record_playground_change(self.playground, self.manager, "Ausnahme", device)
        db.session.commit()
        self.assertEqual([row.id for row in job.results], result_ids)
        self.assertEqual(job.scope_version, 1)
        self.assertTrue(job.playground_requirements_notice)
        self.assertFalse(self.generate().supplements)

    def test_published_base_refreshes_web_job_once_and_rejects_stale_completion(self):
        self.equipment("A")
        job = self.generate()
        device_id = job.results[1].id
        identity = job.id, job.due_to, job.assigned_user_id, job.period_start
        version = create_safety_inspection_revision(self.base, self.manager)
        version.items[0].title = "Platz kontrollieren"
        db.session.commit()
        self.assertEqual(job.scope_version, 1)
        self.assertEqual(
            self.web()
            .post(f"/admin/safety-inspections/templates/{self.base.id}/versions/{version.id}/publish")
            .status_code,
            302,
        )
        self.assertEqual((job.id, job.due_to, job.assigned_user_id, job.period_start), identity)
        self.assertEqual(job.template_version_id, version.id)
        self.assertEqual(job.scope_data["base_version_id"], version.id)
        self.assertEqual(job.results[0].item_title, "Platz kontrollieren")
        self.assertEqual(job.results[1].id, device_id)
        refresh_requirements(self.manager, template_ids={self.base.id})
        self.assertEqual(job.scope_version, 2)
        self.assertEqual(AuditLog.query.filter_by(action="playground.requirements_updated").count(), 1)
        response = self.client.post(
            f"/api/safety-inspections/{job.id}/complete", json={"scope_version": 1}, headers=self.auth()
        )
        self.assertEqual(response.status_code, 409)

    def test_protected_jobs_keep_results_and_scope_and_show_notice(self):
        self.equipment("A")
        job = self.generate()
        db.session.commit()
        self.client.post(
            "/api/safety-inspections/offline-details", json={"ids": [job.id]}, headers=self.auth()
        )
        self.assertIsNotNone(job.scope_locked_at)
        original = deepcopy(job.scope_data)
        result_ids = [result.id for result in job.results]
        self.publish(self.device)
        self.assertEqual(job.scope_version, 1)
        self.assertEqual([result.id for result in job.results], result_ids)
        self.assertEqual(job.scope_data["equipment"], original["equipment"])
        self.assertFalse(job.supplements)
        payload = self.client.get(f"/api/safety-inspections/{job.id}", headers=self.auth()).json["item"]
        self.assertIn("Prüfvorgaben", payload["playground"]["requirements_notice"])
        for url in (f"{self.path}/{self.playground.id}", f"/admin/safety-inspections/jobs/{job.id}"):
            self.assertIn("Prüfvorgaben", self.web().get(url).text)

    def test_started_job_and_supplement_are_handled_independently(self):
        self.equipment("A")
        job = self.generate()
        job.status = "in_progress"
        job.started_at = utc_now()
        job.results[1].note = "Schon erfasst"
        second = self.equipment("B")
        record_playground_change(self.playground, self.manager, "Änderung", second)
        db.session.commit()
        (supplement,) = job.supplements
        self.publish(self.device)
        self.assertTrue(job.playground_requirements_notice)
        self.assertEqual(job.results[1].note, "Schon erfasst")
        self.assertEqual(job.scope_version, 1)
        self.assertEqual(supplement.scope_version, 2)
        self.assertEqual([r.equipment_id for r in supplement.results], [None, second.id])
        self.assertEqual(supplement.results[1].item_title, "Neue Vorgabe")
        self.assertEqual(SafetyInspectionJob.query.count(), 2)

    def test_final_job_is_unchanged(self):
        self.equipment("A")
        job = self.generate()
        job.status = "completed"
        db.session.commit()
        original = deepcopy(job.scope_data)
        previous = job.updated_at
        self.publish(self.base)
        self.assertEqual(job.scope_data, original)
        self.assertEqual(job.updated_at, previous)
        self.assertIsNone(job.playground_requirements_notice)
        self.assertEqual(job.scope_version, 1)

    def test_profiles_missing_and_restored_and_assignment_reverted(self):
        self.equipment("A")
        job = self.generate()
        extra = self.component("Zweiter Baustein", "Zweiter Prüfpunkt")
        db.session.commit()
        self.change_profiles()
        self.assertIn("fehlt", job.playground_requirements_notice)
        self.assertEqual(job.scope_version, 1)
        self.assertEqual(len(job.results), 2)
        self.change_profiles(self.device, extra)
        self.assertEqual(job.scope_version, 2)
        self.assertEqual(job.results[-1].item_title, "Zweiter Prüfpunkt")
        self.assertIsNone(job.playground_requirements_notice)
        job.scope_locked_at = utc_now()
        db.session.commit()
        self.change_profiles(self.device)
        self.assertTrue(job.playground_requirements_notice)
        self.change_profiles(self.device, extra)
        self.assertIsNone(job.playground_requirements_notice)
        self.assertEqual(job.scope_version, 2)

    def test_shared_block_placement_removal_and_order(self):
        self.equipment("A")
        job = self.generate()
        ids = [r.id for r in job.results]
        extra = self.component("Weitere Punkte", "Neue Kontrolle")
        db.session.commit()
        url = f"{self.path}/blocks"
        fields = {
            "template_id": extra.id,
            "inspection_kind": "visual",
            "target": "all",
            "position_index": "1",
            "placement": "before",
        }
        self.assertEqual(self.web().post(url, data=fields).status_code, 302)
        self.assertEqual(job.results[1].item_title, "Neue Kontrolle")
        url += f"/{PlaygroundInspectionBlock.query.one().id}"
        self.assertEqual(
            self.web().post(url, data=dict(fields, placement="after", revision=1)).status_code, 302
        )
        self.assertEqual(job.results[-1].item_title, "Neue Kontrolle")
        self.assertEqual(self.web().post(url, data={"action": "remove", "revision": 2}).status_code, 302)
        self.assertEqual([r.id for r in job.results], ids)
        self.assertNotIn("block_sections", job.scope_data)
        self.assertEqual(job.scope_version, 4)

    def test_plan_switch_and_previous_exclusions(self):
        old = self.equipment("A")
        job = self.generate()
        old.status, old.removed_on = "removed", self.today
        record_playground_change(self.playground, self.manager, "Abbau", old)
        extra = self.component("Platz", "Anderer Platzbaustein")
        db.session.commit()
        previous = job.results[1].id
        result = self.web().post(
            f"{self.path}/{self.playground.id}/plans/{self.group.id}",
            data={
                "name": self.group.name,
                "inspection_kind": "visual",
                "template_id": extra.id,
                "first_period_start": self.today.isoformat(),
                "fallback_user_id": self.manager.id,
                "schedule_id": self.group.schedule_id,
                "active": "yes",
            },
        )
        self.assertEqual(result.status_code, 302, result.data)
        self.assertEqual(job.template_version.template_id, extra.id)
        self.assertEqual(job.results[0].item_title, "Anderer Platzbaustein")
        self.assertEqual(job.results[1].id, previous)
        self.assertTrue(job.results[1].excluded_reason)
        self.assertEqual(job.scope_version, 3)

    def test_inherited_defaults_change_result_version_but_keep_identity(self):
        self.equipment("A")
        job = self.generate()
        db.session.commit()
        device_id = job.results[1].id
        path = "/admin/safety-inspections/templates"
        result = self.web().post(f"{path}/{self.device.id}/not-present", data={"allow_not_present": "no"})
        self.assertEqual(result.status_code, 302)
        self.assertFalse(job.results[1].allow_not_present)
        self.assertEqual(job.results[1].id, device_id)
        self.assertEqual(job.results[1].version, 2)
        result = self.web().post(
            f"{path}/bulk",
            data={
                "allow_not_present": "without_note",
                "template_ids": [str(self.device.id), str(self.base.id)],
            },
        )
        self.assertEqual(result.status_code, 302)
        self.assertTrue(job.results[1].allow_not_present)
        self.assertFalse(job.results[0].require_not_present_note)
        self.assertEqual(job.scope_version, 3)

    def test_rollback_restores_existing_unchecked_points(self):
        self.equipment("A")
        job = self.generate()
        db.session.commit()
        original = [(item.id, item.position_index, item.item_key) for item in job.results]
        version = create_safety_inspection_revision(self.device, self.manager)
        version.items[0].title = "Abgebrochene Änderung"
        publish_safety_inspection_version(version, self.manager)
        self.assertEqual(job.scope_version, 2)
        db.session.rollback()
        self.assertEqual(job.scope_version, 1)
        self.assertEqual([(item.id, item.position_index, item.item_key) for item in job.results], original)
        self.assertEqual(AuditLog.query.filter_by(action="playground.requirements_updated").count(), 0)
