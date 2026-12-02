import importlib.util
import os
from pathlib import Path
from unittest import TestCase

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy.engine import make_url


class ExternalChargeMigrationTests(TestCase):
    def test_additive_migration_keeps_numbers_and_documents_and_protects_existing_recharges(self):
        url = make_url(os.environ.get("DATLAEUFT_TEST_DATABASE_URL", "sqlite://"))
        if url.get_backend_name() != "sqlite" and not (url.database or "").startswith("datlaeuft_test_"):
            self.fail("Migrationstests benötigen eine separate datlaeuft_test-Datenbank.")
        engine = sa.create_engine(url)
        self.addCleanup(engine.dispose)
        if any(sa.inspect(engine).has_table(name) for name in ("invoice", "external_charge")):
            self.skipTest("Die Migration benötigt eigene leere Testtabellen.")
        path = Path(__file__).resolve().parents[1] / "migrations/versions/9d53f8b2c160_external_charges.py"
        spec = importlib.util.spec_from_file_location("external_charge_migration", path)
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        try:
            with engine.begin() as connection:
                connection.execute(sa.text("CREATE TABLE invoice (id INTEGER PRIMARY KEY, invoice_kind VARCHAR(30), invoice_number VARCHAR(160), document_filename VARCHAR(255))"))
                connection.execute(sa.text("INSERT INTO invoice VALUES (1, 'invoice', 'GMBH-2026-001', 'original.pdf')"))
                with Operations.context(MigrationContext.configure(connection)):
                    migration.upgrade()
                    self.assertEqual(connection.execute(sa.text("SELECT * FROM invoice")).one(), (1, "invoice", "GMBH-2026-001", "original.pdf"))
                    connection.execute(sa.text("INSERT INTO invoice VALUES (2, 'external_charge', NULL, 'source.pdf')"))
                    connection.execute(sa.text("INSERT INTO external_charge (invoice_id, invoice_number) VALUES (2, 'RE306039')"))
                    with self.assertRaises(RuntimeError):
                        migration.downgrade()
                    self.assertTrue(sa.inspect(connection).has_table("external_charge"))
                    connection.execute(sa.text("DELETE FROM external_charge"))
                    connection.execute(sa.text("DELETE FROM invoice WHERE id = 2"))
                    migration.downgrade()
                self.assertFalse(sa.inspect(connection).has_table("external_charge"))
                self.assertEqual(connection.execute(sa.text("SELECT invoice_number, document_filename FROM invoice")).one(), ("GMBH-2026-001", "original.pdf"))
        finally:
            with engine.begin() as connection:
                connection.execute(sa.text("DROP TABLE IF EXISTS external_charge"))
                connection.execute(sa.text("DROP TABLE IF EXISTS invoice"))
