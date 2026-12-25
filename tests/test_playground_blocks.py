from datetime import timedelta
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import unittest
from uuid import uuid4

from alembic.migration import MigrationContext
from alembic.operations import Operations
from lxml import html
import sqlalchemy as sa
import test_playgrounds as fixtures

from app.extensions import db
from app.models import (
    AuditLog,
    PlaygroundEquipmentProfile,
    PlaygroundEquipmentType,
    PlaygroundInspectionBlock,
    SafetyInspectionGroup,
    SafetyInspectionGroupTarget,
    SafetyInspectionJob,
    SafetyInspectionTemplateItem,
)
from app.playground_rebuild import rebuild_preview
from app.playground_service import generate_playground_inspections, record_playground_change
from app.safety_inspection_service import (
    create_safety_inspection_revision,
    generate_safety_inspection_jobs,
    publish_safety_inspection_version,
    validate_safety_inspection_results,
)
from app.safety_inspection_template_deletion import (
    BLOCK_DELETE_REASON,
    delete_safety_inspection_template,
    get_safety_inspection_template_delete_reasons,
)


class PlaygroundBlockTests(unittest.TestCase):
    setUp = fixtures.PlaygroundTests.setUp
    component = fixtures.PlaygroundTests.component
    equipment = fixtures.PlaygroundTests.equipment
    generate = fixtures.PlaygroundTests.generate
    auth = fixtures.PlaygroundTests.auth
    web = fixtures.PlaygroundTests.web
    url = "/admin/safety-inspections/playgrounds/blocks"

    def block(self, name, position=1, placement="before", kind="visual", types=None):
        item = PlaygroundInspectionBlock(
            template=self.component(name, name), inspection_kind=kind, placement=placement,
            position_index=position, all_types=types is None, equipment_types=types or [],
        )
        db.session.add(item)
        db.session.flush()
        return item

    def test_equipment_type_list_counts_direct_profiles_by_inspection_kind(self):
        self.block("Gemeinsamer Baustein")
        db.session.add_all([
            PlaygroundEquipmentType(name="Ohne Zuordnung"),
            PlaygroundEquipmentProfile(
                equipment_type=self.equipment_type, inspection_kind="visual", template=self.base,
            ),
            PlaygroundEquipmentProfile(
                equipment_type=self.equipment_type, inspection_kind="annual", template=self.device,
            ),
        ])
        db.session.commit()
        response = self.web().get("/admin/safety-inspections/playgrounds/types")
        self.assertEqual(response.status_code, 200)
        page = html.fromstring(response.text)
        counts = {
            link.findtext("span"): link.find("small")
            for link in page.xpath("//a[small/span[@title]]")
        }
        self.assertEqual(counts["Testgerät"].text_content(), "(2/0/1)")
        self.assertEqual(counts["Ohne Zuordnung"].text_content(), "(0/0/0)")
        self.assertEqual(
            counts["Testgerät"].xpath("span/@title"),
            ["Sichtprüfung", "Verschleißprüfung", "Jahresprüfung"],
        )

    def test_scoped_order_and_offline_headings_keep_repeated_devices_separate(self):
        self.block("Ende", placement="after", types=[self.equipment_type])
        self.block("Zweiter Teil", position=2)
        first = self.block("Erster Teil")
        first.template.require_not_present_note = False
        first.template.versions[0].items.extend([
            SafetyInspectionTemplateItem(title="Abschnitt", position_index=1, row_type="heading"),
            SafetyInspectionTemplateItem(title="Zusatz", position_index=2, allow_not_present=False),
        ])
        self.block("Andere Prüfart", kind="annual")
        self.equipment("A")
        self.equipment("B")
        other = self.equipment("C")
        other.equipment_type = PlaygroundEquipmentType(name="Neuer Typ")
        db.session.add(PlaygroundEquipmentProfile(
            equipment_type=other.equipment_type, inspection_kind="visual", template=self.device,
        ))
        db.session.commit()
        job = self.generate()
        db.session.commit()
        expected = ["Erster Teil", "Zusatz", "Zweiter Teil", "Verbindungen prüfen", "Ende"]
        path = f"/api/safety-inspections/{job.id}"
        details = self.client.get(path, headers=self.auth()).json["item"]
        rows = details["results"]
        self.assertEqual([row["title"] for row in rows], ["Umfeld prüfen"] + expected * 2 + expected[:-1])
        self.assertNotIn("playground_block", rows[0])
        self.assertNotIn("playground_block", rows[4])
        self.assertNotEqual(rows[1]["section_key"], rows[2]["section_key"])
        self.assertEqual(rows[1]["playground_block"]["key"], rows[2]["playground_block"]["key"])
        self.assertNotEqual(rows[1]["playground_block"]["key"], rows[6]["playground_block"]["key"])
        self.assertEqual(rows[2]["playground_block"]["heading"], "Abschnitt")
        self.assertFalse(rows[2]["allow_not_present"])
        self.assertEqual([index for index, row in enumerate(rows) if not row["require_not_present_note"]], [1, 6, 11])
        offline = self.client.post(
            "/api/safety-inspections/offline-details", headers=self.auth(), json={"ids": [job.id]},
        ).json["items"][0]
        self.assertEqual(offline["results"], rows)
        self.assertEqual(rebuild_preview(on=self.today)["batches"][0]["point_count"], len(rows))

    def test_replacement_drops_old_shared_sections_and_preserves_other_devices(self):
        self.block("Gemeinsame Vorlage")
        old = self.equipment("A")
        retained = self.equipment("B")
        job = self.generate()
        old_section = job.results[1].section_key
        retained_ids = [row.id for row in job.results if row.equipment_id != old.id]
        old.status, old.removed_on = "removed", self.today
        new = self.equipment("C")
        record_playground_change(self.playground, self.manager, "Gerät getauscht", old)
        db.session.commit()
        self.assertEqual([row.id for row in job.results[:3]], retained_ids)
        self.assertEqual([row.equipment_id for row in job.results], [None, retained.id, retained.id, new.id, new.id])
        self.assertEqual([row.position_index for row in job.results], list(range(5)))
        self.assertNotIn(old_section, job.scope_data["block_sections"])
        self.assertEqual(set(job.scope_data["block_sections"]), {job.results[1].section_key, job.results[3].section_key})
        self.assertFalse(job.supplements)

    def legacy_removal(self):
        self.block("Gemeinsame Vorlage")
        old = self.equipment("A")
        job = self.generate()
        old.status, old.removed_on = "removed", self.today
        job.scope_data = {**job.scope_data, "equipment": []}
        job.scope_version = 2
        for row in job.results[1:]:
            row.state = "not_present"
            row.required = False
            row.excluded_reason = row.note = "Gerätebestand vor Prüfungsbeginn geändert."
        db.session.commit()
        return job

    def test_generation_removes_previous_automatic_exclusions_once(self):
        job = self.legacy_removal()
        self.generate()
        db.session.commit()
        self.generate()
        self.assertEqual([row.equipment_id for row in job.results], [None])
        self.assertNotIn("block_sections", job.scope_data)
        self.assertEqual(job.scope_version, 3)
        self.assertIsNone(job.scope_locked_at)

    def test_offline_preparation_cleans_previous_exclusions_before_locking(self):
        job = self.legacy_removal()
        details, = self.client.post(
            "/api/safety-inspections/offline-details", headers=self.auth(), json={"ids": [job.id]},
        ).json["items"]
        self.assertEqual([row["equipment_id"] for row in details["results"]], [None])
        self.assertEqual(details["playground"]["scope_version"], 3)
        self.assertNotIn("block_sections", job.scope_data)
        self.assertIsNotNone(job.scope_locked_at)

    def test_existing_offline_scope_retains_its_earlier_exclusions(self):
        job = self.legacy_removal()
        job.scope_locked_at = job.updated_at
        db.session.commit()
        before = [(row.id, row.excluded_reason) for row in job.results]
        self.generate()
        details, = self.client.post(
            "/api/safety-inspections/offline-details", headers=self.auth(), json={"ids": [job.id]},
        ).json["items"]
        self.assertEqual([(row["id"], row["excluded_reason"]) for row in details["results"]], before)
        self.assertEqual(details["playground"]["scope_version"], 2)

    def test_publication_refreshes_untouched_blocks_and_preserves_unaffected_results(self):
        self.equipment("A")
        block = self.block("Vorlage")
        job = self.generate()
        db.session.commit()
        device_result_id = job.results[2].id
        first_key = job.results[1].section_key
        before = rebuild_preview(on=self.today)["fingerprint"]
        block.template.name = "Neue Bezeichnung"
        block.placement = "after"
        version = create_safety_inspection_revision(block.template, self.manager)
        version.items[0].title = "Neue Version"
        publish_safety_inspection_version(version, self.manager)
        db.session.commit()
        self.assertNotEqual(rebuild_preview(on=self.today)["fingerprint"], before)
        second = self.equipment("B")
        record_playground_change(self.playground, self.manager, "Ergänzung", second)
        db.session.commit()
        self.assertEqual(job.results[1].id, device_result_id)
        self.assertEqual(job.results[2].item_title, "Neue Version")
        self.assertNotIn(first_key, job.scope_data["block_sections"])
        self.assertEqual(job.scope_data["block_sections"][job.results[2].section_key]["placement"], "after")
        self.assertEqual(job.scope_version, 3)
        self.assertEqual(job.scope_data["equipment"][0]["template_versions"][0], job.results[1].template_item.template_version_id)
        self.assertEqual(job.results[-1].item_title, "Neue Version")
        self.assertEqual(generate_playground_inspections(self.today + timedelta(days=7))["errors"], 0)
        new_job = SafetyInspectionJob.query.filter(SafetyInspectionJob.id != job.id).one()
        self.assertEqual([result.item_title for result in new_job.results].count("Neue Version"), 2)
        self.assertEqual(new_job.results[2].item_title, "Neue Version")

    def test_prepared_shared_block_accepts_optional_notes_without_replacing_offline_results(self):
        wood = self.block("Bestandteile aus Holz")
        wood.template.versions[0].items.extend([
            SafetyInspectionTemplateItem(title="Einzelregel", position_index=1, allow_not_present=True),
            SafetyInspectionTemplateItem(title="Gesperrt", position_index=2, allow_not_present=False),
        ])
        self.equipment("A")
        job = self.generate()
        db.session.commit()
        path = f"/api/safety-inspections/{job.id}"
        prepared = self.client.post(
            "/api/safety-inspections/offline-details", headers=self.auth(), json={"ids": [job.id]},
        ).json["items"][0]
        self.assertTrue(prepared["results"][1]["require_not_present_note"])
        response = self.web().post(
            f"/admin/safety-inspections/templates/{wood.template_id}/not-present",
            data={"allow_not_present": "without_note"},
        )
        self.assertEqual(response.status_code, 302)
        current = self.client.get(path, headers=self.auth()).json["item"]
        rows = current["results"]
        self.assertEqual([row["require_not_present_note"] for row in rows], [True, False, True, True, True])
        self.assertFalse(rows[3]["allow_not_present"])
        self.assertEqual(current["playground"]["scope_version"], prepared["playground"]["scope_version"])
        self.assertIsNone(current["playground"]["requirements_notice"])
        for index, row in enumerate(prepared["results"]):
            self.assertEqual(rows[index]["id"], row["id"])
            response = self.client.post(path + "/offline-operations", headers=self.auth(), json={
                "job_id": job.id, "operation_id": str(uuid4()), "kind": "result",
                "result_id": row["id"], "version": row["version"],
                "state": "not_present" if index == 1 else "no_defect",
            })
            self.assertEqual(response.status_code, 200, response.json)
        response = self.client.post(path + "/offline-operations", headers=self.auth(), json={
            "job_id": job.id, "operation_id": str(uuid4()), "kind": "complete",
            "scope_version": prepared["playground"]["scope_version"], "duration_minutes": 5,
        })
        self.assertEqual(response.status_code, 200, response.json)
        self.assertEqual(response.json["item"]["status"], "completed")
        self.assertIsNone(response.json["item"]["results"][1]["note"])

    def test_mobile_refresh_repairs_old_shared_defaults_once_and_keeps_photos_and_history(self):
        wood = self.block("Holz")
        wood.template.versions[0].items[0].photo_required_not_present = True
        steel = self.block("Stahl", position=2)
        self.equipment("A")
        job = self.generate()
        job.status = "in_progress"
        job.results[1].note = "Hinweis"
        db.session.commit()

        def mobile_rows():
            return self.client.post(
                "/api/safety-inspections/offline-details", headers=self.auth(), json={"ids": [job.id]},
            ).json["items"][0]["results"]

        original = mobile_rows()
        wood.template.require_not_present_note = False
        self.device.require_not_present_note = False
        db.session.commit()
        updated = mobile_rows()
        self.assertEqual(updated[1], {**original[1], "require_not_present_note": False,
                                     "updated_at": updated[1]["updated_at"]})
        self.assertTrue(updated[1]["photo_requirements"]["not_present"])
        self.assertEqual(updated[2:], original[2:])
        self.assertEqual(mobile_rows(), updated)
        self.assertEqual(AuditLog.query.filter_by(action="playground.shared_notes_optional").count(), 1)
        job.status = "completed"
        steel.template.require_not_present_note = False
        db.session.commit()
        self.assertEqual(mobile_rows(), updated)

    def test_shared_component_does_not_duplicate_a_profile_or_mask_missing_profiles(self):
        self.equipment("A")
        db.session.add(PlaygroundInspectionBlock(
            template=self.device, inspection_kind="visual", placement="after", position_index=1, all_types=True,
        ))
        job = self.generate()
        self.assertEqual(len(job.results), 2)
        self.assertEqual(len(job.scope_data["block_sections"]), 1)
        self.equipment("B").equipment_type = PlaygroundEquipmentType(name="Ohne Zuordnung")
        db.session.flush()
        self.assertEqual(generate_playground_inspections(self.today)["errors"], 1)
        self.assertEqual(len(job.results), 2)

    def test_admin_targets_and_labels_are_validated_and_protected(self):
        template = self.component("Baustein", "Punkt")
        db.session.commit()
        self.assertEqual(self.web(self.reader).get(self.url).status_code, 403)
        client = self.web()
        self.assertIn("Verschleißprüfung", client.get(self.url).text)
        labels = {"visual": "Kurz", "annual": "Jahr", "operational": "Eigene Bezeichnung"}
        self.assertEqual(client.post(self.url + "/labels", data=labels).status_code, 302)
        self.assertIn("Eigene Bezeichnung", client.get(self.url).text)
        self.assertIn('title="Eigene Bezeichnung"', client.get("/admin/safety-inspections/playgrounds/types").text)
        form = {
            "template_id": template.id, "inspection_kind": "operational", "placement": "after",
            "position_index": "3", "target": "selected",
        }
        self.assertEqual(client.post(self.url, data=form).status_code, 200)
        self.assertEqual(PlaygroundInspectionBlock.query.count(), 0)
        form["equipment_types"] = [self.equipment_type.id]
        self.assertEqual(client.post(self.url, data=form).status_code, 302)
        self.assertEqual(client.post(self.url, data=form).status_code, 200)
        block = PlaygroundInspectionBlock.query.one()
        self.assertEqual(block.equipment_types, [self.equipment_type])
        self.assertFalse(block.all_types)
        self.assertEqual(get_safety_inspection_template_delete_reasons([template])[template.id], BLOCK_DELETE_REASON)
        with self.assertRaisesRegex(ValueError, "Gemeinsame Vorlagen"):
            delete_safety_inspection_template(template.id, self.manager)
        url = f"{self.url}/{block.id}"
        self.assertEqual(client.get(url).status_code, 200)
        self.assertEqual(client.post(url, data={**form, "target": "all", "revision": 1}).status_code, 302)
        self.assertTrue(block.all_types)
        self.assertEqual(block.equipment_types, [])
        self.assertEqual(client.post(url, data={"action": "remove", "revision": 1}).status_code, 200)
        self.assertEqual(PlaygroundInspectionBlock.query.count(), 1)
        self.assertEqual(client.post(url, data={"action": "remove", "revision": 2}).status_code, 302)
        self.assertIsNone(get_safety_inspection_template_delete_reasons([template])[template.id])

    def test_parallel_regular_and_operational_inspections_keep_their_own_rules(self):
        self.equipment("A")
        wear = self.block("Gemeinsamer Teil", kind="operational")
        wear.template.require_not_present_note = False
        wear.template.versions[0].items[0].photo_required_not_present = True
        db.session.add(PlaygroundEquipmentProfile(
            equipment_type=self.equipment_type, inspection_kind="operational", template=self.device,
        ))
        ordinary = self.component("Vollständiger Detailplan", "Eigener Punkt")
        ordinary.usage = "plan"
        estate_id = self.unit.erp_id
        operational = SafetyInspectionGroup(
            name="Zweiter Plan", playground=self.playground, inspection_kind="operational",
            object_level="playground", template=self.base, schedule=self.group.schedule,
            fallback_user=self.manager, created_by=self.manager, first_period_start=self.today,
        )
        normal = SafetyInspectionGroup(
            name="Allgemeine Prüfung", object_level="economic_unit",
            targets=[SafetyInspectionGroupTarget(object_type="economic_unit", object_erp_id=estate_id)],
            template=ordinary, schedule=self.group.schedule, fallback_user=self.manager,
            created_by=self.manager, first_period_start=self.today,
        )
        db.session.add_all([normal, operational])
        db.session.commit()
        stats = generate_safety_inspection_jobs(self.today)
        self.assertEqual(stats["errors"], 0, normal.last_generation_error)
        self.assertEqual(stats["created"], 3)
        db.session.commit()
        job = SafetyInspectionJob.query.filter_by(group_id=normal.id).one()
        self.assertEqual([row.item_title for row in job.results], ["Eigener Punkt"])
        self.assertEqual(len(SafetyInspectionJob.query.filter_by(group_id=self.group.id).one().results), 2)
        path = f"/api/safety-inspections/{job.id}"
        regular = self.client.get(path, headers=self.auth()).json["item"]
        self.assertNotIn("playground", regular)
        self.assertNotIn("playground_block", regular["results"][0])
        self.assertEqual(self.web().get(
            f"/admin/safety-inspections/playgrounds/{self.playground.id}/plans/{normal.id}"
        ).status_code, 404)
        self.assertIsNone(normal.playground_id)
        job = SafetyInspectionJob.query.filter_by(group_id=operational.id).one()
        self.assertEqual(job.scope_data["inspection_kind_label"], "Verschleißprüfung")
        result = job.results[1]
        self.assertEqual(result.item_title, "Gemeinsamer Teil")
        response = self.client.post(
            f"/api/safety-inspections/{job.id}/offline-operations", headers=self.auth(),
            json={
                "operation_id": str(uuid4()), "job_id": job.id, "kind": "result", "result_id": result.id,
                "state": "not_present", "version": result.version,
            },
        )
        self.assertEqual(response.status_code, 200, response.json)
        self.assertIsNone(result.note)
        with self.assertRaisesRegex(ValueError, "Foto"):
            validate_safety_inspection_results([result])
        result.state = "defect_info"
        with self.assertRaisesRegex(ValueError, "Beschreibung"):
            validate_safety_inspection_results([result])


