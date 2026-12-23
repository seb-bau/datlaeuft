import unittest
from datetime import datetime, timedelta

from lxml import html

import test_playground_blocks as playground_fixtures
import test_safety_inspection_times as inspection_fixtures
from app.extensions import db
from app.models import AuditLog, SafetyInspectionJob, SafetyInspectionTemplateItem, User
from app.playground_service import generate_playground_inspections
from app.safety_inspection_service import update_safety_inspection_result


LIST_URL = "/admin/safety-inspections/not-present"
ACKNOWLEDGED_URL = LIST_URL + "?view=acknowledged"
ALL_URL = LIST_URL + "?view=all"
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
        for path in (LIST_URL, ACKNOWLEDGED_URL, ALL_URL, REPORT_URL, OLD_REPORT_URL):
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

    def add_device_points(self, count):
        self.device.versions[0].items.extend(
            SafetyInspectionTemplateItem(title=f"Befestigung {index}", position_index=index)
            for index in range(1, count + 1)
        )

    def test_acknowledged_view_uses_the_matching_audit_entry_and_local_time(self):
        self.equipment("A")
        first, second = self.generate().results
        for point in (first, second):
            update_safety_inspection_result(point, "not_present", "Fehlt", None, self.manager)
        db.session.commit()
        client = self.web(self.reader)
        client.post(f"{LIST_URL}/{first.public_id}/acknowledge", data={"version": first.version})
        log = AuditLog.query.filter_by(action="safety_inspection.not_present_acknowledged").one()
        log.created_at = datetime(2026, 6, 30, 22, 15)
        for changes in ({"version": first.version - 1}, {"public_id": "previous-result"}, {"job_id": -1}):
            db.session.add(AuditLog(
                action=log.action, entity_type=log.entity_type, entity_id=log.entity_id,
                metadata_json={**log.metadata_json, **changes}, actor_user_id=self.manager.id,
                created_at=datetime(2026, 7, 1, 10, 30),
            ))
        db.session.commit()
        other = self.web()
        for url in (LIST_URL, LIST_URL + "?view=invalid"):
            page = html.fromstring(other.get(url).text)
            self.assertNotIn("Umfeld prüfen", page.text_content())
            self.assertIn("Verbindungen prüfen", page.text_content())
            self.assertEqual(page.xpath('//a[normalize-space(.)="Zur Kenntnis genommen"]/@href'), [ACKNOWLEDGED_URL])
        page = html.fromstring(other.get(ACKNOWLEDGED_URL).text)
        self.assertEqual(page.xpath('//a[@data-reset-table-state]/@href'), [ACKNOWLEDGED_URL])
        self.assertTrue(page.xpath('//th[normalize-space(.)="Kenntnisnahme" and not(@data-filter)]'))
        row, = page.xpath("//tbody/tr")
        self.assertIn("Umfeld prüfen", row.text_content())
        self.assertIn("Verwaltung", row.xpath("td[2]")[0].text_content())
        info, = row.xpath("td[last()]")
        self.assertIn("Leser", info.text_content())
        self.assertIn("01.07.2026 00:15", info.text_content())
        self.assertIn("Leser", info.get("data-search"))
        self.assertEqual(info.get("data-order"), "2026-06-30T22:15:00")
        self.assertNotIn("Verwaltung", info.text_content())
        self.assertFalse(row.xpath(".//form"))
        self.assertTrue(row.xpath('.//a[normalize-space(.)="Prüfauftrag öffnen"]'))
        all_rows = html.fromstring(other.get(ALL_URL).text).xpath("//tbody/tr")
        self.assertEqual(len(all_rows), 2)
        self.assertEqual(sum(bool(row.xpath(".//form")) for row in all_rows), 1)
        other.post(f"{LIST_URL}/{second.public_id}/acknowledge", data={"version": second.version})
        latest = AuditLog.query.filter_by(action=log.action, entity_id=str(second.id)).one()
        latest.created_at = datetime(2026, 8, 3, 9, 0)
        db.session.commit()
        newest, older = html.fromstring(other.get(ACKNOWLEDGED_URL).text).xpath("//tbody/tr")
        self.assertIn("03.08.2026 11:00", newest.text_content())
        self.assertIn("01.07.2026 00:15", older.text_content())

    def test_mixed_group_shows_actors_per_point_and_only_confirms_pending_versions(self):
        self.add_device_points(2)
        self.equipment("A")
        first, second, last = self.generate().results[1:]
        update_safety_inspection_result(first, "not_present", "Vorab bestätigt", None, self.manager)
        first.checked_at = datetime(2026, 1, 2, 10, 0)
        db.session.commit()
        reader = self.web(self.reader)
        reader.post(f"{LIST_URL}/{first.public_id}/acknowledge", data={"version": first.version})
        log = AuditLog.query.filter_by(action="safety_inspection.not_present_acknowledged").one()
        log.created_at = datetime(2026, 1, 2, 15, 5)
        for point in (second, last):
            update_safety_inspection_result(point, "not_present", "Weitere Meldung", None, self.manager)
            point.checked_at = datetime(2026, 1, 2, 9, 0)
        db.session.commit()
        manager = self.web()
        history, = html.fromstring(manager.get(ACKNOWLEDGED_URL).text).xpath("//tbody/tr")
        self.assertIn("1 bestätigt", history.text_content())
        self.assertNotIn("Weitere Meldung", history.text_content())
        self.assertFalse(history.xpath(".//form"))
        row, = html.fromstring(manager.get(ALL_URL).text).xpath("//tbody/tr")
        self.assertIn("Gesamtes Gerät (3/3)", row.text_content())
        self.assertIn("2 offen", row.text_content())
        self.assertIn("Alle 2 zur Kenntnis nehmen", row.text_content())
        items = row.xpath(".//details//li")
        self.assertIn("Leser · 02.01.2026 16:05", items[0].text_content())
        self.assertIn("Offen", items[1].text_content())
        form, = row.xpath(".//form")
        self.assertNotIn(first.public_id, form.action)
        response = manager.post(form.action, data=dict(form.form_values()))
        self.assertEqual(response.location, ALL_URL)
        self.assertEqual(AuditLog.query.filter_by(action=log.action).count(), 3)
        for url in (ALL_URL, ACKNOWLEDGED_URL):
            row, = html.fromstring(manager.get(url).text).xpath("//tbody/tr")
            self.assertFalse(row.xpath(".//form"))
            items = row.xpath(".//details//li")
            self.assertEqual(len(items), 3)
            self.assertIn("Leser · 02.01.2026 16:05", items[0].text_content())
            self.assertIn("Verwaltung ·", items[1].text_content().split("Kenntnisnahme")[-1])
            self.assertIn("Leser", row.xpath("td[last()]/@data-search")[0])
            self.assertIn("Verwaltung", row.xpath("td[last()]/@data-search")[0])
        self.assertFalse(html.fromstring(manager.get(LIST_URL).text).xpath("//tbody/tr"))

    def test_missing_audit_record_does_not_make_an_acknowledged_result_pending(self):
        point = self.generate().results[0]
        update_safety_inspection_result(point, "not_present", "Bauteil fehlt", None, self.manager)
        point.not_present_acknowledged_version = point.version
        db.session.commit()
        client = self.web(self.reader)
        row, = html.fromstring(client.get(ACKNOWLEDGED_URL).text).xpath("//tbody/tr")
        self.assertIn("Angaben fehlen", row.text_content())
        self.assertFalse(row.xpath(".//form"))
        self.assertNotIn("Bauteil fehlt", client.get(LIST_URL).text)

    def test_entire_device_groups_only_its_own_points_and_keeps_details_searchable(self):
        self.add_device_points(30)
        self.block("Gemeinsamer Anfang")
        self.block("Gemeinsames Ende", placement="after")
        equipment = self.equipment("Wippe")
        job = self.generate()
        site, shared, *points, excluded, other_shared = job.results
        update_safety_inspection_result(site, "not_present", "Fläche fehlt", None, self.manager)
        update_safety_inspection_result(shared, "not_present", "Ausgeblendet", None, self.manager)
        update_safety_inspection_result(other_shared, "no_defect", None, None, self.manager)
        excluded.excluded_reason = "Bestand geändert"
        for index, point in enumerate(points):
            note = "Gerät abgebaut" if index else "Nur Fundament vorhanden"
            update_safety_inspection_result(point, "not_present", note, None, self.manager)
        db.session.commit()
        original = [(point.version, point.updated_at, point.checked_at, point.note) for point in points]
        edit_url = f"/admin/safety-inspections/playgrounds/{job.playground_id}/equipment/{equipment.id}"
        manager_page = html.fromstring(self.web().get(LIST_URL).text)
        self.assertEqual(manager_page.xpath('//a[normalize-space(.)="Gerät bearbeiten"]/@href'), [edit_url])
        client = self.web(self.reader)
        page = html.fromstring(client.get(LIST_URL).text)
        self.assertNotIn(edit_url, page.xpath("//a/@href"))
        self.assertEqual(len(page.xpath("//tbody/tr")), 2)
        row, = page.xpath("//tbody/tr[.//details]")
        self.assertIn("Gesamtes Gerät (30/30)", row.text_content())
        self.assertIn("Wippe · Gerät Wippe", row.text_content())
        self.assertNotIn("Gemeinsamer Anfang", row.text_content())
        self.assertNotIn("Ausgeblendet", row.text_content())
        self.assertNotIn("Befestigung 30", row.text_content())
        details = row.xpath(".//details//li")
        self.assertEqual(len(details), 30)
        self.assertIn("Verbindungen prüfen", details[0].text_content())
        self.assertIn("Nur Fundament vorhanden", details[0].text_content())
        self.assertIn("Befestigung 29", row.xpath("td[6]/@data-search")[0])
        self.assertIn("Gerät abgebaut", row.xpath("td[7]/@data-search")[0])
        self.assertIn("Alle 30 zur Kenntnis nehmen", row.text_content())
        form, = row.xpath(".//form")
        for _ in range(2):
            self.assertEqual(client.post(form.action, data=dict(form.form_values())).status_code, 302)
        db.session.expire_all()
        self.assertEqual([(point.version, point.updated_at, point.checked_at, point.note) for point in points], original)
        self.assertTrue(all(point.not_present_acknowledged_version == point.version for point in points))
        for point in (site, shared, other_shared, excluded):
            self.assertIsNone(point.not_present_acknowledged_version)
        logs = AuditLog.query.filter_by(action="safety_inspection.not_present_acknowledged").all()
        self.assertEqual(len(logs), 30)
        self.assertEqual({log.actor_user_id for log in logs}, {self.reader.id})
        remaining, = html.fromstring(self.web().get(LIST_URL).text).xpath("//tbody/tr")
        self.assertIn("Fläche fehlt", remaining.text_content())
        self.assertEqual(equipment.status, "active")

    def test_partial_reports_stay_separate_and_acknowledged_points_do_not_reappear(self):
        self.add_device_points(2)
        self.equipment("A")
        job = self.generate()
        first, second, last = job.results[1:]
        update_safety_inspection_result(first, "not_present", "Erste Meldung", None, self.manager)
        update_safety_inspection_result(second, "not_present", "Zweite Meldung", None, self.manager)
        client = self.web()
        for state in ("not_checked", "no_defect", "not_present"):
            last.state = state
            db.session.commit()
            page = html.fromstring(client.get(LIST_URL).text)
            self.assertEqual(len(page.xpath("//tbody/tr")), 2)
            self.assertFalse(page.xpath("//tbody//details"))
        form, = page.xpath('//tbody/tr[td[normalize-space(.)="Erste Meldung"]]//form')
        client.post(form.action, data=dict(form.form_values()))
        update_safety_inspection_result(last, "not_present", "Letzte Meldung", None, self.manager)
        db.session.commit()
        row, = html.fromstring(client.get(LIST_URL).text).xpath("//tbody/tr")
        self.assertIn("Gesamtes Gerät (3/3)", row.text_content())
        self.assertIn("2 offen", row.text_content())
        self.assertNotIn("Erste Meldung", row.text_content())
        form, = row.xpath(".//form")
        client.post(form.action, data=dict(form.form_values()))
        self.assertFalse(html.fromstring(client.get(LIST_URL).text).xpath("//tbody/tr"))
        self.assertEqual(AuditLog.query.filter_by(action="safety_inspection.not_present_acknowledged").count(), 3)
        update_safety_inspection_result(first, "not_present", "Erneut gemeldet", None, self.manager)
        db.session.commit()
        reopened, = html.fromstring(client.get(LIST_URL).text).xpath("//tbody//details//li")
        self.assertIn("Erneut gemeldet", reopened.text_content())

    def test_stale_group_cannot_acknowledge_a_changed_point_or_only_the_remaining_points(self):
        self.add_device_points(1)
        self.equipment("A")
        job = self.generate()
        first, second = job.results[1:]
        for point in (first, second):
            update_safety_inspection_result(point, "not_present", "Fehlt", None, self.manager)
        first.checked_at = datetime(2026, 5, 1)
        second.checked_at = datetime(2026, 5, 2)
        db.session.commit()
        client = self.web()
        form, = html.fromstring(client.get(LIST_URL).text).xpath("//tbody//form")
        self.assertIn(second.public_id, form.action)
        for state in ("not_present", "no_defect"):
            update_safety_inspection_result(first, state, "Korrektur", None, self.manager)
            first.checked_at = datetime(2026, 5, 1)
            db.session.commit()
            response = client.post(form.action, data=dict(form.form_values()), follow_redirects=True)
            self.assertIn("inzwischen geändert", response.text)
            db.session.expire_all()
            self.assertIsNone(first.not_present_acknowledged_version)
            self.assertIsNone(second.not_present_acknowledged_version)
        self.assertFalse(AuditLog.query.filter_by(action="safety_inspection.not_present_acknowledged").count())

    def test_groups_are_scoped_to_one_job_and_one_device(self):
        self.add_device_points(1)
        self.equipment("A")
        self.equipment("B")
        original = self.generate()
        generate_playground_inspections(self.today + timedelta(days=7))
        for job in SafetyInspectionJob.query.all():
            for point in job.results[1:]:
                update_safety_inspection_result(point, "not_present", "Abgebaut", None, self.manager)
        db.session.commit()
        client = self.web()
        page = html.fromstring(client.get(LIST_URL).text)
        self.assertEqual(len(page.xpath("//tbody/tr[.//details]")), 4)
        form, = page.xpath(f'//tbody//form[contains(@action, "{original.results[2].public_id}")]')
        client.post(form.action, data=dict(form.form_values()))
        db.session.expire_all()
        remaining = html.fromstring(client.get(LIST_URL).text).xpath("//tbody/tr")
        self.assertEqual(len(remaining), 3)
        self.assertEqual(sum("A · Gerät A" in row.text_content() for row in remaining), 1)
        self.assertEqual(sum("B · Gerät B" in row.text_content() for row in remaining), 2)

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
        shared.not_present_acknowledged_version = shared.version
        db.session.commit()
        for url in (ACKNOWLEDGED_URL, ALL_URL):
            self.assertNotIn("Gemeinsamer Anfang", self.web(self.reader).get(url).text)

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
        self.assertFalse(html.fromstring(other.get(ACKNOWLEDGED_URL).text).xpath("//tbody/tr"))
        self.assertFalse(html.fromstring(other.get(ALL_URL).text).xpath('//tbody//td[contains(@data-search,"Leser")]'))
