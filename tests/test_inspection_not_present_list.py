import unittest
from datetime import datetime

from lxml import html

import test_playground_blocks as playground_fixtures
import test_safety_inspection_times as inspection_fixtures
from app.extensions import db
from app.models import AuditLog, SafetyInspectionJob, SafetyInspectionTemplateItem, User
from app.safety_inspection_service import update_safety_inspection_result


LIST_URL = "/admin/safety-inspections/not-present"
REPORT_URL = "/admin/safety-inspections/report"
OLD_REPORT_URL = "/admin/reports/safety-inspections"


class InspectionNavigationTests(unittest.TestCase):
    setUp = inspection_fixtures.SafetyInspectionTimeTests.setUp
    web_client = inspection_fixtures.SafetyInspectionTimeTests.web_client

    def test_safety_report_navigation_and_existing_export_links(self):
        client = self.web_client(self.manager_id)
        for url in (REPORT_URL, OLD_REPORT_URL):
            response = client.get(url)
            self.assertEqual(response.status_code, 200)
            page = html.fromstring(response.text)
            self.assertEqual(page.xpath('//*[@id="navSafety"]//a[@aria-current="page"]/@href'), [REPORT_URL])
            self.assertTrue(page.xpath('//*[@id="navSafety" and contains(@class,"show")]//a[normalize-space(.)="Auswertung"]'))
            self.assertFalse(page.xpath('//*[@id="navReports"]//a[normalize-space(.)="Verkehrssicherung"]'))
            self.assertEqual(len(page.xpath('//*[@id="navReports"]//a')), 3)
            group_id, = page.xpath('//input[@name="group_id"]/@value')
            export = client.get(url, query_string={"export": "xlsx", "group_scope": "selected", "group_id": group_id})
            self.assertEqual(export.status_code, 200)
            self.assertTrue(export.data.startswith(b"PK"))

    def test_regular_inspection_shows_the_actual_reviewer_and_the_recorded_note(self):
        with self.app.app_context():
            job = db.session.get(SafetyInspectionJob, self.job_id)
            result = job.results[0]
            update_safety_inspection_result(
                result, "not_present", "Geländer fehlt", None, db.session.get(User, self.manager_id),
            )
            result.checked_at = datetime(2026, 6, 30, 22, 15)
            result.item_catalog_position = "1.02"
            job.status = "completed"
            db.session.commit()
        client = self.web_client(self.manager_id)
        page = html.fromstring(client.get(LIST_URL).text)
        table, = page.xpath('//table[contains(@class, "datatable")]')
        self.assertEqual(table.xpath('thead/tr/th[@data-filter="false"]/text()'), ["Aktionen"])
        row, = table.xpath('tbody/tr')
        self.assertEqual(row.xpath('td[1]/@data-order'), ["2026-06-30T22:15:00"])
        for value in ("01.07.2026 00:15", "Administrator", "Spielplätze Nord", "Beispielstraße 1",
                      "1.02 · Standsicherheit", "Geländer fehlt", "Abgeschlossen"):
            self.assertIn(value, row.text_content())
        self.assertNotIn("Max Mustermann", row.text_content())
        self.assertEqual(row.xpath("td//a/@href"), [self.job_url])

    def test_foreman_without_inspection_permissions_has_no_access(self):
        client = self.web_client(self.foreman_id)
        for path in (LIST_URL, REPORT_URL, OLD_REPORT_URL):
            self.assertEqual(client.get(path).status_code, 403)
        self.assertEqual(self.client.get(LIST_URL).status_code, 302)
        self.assertEqual(client.post(f"{LIST_URL}/invalid/acknowledge").status_code, 403)
        page = html.fromstring(client.get("/admin/reports/service-positions").text)
        self.assertFalse(page.xpath('//*[@id="navSafety"]'))
        self.assertTrue(page.xpath('//*[@id="navReports" and contains(@class,"show")]'))