class PlaygroundBlockMigrationTests(unittest.TestCase):
    def test_upgrade_and_downgrade_preserve_existing_tables_without_seeding_content(self):
        path = Path(__file__).parents[1] / "migrations/versions/ea41bf83f296_playground_inspection_blocks.py"
        spec = spec_from_file_location("playground_block_migration", path)
        migration = module_from_spec(spec)
        spec.loader.exec_module(migration)
        engine = sa.create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        with engine.begin() as connection:
            connection.exec_driver_sql("PRAGMA foreign_keys=ON")
            for name in ("safety_inspection_template", "playground_equipment_type"):
                connection.exec_driver_sql(f"CREATE TABLE {name} (id INTEGER PRIMARY KEY)")
                connection.exec_driver_sql(f"INSERT INTO {name} (id) VALUES (1)")
            migration.op = Operations(MigrationContext.configure(connection))
            original = set(sa.inspect(connection).get_table_names())
            migration.upgrade()
            tables = set(sa.inspect(connection).get_table_names()) - original
            self.assertEqual(tables, {"playground_inspection_block", "playground_block_type", "playground_inspection_label"})
            for table in tables:
                self.assertEqual(connection.exec_driver_sql(f"SELECT COUNT(*) FROM {table}").scalar(), 0)
            connection.exec_driver_sql(
                "INSERT INTO playground_inspection_block (inspection_kind, template_id, placement, position_index) "
                "VALUES ('visual', 1, 'before', 1)"
            )
            connection.exec_driver_sql("INSERT INTO playground_block_type VALUES (1, 1)")
            migration.downgrade()
            self.assertEqual(set(sa.inspect(connection).get_table_names()), original)
            for table in original:
                self.assertEqual(connection.exec_driver_sql(f"SELECT COUNT(*) FROM {table}").scalar(), 1)
