import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch

from alembic.migration import MigrationContext
from alembic.operations import Operations
import sqlalchemy as sa
from sqlalchemy.dialects import mysql

from app.models import SafetyInspectionCategory


class InspectionCategoryIconMigrationTests(unittest.TestCase):
    def test_existing_categories_survive_upgrade_and_downgrade(self):
        path = Path(__file__).resolve().parents[1] / "migrations/versions/3b7e9f1a5c62_inspection_category_icons.py"
        spec = importlib.util.spec_from_file_location("category_icons_migration", path)
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        engine = sa.create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        with engine.begin() as connection, patch.object(migration, "op", Operations(MigrationContext.configure(connection))):
            connection.execute(sa.text("CREATE TABLE safety_inspection_category (id INTEGER PRIMARY KEY, name VARCHAR(120) NOT NULL UNIQUE)"))
            connection.execute(sa.text("INSERT INTO safety_inspection_category VALUES (1, 'Pumpen')"))
            migration.upgrade()
            self.assertEqual(connection.execute(sa.text("SELECT name, icon_data, icon_version FROM safety_inspection_category")).one(), ("Pumpen", None, None))
            connection.execute(sa.text("UPDATE safety_inspection_category SET icon_data = :data, icon_version = 'version'"), {"data": b"icon"})
            migration.downgrade()
            self.assertEqual(connection.execute(sa.text("SELECT id, name FROM safety_inspection_category")).one(), (1, "Pumpen"))
            self.assertEqual({column["name"] for column in sa.inspect(connection).get_columns("safety_inspection_category")}, {"id", "name"})
        self.assertEqual(SafetyInspectionCategory.__table__.c.icon_data.type.compile(dialect=mysql.dialect()), "MEDIUMBLOB")
