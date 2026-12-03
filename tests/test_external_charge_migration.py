import importlib.util
import json
import os
from pathlib import Path
from unittest import TestCase

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy.engine import make_url


class ExternalChargeMigrationTests(TestCase):
    def test_recipient_migration_starts_empty_and_preserves_existing_company_settings(self):
        url = make_url(os.environ.get("DATLAEUFT_TEST_DATABASE_URL", "sqlite://"))
        if url.get_backend_name() != "sqlite" and not (url.database or "").startswith("datlaeuft_test_"):
            self.fail("Migrationstests benötigen eine separate datlaeuft_test-Datenbank.")
        engine = sa.create_engine(url)
        self.addCleanup(engine.dispose)
        if sa.inspect(engine).has_table("wowi_company_code"):
            self.skipTest("Die Migration benötigt eigene leere Testtabellen.")
        path = Path(__file__).resolve().parents[1] / "migrations/versions/4e8c6a9d2b71_external_charge_recipients.py"
        spec = importlib.util.spec_from_file_location("external_charge_recipients_migration", path)
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        recipients = json.dumps(["invoice-only@example.invalid"])
        try:
            with engine.begin() as connection:
                connection.execute(sa.text("CREATE TABLE wowi_company_code (id INTEGER PRIMARY KEY, tenant_billing_recipient_email VARCHAR(255), invoice_delivery_recipients JSON)"))
                connection.execute(sa.text("INSERT INTO wowi_company_code VALUES (1, 'billing@example.invalid', :recipients), (2, NULL, NULL)"), {"recipients": recipients})
                original = connection.execute(sa.text("SELECT * FROM wowi_company_code ORDER BY id")).all()
                with Operations.context(MigrationContext.configure(connection)):
                    migration.upgrade()
                    self.assertEqual(connection.execute(sa.text("SELECT id, tenant_billing_recipient_email, invoice_delivery_recipients FROM wowi_company_code ORDER BY id")).all(), original)
                    self.assertEqual(connection.execute(sa.text("SELECT external_charge_delivery_recipients FROM wowi_company_code ORDER BY id")).scalars().all(), [None, None])
                    connection.execute(sa.text("UPDATE wowi_company_code SET external_charge_delivery_recipients = :recipients WHERE id = 1"), {"recipients": json.dumps(["charges@example.invalid"])})
                    migration.downgrade()
                    self.assertNotIn("external_charge_delivery_recipients", {column["name"] for column in sa.inspect(connection).get_columns("wowi_company_code")})
                    self.assertEqual(connection.execute(sa.text("SELECT * FROM wowi_company_code ORDER BY id")).all(), original)
                    migration.upgrade()
                    self.assertEqual(connection.execute(sa.text("SELECT external_charge_delivery_recipients FROM wowi_company_code ORDER BY id")).scalars().all(), [None, None])
        finally:
            with engine.begin() as connection:
                connection.execute(sa.text("DROP TABLE IF EXISTS wowi_company_code"))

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
