import importlib.util
from pathlib import Path
import unittest

from alembic.migration import MigrationContext
from alembic.operations import Operations
import sqlalchemy as sa


class PreferredContactsMigrationTests(unittest.TestCase):
    def test_existing_orders_remain_without_preferences_and_json_roundtrips(self):
        path = Path(__file__).resolve().parents[1] / "migrations/versions/6e2c8a9b4d10_commission_preferred_contacts.py"
        spec = importlib.util.spec_from_file_location("preferred_contacts_migration", path)
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        engine = sa.create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        with engine.begin() as connection:
            connection.execute(sa.text("CREATE TABLE commission (id INTEGER PRIMARY KEY, title TEXT)"))
            connection.execute(sa.text("INSERT INTO commission VALUES (1, 'Bestehender Auftrag')"))
            with Operations.context(MigrationContext.configure(connection)):
                migration.upgrade()
                table = sa.Table("commission", sa.MetaData(), autoload_with=connection)
                self.assertIsNone(connection.execute(sa.select(table.c.preferred_contact_refs)).scalar())
                references = [{"agreement_id": 404, "person_id": 11, "phone_id": 71}]
                connection.execute(table.update().values(preferred_contact_refs=references))
                self.assertEqual(connection.execute(sa.select(table.c.preferred_contact_refs)).scalar(), references)
                migration.downgrade()
            self.assertEqual(connection.execute(sa.text("SELECT title FROM commission")).scalar(), "Bestehender Auftrag")
            self.assertNotIn("preferred_contact_refs", [column["name"] for column in sa.inspect(connection).get_columns("commission")])
