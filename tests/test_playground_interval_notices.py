from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import unittest

from alembic.migration import MigrationContext
from alembic.operations import Operations
import sqlalchemy as sa


INTERVAL_NOTICE = (
    "INTERVALL PRÜFEN: Bestandsangabe zweiwöchentlich. "
    "Keine Bestätigung der DIN- oder Herstellerkonformität. "
    "Gefährdungsbeurteilung und Herstellerfristen prüfen; "
    "erforderlichenfalls sofort kürzer planen."
)
START_NOTICE = (
    "Erste Prüfung ab Startdatum; frühere Prüfdaten unbekannt. "
    "Kürzere Hersteller- und Risikofristen haben Vorrang. "
    "Qualifikation vor Ort dokumentieren."
)


class PlaygroundIntervalNoticeMigrationTests(unittest.TestCase):
    def setUp(self):
        path = Path(__file__).parents[1] / "migrations/versions/df93c6b0a251_remove_playground_interval_notices.py"
        spec = spec_from_file_location("playground_interval_notice_migration", path)
        self.migration = module_from_spec(spec)
        spec.loader.exec_module(self.migration)
        self.engine = sa.create_engine("sqlite://")
        self.addCleanup(self.engine.dispose)
        metadata = sa.MetaData()
        self.groups = sa.Table(
            "safety_inspection_group", metadata,
            sa.Column("id", sa.Integer, primary_key=True),
            sa.Column("playground_id", sa.Integer),
            sa.Column("description", sa.Text),
            sa.Column("schedule_id", sa.Integer, nullable=False, default=17),
        )
        self.logs = sa.Table(
            "audit_log", metadata,
            sa.Column("id", sa.Integer, primary_key=True),
            sa.Column("action", sa.String(120), nullable=False),
            sa.Column("entity_type", sa.String(120)),
            sa.Column("entity_id", sa.String(120)),
            sa.Column("metadata_json", sa.JSON),
            sa.Column("created_at", sa.DateTime, nullable=False),
        )
        self.jobs = sa.Table(
            "safety_inspection_job", metadata,
            sa.Column("id", sa.Integer, primary_key=True),
            sa.Column("group_id", sa.Integer),
            sa.Column("status", sa.String(30)),
            sa.Column("scope_data", sa.JSON),
        )
        metadata.create_all(self.engine)

    def seed(self, descriptions, playground_ids=None):
        playground_ids = playground_ids or [1] * len(descriptions)
        with self.engine.begin() as connection:
            connection.execute(self.groups.insert(), [
                {"id": index, "playground_id": playground_id, "description": description, "schedule_id": 17}
                for index, (description, playground_id) in enumerate(zip(descriptions, playground_ids), 1)
            ])

    def migrate(self, direction="upgrade"):
        with self.engine.begin() as connection:
            with Operations.context(MigrationContext.configure(connection)):
                getattr(self.migration, direction)()

    def descriptions(self):
        with self.engine.connect() as connection:
            return connection.execute(sa.select(self.groups.c.description).order_by(self.groups.c.id)).scalars().all()

    def audits(self):
        with self.engine.connect() as connection:
            return connection.execute(sa.select(self.logs).order_by(self.logs.c.id)).mappings().all()

    def test_cleanup_preserves_other_notes_regular_groups_and_inspection_data(self):
        before = "Schlüssel bei der Hausverwaltung.\n\n" + INTERVAL_NOTICE + "\n\n" + START_NOTICE
        self.seed([before, START_NOTICE, "  Eigener Hinweis.  ", None, ""], [1, None, 2, 1, 1])
        with self.engine.begin() as connection:
            connection.execute(self.jobs.insert(), {
                "id": 1, "group_id": 1, "status": "completed", "scope_data": {"revision": 9},
            })
        self.migrate()
        self.assertEqual(self.descriptions(), ["Schlüssel bei der Hausverwaltung.", START_NOTICE, "  Eigener Hinweis.  ", None, ""])
        audits = self.audits()
        self.assertEqual(len(audits), 1)
        self.assertEqual(audits[0]["entity_type"], "playground")
        self.assertEqual(audits[0]["entity_id"], "1")
        self.assertEqual(audits[0]["metadata_json"]["old_description"], before)
        self.assertEqual(audits[0]["metadata_json"]["new_description"], "Schlüssel bei der Hausverwaltung.")
        with self.engine.connect() as connection:
            self.assertEqual(connection.execute(sa.select(self.groups.c.schedule_id)).scalars().all(), [17] * 5)
            job = connection.execute(sa.select(self.jobs)).mappings().one()
            self.assertEqual(dict(job), {"id": 1, "group_id": 1, "status": "completed", "scope_data": {"revision": 9}})

    def test_wrapped_text_other_interval_wordings_and_empty_results(self):
        wrapped = "\n".join(INTERVAL_NOTICE.split())
        self.seed([wrapped, INTERVAL_NOTICE.replace("zweiwöchentlich", "monatlich"), START_NOTICE, INTERVAL_NOTICE + "\n\n" + START_NOTICE])
        self.migrate()
        self.assertEqual(self.descriptions(), [None] * 4)
        self.assertEqual(len(self.audits()), 4)

    def test_incomplete_or_unrelated_interval_notes_are_preserved(self):
        descriptions = [
            "INTERVALL PRÜFEN: Eigener Hinweis zur Organisation.",
            "Keine Bestätigung der DIN- oder Herstellerkonformität.",
            "Erste Prüfung ab Startdatum; anschließend mit Hausverwaltung abstimmen.",
        ]
        self.seed(descriptions)
        self.migrate()
        self.assertEqual(self.descriptions(), descriptions)
        self.assertEqual(self.audits(), [])

    def test_repeated_cleanup_is_idempotent(self):
        self.seed([INTERVAL_NOTICE, START_NOTICE])
        self.migrate()
        self.migrate()
        self.assertEqual(self.descriptions(), [None, None])
        self.assertEqual(len(self.audits()), 2)

    def test_downgrade_restores_exact_original_descriptions(self):
        before = ["  " + INTERVAL_NOTICE + "\n\n" + START_NOTICE + "  ", START_NOTICE + "\nEigene Notiz."]
        self.seed(before)
        self.migrate()
        self.migrate("downgrade")
        self.assertEqual(self.descriptions(), before)
        self.assertEqual([entry["action"] for entry in self.audits()], [
            self.migration.REMOVED_ACTION, self.migration.REMOVED_ACTION,
            self.migration.RESTORED_ACTION, self.migration.RESTORED_ACTION,
        ])

    def test_downgrade_preserves_later_edits_and_reassigned_plans(self):
        self.seed([INTERVAL_NOTICE, START_NOTICE])
        self.migrate()
        with self.engine.begin() as connection:
            connection.execute(self.groups.update().where(self.groups.c.id == 1).values(description="Nachträglich gepflegt."))
            connection.execute(self.groups.update().where(self.groups.c.id == 2).values(playground_id=2))
        self.migrate("downgrade")
        self.assertEqual(self.descriptions(), ["Nachträglich gepflegt.", None])
        self.assertEqual(len(self.audits()), 2)

    def test_upgrade_and_downgrade_can_be_repeated(self):
        self.seed([INTERVAL_NOTICE + "\nEigene Notiz."])
        self.migrate()
        self.migrate("downgrade")
        self.migrate()
        self.migrate("downgrade")
        self.migrate("downgrade")
        self.assertEqual(self.descriptions(), [INTERVAL_NOTICE + "\nEigene Notiz."])
        self.assertEqual(len(self.audits()), 4)

    def test_failed_audit_rolls_back_all_description_changes(self):
        before = [INTERVAL_NOTICE, START_NOTICE]
        self.seed(before)
        writes = []

        def fail_second_audit(connection, cursor, statement, parameters, context, executemany):
            if statement.startswith("INSERT INTO audit_log"):
                writes.append(statement)
                if len(writes) == 2:
                    raise RuntimeError("Testfehler")

        sa.event.listen(self.engine, "before_cursor_execute", fail_second_audit)
        try:
            with self.assertRaisesRegex(RuntimeError, "Testfehler"):
                self.migrate()
        finally:
            sa.event.remove(self.engine, "before_cursor_execute", fail_second_audit)
        self.assertEqual(self.descriptions(), before)
        self.assertEqual(self.audits(), [])


if __name__ == "__main__":
    unittest.main()