class PlaygroundNotPresentTests(unittest.TestCase):
    setUp = playground_fixtures.PlaygroundBlockTests.setUp
    component = playground_fixtures.PlaygroundBlockTests.component
    equipment = playground_fixtures.PlaygroundBlockTests.equipment
    generate = playground_fixtures.PlaygroundBlockTests.generate
    block = playground_fixtures.PlaygroundBlockTests.block
    web = playground_fixtures.PlaygroundBlockTests.web

    def test_shared_sections_follow_the_recorded_scope_even_after_reconfiguration(self):
        before = self.block("Gemeinsamer Anfang")
        before.template.versions[0].items.extend([
            SafetyInspectionTemplateItem(title="Abschnitt", row_type="heading", position_index=1),
            SafetyInspectionTemplateItem(title="Gemeinsamer Unterpunkt", position_index=2),
        ])
        self.block("Gemeinsames Ende", placement="after")
        self.equipment("A")
        job = self.generate()
        for result in job.results:
            update_safety_inspection_result(result, "not_present", None, None, self.manager)
        db.session.delete(before)
        db.session.commit()
        response = self.web(self.reader).get(LIST_URL)
        self.assertEqual(response.status_code, 200)
        page = html.fromstring(response.text)
        self.assertFalse(page.xpath('//*[@id="navReports"]'))
        self.assertEqual(page.xpath('//*[@id="navSafety"]//a[@aria-current="page"]/@href'), [LIST_URL])
        self.assertEqual(page.xpath('//*[@id="navSafety"]//a[normalize-space(.)="Auswertung"]/@href'), [REPORT_URL])
        rows = page.xpath("//table/tbody/tr")
        self.assertEqual(len(rows), 2)
        text = " ".join(row.text_content() for row in rows)
        for value in ("Umfeld prüfen", "Verbindungen prüfen", "Testspielplatz", "A · Gerät A", "In Bearbeitung"):
            self.assertIn(value, text)
        self.assertNotIn("Gemeinsamer", text)
        self.assertNotIn("Gemeinsames Ende", text)
        shared = job.results[1]
        self.web(self.reader).post(
            f"{LIST_URL}/{shared.public_id}/acknowledge", data={"version": shared.version},
        )
        self.assertIsNone(shared.not_present_acknowledged_version)
        self.assertFalse(AuditLog.query.filter_by(action="safety_inspection.not_present_acknowledged").count())

    def test_automatic_exclusions_unattributed_and_changed_results_are_not_listed(self):
        self.equipment("A")
        self.equipment("B")
        job = self.generate()
        first, second, third = job.results
        first.state = "not_present"
        update_safety_inspection_result(second, "not_present", None, None, self.manager)
        second.excluded_reason = "Gerätebestand vor Prüfungsbeginn geändert."
        update_safety_inspection_result(third, "not_present", None, None, self.manager)
        update_safety_inspection_result(third, "no_defect", None, None, self.manager)
        db.session.commit()
        page = html.fromstring(self.web().get(LIST_URL).text)
        self.assertTrue(page.xpath('//table[@data-empty-message]'))
        self.assertFalse(page.xpath("//table/tbody/tr"))

    def test_acknowledgement_is_shared_and_only_applies_to_the_selected_version(self):
        self.equipment("A")
        job = self.generate()
        first, second = job.results
        for result in (first, second):
            update_safety_inspection_result(result, "not_present", "Angabe vor Ort", None, self.manager)
        db.session.commit()
        original = (first.version, first.checked_at, first.checked_by_user_id, first.updated_at, job.updated_at)
        client = self.web(self.reader)
        page = html.fromstring(client.get(LIST_URL).text)
        form, = page.xpath('//tbody/tr[td[normalize-space(.)="Umfeld prüfen"]]//form')
        action = form.get("action")
        data = dict(form.form_values())
        self.assertIn("csrf_token", data)
        self.assertEqual(client.get(action).status_code, 405)
        self.assertEqual(client.post(action, data=data).status_code, 302)
        self.assertEqual(client.post(action, data=data).status_code, 302)
        db.session.expire_all()
        self.assertEqual(first.not_present_acknowledged_version, first.version)
        self.assertEqual((first.version, first.checked_at, first.checked_by_user_id, first.updated_at, job.updated_at), original)
        self.assertEqual((first.state, first.note), ("not_present", "Angabe vor Ort"))
        log = AuditLog.query.filter_by(action="safety_inspection.not_present_acknowledged").one()
        self.assertEqual((log.actor_user_id, log.entity_id), (self.reader.id, str(first.id)))
        other = self.web()
        listing = other.get(LIST_URL).text
        self.assertNotIn("Umfeld prüfen", listing)
        self.assertIn("Verbindungen prüfen", listing)
        self.assertIn("Umfeld prüfen", other.get(f"/admin/safety-inspections/jobs/{job.id}").text)

        update_safety_inspection_result(first, "no_defect", None, None, self.manager)
        update_safety_inspection_result(first, "not_present", "Neue Meldung", None, self.manager)
        db.session.commit()
        stale = other.post(action, data=data, follow_redirects=True)
        self.assertIn("Neue Meldung", stale.text)
        self.assertIn("inzwischen geändert", stale.text)
        self.assertEqual(AuditLog.query.filter_by(action="safety_inspection.not_present_acknowledged").count(), 1)
        self.app.config["WTF_CSRF_ENABLED"] = True
        self.assertEqual(other.post(action, data={"version": first.version}).status_code, 400)
        self.assertIn("Neue Meldung", other.get(LIST_URL).text)
