import unittest
from datetime import datetime
from decimal import Decimal
from unittest.mock import Mock
from uuid import uuid4

from pydantic import ValidationError

from .catalog import DATASETS, LINKS
from .details import execute, page
from .provision import OWNER, definition, provision, source_columns, update_equipment
from .query import Coverage, Page, Query, QueryError, compile_query

TYPES = {
    "id": "Ganzzahl",
    "craftsman": "Text",
    "description": "Langtext",
    "active": "Ganzzahl",
    "recording_date": "Zeitpunkt",
    "craftsman_key": "Text",
}


class DetailTests(unittest.TestCase):
    def test_catalog_fields_and_links(self):
        for dataset in DATASETS.values():
            self.assertIn("id", dataset.fields)
            self.assertEqual(len(dataset.fields), len(set(dataset.fields)))
        for parent, key, child, reference in LINKS:
            self.assertIn(key, DATASETS[parent].fields)
            self.assertIn(reference, DATASETS[child].fields)
        raw = set().union(*source_columns().values())
        self.assertTrue(
            raw.isdisjoint(
                {"password_hash", "token_hash", "raw_payload", "email", "seller_iban", "payload"}
            )
        )
        self.assertNotIn("entra_oid", DATASETS["users"].fields)
        with self.assertRaises(ValueError):
            provision("invalid", str(uuid4()), None)
        sql = provision(str(uuid4()), str(uuid4()), None)
        self.assertNotIn("wattnu_test", sql)
        self.assertNotIn("GRANT ALL", sql)

    def test_equipment_update_only_alters_existing_equipment_views(self):
        sql = update_equipment()
        self.assertIn("SIGNAL SQLSTATE", sql[:sql.index("GRANT")])
        self.assertNotIn("datlaeuft_mcp'@", sql)
        self.assertNotIn("CREATE ", sql)
        self.assertNotIn("DROP ", sql)
        self.assertEqual(sql.count("GRANT "), 2)
        self.assertEqual(sql.count("ALTER "), 2)
        for name in ("equipment", "equipment_types"):
            item = DATASETS[name]
            self.assertIn(
                f"ALTER DEFINER = {OWNER} SQL SECURITY DEFINER VIEW datlaeuft_mcp.web_{name} AS\n"
                f"{definition(item)};",
                sql,
            )
            self.assertIn(
                "GRANT SELECT (`requires_visual_inspection`, `requires_operational_inspection`, "
                f"`requires_annual_inspection`) ON wattnu.`{item.table}` TO {OWNER};",
                sql,
            )

    def test_invalid_queries(self):
        for args in [
            {"sql": "SELECT 1"},
            {"offset": -1},
            {"limit": 0},
            {"limit": 51},
            {"fields": ["id"] * 16},
            {"filters": [{"field": "id", "operator": "like"}]},
            {"related": {"dataset": "tickets", "sql": ""}},
            {"limit": True},
            {"operation": "other"},
            {"filters": [{"field": "id", "operator": "in", "value": list(range(31))}]},
        ]:
            with self.subTest(args=args), self.assertRaises(ValidationError):
                Query(dataset="commissions", **args)
        for args in [
            {"fields": ["id", "id"]},
            {"fields": ["password_hash"]},
            {"order_by": "id DESC"},
            {"filters": [{"field": "id", "operator": "eq", "value": "3x"}]},
            {"filters": [{"field": "recording_date", "operator": "gte", "value": "unbekannt"}]},
            {"filters": [{"field": "active", "operator": "contains", "value": "1"}]},
            {"filters": [{"field": "active", "operator": "in", "value": 1}]},
            {"filters": [{"field": "id", "operator": "present", "value": "1"}]},
            {"filters": [{"field": "id = 1", "operator": "eq", "value": 3}]},
            {"related": {"dataset": "users"}},
            {"operation": "sum", "measure": "craftsman"},
            {"operation": "count", "group_by": ["description"]},
            {"group_by": ["id"]},
            {"text_offset": 1},
        ]:
            with self.subTest(args=args), self.assertRaises(QueryError):
                compile_query(Query(dataset="commissions", **args), TYPES, TYPES)

    def test_search_terms_bound_and_sort_stable(self):
        term = "Meier's 100%_"
        request = Query(
            dataset="commissions",
            fields=["id", "craftsman"],
            filters=[
                {"field": "craftsman", "operator": "contains", "value": term},
                {"field": "recording_date", "operator": "gte", "value": "2026-01-01"},
                {"field": "id", "operator": "in", "value": [1, 2]},
            ],
            order_by="craftsman",
            descending=True,
            limit=2,
            offset=3,
        )
        sql, params = compile_query(request, TYPES)
        self.assertNotIn(term, sql)
        self.assertIn("LOCATE(%s, r.`craftsman`)", sql)
        self.assertIn("ORDER BY r.`craftsman` DESC, r.`id`", sql)
        self.assertEqual(params, [term, datetime(2026, 1, 1), 1, 2, 3, 3])

    def test_totals_and_filtering_through_link(self):
        request = Query(
            dataset="invoices",
            operation="sum",
            measure="total_net",
            group_by=["status"],
            order_by="result",
            descending=True,
            filters=[{"field": "total_net", "operator": "gte", "value": "1.25"}],
            related={"dataset": "invoice_links", "exists": False},
        )
        sql, params = compile_query(
            request, {"status": "Text", "total_net": "Dezimalzahl"}, {"id": "Ganzzahl"}
        )
        self.assertIn("SUM(r.`total_net`)", sql)
        self.assertIn("NOT EXISTS", sql)
        self.assertIn("GROUP BY r.`status` ORDER BY result DESC, r.`status`", sql)
        self.assertEqual(params, [Decimal("1.25"), 21, 0])

    def test_page_limits_and_precision(self):
        result = page(
            [{"name": "a" * 1001, "amount": Decimal("12.34")}, {"id": 2}], Page(limit=1, offset=6)
        )
        self.assertEqual(result["Nächster Offset"], 7)
        self.assertEqual(result["Gekürzte Textfelder"], ["name"])
        self.assertEqual(result["Zeilen"][0]["amount"], "12.34")
        self.assertEqual(len(result["Zeilen"][0]["name"]), 1000)
        large = page([{"name": "ö" * 1000}] * 20, Page())
        self.assertLess(large["Nächster Offset"], 20)
        self.assertEqual(large["Nächster Offset"], len(large["Zeilen"]))

    def test_empty_inventory_has_no_positive_coverage(self):
        cursor = Mock()
        cursor.fetchall.side_effect = [[{"manage": 1, "objects": 1}], []]
        cursor.fetchone.side_effect = [{"name": "Haus"}, {"eligible": 0, "missing": 0}]
        result = execute(cursor, Mock(), "building_coverage", Coverage(plan_id=1))
        self.assertIsNone(result["Alle prüfbaren Gebäude zugeordnet"])

    def test_viewer_and_related_roles_required(self):
        for viewer in ([], [{"foreman": 1}] * 2, [{"invoices": 1}], [{"foreman": 1}]):
            cursor = Mock()
            cursor.fetchall.return_value = viewer
            cursor.description = []
            request = Query(dataset="commissions", related={"dataset": "invoice_links"})
            with self.assertRaises(QueryError):
                execute(cursor, Mock(), "query_records", request)
            for call in cursor.execute.call_args_list:
                self.assertNotIn("web_invoice_links", call.args[0])
