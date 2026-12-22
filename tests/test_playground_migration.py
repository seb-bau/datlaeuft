from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import unittest

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations


class PlaygroundMigrationTests(unittest.TestCase):
    def test_equipment_exemption_defaults_to_false_for_existing_and_new_devices(self):
        path = Path(__file__).parents[1] / "migrations/versions/ce971b458ad2_playground_equipment_exemption.py"
        spec = spec_from_file_location("equipment_exemption", path)
        migration = module_from_spec(spec)
        spec.loader.exec_module(migration)
        with sa.create_engine("sqlite://").begin() as connection:
            connection.exec_driver_sql("CREATE TABLE playground_equipment (id INTEGER PRIMARY KEY)")
            connection.exec_driver_sql("INSERT INTO playground_equipment (id) VALUES (1)")
            with Operations.context(MigrationContext.configure(connection)):
                migration.upgrade()
                connection.exec_driver_sql("INSERT INTO playground_equipment (id) VALUES (2)")
                self.assertEqual(connection.exec_driver_sql(
                    "SELECT inspection_exempt FROM playground_equipment ORDER BY id"
                ).scalars().all(), [False, False])
                migration.downgrade()
                self.assertEqual(connection.exec_driver_sql("SELECT * FROM playground_equipment ORDER BY id").all(),
                                 [(1,), (2,)])

    def test_inspection_kinds_preserve_global_exemptions_and_inventory_revisions(self):
        path = Path(__file__).parents[1] / "migrations/versions/df7c91e24a63_equipment_inspection_kinds.py"
        spec = spec_from_file_location("equipment_inspection_kinds", path)
        migration = module_from_spec(spec)
        spec.loader.exec_module(migration)
        with sa.create_engine("sqlite://").begin() as connection:
            connection.exec_driver_sql(
                "CREATE TABLE playground_equipment (id INTEGER PRIMARY KEY, revision INTEGER DEFAULT 1, "
                "inspection_exempt BOOLEAN NOT NULL DEFAULT 0)"
            )
            connection.exec_driver_sql("INSERT INTO playground_equipment VALUES (1, 7, 0), (2, 8, 1)")
            with Operations.context(MigrationContext.configure(connection)):
                migration.upgrade()
                connection.exec_driver_sql("INSERT INTO playground_equipment (id) VALUES (3)")
                self.assertEqual(connection.exec_driver_sql(
                    "SELECT requires_visual_inspection, requires_operational_inspection, "
                    "requires_annual_inspection, inventory_revision FROM playground_equipment ORDER BY id"
                ).all(), [(1, 1, 1, 7), (0, 0, 0, 8), (1, 1, 1, 1)])
                connection.exec_driver_sql("UPDATE playground_equipment SET requires_annual_inspection=0 WHERE id=3")
                migration.downgrade()
                self.assertEqual(connection.exec_driver_sql(
                    "SELECT inspection_exempt FROM playground_equipment ORDER BY id"
                ).scalars().all(), [False, True, False])

    def test_type_settings_start_enabled_for_existing_and_new_types(self):
        path = Path(__file__).parents[1] / "migrations/versions/ab41d63e092c_equipment_type_inspections.py"
        spec = spec_from_file_location("type_inspections", path)
        migration = module_from_spec(spec)
        spec.loader.exec_module(migration)
        with sa.create_engine("sqlite://").begin() as connection:
            connection.exec_driver_sql("CREATE TABLE playground_equipment_type (id INTEGER PRIMARY KEY)")
            connection.exec_driver_sql("INSERT INTO playground_equipment_type (id) VALUES (1)")
            with Operations.context(MigrationContext.configure(connection)):
                migration.upgrade()
                connection.exec_driver_sql("INSERT INTO playground_equipment_type (id) VALUES (2)")
                self.assertEqual(connection.exec_driver_sql(
                    "SELECT requires_visual_inspection, requires_operational_inspection, "
                    "requires_annual_inspection FROM playground_equipment_type ORDER BY id"
                ).all(), [(1, 1, 1), (1, 1, 1)])
                migration.downgrade()
                self.assertEqual(connection.exec_driver_sql(
                    "SELECT * FROM playground_equipment_type ORDER BY id"
                ).all(), [(1,), (2,)])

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
                inventory_path = path.with_name("bd37e5f9a102_playground_existing_inventory.py")
                inventory_spec = spec_from_file_location("playground_inventory_migration", inventory_path)
                inventory_migration = module_from_spec(inventory_spec)
                inventory_spec.loader.exec_module(inventory_migration)
                connection.execute(sa.text("INSERT INTO safety_inspection_group (id) VALUES (1)"))
                inventory_migration.upgrade()
                self.assertIn("inventory_recorded_on", {
                    value["name"] for value in sa.inspect(connection).get_columns("playground_equipment")
                })
                self.assertEqual(connection.execute(sa.text(
                    "SELECT due_at_period_start FROM safety_inspection_group WHERE id=1"
                )).scalar(), 0)
                replacement_path = path.with_name("ce48f6a0b213_playground_job_replacements.py")
                replacement_spec = spec_from_file_location("playground_replacement_migration", replacement_path)
                replacement_migration = module_from_spec(replacement_spec)
                replacement_spec.loader.exec_module(replacement_migration)
                connection.execute(sa.text("INSERT INTO safety_inspection_job (id, object_erp_id) VALUES (1, 101)"))
                replacement_migration.upgrade()
                self.assertIsNone(connection.execute(sa.text(
                    "SELECT replacement_job_id FROM safety_inspection_job WHERE id=1"
                )).scalar())
                connection.execute(sa.text("INSERT INTO safety_inspection_job (id, object_erp_id) VALUES (2, 102)"))
                connection.execute(sa.text("UPDATE safety_inspection_job SET replacement_job_id=2 WHERE id=1"))
                self.assertEqual(connection.execute(sa.text(
                    "SELECT replacement_job_id FROM safety_inspection_job WHERE id=1"
                )).scalar(), 2)
                replacement_migration.downgrade()
                self.assertNotIn("replacement_job_id", {
                    value["name"] for value in sa.inspect(connection).get_columns("safety_inspection_job")
                })
                inventory_migration.downgrade()
                self.assertNotIn("inventory_recorded_on", {
                    value["name"] for value in sa.inspect(connection).get_columns("playground_equipment")
                })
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
