import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from .reports import REPORTS

FIXTURE = """
FLUSH PRIVILEGES;
CREATE DATABASE datlaeuft;
CREATE TABLE datlaeuft.commission (
    local_status VARCHAR(40), deleted_at DATETIME, recording_date DATETIME,
    is_high_priority BOOLEAN, erp_sync_state VARCHAR(30),
    document_sync_error TEXT, media_sync_error TEXT, tenant_name TEXT
);
CREATE TABLE datlaeuft.erp_outbox_operation (state VARCHAR(30), created_at DATETIME);
INSERT INTO datlaeuft.commission VALUES
    ('open', NULL, UTC_TIMESTAMP() - INTERVAL 31 DAY, 1, 'failed', 'A', 'B', 'C'),
    ('open', NULL, NULL, 0, 'synced', NULL, NULL, 'D'),
    ('open', NOW(), NOW(), 1, 'failed', 'E', NULL, NULL),
    ('deleted', NULL, NULL, 1, 'failed', NULL, NULL, NULL),
    ('in_progress', NULL, NOW(), 0, 'pending', 'F', NULL, NULL);
INSERT INTO datlaeuft.erp_outbox_operation VALUES
    ('pending', UTC_TIMESTAMP() - INTERVAL 2 DAY),
    ('succeeded', UTC_TIMESTAMP() - INTERVAL 3 DAY),
    ('processing', UTC_TIMESTAMP()),
    ('failed', UTC_TIMESTAMP());
"""


@unittest.skipUnless(os.getenv("MARIADB_BASEDIR"), "MARIADB_BASEDIR ist nicht gesetzt")
class DatabaseTests(unittest.TestCase):
    def test_isolated_views_and_grants(self):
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
            sql = FIXTURE + Path(__file__).with_name("setup.sql").read_text()
            for name, report in REPORTS.items():
                sql += (
                    f"SELECT {', '.join(report.columns)} FROM datlaeuft_mcp.{name} "
                    f"INTO OUTFILE '{root}/{name}';\n"
                )
            sql += f"""
SELECT Db, Table_name, Table_priv FROM mysql.tables_priv
WHERE User = 'datlaeuft_mcp' ORDER BY Table_name INTO OUTFILE '{root}/grants';
SELECT COUNT(*) FROM mysql.db WHERE User = 'datlaeuft_mcp' INTO OUTFILE '{root}/schema_grants';
SELECT JSON_VALUE(Priv, '$.access') FROM mysql.global_priv
WHERE User = 'datlaeuft_mcp' INTO OUTFILE '{root}/global_grants';
SELECT JSON_VALUE(Priv, '$.account_locked') FROM mysql.global_priv
WHERE User = 'datlaeuft_mcp_view' INTO OUTFILE '{root}/locked';
SELECT COUNT(*) FROM information_schema.VIEWS
WHERE TABLE_SCHEMA = 'datlaeuft_mcp' AND IS_UPDATABLE = 'NO' INTO OUTFILE '{root}/views';
SELECT plugin, max_user_connections, CAST(max_statement_time AS UNSIGNED)
FROM mysql.user WHERE User = 'datlaeuft_mcp' INTO OUTFILE '{root}/account';
"""
            subprocess.run(
                [
                    base / "sbin/mariadbd",
                    *options,
                    "--bootstrap",
                    "--skip-networking",
                    "--innodb-buffer-pool-size=32M",
                    f"--secure-file-priv={root}",
                ],
                input=sql,
                text=True,
                check=True,
            )
            self.assertEqual((root / "views").read_text().strip(), "3")
            self.assertEqual((root / "schema_grants").read_text().strip(), "0")
            self.assertEqual((root / "global_grants").read_text().strip(), "0")
            self.assertIn((root / "locked").read_text().strip(), {"1", "true"})
            self.assertEqual(
                (root / "account").read_text().split(), ["unix_socket", "2", "5"]
            )
            self.assertEqual(
                (root / "grants").read_text().splitlines(),
                [f"datlaeuft_mcp\t{name}\tSelect" for name in sorted(REPORTS)],
            )
            expected = {
                "commission_overview": [3, 0, 0, 0, 2, 1, 0, 0, 0, 0, 0, 1, 1, 1],
                "sync_overview": [1, 1, 1, 2, 1, 2],
                "erp_queue": [1, 1, 1, 1],
            }
            for name, values in expected.items():
                self.assertEqual(
                    list(map(int, (root / name).read_text().split())), values
                )
