import importlib.util
from pathlib import Path
import unittest

from alembic.migration import MigrationContext
from alembic.operations import Operations
import sqlalchemy as sa


class InspectionCategoryMigrationTests(unittest.TestCase):
    def test_existing_plans_are_categorized_without_changing_time_bookings(self):
        path = Path(__file__).resolve().parents[1] / "migrations/versions/2a6d8e0f4b91_inspection_categories_duration.py"
        spec = importlib.util.spec_from_file_location("inspection_categories_migration", path)
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        engine = sa.create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        with engine.begin() as connection:
            connection.execute(sa.text("CREATE TABLE safety_inspection_template (id INTEGER PRIMARY KEY, name VARCHAR(255) NOT NULL, time_allowance_minutes INTEGER)"))
            connection.execute(sa.text("CREATE TABLE safety_inspection_group (id INTEGER PRIMARY KEY, template_id INTEGER NOT NULL, playground_id INTEGER)"))
            connection.execute(sa.text("CREATE TABLE playground_equipment_profile (id INTEGER PRIMARY KEY, template_id INTEGER NOT NULL)"))
            connection.execute(sa.text("CREATE TABLE safety_inspection_job (id INTEGER PRIMARY KEY, status VARCHAR(40))"))
            connection.execute(sa.text("CREATE TABLE time_entry (id INTEGER PRIMARY KEY, minutes INTEGER)"))
            connection.execute(sa.text("INSERT INTO safety_inspection_template VALUES (1, 'Pumpenwartung', 45), (2, 'Spielplatz Nord', 30), (3, 'Sichtkontrolle', NULL), (4, 'Gerätekontrolle', NULL)"))
            connection.execute(sa.text("INSERT INTO safety_inspection_group VALUES (1, 3, 10)"))
            connection.execute(sa.text("INSERT INTO playground_equipment_profile VALUES (1, 4)"))
            connection.execute(sa.text("INSERT INTO safety_inspection_job VALUES (1, 'completed')"))
            connection.execute(sa.text("INSERT INTO time_entry VALUES (1, 45)"))
            with Operations.context(MigrationContext.configure(connection)):
                migration.upgrade()
                rows = connection.execute(sa.text(
                    "SELECT t.id, c.name, t.requires_duration, t.time_allowance_minutes "
                    "FROM safety_inspection_template t JOIN safety_inspection_category c ON c.id=t.category_id ORDER BY t.id"
                )).all()
                self.assertEqual(rows, [(1, "Allgemein", 0, 45), (2, "Spielplatz", 0, 30), (3, "Spielplatz", 0, None), (4, "Spielplatz", 0, None)])
                columns = sa.inspect(connection).get_columns("safety_inspection_template")
                self.assertFalse(next(column for column in columns if column["name"] == "category_id")["nullable"])
                self.assertIsNone(connection.execute(sa.text("SELECT duration_minutes FROM safety_inspection_job")).scalar_one())
                self.assertEqual(connection.execute(sa.text("SELECT minutes FROM time_entry")).scalar_one(), 45)
                migration.downgrade()
                self.assertEqual(connection.execute(sa.text("SELECT name, time_allowance_minutes FROM safety_inspection_template WHERE id=1")).one(), ("Pumpenwartung", 45))
                self.assertEqual(connection.execute(sa.text("SELECT minutes FROM time_entry")).scalar_one(), 45)
