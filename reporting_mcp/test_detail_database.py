import os
import subprocess
import tempfile
import unittest
from dataclasses import replace
from datetime import date
from pathlib import Path
from uuid import uuid4

import pymysql

from .catalog import DATASETS
from .details import COVERAGE_SQL, COVERAGE_TOTALS, MATCHES
from .provision import OWNER, definition, provision, remove, source_columns, update_equipment
from .query import Query, compile_query

FIXTURE = """
INSERT INTO wattnu.user_account (id, entra_oid, display_name, is_active_flag, is_admin)
VALUES (1, '{oid}', 'Leitung', 1, 1), (2, NULL, 'Max Mustermann', 1, 0), (3, NULL, 'Max Mustermann', 1, 0);
INSERT INTO wattnu.commission (id, user_id, local_status, deleted_at, review_resolved_at, rejected_at) VALUES
(1,2,'open',NULL,NULL,NULL), (2,2,'completion_review',NULL,NULL,NULL),
(3,2,'completion_review',NULL,NULL,NOW()), (4,2,'done',NULL,NULL,NULL),
(5,2,'open',NOW(),NULL,NULL), (6,2,'in_progress',NULL,NOW(),NULL),
(7,3,'open',NULL,NULL,NULL), (8,2,'canceled',NULL,NULL,NULL);
INSERT INTO wattnu.invoice (id, status, total_net) VALUES (10,'draft',2), (11,'draft',3);
INSERT INTO wattnu.invoice_commission (id,commission_id,invoice_id) VALUES (1,1,10),(2,1,11);
INSERT INTO wattnu.wowi_economic_unit (id,active) VALUES (1,1),(2,0);
INSERT INTO wattnu.wowi_building (id,erp_id,economic_unit_id,active) VALUES
(1,101,1,1),(2,102,1,1),(3,103,1,1),(4,104,2,1),(5,105,1,0),(6,106,1,1);
INSERT INTO wattnu.wowi_use_unit (id,building_id,active) VALUES
(1,1,1),(2,1,1),(3,2,1),(4,3,0),(5,4,1),(6,5,1),(7,6,1);
INSERT INTO wattnu.safety_inspection_template (id,name,`usage`,active)
VALUES (1,'Haus','plan',1),(2,'Haus alt','plan',1);
INSERT INTO wattnu.safety_inspection_template_version (id,template_id,status,version_number)
VALUES (1,1,'published',1),(2,2,'draft',1);
INSERT INTO wattnu.safety_inspection_schedule (id,active) VALUES(1,1),(2,0);
INSERT INTO wattnu.safety_inspection_group
(id,template_id,schedule_id,object_level,selection_mode,active,first_period_start,ends_on,last_generation_error) VALUES
(1,1,1,'building','fixed',1,'2026-01-01',NULL,NULL),
(2,1,1,'building','fixed',1,'2026-02-01','2026-02-01','Warnung'),
(3,1,1,'economic_unit','fixed',1,'2026-01-01',NULL,NULL),
(4,1,1,'building','fixed',1,'2026-01-01','2026-01-31',NULL),
(5,1,2,'building','fixed',1,'2026-01-01',NULL,NULL),
(6,1,1,'building','fixed',0,'2026-01-01',NULL,NULL),
(7,1,1,'building','fixed',1,'2026-02-02',NULL,NULL),
(8,1,1,'building','fixed',1,'2026-01-01',NULL,NULL),
(9,2,1,'building','fixed',1,'2026-01-01',NULL,NULL);
INSERT INTO wattnu.safety_inspection_group_target (group_id,object_type,object_erp_id,included) VALUES
(1,'building',101,1),(1,'building',106,1),(2,'building',101,1),(3,'economic_unit',102,1),
(4,'building',102,1),(5,'building',102,1),(6,'building',102,1),(7,'building',102,1),
(8,'building',102,1),(8,'building',101,0),(9,'building',102,1);
"""


def schema():
    for table, columns in sorted(source_columns().items()):
        fields = []
        for key in sorted(columns):
            integer = key == "id" or key.endswith("_id") and key != "entra_oid"
            kind = "INT" if integer else "VARCHAR(100)"
            fields.append(f"`{key}` {kind}")
        yield f"CREATE TABLE wattnu.`{table}` ({', '.join(fields)});"


