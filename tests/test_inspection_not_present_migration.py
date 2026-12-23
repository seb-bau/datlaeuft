from pathlib import Path
import unittest

from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from alembic.util import load_python_file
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

    def test_existing_rules_and_results_require_a_note_after_upgrade(self):
        directory = Path(__file__).resolve().parents[1] / "migrations" / "versions"
        migration = load_python_file(directory, "4f2c8a93de71_inspection_not_present_note.py")
        engine = sa.create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        tables = ("safety_inspection_template", "safety_inspection_template_item", "safety_inspection_result")
        with engine.begin() as connection, Operations.context(MigrationContext.configure(connection)):
            execute = connection.exec_driver_sql
            for table in tables:
                execute(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY, allow_not_present BOOLEAN)")
                execute(f"INSERT INTO {table} VALUES (1, 1), (2, 0)")
            execute("INSERT INTO safety_inspection_template_item VALUES (3, NULL)")
            migration.upgrade()
            for table in tables:
                execute(f"INSERT INTO {table} (id, allow_not_present) VALUES (4, 1)")
                self.assertEqual(execute(f"SELECT DISTINCT require_not_present_note FROM {table}").scalars().all(), [True])
                execute(f"UPDATE {table} SET require_not_present_note = 0 WHERE id = 4")
            migration.downgrade()
            for table in tables:
                expected = [(1, 1), (2, 0)]
                if table == "safety_inspection_template_item":
                    expected.append((3, None))
                self.assertEqual(execute(f"SELECT * FROM {table} ORDER BY id").all(), expected + [(4, 1)])

    def test_acknowledgement_migration_keeps_previous_results_open_and_reversible(self):
        scripts = ScriptDirectory(str(Path(__file__).resolve().parents[1] / "migrations"))
        migration = scripts.get_revision("ce3127f48b06").module
        engine = sa.create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        with engine.begin() as connection, Operations.context(MigrationContext.configure(connection)):
            execute = connection.exec_driver_sql
            execute("CREATE TABLE safety_inspection_result (id INTEGER PRIMARY KEY, version INTEGER, state TEXT)")
            execute("INSERT INTO safety_inspection_result VALUES (1, 3, 'not_present')")
            migration.upgrade()
            self.assertEqual(execute("SELECT * FROM safety_inspection_result").one(), (1, 3, "not_present", None))
            execute("UPDATE safety_inspection_result SET not_present_acknowledged_version = 3")
            migration.downgrade()
            self.assertEqual(execute("SELECT * FROM safety_inspection_result").one(), (1, 3, "not_present"))
