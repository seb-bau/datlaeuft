import unittest

from lxml import html

import test_safety_inspection_times as fixtures
from app.models import SafetyInspectionGroup


class TableExportTests(unittest.TestCase):
    setUp = fixtures.SafetyInspectionTimeTests.setUp
    web_client = fixtures.SafetyInspectionTimeTests.web_client

    def test_export_choices_target_the_correct_table_without_submitting_a_form(self):
        manager = self.web_client(self.manager_id)
        with self.app.app_context():
            group_id = SafetyInspectionGroup.query.one().id
        for path, target in (
            ("/admin/commissions?priority=high", '//table[@id="commissionTable"]'),
            ("/admin/safety-inspections/groups/new", '//table[tbody[@id="previewTableBody"]]'),
            (f"/admin/safety-inspections/groups/{group_id}", '//table[tbody[@id="previewTableBody"]]'),
        ):
            with self.subTest(path=path):
                page = html.fromstring(manager.get(path).data)
                table, = page.xpath(target)
                menu, = page.xpath('//*[@data-export-table]')
                self.assertIn("datatable", table.classes)
                self.assertEqual(menu.get("data-export-table"), table.get("id"))
                self.assertEqual(menu.xpath('.//button/@data-format'), ["csv", "xlsx"])
                self.assertFalse(menu.xpath('.//button[not(@type="button")]'))
                self.assertTrue(all(cell.text_content().strip() for cell in table.xpath('./thead/tr[1]/th')))
                self.assertTrue(page.xpath('//script[contains(@src, "js/table_export.js")]'))
                if table.get("id") == "previewTable":
                    self.assertEqual(table.get("data-info-empty"), "0 Einträge")
                    self.assertEqual(len(table.xpath('./thead/tr[1]/th[not(@data-filter="false")]')), 6)
                    self.assertFalse(page.xpath('//*[@id="objectPreview"]//input[@type="search"]'))