@unittest.skipUnless(os.getenv("MARIADB_BASEDIR"), "MARIADB_BASEDIR ist nicht gesetzt")
class DetailDatabaseTests(unittest.TestCase):
    def test_views_roles_blacklist_coverage_and_removal(self):
        base = Path(os.environ["MARIADB_BASEDIR"]).resolve()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            self.assertNotIn("'", str(root))
            self.assertNotIn("\\", str(root))
            options = ["--no-defaults", f"--basedir={base}", f"--datadir={root}/data"]
            subprocess.run(
                [base / "bin/mariadb-install-db", *options, "--skip-test-db"],
                check=True,
                stdout=subprocess.DEVNULL,
            )
            oid = str(uuid4())
            tenant = str(uuid4())
            statements = [
                "FLUSH PRIVILEGES;",
                "CREATE DATABASE wattnu;",
                "CREATE DATABASE datlaeuft_mcp;",
                "CREATE USER 'datlaeuft_mcp'@'localhost' IDENTIFIED VIA unix_socket;",
                "CREATE TABLE wattnu.app_setting (`key` VARCHAR(160), value_text TEXT);",
                f"INSERT INTO wattnu.app_setting VALUES ('entra.tenant_id','{tenant}');",
                *schema(),
                FIXTURE.format(oid=oid),
                provision(oid, tenant, None),
                "USE datlaeuft_mcp;",
            ]
            expected = {}
            connection = pymysql.connect(defer_connect=True)
            connection.server_status = 0

            def check(sql, result, values=None):
                path = root / str(len(expected))
                expected[path] = result
                text = connection.cursor().mogrify(sql, values)
                statements.append(f"{text} INTO OUTFILE '{path}';")

            for name in DATASETS:
                statements.append(f"SELECT * FROM web_{name} LIMIT 1;")
            check(
                "SELECT COUNT(*) FROM mysql.tables_priv WHERE User='datlaeuft_mcp' "
                "AND (Table_priv <> 'Select' OR Db <> 'datlaeuft_mcp' OR LEFT(Table_name,4) <> 'web_')",
                "0",
            )
            check(
                "SELECT COUNT(*) FROM mysql.tables_priv WHERE User='datlaeuft_mcp'",
                str(len(DATASETS) + 1),
            )
            check("SELECT COUNT(*) FROM mysql.columns_priv WHERE User='datlaeuft_mcp'", "0")
            check("SELECT COUNT(*) FROM mysql.db WHERE User='datlaeuft_mcp'", "0")
            check("SELECT COUNT(*) FROM web_access", "1")
            flags = "requires_visual_inspection, requires_operational_inspection, requires_annual_inspection"
            for name in ("equipment", "equipment_types"):
                item = DATASETS[name]
                old = replace(
                    item, columns=item.columns.split(" requires_visual_inspection")[0], derived={}, joins=""
                )
                statements.extend([
                    f"ALTER DEFINER = {OWNER} SQL SECURITY DEFINER VIEW web_{name} AS {definition(old)};",
                    f"REVOKE SELECT ({flags}) ON wattnu.`{item.table}` FROM {OWNER};",
                ])
            statements.extend([
                "INSERT INTO wattnu.playground (id) VALUES (10), (11);",
                f"INSERT INTO wattnu.playground_equipment_type (id, {flags}) VALUES (1,1,1,0);",
                f"INSERT INTO wattnu.playground_equipment (id,playground_id,equipment_type_id,{flags}) "
                "VALUES (1,10,1,1,0,1);",
                update_equipment(),
                update_equipment(),
            ])
            check("SELECT COUNT(*) FROM mysql.columns_priv WHERE User='datlaeuft_mcp'", "0")
            for name in ("equipment", "equipment_types"):
                columns = ", ".join(f"`{key}`" for key in DATASETS[name].fields)
                statements.append(f"SELECT {columns} FROM web_{name} LIMIT 0;")
            check(
                "SELECT effective_visual_inspection, effective_operational_inspection, "
                "effective_annual_inspection FROM web_equipment",
                "1\t0\t0",
            )
            request = Query(dataset="playgrounds", operation="count", related={"dataset": "equipment"})
            sql, values = compile_query(request, {"id": "Ganzzahl"}, {"playground_id": "Ganzzahl"})
            check(sql, "1", values)
            check("SELECT COUNT(*) FROM web_equipment_types", "1")
            types = {
                "id": "Ganzzahl",
                "craftsman": "Text",
                "craftsman_key": "Text",
                "display_status": "Text",
                "active": "Ganzzahl",
            }
            filters = [
                {"field": "active", "operator": "eq", "value": 1},
                {"field": "craftsman", "operator": "eq", "value": "Max Mustermann"},
            ]

            def commissions(expected, **kwargs):
                query = Query(dataset="commissions", filters=filters, **kwargs)
                sql, values = compile_query(query, types, {"id": "Ganzzahl"})
                check(sql, expected, values)

            commissions("user:2\t3\nuser:3\t1", operation="count", group_by=["craftsman_key"])
            commissions("1", operation="count", related={"dataset": "invoice_links"})
            commissions(
                "2\n3\n7", fields=["id"], related={"dataset": "invoice_links", "exists": False}
            )
            filters.append(
                {"field": "display_status", "operator": "eq", "value": "completion_review"}
            )
            commissions("2", fields=["id"])
            today = date(2026, 2, 1)
            params = (1, today, today)
            check(COVERAGE_SQL + COVERAGE_TOTALS, "5\t3\t2\t2\t1\t1\t1", params)
            check(COVERAGE_SQL + COVERAGE_TOTALS, "5\t3\t2\t0\t3\t0\t0", (2, today, today))
            for mode, ids in {
                "missing": "102",
                "multiple": "101",
                "excluded": "103\n104",
                "covered": "101\n106",
            }.items():
                check(
                    COVERAGE_SQL
                    + f"SELECT erp_id FROM inventory WHERE {MATCHES[mode]} ORDER BY erp_id",
                    ids,
                    params,
                )
            statements.append(
                "UPDATE wattnu.user_account SET is_admin=0,can_manage_invoices=1 WHERE id=1;"
            )
            check("SELECT COUNT(*) FROM web_commissions", "0")
            check("SELECT COUNT(*) FROM web_invoices", "2")
            check("SELECT COUNT(*) FROM web_plans", "0")
            check("SELECT COUNT(*) FROM web_equipment", "0")
            statements.append("UPDATE wattnu.user_account SET can_review_safety_inspections=1 WHERE id=1;")
            check("SELECT COUNT(*) FROM web_equipment", "1")
            check("SELECT COUNT(*) FROM web_equipment_types", "0")
            statements.append("UPDATE wattnu.user_account SET can_review_safety_inspections=0 WHERE id=1;")
            statements.append(
                "UPDATE wattnu.user_account SET is_foreman=1,internal_commission_approver_user_id=2 WHERE id=1;"
            )
            check("SELECT foreman,office FROM web_access", "1\t0")
            statements.append("UPDATE wattnu.user_account SET is_active_flag=0 WHERE id=1;")
            check("SELECT COUNT(*) FROM web_access", "0")
            statements.extend(
                [
                    "UPDATE wattnu.user_account SET is_active_flag=1,person_erp_id=33 WHERE id=1;",
                    "INSERT INTO wattnu.wowi_responsible_official (erp_id,person_erp_id) VALUES (9,33);",
                    "INSERT INTO wattnu.blacklist_entry (target_type,target_id) VALUES ('official',9);",
                ]
            )
            check("SELECT COUNT(*) FROM web_access", "0")
            check("SELECT COUNT(*) FROM web_invoices", "0")
            statements.append("SET max_recursive_iterations=0;")
            check("SELECT COUNT(*) FROM web_access", "0")
            statements.append(remove())
            check("SELECT COUNT(*) FROM mysql.tables_priv WHERE User='datlaeuft_mcp'", "0")
            subprocess.run(
                [
                    base / "sbin/mariadbd",
                    *options,
                    "--bootstrap",
                    "--skip-networking",
                    "--innodb-buffer-pool-size=32M",
                    f"--secure-file-priv={root}",
                ],
                input="\n".join(statements) + "\n",
                text=True,
                check=True,
            )
            for path, result in expected.items():
                with self.subTest(path=path.name):
                    self.assertEqual(path.read_text().strip(), result)
