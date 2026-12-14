from pathlib import Path
import unittest

from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
import sqlalchemy as sa


class InspectionTimeSurchargeMigrationTests(unittest.TestCase):
    def test_surcharges_are_unique_positive_and_preserve_existing_jobs(self):
        scripts = ScriptDirectory(str(Path(__file__).resolve().parents[1] / "migrations"))
        migration = scripts.get_revision("ab47c3d95e22").module
        engine = sa.create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        with engine.begin() as connection, Operations.context(MigrationContext.configure(connection)):
            connection.exec_driver_sql("PRAGMA foreign_keys = ON")
            connection.exec_driver_sql("CREATE TABLE safety_inspection_template (id INTEGER PRIMARY KEY)")
            connection.exec_driver_sql("CREATE TABLE safety_inspection_job (id INTEGER PRIMARY KEY, duration_minutes INTEGER)")
            connection.exec_driver_sql("INSERT INTO safety_inspection_template VALUES (1)")
            connection.exec_driver_sql("INSERT INTO safety_inspection_job VALUES (1, 25)")
            migration.upgrade()
            self.assertEqual(connection.exec_driver_sql("SELECT * FROM safety_inspection_job").one(), (1, 25, None))
            table = sa.Table("safety_inspection_time_surcharge", sa.MetaData(), autoload_with=connection)
            rule = {"template_id": 1, "object_type": "building", "object_erp_id": 7, "minutes": 10}
            connection.execute(table.insert(), rule)
            for changes in ({"minutes": 15}, {"object_erp_id": 8, "minutes": 0}, {"object_type": "invalid"}, {"template_id": 2}):
                with self.assertRaises(sa.exc.IntegrityError), connection.begin_nested():
                    connection.execute(table.insert(), {**rule, **changes})
            connection.exec_driver_sql("DELETE FROM safety_inspection_template")
            self.assertEqual(connection.scalar(sa.select(sa.func.count()).select_from(table)), 0)
            migration.downgrade()
            self.assertNotIn(table.name, sa.inspect(connection).get_table_names())
            self.assertEqual(connection.exec_driver_sql("SELECT * FROM safety_inspection_job").one(), (1, 25))
