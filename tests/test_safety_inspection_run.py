import unittest
from datetime import date
from unittest.mock import patch

from lxml import html
import test_playgrounds as fixtures

from app import safety_inspection_run as runs
from app.extensions import db
from app.models import AuditLog, SafetyInspectionGroup, SafetyInspectionGroupTarget, SafetyInspectionJob


DASHBOARD = "/admin/safety-inspections"
RUN = DASHBOARD + "/run"
COMMAND = "datlaeuft-run-safety-inspections"


class SafetyInspectionRunTests(unittest.TestCase):
    setUp = fixtures.PlaygroundTests.setUp
    component = fixtures.PlaygroundTests.component
    web = fixtures.PlaygroundTests.web

    def test_dashboard_runs_all_groups_and_refresh_does_not_repeat_the_run(self):
        template = self.component("Gebäudekontrolle", "Eingang")
        template.usage = "plan"
        group = SafetyInspectionGroup(
            name="Hauseingänge", object_level="economic_unit", template=template, schedule=self.group.schedule,
            targets=[SafetyInspectionGroupTarget(object_type="economic_unit", object_erp_id=self.unit.erp_id)],
            fallback_user=self.manager, created_by=self.manager, first_period_start=self.today,
        )
        db.session.add(group)
        db.session.commit()
        client = self.web()
        self.app.config["WTF_CSRF_ENABLED"] = True
        form, = html.fromstring(client.get(DASHBOARD).text).xpath('//form[@id="inspectionRunForm"]')
        self.assertIn("Prüflauf jetzt ausführen", form.text_content())
        self.assertEqual(form.action, RUN)
        self.assertEqual(client.get(RUN).status_code, 405)
        self.assertEqual(client.post(RUN).status_code, 400)
        self.assertEqual(SafetyInspectionJob.query.count(), 0)
        data = dict(form.form_values(), group_id=self.group.id, run_date="1990-01-01", archive_limit=0)
        response = client.post(RUN, data=data)
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.location.startswith(DASHBOARD + "?run="))
        for _ in range(2):
            page = html.fromstring(client.get(response.location).text)
            self.assertIn("Erfolgreich abgeschlossen", page.text_content())
            self.assertIn("Die Archivierung ist deaktiviert.", page.text_content())
            self.assertEqual(page.xpath('//dt[.="Neu erstellt"]/following-sibling::dd/text()'), ["2"])
            self.assertEqual(page.xpath('//a[contains(@href, "/jobs")][1]//div[@class="display-6"]/text()')[0].strip(), "2")
        self.assertEqual({job.group_id for job in SafetyInspectionJob.query.all()}, {group.id, self.group.id})
        log = AuditLog.query.filter_by(action="safety_inspection.manual_run").one()
        self.assertEqual(log.actor_user_id, self.manager.id)
        self.assertEqual(log.metadata_json["generation"]["created"], 2)
        again = client.post(RUN, data=data, follow_redirects=True)
        self.assertEqual(html.fromstring(again.text).xpath('//dt[.="Bereits vorhanden"]/following-sibling::dd/text()'), ["2"])
        self.assertEqual(SafetyInspectionJob.query.count(), 2)

    def test_only_managers_may_trigger_a_run_or_see_their_own_result(self):
        self.assertEqual(self.app.test_client().post(RUN).status_code, 302)
        reader = self.web(self.reader)
        self.assertFalse(html.fromstring(reader.get(DASHBOARD).text).xpath('//form[@id="inspectionRunForm"]'))
        self.assertEqual(reader.post(RUN).status_code, 403)
        self.assertEqual(SafetyInspectionJob.query.count(), 0)
        self.reader.can_manage_safety_inspections = True
        db.session.commit()
        self.assertIn("Prüflauf jetzt ausführen", reader.get(DASHBOARD).text)
        response = reader.post(RUN)
        self.assertIn("Ergebnis des Prüflaufs", reader.get(response.location).text)
        self.assertNotIn("Ergebnis des Prüflaufs", self.web().get(response.location).text)
        self.assertEqual(AuditLog.query.filter_by(action="safety_inspection.manual_run").one().actor_user_id, self.reader.id)

    def test_web_and_command_use_the_same_steps_defaults_and_counts(self):
        archive = dict(seen=10, archived=7, existing=2, failed=1, photo_seen=20, photo_archived=11,
                       photo_existing=6, photo_failed=3, disabled=0)
        with (
            patch.object(runs, "generate_safety_inspection_jobs", return_value=dict(
                groups=5, created=3, existing=1, unassigned=2, missed=4, errors=1,
            )) as generate,
            patch.object(runs, "reconcile_safety_inspection_assignments", return_value=dict(
                seen=8, assigned=7, unresolved=1,
            )) as assign,
            patch.object(runs, "reconcile_safety_inspection_defects", return_value=dict(
                seen=12, changed=9, unchanged=3,
            )) as defects,
            patch.object(runs, "process_pending_safety_inspection_archives", return_value=archive) as process,
        ):
            response = self.web().post(RUN, data={"archive_limit": 0, "group_id": -1}, follow_redirects=True)
            generate.assert_called_once_with(run_date=None, group_id=None)
            process.assert_called_once_with(limit=50)
            self.assertIn("Mit Hinweisen abgeschlossen", response.text)
            page = html.fromstring(response.text)
            self.assertEqual(page.xpath("//section//dd/text()"), ["5", "3", "1", "2", "4", "1", "8", "7", "1", "12", "9", "3"])
            self.assertEqual(page.xpath("//section//td/text()"), ["10", "7", "2", "1", "20", "11", "6", "3"])
            runner = self.app.test_cli_runner()
            result = runner.invoke(args=[COMMAND])
            self.assertEqual(result.exit_code, 0, result.output)
            self.assertIn("Prüfgruppen=5 Neu=3 Vorhanden=1 Unzugeordnet=2 Abgelaufen=4 Fehler=1", result.output)
            self.assertIn("Zuordnungen_geprüft=8 Neu_zugeordnet=7 Weiterhin_unzugeordnet=1", result.output)
            self.assertIn("Mängel_geprüft=12 Mängel_geändert=9 Mängel_unverändert=3", result.output)
            self.assertIn("Fotofehler=3 Archivierung_deaktiviert=0", result.output)
            for step in (generate, assign, defects, process):
                self.assertEqual(step.call_count, 2)
            generate.assert_called_with(run_date=None, group_id=None)
            process.assert_called_with(limit=50)
            custom = runner.invoke(args=[COMMAND, "--run-date", "2026-04-03", "--group-id", "42", "--archive-limit", "-1"])
            self.assertEqual(custom.exit_code, 0, custom.output)
            generate.assert_called_with(run_date=date(2026, 4, 3), group_id=42)
            process.assert_called_with(limit=0)

    def test_rollback_prevents_archiving_and_does_not_expose_exception_details(self):
        def fail():
            self.group.name = "Nicht übernehmen"
            db.session.flush()
            raise RuntimeError("internal detail")

        with (
            patch.object(runs, "reconcile_safety_inspection_assignments", side_effect=fail),
            patch.object(runs, "process_pending_safety_inspection_archives") as archive,
            self.assertLogs(self.app.logger, level="ERROR"),
        ):
            response = self.web().post(RUN, follow_redirects=True)
        self.assertIn("Der Prüflauf konnte nicht abgeschlossen werden", response.text)
        self.assertNotIn("internal detail", response.text)
        self.assertNotIn("Ergebnis des Prüflaufs", response.text)
        self.assertEqual(self.group.name, "Test-Sichtkontrolle")
        self.assertEqual(SafetyInspectionJob.query.count(), 0)
        archive.assert_not_called()

    def test_archive_failure_preserves_generation_and_displays_partial_result(self):
        with (
            patch.object(runs, "process_pending_safety_inspection_archives", side_effect=RuntimeError("internal detail")),
            self.assertLogs(self.app.logger, level="ERROR"),
        ):
            response = self.web().post(RUN, follow_redirects=True)
        self.assertIn("Die Archivierung wurde abgebrochen", response.text)
        self.assertNotIn("internal detail", response.text)
        self.assertEqual(html.fromstring(response.text).xpath('//dt[.="Neu erstellt"]/following-sibling::dd/text()'), ["1"])
        self.assertEqual(SafetyInspectionJob.query.count(), 1)

    def test_concurrent_manual_and_scheduled_runs_are_blocked(self):
        client = self.web()
        with runs._exclusive_run():
            self.assertIn("Ein Prüflauf ist bereits aktiv", client.post(RUN, follow_redirects=True).text)
            result = self.app.test_cli_runner().invoke(args=[COMMAND])
            self.assertNotEqual(result.exit_code, 0)
            self.assertIn("Ein Prüflauf ist bereits aktiv", result.output)
            self.assertEqual(SafetyInspectionJob.query.count(), 0)
        self.assertIn("Ergebnis des Prüflaufs", client.post(RUN, follow_redirects=True).text)

    def test_database_lock_is_released_on_error_and_respects_other_workers(self):
        with patch.object(runs, "db") as database:
            database.engine.dialect.name = "mysql"
            database.engine.url.database = "datlaeuft_test"
            connection = database.engine.connect.return_value.__enter__.return_value
            connection.scalar.side_effect = [1, 1, 0]
            with self.assertRaisesRegex(ValueError, "Abbruch"), runs._exclusive_run():
                raise ValueError("Abbruch")
            with self.assertRaises(runs.InspectionRunBusy), runs._exclusive_run():
                self.fail("Zweiter Start trotz aktiver Sperre")
            acquire, release, retry = connection.scalar.call_args_list
            self.assertIn("GET_LOCK", str(acquire.args[0]))
            self.assertIn("RELEASE_LOCK", str(release.args[0]))
            self.assertIn("GET_LOCK", str(retry.args[0]))
            self.assertEqual(acquire.args[1], release.args[1])
            self.assertEqual(acquire.args[1], retry.args[1])
