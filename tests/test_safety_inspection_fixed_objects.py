from datetime import date
from io import BytesIO
import json
from pathlib import Path
import unittest

from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from lxml import html

import test_safety_inspection_times as fixtures
from app.extensions import db
from app.models import (
    Playground,
    SafetyInspectionGroup,
    SafetyInspectionGroupTarget,
    SafetyInspectionJob,
    WowiBuilding,
    WowiEconomicUnit,
    WowiLicenseAgreement,
    WowiUseUnit,
)
from app.safety_inspection_group_objects import group_rows, target_version
from app.safety_inspection_service import generate_safety_inspection_jobs, resolve_group_object_contexts


def target(kind, erp_id, included=True):
    return SafetyInspectionGroupTarget(object_type=kind, object_erp_id=erp_id, included=included)


class FixedInspectionObjectTests(unittest.TestCase):
    web_client = fixtures.SafetyInspectionTimeTests.web_client
    base = "/admin/safety-inspections/groups"

    def setUp(self):
        fixtures.SafetyInspectionTimeTests.setUp(self)
        self.manager = self.web_client(self.manager_id)
        with self.app.app_context():
            group = SafetyInspectionGroup.query.one()
            group.fallback_user_id = self.craftsman_id
            group.schedule.generation_day_of_month = 1
            self.path = f"{self.base}/{group.id}"
            self.form = {
                "name": group.name, "schedule_id": group.schedule_id, "template_id": group.template_id,
                "fallback_user_id": self.craftsman_id, "first_period_start": group.first_period_start.isoformat(),
                "active": "on", "target_version": target_version(group),
            }
            north = WowiEconomicUnit(erp_id=7, id_num="0007", name="Nord")
            south = WowiEconomicUnit(erp_id=8, id_num="0008", name="Süd")
            closed = WowiEconomicUnit(erp_id=9, id_num="0009", active=False)
            first = WowiBuilding(erp_id=7, id_num="B1", economic_unit=north, address="Am Park 1")
            second = WowiBuilding(erp_id=12, id_num="B2", economic_unit=north)
            third = WowiBuilding(erp_id=13, id_num="B3", economic_unit=south)
            empty = WowiBuilding(erp_id=14, id_num="B4", economic_unit=south)
            inactive = WowiBuilding(erp_id=15, id_num="B5", economic_unit=south, active=False)
            hidden = WowiBuilding(erp_id=16, id_num="B6", economic_unit=closed)
            db.session.add_all([north, south, closed])
            for erp_id, building in enumerate([first, first, second, third, empty, inactive, hidden], 21):
                unit = WowiUseUnit(
                    erp_id=erp_id, id_num=f"W{erp_id}", building=building, economic_unit=building.economic_unit,
                    address=building.address, active=erp_id != 25,
                    usage_type_name="Garage" if erp_id == 23 else "Wohnung",
                )
                unit.license_agreements.append(WowiLicenseAgreement(
                    erp_id=erp_id, is_vacancy=erp_id == 22, active=erp_id != 23,
                ))
                db.session.add(unit)
            db.session.commit()

    def migrate(self, direction="upgrade"):
        scripts = ScriptDirectory(str(Path(__file__).resolve().parents[1] / "migrations"))
        revision = scripts.get_revision("91dc2b8aef37").module
        db.session.flush()
        with Operations.context(MigrationContext.configure(db.session.connection())):
            getattr(revision, direction)()
        db.session.expire_all()

    def test_freezes_preview_for_every_level_mode_and_override_without_touching_jobs_or_playgrounds(self):
        with self.app.app_context():
            original = SafetyInspectionGroup.query.one()
            original.selection_mode = "whitelist"
            original.object_level = "use_unit"
            original.targets = [target("economic_unit", 7), target("building", 7, False)]
            original.id_num_regex = "  ^w2[46]$  "
            original.id_num_regex_action = "include"
            expected = {original.name: ("use_unit", {23, 24})}
            job_before = db.session.execute(db.select(SafetyInspectionJob.__table__)).one()
            for name, level, mode, vacancies, rules, ids in (
                ("Ausnahmen", "use_unit", "blacklist", True,
                 [target("building", 7, False), target("use_unit", 22)], {22, 23}),
                ("Vermietet", "use_unit", "blacklist", False, [], {21}),
                ("Leerstand", "use_unit", "whitelist", False, [target("use_unit", 22)], set()),
                ("Gebäude", "building", "whitelist", False,
                 [target("use_unit", 22), target("building", 14), target("use_unit", 27)], {7}),
                ("Übergeordnet", "economic_unit", "whitelist", False,
                 [target("use_unit", 22), target("building", 13), target("use_unit", 24, False)], {7, 8}),
                ("Alle Häuser", "building", "blacklist", True, [target("economic_unit", 8, False)], {7, 12}),
                ("Deaktiviert", "economic_unit", "blacklist", True, [target("economic_unit", 7, False)], {8}),
            ):
                group = SafetyInspectionGroup(
                    name=name, object_level=level, selection_mode=mode, include_vacancies=vacancies,
                    active=name != "Deaktiviert", targets=rules, created_by=original.created_by,
                    template=original.template, schedule=original.schedule, first_period_start=date.today(),
                    id_num_regex="w24" if mode == "blacklist" else None,
                    id_num_regex_action="exclude" if mode == "blacklist" else None,
                )
                db.session.add(group)
                expected[name] = (level, ids)
            playground = Playground(name="Spielplatz", economic_unit_erp_id=7, created_by_user_id=self.manager_id)
            plan = SafetyInspectionGroup(
                name="Spielplatz", object_level="playground", selection_mode="blacklist", playground=playground,
                template=original.template, schedule=original.schedule, created_by=original.created_by,
                first_period_start=date.today(), targets=[target("building", 12, False)],
            )
            db.session.add(plan)
            self.migrate()
            self.assertEqual(plan.selection_mode, "blacklist")
            self.assertFalse(plan.targets[0].included)
            self.assertEqual(db.session.execute(db.select(SafetyInspectionJob.__table__)).one(), job_before)
            for group in SafetyInspectionGroup.query.filter_by(playground_id=None):
                level, ids = expected[group.name]
                with self.subTest(group=group.name):
                    self.assertEqual(group.selection_mode, "fixed")
                    self.assertIsNone(group.id_num_regex)
                    self.assertIsNone(group.id_num_regex_action)
                    self.assertTrue(group.include_vacancies)
                    self.assertEqual(
                        {(row.object_type, row.object_erp_id, row.included) for row in group.targets},
                        {(level, erp_id, True) for erp_id in ids},
                    )
                    self.assertEqual({row.object_erp_id for row in resolve_group_object_contexts(group)}, ids)
            count = SafetyInspectionGroupTarget.query.count()
            self.migrate()
            self.assertEqual(SafetyInspectionGroupTarget.query.count(), count)
            self.migrate("downgrade")
            self.assertEqual(original.selection_mode, "whitelist")
            self.assertEqual({row.object_erp_id for row in original.targets}, {23, 24})

    def test_large_blacklist_expands_across_batches_and_keeps_explicit_regex_overrides(self):
        with self.app.app_context():
            group = SafetyInspectionGroup.query.one()
            group.selection_mode = "blacklist"
            group.id_num_regex = "^extra"
            group.id_num_regex_action = "exclude"
            group.targets = [target("economic_unit", 1100), target("economic_unit", 8, False)]
            db.session.execute(db.insert(WowiEconomicUnit), [
                {"erp_id": value, "id_num": f"Extra{value}" if value % 10 == 0 else str(value)}
                for value in range(1000, 2300)
            ])
            self.migrate()
            expected = {value for value in range(1000, 2300) if value % 10} | {7, 1100}
            self.assertEqual({row.object_erp_id for row in group.targets}, expected)
            self.assertEqual({row.object_erp_id for row in resolve_group_object_contexts(group)}, expected)

    def test_invalid_pattern_stops_before_changing_any_group(self):
        with self.app.app_context():
            first = SafetyInspectionGroup.query.one()
            first.selection_mode = "blacklist"
            second = SafetyInspectionGroup(
                name="Ungültig", template=first.template, schedule=first.schedule, created_by=first.created_by,
                object_level="use_unit", selection_mode="whitelist", first_period_start=date.today(),
                id_num_regex="[", id_num_regex_action="include",
            )
            db.session.add(second)
            with self.assertRaisesRegex(ValueError, "RegEx"):
                self.migrate()
            db.session.expire_all()
            self.assertEqual(first.selection_mode, "blacklist")
            self.assertFalse(first.targets)

    def test_id_mismatch_with_the_same_count_aborts_and_can_be_rolled_back(self):
        with self.app.app_context():
            group = SafetyInspectionGroup.query.one()
            group.selection_mode = "blacklist"
            group.targets = [target("economic_unit", 7, False)]
            db.session.commit()
            db.session.connection().exec_driver_sql("""
                CREATE TRIGGER change_target AFTER INSERT ON safety_inspection_group_target
                BEGIN
                    UPDATE safety_inspection_group_target SET object_erp_id = 7 WHERE id = NEW.id;
                END
            """)
            with self.assertRaisesRegex(RuntimeError, "Abweichung"):
                self.migrate()
            db.session.rollback()
            self.assertEqual(group.selection_mode, "blacklist")
            self.assertEqual([(t.object_erp_id, t.included) for t in group.targets], [(7, False)])

    def save(self, level, ids, cleared=False, **extra):
        payload = json.dumps({"level": level, "ids": ids, "cleared": cleared})
        return self.manager.post(self.path, data={**self.form, "object_level": level, "targets_json": payload, **extra})

    def refresh(self):
        with self.app.app_context():
            group = SafetyInspectionGroup.query.one()
            self.form["target_version"] = target_version(group)
            return group.object_level, {t.object_erp_id for t in group.targets}

    def test_fixed_inspector_without_craftsman_id_receives_new_jobs(self):
        page = html.fromstring(self.manager.get(self.path).data)
        self.assertIn(str(self.foreman_id), page.xpath('//select[@name="fallback_user_id"]/option/@value'))
        response = self.save("economic_unit", [8], fallback_user_id=self.foreman_id)
        self.assertEqual(response.status_code, 302)
        with self.app.app_context():
            group = SafetyInspectionGroup.query.one()
            self.assertEqual(group.fallback_user_id, self.foreman_id)
            stats = generate_safety_inspection_jobs(group_id=group.id)
            self.assertEqual(stats["errors"], 0, group.last_generation_error)
            jobs = SafetyInspectionJob.query.filter_by(economic_unit_erp_id=8).all()
            self.assertTrue(jobs)
            for job in jobs:
                self.assertEqual(job.assigned_user_id, self.foreman_id)
                self.assertEqual(job.assignment_source, "direct")

    def test_save_locks_the_level_until_empty_and_detects_concurrent_changes(self):
        self.assertEqual(self.save("economic_unit", [7, 7]).status_code, 302)
        self.assertIn("zwischenzeitlich", self.save("economic_unit", [8]).get_data(as_text=True))
        self.assertEqual(self.refresh(), ("economic_unit", {7}))
        self.assertIn("zuerst die Objektliste leeren", self.save("building", [7]).get_data(as_text=True))
        self.assertEqual(self.refresh(), ("economic_unit", {7}))
        self.assertEqual(self.save("economic_unit", []).status_code, 302)
        self.assertEqual(self.refresh(), ("economic_unit", set()))
        self.assertEqual(self.save("building", [7]).status_code, 302)
        self.refresh()
        self.assertEqual(self.save("use_unit", [21, 22], cleared=True).status_code, 302)
        self.assertEqual(self.refresh(), ("use_unit", {21, 22}))
        with self.app.app_context():
            self.assertEqual(SafetyInspectionJob.query.one().object_level, "economic_unit")

    def test_pending_migration_cannot_be_overwritten_or_generate_unresolved_jobs(self):
        with self.app.app_context():
            group = SafetyInspectionGroup.query.one()
            group.selection_mode = "blacklist"
            group.targets = [target("economic_unit", 7, False)]
            db.session.commit()
            stats = generate_safety_inspection_jobs(group_id=group.id)
            self.assertEqual((stats["errors"], stats["created"]), (1, 0))
        response = self.save("economic_unit", [])
        self.assertEqual(response.location, self.base)
        self.assertEqual(self.refresh(), ("economic_unit", {7}))

    def test_bad_payloads_cannot_reinterpret_or_erase_objects(self):
        self.assertEqual(self.save("building", [7]).status_code, 302)
        self.refresh()
        for value in ("", "[]", "{}", '{"level":"use_unit","ids":[21]}', '{"level":"building","ids":[true]}'):
            self.assertEqual(self.save("building", [], targets_json=value).status_code, 200)
        for erp_id in (14, 15, 16, 9999):
            self.assertEqual(self.save("building", [erp_id]).status_code, 200)
        self.assertEqual(self.refresh(), ("building", {7}))

    def test_new_objects_and_occupancy_changes_never_modify_membership(self):
        self.assertEqual(self.save("use_unit", [21, 22]).status_code, 302)
        with self.app.app_context():
            group = SafetyInspectionGroup.query.one()
            first = WowiUseUnit.query.filter_by(erp_id=21).one()
            first.license_agreements[0].is_vacancy = True
            first.address = "Neue Straße 3"
            second = WowiUseUnit.query.filter_by(erp_id=22).one()
            second.active = False
            db.session.add(WowiUseUnit(
                erp_id=99, id_num="W99", building=first.building, economic_unit=first.economic_unit,
            ))
            db.session.commit()
            rows = {row["object_erp_id"]: row for row in group_rows(group)}
            self.assertEqual(set(rows), {21, 22})
            self.assertTrue(rows[22]["unavailable"])
            self.assertEqual(rows[21]["address"], "Neue Straße 3")
            stats = generate_safety_inspection_jobs(group_id=group.id)
            self.assertEqual(stats["errors"], 0, group.last_generation_error)
            self.assertEqual({job.object_erp_id for job in group.jobs if job.object_level == "use_unit"}, {21})
            db.session.commit()
        self.refresh()
        self.assertEqual(self.save("use_unit", [21, 22]).status_code, 302)
        self.assertEqual(self.refresh(), ("use_unit", {21, 22}))

    def test_picker_and_import_resolve_current_objects_without_saving(self):
        path = self.base + "/candidates?object_level=use_unit"
        self.assertEqual(self.web_client(self.craftsman_id).get(path).status_code, 403)
        self.assertEqual(self.manager.get(self.base + "/candidates?object_level=other").status_code, 400)
        rows = self.manager.get(path).json["items"]
        self.assertEqual({row["object_erp_id"] for row in rows}, {21, 22, 23, 24})
        self.assertEqual({row["object_erp_id"] for row in rows if row["occupied"]}, {21, 24})
        self.assertEqual({row["object_erp_id"] for row in rows if row["building_id"] == 7}, {21, 22})
        self.assertEqual({row["object_erp_id"] for row in rows if row["usage_type"] == "Garage"}, {23})
        content = "Objekttyp;IdNum\nWirtschaftseinheit;0007\nGebäude;B1\nNutzungseinheit;W21\n".encode()
        for level, expected in (("use_unit", 200), ("building", 400)):
            response = self.manager.post(self.base + "/import-objects", data={
                "object_level": level, "file": (BytesIO(content), "objekte.csv"),
            })
            self.assertEqual(response.status_code, expected)
            if expected == 200:
                self.assertEqual(sorted(row["object_erp_id"] for row in response.json["items"]), [21, 22, 23])
        self.assertEqual(self.refresh(), ("economic_unit", set()))

    def test_new_group_uses_a_single_table_and_fixed_targets(self):
        self.path = self.base + "/new"
        response = self.save("use_unit", [21, 24], name="Neue Gruppe")
        self.assertEqual(response.status_code, 302)
        page = html.fromstring(self.manager.get(response.location).data)
        self.assertTrue(page.xpath('//select[@id="objectLevel" and @disabled]'))
        self.assertFalse(page.xpath('//*[@id="previewButton" or @name="selection_mode" or @name="id_num_regex"]'))
        rows = json.loads(page.get_element_by_id("initialObjects").text)
        self.assertEqual({row["object_erp_id"] for row in rows}, {21, 24})
