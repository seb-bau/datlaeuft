from pathlib import Path
import unittest

from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
import sqlalchemy as sa


class InspectionNotPresentMigrationTests(unittest.TestCase):
    def test_existing_points_inherit_while_explicit_blocks_and_results_are_preserved(self):
        scripts = ScriptDirectory(str(Path(__file__).resolve().parents[1] / "migrations"))
        migration = scripts.get_revision("ce82b58fe943").module
        engine = sa.create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        with engine.begin() as connection, Operations.context(MigrationContext.configure(connection)):
            execute = connection.exec_driver_sql
            execute("PRAGMA foreign_keys = ON")
            execute("CREATE TABLE safety_inspection_template (id INTEGER PRIMARY KEY)")
            execute("CREATE TABLE safety_inspection_template_version (id INTEGER PRIMARY KEY, template_id INTEGER)")
            execute("""CREATE TABLE safety_inspection_template_item (
                id INTEGER PRIMARY KEY, template_version_id INTEGER, allow_not_present BOOLEAN NOT NULL DEFAULT 1
            )""")
            execute("""CREATE TABLE safety_inspection_result (
                template_item_id INTEGER REFERENCES safety_inspection_template_item(id), allow_not_present BOOLEAN
            )""")
            execute("INSERT INTO safety_inspection_template VALUES (1), (2)")
            execute("INSERT INTO safety_inspection_template_version VALUES (10, 1), (20, 2)")
            execute("INSERT INTO safety_inspection_template_item VALUES (1, 10, 1), (2, 10, 0), (3, 20, 1)")
            execute("INSERT INTO safety_inspection_result VALUES (1, 1), (2, 0)")
            migration.upgrade()
            self.assertEqual(execute("SELECT allow_not_present FROM safety_inspection_template").all(), [(1,), (1,)])
            execute("INSERT INTO safety_inspection_template_item (id, template_version_id) VALUES (4, 10)")
            values = "SELECT allow_not_present FROM safety_inspection_template_item ORDER BY id"
            self.assertEqual(execute(values).scalars().all(), [None, False, None, None])
            execute("UPDATE safety_inspection_template SET allow_not_present = 0 WHERE id = 1")
            execute("UPDATE safety_inspection_template_item SET allow_not_present = 1 WHERE id = 4")
            migration.downgrade()
            self.assertEqual(execute(values).scalars().all(), [False, False, True, True])
            self.assertEqual(execute("SELECT * FROM safety_inspection_result ORDER BY template_item_id").all(), [(1, 1), (2, 0)])
            self.assertFalse(execute("PRAGMA foreign_key_check").all())
