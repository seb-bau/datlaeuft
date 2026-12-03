from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import unittest

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations


class PlaygroundMigrationTests(unittest.TestCase):
    def test_existing_schema_upgrades_and_empty_extension_can_be_rolled_back(self):
        engine = sa.create_engine("sqlite://")
        metadata = sa.MetaData()
        sa.Table(
            "user_account", metadata, sa.Column("id", sa.Integer, primary_key=True)
        )
        sa.Table("commission", metadata, sa.Column("id", sa.Integer, primary_key=True))
        sa.Table(
            "safety_inspection_template",
            metadata,
            sa.Column("id", sa.Integer, primary_key=True),
        )
        sa.Table(
            "safety_inspection_group",
            metadata,
            sa.Column("id", sa.Integer, primary_key=True),
        )
        sa.Table(
            "safety_inspection_job",
            metadata,
            sa.Column("id", sa.Integer, primary_key=True),
            sa.Column("object_erp_id", sa.Integer, nullable=False),
            sa.Column("group_id", sa.Integer),
            sa.Column("period_start", sa.Date),
        )
        sa.Table(
            "safety_inspection_result",
            metadata,
            sa.Column("id", sa.Integer, primary_key=True),
            sa.Column("job_id", sa.Integer),
            sa.Column("template_item_id", sa.Integer),
            sa.Column("item_key", sa.String(36)),
            sa.UniqueConstraint(
                "job_id", "template_item_id", name="uq_safety_inspection_result_item"
            ),
        )
        metadata.create_all(engine)
        path = (
            Path(__file__).parents[1]
            / "migrations/versions/ab26c4d8e0f1_playground_inspections.py"
        )
        spec = spec_from_file_location("playground_migration", path)
        migration = module_from_spec(spec)
        spec.loader.exec_module(migration)
        with engine.begin() as connection:
            with Operations.context(MigrationContext.configure(connection)):
                migration.upgrade()
                inspector = sa.inspect(connection)
                self.assertIn("playground", inspector.get_table_names())
                self.assertEqual(
                    connection.execute(
                        sa.text("SELECT COUNT(*) FROM playground")
                    ).scalar(),
                    0,
                )
                columns = {
                    value["name"]: value
                    for value in inspector.get_columns("safety_inspection_job")
                }
                self.assertTrue(columns["object_erp_id"]["nullable"])
                constraint = next(
                    value
                    for value in inspector.get_unique_constraints(
                        "safety_inspection_result"
                    )
                    if value["name"] == "uq_safety_inspection_result_item"
                )
                self.assertEqual(constraint["column_names"], ["job_id", "item_key"])
                migration.downgrade()
                inspector = sa.inspect(connection)
                self.assertNotIn("playground", inspector.get_table_names())
                self.assertNotIn(
                    "usage",
                    {
                        value["name"]
                        for value in inspector.get_columns("safety_inspection_template")
                    },
                )
