import json
import unittest
from uuid import uuid4

from lxml import html

import test_safety_inspection_times as fixtures
from app.extensions import db
from app.models import (
    AuditLog,
    SafetyInspectionJob,
    SafetyInspectionTemplate,
    SafetyInspectionTemplateItem,
    User,
)
from app.safety_inspection_service import (
    create_safety_inspection_revision,
    create_safety_inspection_template,
)


class InspectionTemplatePublishTests(unittest.TestCase):
    web_client = fixtures.SafetyInspectionTimeTests.web_client

    def setUp(self):
        fixtures.SafetyInspectionTimeTests.setUp(self)
        context = self.app.app_context()
        context.push()
        self.addCleanup(context.pop)
        self.addCleanup(db.session.remove)
        self.manager = self.web_client(self.manager_id)
        self.user = db.session.get(User, self.manager_id)
        self.template, self.version = create_safety_inspection_template(
            "Neuer Detailplan", "Bisherige Beschreibung", "Alte Grundlage", self.user,
        )
        db.session.commit()
        self.edit_url = f"/admin/safety-inspections/templates/{self.template.id}"
        self.publish_url = self.edit_url + f"/versions/{self.version.id}/publish"
        self.rows = [
            {"stable_key": str(uuid4()), "row_type": "heading", "title": "Außenbereich"},
            {
                "stable_key": str(uuid4()), "title": "Geländer prüfen", "catalog_position": "01.02",
                "description": "Befestigungen kontrollieren", "help_text": "Auf lockere Schrauben achten",
                "required": False, "allow_not_present": True, "require_not_present_note": False,
                "photo_required_no_defect": True, "photo_required_not_present": True,
                "photo_required_defect_info": True, "photo_required_defect_urgent": True,
            },
        ]

    def form(self, **overrides):
        return {
            "version_id": str(self.version.id), "name": "Aktueller Detailplan",
            "description": "Aktuelle Beschreibung", "legal_reference": "Neue Grundlage",
            "usage": "plan", "active": "on", "change_note": "Erste vollständige Fassung",
            "initial_allow_not_present": "yes", "allow_not_present": "without_note",
            "items_json": json.dumps(self.rows), **overrides,
        }

    def editor_rows(self, response):
        page = html.fromstring(response.data)
        return json.loads(page.xpath('string(//script[@id="templateEditorConfig"])'))["rows"]

    def test_legal_reference_is_only_shown_in_the_editor(self):
        response = self.manager.get("/admin/safety-inspections/templates")
        self.assertEqual(response.status_code, 200)
        table = html.fromstring(response.text).xpath('//table[contains(@class, "datatable")]')[0]
        headers = table.xpath("thead/tr/th")
        self.assertNotIn("Rechtsgrundlage", table.text_content())
        self.assertNotIn("Alte Grundlage", table.text_content())
        self.assertIn("Neuer Detailplan", table.text_content())
        for row in table.xpath("tbody/tr"):
            self.assertEqual(len(row.xpath("td")), len(headers))
        editor = html.fromstring(self.manager.get(self.edit_url).text)
        self.assertEqual(editor.xpath('//input[@name="legal_reference"]/@value'), ["Alte Grundlage"])

    def test_publish_submits_the_editor_form_and_its_single_change_note(self):
        response = self.manager.get(self.edit_url)
        self.assertEqual(response.status_code, 200)
        page = html.fromstring(response.data)
        button = page.xpath('//button[normalize-space(.)="Version veröffentlichen"]')[0]
        self.assertEqual(button.get("form"), "templateForm")
        self.assertEqual(button.get("formaction"), self.publish_url)
        self.assertEqual(button.get("type"), "submit")
        self.assertEqual(len(page.xpath('//form[@id="templateForm"]')), 1)
        self.assertEqual(len(page.xpath('//*[@name="change_note"]')), 1)
        self.assertEqual(len(page.xpath('//form[@id="templateForm"]//*[@name="items_json"]')), 1)
        self.assertFalse(page.xpath('//form[@action=$url]', url=self.publish_url))

    def test_publish_saves_unsaved_points_and_plan_fields_in_one_request(self):
        response = self.manager.post(self.publish_url, data=self.form())
        self.assertEqual(response.status_code, 302)
        db.session.expire_all()
        self.assertEqual(self.version.status, "published")
        self.assertEqual(self.version.published_by_user_id, self.user.id)
        self.assertIsNotNone(self.version.published_at)
        self.assertEqual(self.version.change_note, "Erste vollständige Fassung")
        self.assertEqual(self.template.name, "Aktueller Detailplan")
        self.assertEqual(self.template.description, "Aktuelle Beschreibung")
        self.assertEqual(self.template.legal_reference, "Neue Grundlage")
        self.assertTrue(self.template.active)
        self.assertFalse(self.template.require_not_present_note)
        self.assertEqual([item.title for item in self.version.items], [row["title"] for row in self.rows])
        heading, point = self.version.items
        self.assertEqual(heading.row_type, "heading")
        self.assertEqual(point.stable_key, self.rows[1]["stable_key"])
        self.assertEqual(point.catalog_position, "01.02")
        self.assertEqual(point.description, "Befestigungen kontrollieren")
        self.assertEqual(point.help_text, "Auf lockere Schrauben achten")
        self.assertFalse(point.required)
        self.assertTrue(point.allow_not_present)
        self.assertFalse(point.require_not_present_note)
        for field in ("photo_required_no_defect", "photo_required_not_present", "photo_required_defect_info", "photo_required_defect_urgent"):
            self.assertTrue(getattr(point, field))
        self.assertEqual(AuditLog.query.filter_by(action="safety_inspection.template_updated").count(), 1)
        self.assertEqual(AuditLog.query.filter_by(action="safety_inspection.version_published").count(), 1)

    def test_publish_archives_the_previous_version_without_changing_existing_results(self):
        job = db.session.get(SafetyInspectionJob, self.job_id)
        previous = job.template_version
        draft = create_safety_inspection_revision(previous.template, self.user)
        db.session.commit()
        snapshot = [(result.id, result.item_title, result.template_item_id) for result in job.results]
        response = self.manager.post(
            f"/admin/safety-inspections/templates/{previous.template_id}/versions/{draft.id}/publish",
            data=self.form(version_id=str(draft.id)),
        )
        self.assertEqual(response.status_code, 302)
        db.session.expire_all()
        self.assertEqual(previous.status, "archived")
        self.assertEqual(draft.status, "published")
        self.assertEqual(previous.items[0].title, "Standsicherheit")
        self.assertEqual([item.title for item in draft.items], [row["title"] for row in self.rows])
        self.assertEqual(snapshot, [(result.id, result.item_title, result.template_item_id) for result in job.results])

    def test_failed_publication_rolls_back_changes_and_keeps_inputs_for_correction(self):
        stored = SafetyInspectionTemplateItem(title="Gespeicherter Prüfpunkt", position_index=0)
        self.version.items.append(stored)
        db.session.commit()
        rows = [self.rows[0]]
        response = self.manager.post(self.publish_url, data=self.form(items_json=json.dumps(rows)))
        self.assertEqual(response.status_code, 400)
        self.assertIn("mindestens einen Prüfpunkt", response.text)
        db.session.expire_all()
        self.assertEqual(self.version.status, "draft")
        self.assertEqual([item.title for item in self.version.items], ["Gespeicherter Prüfpunkt"])
        self.assertEqual(self.template.name, "Neuer Detailplan")
        self.assertTrue(self.template.require_not_present_note)
        self.assertEqual(AuditLog.query.filter(AuditLog.action.in_([
            "safety_inspection.template_updated", "safety_inspection.version_published",
            "safety_inspection.template_not_present_updated",
        ])).count(), 0)
        self.assertEqual(self.editor_rows(response)[0]["title"], "Außenbereich")
        page = html.fromstring(response.data)
        self.assertEqual(page.xpath('string(//input[@name="name"]/@value)'), "Aktueller Detailplan")
        self.assertEqual(page.xpath('string(//textarea[@name="change_note"])'), "Erste vollständige Fassung")
        self.assertEqual(page.xpath('string(//select[@id="notPresentDefault"]/option[@selected]/@value)'), "without_note")
        corrected = self.manager.post(self.publish_url, data=self.form())
        self.assertEqual(corrected.status_code, 302)
        self.assertEqual(self.version.status, "published")

    def test_invalid_point_is_not_published_or_lost_from_the_editor(self):
        rows = [{"title": "", "description": "Noch zu ergänzende Bezeichnung"}]
        response = self.manager.post(self.publish_url, data=self.form(items_json=json.dumps(rows)))
        self.assertEqual(response.status_code, 400)
        self.assertIn("Eine Bezeichnung ist erforderlich", response.text)
        self.assertEqual(self.editor_rows(response), rows)
        db.session.expire_all()
        self.assertEqual(self.version.status, "draft")
        self.assertEqual(self.version.items, [])
        self.assertEqual(self.template.name, "Neuer Detailplan")

    def test_published_version_cannot_be_overwritten_by_another_publish(self):
        self.assertEqual(self.manager.post(self.publish_url, data=self.form()).status_code, 302)
        response = self.manager.post(self.publish_url, data=self.form(
            name="Unzulässige Änderung", items_json=json.dumps([{"title": "Falscher Prüfpunkt"}]),
        ))
        self.assertEqual(response.status_code, 302)
        db.session.expire_all()
        self.assertEqual(self.template.name, "Aktueller Detailplan")
        self.assertEqual([item.title for item in self.version.items], [row["title"] for row in self.rows])
        self.assertEqual(AuditLog.query.filter_by(action="safety_inspection.version_published").count(), 1)

    def test_draft_save_uses_the_same_fields_without_publishing(self):
        response = self.manager.post(self.edit_url, data=self.form())
        self.assertEqual(response.status_code, 302)
        db.session.expire_all()
        self.assertEqual(self.version.status, "draft")
        self.assertEqual([item.title for item in self.version.items], [row["title"] for row in self.rows])
        self.assertEqual(self.template.name, "Aktueller Detailplan")
        self.assertEqual(AuditLog.query.filter_by(action="safety_inspection.template_updated").count(), 1)
        self.assertEqual(AuditLog.query.filter_by(action="safety_inspection.version_published").count(), 0)

    def test_saved_draft_can_still_be_published_without_editor_fields(self):
        self.version.items.append(SafetyInspectionTemplateItem(title="Gespeicherter Prüfpunkt", position_index=0))
        db.session.commit()
        response = self.manager.post(self.publish_url, data={"change_note": "Freigabe"})
        self.assertEqual(response.status_code, 302)
        db.session.expire_all()
        self.assertEqual(self.version.status, "published")
        self.assertEqual(self.version.change_note, "Freigabe")
        self.assertEqual([item.title for item in self.version.items], ["Gespeicherter Prüfpunkt"])
        self.assertEqual(self.template.name, "Neuer Detailplan")

    def test_publish_requires_manage_permission(self):
        worker = self.web_client(self.craftsman_id)
        self.assertEqual(worker.post(self.publish_url, data=self.form()).status_code, 403)
        self.assertEqual(self.version.status, "draft")
        self.assertEqual(self.version.items, [])

    def test_publish_requires_a_matching_version(self):
        wrong_url = self.edit_url + f"/versions/{db.session.get(SafetyInspectionJob, self.job_id).template_version_id}/publish"
        self.assertEqual(self.manager.post(wrong_url, data=self.form()).status_code, 404)
        self.assertEqual(self.version.status, "draft")
        self.assertEqual(self.version.items, [])


if __name__ == "__main__":
    unittest.main()
