import asyncio
import base64
import json
from dataclasses import replace
from datetime import date
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

import test_safety_inspection_times as fixtures
from flask import g
from PIL import Image
from pydantic import ValidationError

from app import create_app
from app.dms_service import document_path, register_generated_pdf
from app.extensions import db
from app.models import (
    AppSetting,
    AuditLog,
    DmsDocument,
    Playground,
    PlaygroundEquipment,
    PlaygroundEquipmentType,
    PlaygroundInspectionBlock,
    SafetyInspectionCategory,
    SafetyInspectionDefect,
    SafetyInspectionGroup,
    SafetyInspectionGroupTarget,
    SafetyInspectionJob,
    SafetyInspectionProtocol,
    SafetyInspectionSchedule,
    SafetyInspectionTemplate,
    User,
    WowiBuilding,
    WowiEconomicUnit,
    WowiUseUnit,
)
from app.photo_service import commission_photo_path, store_commission_photo_bytes
from machma_mcp.core.contract import Envelope
from machma_mcp.write.actions import ACTIONS, JOB, PDF, PLAN, SITE
from machma_mcp.write.service import Inspections, Rejected
from machma_mcp.write.web import batch_transaction
from machma_mcp.write.worker import Worker
from reporting_mcp.identity import Identity


class InspectionTests(TestCase):
    def setUp(self):
        fixtures.SafetyInspectionTimeTests.setUp(self)
        self.app.config.update(WTF_CSRF_ENABLED=True, SECRET_KEY="local-unit-test-key")
        identity = Identity(
            *(str(uuid4()) for _ in range(4)),
            resource="https://example.org/mcp",
            details=True,
            group_id=str(uuid4()),
            inspections=True,
        )
        self.service = Inspections(self.app, identity, allow_apply=True)
        with self.app.app_context():
            actor = db.session.get(User, self.manager_id)
            actor.entra_oid = identity.user_id
            for key, value in [("tenant_id", identity.tenant_id), ("allowed_group_id", identity.group_id)]:
                db.session.add(
                    AppSetting(
                        key="entra." + key, value_text=value, value_type="string", label="Test", group="Entra"
                    )
                )
            group = SafetyInspectionGroup.query.one()
            self.group_id = group.id
            self.schedule_id = group.schedule_id
            self.version_id = group.template.versions[0].id
            group.schedule.generation_day_of_month = 1
            group.fallback_user_id = self.craftsman_id
            group.targets.append(SafetyInspectionGroupTarget(object_type="economic_unit", object_erp_id=7))
            for key in [7, 8]:
                unit = WowiEconomicUnit(erp_id=key, id_num=str(key), name="WE " + str(key))
                building = WowiBuilding(
                    erp_id=key,
                    id_num="B" + str(key),
                    economic_unit=unit,
                    economic_unit_erp_id=key,
                    address="Testweg",
                )
                db.session.add(
                    WowiUseUnit(erp_id=key, id_num="W" + str(key), economic_unit=unit, building=building)
                )
            db.session.commit()

    def preview(self, action, fields=None, **ids):
        return self.service.run("card", {"action": action, "ids": ids, "fields": fields or {}})

    def apply(self, preview, decision="confirm"):
        payload = {k: preview["control"][k] for k in ("preview_id", "confirmation", "test_only")}
        return self.service.run("decide", {**payload, "decision": decision})

    def batch(self, *commands):
        return self.service.run("card", {"commands": list(commands)})

    def category(self, name):
        return {"action": "category_create", "fields": {"name": name}}

    def test_eight_categories_share_one_decision_and_audit_id(self):
        names = [f"Gruppe {i}" for i in range(1, 9)]
        preview = self.batch(*(self.category(name) for name in names))
        self.assertEqual(preview["control"]["count"], 8)
        self.assertEqual([row["Eingaben"]["name"] for row in preview["display"]["Vorschau"]], names)
        self.assertEqual(len(self.service.session.items), 1)
        with self.app.app_context():
            created = SafetyInspectionCategory.query.filter(SafetyInspectionCategory.name.in_(names))
            self.assertEqual(created.count(), 0)
        result = self.apply(preview)
        self.assertEqual(result["Anzahl"], 8)
        self.assertTrue(result["Speicherung"])
        with self.assertRaises(Rejected):
            self.apply(preview)
        with self.app.app_context():
            created = SafetyInspectionCategory.query.filter(SafetyInspectionCategory.name.in_(names))
            self.assertCountEqual([row.name for row in created], names)
            logs = AuditLog.query.filter_by(action="machma_mcp.inspection").all()
            self.assertEqual(len(logs), 8)
            self.assertEqual({row.entity_id for row in logs}, {preview["control"]["preview_id"]})
            self.assertEqual({row.actor_user_id for row in logs}, {self.manager_id})

    def equipment_commands(self, count=2):
        with self.app.app_context():
            site = Playground(name="Zielplatz", economic_unit_erp_id=7, created_by_user_id=self.manager_id)
            kind = PlaygroundEquipmentType(name="Wippe")
            db.session.add_all([site, kind])
            db.session.commit()
            return [
                {
                    "action": "equipment_create",
                    "ids": {"playground_id": site.id},
                    "fields": {
                        "identifier": f"W{i}",
                        "name": f"Wippe {i}",
                        "equipment_type_id": kind.id,
                        "status": "existing",
                        "inventory_recorded_on": "2026-01-01",
                        "requires_operational_inspection": False,
                        "change_reason": "Kopie",
                    },
                }
                for i in range(1, count + 1)
            ]

    def test_equipment_create_without_reason_requires_active_status(self):
        command = self.equipment_commands(1)[0]
        fields = command["fields"]
        del fields["change_reason"]
        with self.assertRaisesRegex(Rejected, "Grund"):
            self.batch(command)
        fields["status"] = "active"
        del fields["inventory_recorded_on"]
        result = self.apply(self.batch(command))
        self.assertTrue(result["Speicherung"], result)
        with self.app.app_context():
            device = PlaygroundEquipment.query.one()
            self.assertEqual(device.status, "active")
            self.assertIsNone(device.inventory_recorded_on)
            self.assertIsNone(device.active_from)
            self.assertIsNone(device.commissioning_reference)

    def test_equipment_activation_requires_only_status(self):
        command = self.equipment_commands(1)[0]
        self.apply(self.preview(command["action"], command["fields"], **command["ids"]))
        with self.app.app_context():
            device = PlaygroundEquipment.query.one()
            device_id = device.id
            recorded_on = device.inventory_recorded_on
            revision = device.revision
            inventory_revision = device.inventory_revision
        preview = self.preview(
            "equipment_edit", {"status": "active"}, equipment_id=device_id, **command["ids"]
        )
        result = self.apply(preview)
        self.assertTrue(result["Speicherung"], result)
        with self.app.app_context():
            device = PlaygroundEquipment.query.one()
            self.assertEqual(device.status, "active")
            self.assertEqual(device.inventory_recorded_on, recorded_on)
            self.assertEqual(device.revision, revision + 1)
            self.assertEqual(device.inventory_revision, inventory_revision)
            self.assertFalse(device.requires_operational_inspection)
            self.assertIsNone(device.installed_on)
            self.assertIsNone(device.active_from)
            self.assertIsNone(device.commissioning_reference)
        with self.assertRaisesRegex(Rejected, "Grund"):
            self.preview(
                "equipment_edit",
                {"status": "active", "name": "Umbenannt"},
                equipment_id=device_id,
                **command["ids"],
            )

    def test_batch_copies_equipment_to_one_playground(self):
        commands = self.equipment_commands(8)
        preview = self.batch(*commands)
        result = self.apply(preview)
        self.assertTrue(result["Speicherung"], result)
        self.assertEqual(result["Anzahl"], 8)
        with self.app.app_context():
            site = Playground.query.one()
            self.assertEqual((site.revision, site.site_revision), (9, 1))
            expected = [cmd["fields"]["identifier"] for cmd in commands]
            self.assertCountEqual([row.identifier for row in site.equipment], expected)
            self.assertTrue(all(not row.requires_operational_inspection for row in site.equipment))
            logs = AuditLog.query.filter_by(
                action="machma_mcp.inspection", entity_id=preview["control"]["preview_id"]
            )
            self.assertEqual(logs.count(), 8)

    def test_batch_rejects_inventory_change_since_preview(self):
        first, second, other = self.equipment_commands(3)
        preview = self.batch(first, second)
        self.apply(self.preview(other["action"], other["fields"], **other["ids"]))
        with patch("machma_mcp.write.service.dispatch") as dispatch:
            result = self.apply(preview)
            self.assertFalse(result["Speicherung"])
            self.assertIn("Zwischenzeitliche Änderung", result["Meldungen"][0])
            dispatch.assert_not_called()
        with self.app.app_context():
            self.assertEqual(PlaygroundEquipment.query.one().identifier, "W3")

    def test_batch_duplicate_equipment_identifier_rolls_back_inventory(self):
        first, second, third = self.equipment_commands(3)
        third["fields"]["identifier"] = first["fields"]["identifier"]
        result = self.apply(self.batch(first, second, third))
        self.assertFalse(result["Speicherung"])
        self.assertIn("Änderung 3 von 3", result["Meldungen"][0])
        with self.app.app_context():
            self.assertEqual(PlaygroundEquipment.query.count(), 0)
            self.assertEqual(Playground.query.one().revision, 1)
            self.assertEqual(AuditLog.query.count(), 0)

    def test_batch_equipment_does_not_refresh_a_playground_edit(self):
        first, second = self.equipment_commands()
        edit = {"action": "playground_edit", "ids": first["ids"], "fields": {"name": "Anderer Name"}}
        result = self.apply(self.batch(first, edit, second))
        self.assertFalse(result["Speicherung"])
        self.assertIn("Änderung 2 von 3", result["Meldungen"][0])
        self.assertIn("Zwischenzeitliche Änderung", result["Meldungen"][0])
        with self.app.app_context():
            self.assertEqual(Playground.query.one().name, "Zielplatz")
            self.assertEqual(PlaygroundEquipment.query.count(), 0)

    def test_batch_equipment_edits_still_check_each_device(self):
        self.assertTrue(self.apply(self.batch(*self.equipment_commands()))["Speicherung"])
        with self.app.app_context():
            first, second = PlaygroundEquipment.query.order_by(PlaygroundEquipment.id).all()
            first_id, second_id, site_id = first.id, second.id, first.playground_id

        def edit(device_id, location):
            return {
                "action": "equipment_edit",
                "ids": {"playground_id": site_id, "equipment_id": device_id},
                "fields": {"location": location, "change_reason": "Standort"},
            }

        result = self.apply(self.batch(edit(first_id, "Links"), edit(second_id, "Rechts")))
        self.assertTrue(result["Speicherung"], result)
        result = self.apply(self.batch(edit(first_id, "Vorne"), edit(first_id, "Hinten")))
        self.assertFalse(result["Speicherung"])
        self.assertIn("Zwischenzeitliche Änderung", result["Meldungen"][0])
        with self.app.app_context():
            self.assertEqual(db.session.get(PlaygroundEquipment, first_id).location, "Links")
            self.assertEqual(db.session.get(PlaygroundEquipment, second_id).location, "Rechts")
            self.assertEqual(Playground.query.one().revision, 5)

    def test_mixed_batch_with_web_validation_failure_rolls_back_every_action(self):
        schedule = {"action": "schedule_edit", "ids": {"schedule_id": self.schedule_id}, "fields": {"name": "Neu"}}
        preview = self.batch(schedule, self.category("Haus"), self.category(" HAUS "))
        result = self.apply(preview)
        self.assertFalse(result["Speicherung"])
        self.assertIn("Änderung 3 von 3", result["Meldungen"][0])
        with self.app.app_context():
            self.assertEqual(SafetyInspectionSchedule.query.one().name, "Monatlich")
            self.assertIsNone(SafetyInspectionCategory.query.filter_by(name="Haus").first())
            self.assertEqual(AuditLog.query.count(), 0)
        self.assertTrue(self.apply(self.batch(schedule, self.category("Haus")))["Speicherung"])
        with self.app.app_context():
            self.assertEqual(SafetyInspectionSchedule.query.one().name, "Neu")
            self.assertEqual(SafetyInspectionCategory.query.filter_by(name="Haus").count(), 1)

    def test_batch_preflight_rejects_stale_last_change_before_first_dispatch(self):
        preview = self.batch(
            self.category("A"),
            {"action": "schedule_edit", "ids": {"schedule_id": self.schedule_id}, "fields": {"name": "Neu"}},
        )
        with self.app.app_context():
            SafetyInspectionSchedule.query.one().name = "Anders"
            db.session.commit()
        with patch("machma_mcp.write.service.dispatch") as dispatch:
            result = self.apply(preview)
            self.assertFalse(result["Speicherung"])
            self.assertIn("Zwischenzeitliche", result["Meldungen"][0])
            dispatch.assert_not_called()
        with self.assertRaises(Rejected):
            self.apply(preview)

    def test_batch_validates_every_command_before_creating_a_card(self):
        first = self.category("A")
        for commands in (
            [], [first] * 101, [first, first], [first, {"action": "choices"}],
            [first, {"action": "schedule_edit"}], [first, {"action": "category_create"}],
            [first, {"action": "unknown"}], [first, {"commands": [first]}],
        ):
            with self.assertRaises((Rejected, ValidationError)):
                self.batch(*commands)
        with self.assertRaises(ValidationError):
            self.service.run("card", {**first, "commands": [first]})
        self.assertFalse(self.service.session.items)

    def test_batch_cancel_trial_and_expiry_do_not_dispatch(self):
        commands = [self.category("A"), self.category("B")]
        with patch("machma_mcp.write.service.dispatch") as dispatch:
            card = self.batch(*commands)
            self.assertFalse(self.apply(card, "cancel")["Speicherung"])
            with self.assertRaises(Rejected):
                self.apply(card)
            card = self.batch(*commands)
            with patch("machma_mcp.write.session.time.monotonic", return_value=10**14):
                with self.assertRaises(Rejected):
                    self.apply(card)
            self.service = Inspections(self.app, self.service.identity)
            self.assertTrue(self.apply(self.batch(*commands))["Testlauf"])
            dispatch.assert_not_called()

    def test_batch_rechecks_permissions_and_cannot_mix_cards(self):
        commands = [self.category("A"), self.category("B")]
        first = self.batch(*commands)
        second = self.batch(*reversed(commands))
        first["control"]["confirmation"] = second["control"]["confirmation"]
        with self.assertRaises(Rejected):
            self.apply(first)
        with self.app.app_context():
            actor = db.session.get(User, self.manager_id)
            actor.is_admin = False
            actor.can_review_safety_inspections = True
            db.session.commit()
        with self.assertRaises(Rejected):
            self.apply(second)
        with self.assertRaises(Rejected):
            self.batch({"action": "job_cancel", "ids": {"job_id": self.job_id}, "fields": {"reason": "A"}}, *commands)
        with self.app.app_context():
            self.assertEqual(AuditLog.query.count(), 0)

    def test_batch_rollback_removes_new_photo_copies(self):
        image = BytesIO()
        Image.new("RGB", (4, 4), "red").save(image, format="PNG")
        commission = SimpleNamespace(public_id=str(uuid4()))
        with self.app.app_context():
            g.isolated_inspection_storage = True
            with self.assertRaises(Rejected), batch_transaction():
                copy = store_commission_photo_bytes(commission, image.getvalue(), "Mangel.png")
                paths = [commission_photo_path(name) for name in (copy.storage_name, copy.thumbnail_storage_name)]
                self.assertTrue(all(path.is_file() for path in paths))
                raise Rejected("Abbruch")
            self.assertFalse(any(path.exists() for path in paths))

    def test_batch_rollback_removes_generated_protocol_and_dms_copy(self):
        with self.app.app_context():
            job = db.session.get(SafetyInspectionJob, self.job_id)
            job.status = "completed"
            db.session.commit()
        protocol = {"action": "protocol_create", "ids": {"job_id": self.job_id}}
        preview = self.batch(protocol, self.category("Haus"), self.category(" HAUS "))
        result = self.apply(preview)
        self.assertFalse(result["Speicherung"])
        self.assertIn("Änderung 3 von 3", result["Meldungen"][0])
        self.assertFalse(list(Path(self.app.instance_path).rglob("*.pdf")))
        with self.app.app_context():
            self.assertEqual(SafetyInspectionProtocol.query.count(), 0)
            self.assertEqual(DmsDocument.query.count(), 0)
        self.assertTrue(self.apply(self.batch(protocol, self.category("Haus")))["Speicherung"])
        self.assertEqual(len(list(Path(self.app.instance_path).rglob("*.pdf"))), 2)

    def test_trial_card_is_default_and_cannot_dispatch(self):
        self.service = Inspections(self.app, self.service.identity)
        preview = self.preview("category_create", {"name": "Probelauf"})
        self.assertTrue(preview["display"]["Testlauf"])
        self.assertTrue(preview["control"]["test_only"])
        with patch("machma_mcp.write.service.dispatch") as dispatch:
            result = self.apply(preview)
            self.assertFalse(result["Speicherung"])
            self.assertTrue(result["Testlauf"])
            dispatch.assert_not_called()
        with self.assertRaises(Rejected):
            self.apply(preview)
        with self.app.app_context():
            self.assertEqual(AuditLog.query.count(), 0)
            self.assertIsNone(SafetyInspectionCategory.query.filter_by(name="Probelauf").first())

    def test_cancel_and_wrong_mode_consume_the_card(self):
        with patch("machma_mcp.write.service.dispatch") as dispatch:
            preview = self.preview("category_create", {"name": "Abgebrochen"})
            self.assertEqual(self.apply(preview, "cancel")["Status"], "Abgebrochen")
            with self.assertRaises(Rejected):
                self.apply(preview)
            preview = self.preview("category_create", {"name": "Falscher Modus"})
            preview["control"]["test_only"] = True
            with self.assertRaises(Rejected):
                self.apply(preview)
            dispatch.assert_not_called()

    def test_large_preview_never_includes_approval_in_pages(self):
        name = "Test" * 7000
        preview = self.preview("category_create", {"name": name})
        page = preview["display"]
        parts = [page["JSON-Abschnitt"]]
        while page["offset"] is not None:
            page = self.service.run("page", {key: page[key] for key in ("result_id", "offset")})
            parts.append(page["JSON-Abschnitt"])
        self.assertGreater(len(parts), 1)
        display = "".join(parts)
        self.assertEqual(json.loads(display)["Vorschau"]["Eingaben"]["name"], name)
        self.assertNotIn(preview["control"]["preview_id"], display)
        self.assertNotIn("confirmation", display)

    def test_schedule_preview_commit_audit_and_replay(self):
        preview = self.preview("schedule_edit", {"name": "Neu"}, schedule_id=self.schedule_id)
        with self.app.app_context():
            self.assertEqual(SafetyInspectionSchedule.query.one().name, "Monatlich")
            self.assertEqual(AuditLog.query.count(), 0)
        self.assertTrue(self.apply(preview)["Speicherung"])
        with self.assertRaises(Rejected):
            self.apply(preview)
        with self.app.app_context():
            self.assertEqual(SafetyInspectionSchedule.query.one().name, "Neu")
            audit = AuditLog.query.filter_by(action="machma_mcp.inspection").one()
            self.assertEqual(audit.actor_user_id, self.manager_id)
            self.assertEqual(audit.entity_id, preview["control"]["preview_id"])

    def test_group_patch_keeps_existing_targets(self):
        preview = self.preview("group_edit", {"add_targets": [8]}, group_id=self.group_id)
        self.assertEqual(preview["display"]["Vorschau"]["Objekte"]["Danach"], 2)
        self.assertTrue(self.apply(preview)["Speicherung"])
        with self.app.app_context():
            group = SafetyInspectionGroup.query.one()
            self.assertEqual(sorted(t.object_erp_id for t in group.targets), [7, 8])
            self.assertTrue(group.active)
            self.assertEqual(group.fallback_user_id, self.craftsman_id)
        with self.assertRaises(Rejected):
            self.preview("group_edit", {"add_targets": [9]}, group_id=self.group_id)

    def test_concurrent_change_invalidates_preview(self):
        preview = self.preview("group_edit", {"name": "Anders"}, group_id=self.group_id)
        with self.app.app_context():
            group = SafetyInspectionGroup.query.one()
            group.targets.append(SafetyInspectionGroupTarget(object_type="economic_unit", object_erp_id=8))
            db.session.commit()
        with self.assertRaisesRegex(Rejected, "Zwischenzeitliche"):
            self.apply(preview)

    def test_permissions_are_rechecked(self):
        p = self.preview("job_assign", {"user_id": self.craftsman_id}, job_id=self.job_id)
        with self.app.app_context():
            actor = db.session.get(User, self.manager_id)
            actor.is_admin = False
            actor.can_review_safety_inspections = True
            db.session.commit()
        with self.assertRaises(Rejected):
            self.apply(p)
        with self.assertRaises(Rejected):
            self.preview("category_create", {"name": "Test"})
        actions = self.service.run("catalog", {})["Aktionen"]
        self.assertIn("job_cancel", actions)
        self.assertNotIn("job_assign", actions)
        self.assertTrue(
            self.apply(self.preview("job_cancel", {"reason": "Falsch"}, job_id=self.job_id))["Speicherung"]
        )

    def test_assignment_without_craftsman_id_checks_activity_again_on_confirmation(self):
        with self.app.app_context():
            inspector = User(email="inspector@example.invalid", display_name="Prüfdienst")
            db.session.add(inspector)
            db.session.commit()
            inspector_id = inspector.id
        choices = self.service.run("view", {"action": "choices"})
        self.assertIn({"id": inspector_id, "Name": "Prüfdienst"}, choices["Handwerker"])
        preview = self.preview("job_assign", {"user_id": inspector_id}, job_id=self.job_id)
        self.assertEqual(preview["display"]["Vorschau"]["Ziel"]["Prüfer"], "Prüfdienst")
        self.apply(preview)
        with self.app.app_context():
            self.assertEqual(db.session.get(SafetyInspectionJob, self.job_id).assigned_user_id, inspector_id)
        preview = self.preview("group_edit", {"fallback_user_id": inspector_id}, group_id=self.group_id)
        with self.app.app_context():
            db.session.get(User, inspector_id).is_active_flag = False
            db.session.commit()
        with self.assertRaisesRegex(Rejected, "nicht verfügbar"):
            self.apply(preview)
        with self.app.app_context():
            self.assertEqual(db.session.get(SafetyInspectionGroup, self.group_id).fallback_user_id, self.craftsman_id)

    def test_assignment_and_defect_review(self):
        self.apply(self.preview("job_assign", {"user_id": self.craftsman_id}, job_id=self.job_id))
        with self.app.app_context():
            job = db.session.get(SafetyInspectionJob, self.job_id)
            defect = SafetyInspectionDefect(
                job_id=job.id, result_id=job.results[0].id, severity="defect_info", description="Beispiel"
            )
            db.session.add(defect)
            db.session.commit()
            defect_id = defect.id
        view = self.service.run("view", {"action": "defect_commission", "ids": {"defect_id": defect_id}})
        self.assertEqual(view["Ziel"]["Mangel"]["Feststellung"], "Beispiel")
        self.assertEqual(view["Ziel"]["Beauftragung"]["Gebäude"][0]["Nummer"], "B7")
        with self.assertRaisesRegex(Rejected, "deaktiviert"):
            self.preview("defect_commission", defect_id=defect_id)
        with self.assertRaisesRegex(Rejected, "Wirtschaftseinheit"):
            self.preview("defect_commission", {"building_id": 300}, defect_id=defect_id)
        self.apply(self.preview("defect_dismiss", {"reason": "Doppelt"}, defect_id=defect_id))
        with self.app.app_context():
            self.assertEqual(SafetyInspectionDefect.query.one().status, "dismissed")
        self.apply(self.preview("defect_reopen", defect_id=defect_id))
        with self.app.app_context():
            self.assertEqual(SafetyInspectionDefect.query.one().status, "open")

    def test_account_and_group(self):
        with self.assertRaises(Rejected):
            Inspections(self.app, replace(self.service.identity, group_id=str(uuid4()))).run("catalog", {})
        with self.app.app_context():
            db.session.get(User, self.manager_id).is_active_flag = False
            db.session.commit()
        with self.assertRaises(Rejected):
            self.service.run("catalog", {})

    def test_invalid_confirmation_and_expiry(self):
        p = self.preview("category_create", {"name": "Test"})
        with self.assertRaises(Rejected):
            self.apply(dict(p, control=dict(p["control"], confirmation="Nicht erlaubt")))
        with self.assertRaises(Rejected):
            self.apply(p)
        p = self.preview("category_create", {"name": "Test"})
        with (
            patch("machma_mcp.write.session.time.monotonic", return_value=10**14),
            self.assertRaises(Rejected),
        ):
            self.apply(p)

    def test_closed_action_set_and_fields(self):
        registered = {spec.endpoint for spec in ACTIONS.values() if spec.mode in {"post", "write"}}
        routes = {
            r.endpoint
            for r in self.app.url_map.iter_rules()
            if r.endpoint.startswith((JOB, PDF, PLAN, SITE)) and "POST" in r.methods
        }
        web_only = {JOB + "acknowledge_not_present", SITE + "delete_inspections", PLAN + "run_inspections"}
        self.assertTrue(registered.isdisjoint(web_only))
        self.assertEqual(registered | web_only, routes)
        expected = {
            (rule.endpoint, tuple(sorted(rule.arguments)))
            for rule in self.app.url_map.iter_rules()
            if rule.endpoint in registered and "POST" in rule.methods
        }
        defined = set()
        for key, spec in ACTIONS.items():
            if spec.mode not in {"post", "write"}:
                continue
            parameters = set(spec.ids.split())
            if key == "template_edit":
                parameters.remove("version_id")
            elif key == "category_edit":
                parameters.remove("category_id")
            elif key == "template_export":
                parameters.add("file_format")
            defined.add((spec.endpoint, tuple(sorted(parameters))))
        self.assertEqual(defined, expected)
        self.assertEqual(set(self.service.run("catalog", {})["Aktionen"]), set(ACTIONS))
        for command in [
            {"action": "execute_sql"},
            {"action": "group_delete", "ids": {"group_id": True}},
            {"action": "job_cancel", "fields": {"user_id": 1}},
            {"action": "category_create", "fields": {"name": "A", "is_admin": True}},
            {"action": "category_create", "path": "/admin"},
            {"action": "schedule_edit", "ids": {"schedule_id": 1}, "fields": {"active": "false"}},
        ]:
            with self.assertRaises((Rejected, ValidationError)):
                self.service.run("card", command)
        with self.assertRaises(Rejected):
            self.preview(
                "template_edit", {"name": "X"}, template_id=self.template_id, version_id=self.version_id
            )

    def test_category_plan_and_version(self):
        self.apply(self.preview("category_create", {"name": "Haus"}))
        with self.app.app_context():
            category_id = SafetyInspectionCategory.query.filter_by(name="Haus").one().id
        self.apply(self.preview("template_create", {"name": "Vorlage", "category_id": category_id}))
        with self.app.app_context():
            template = SafetyInspectionTemplate.query.filter_by(name="Vorlage").one()
            ids = {"template_id": template.id, "version_id": template.versions[0].id}
        self.apply(self.preview("template_edit", {"items": [{"title": "Boden"}]}, **ids))
        self.apply(self.preview("template_publish", {"change_note": "Erste Fassung"}, **ids))
        with self.app.app_context():
            template = db.session.get(SafetyInspectionTemplate, ids["template_id"])
            self.assertEqual(template.versions[0].status, "published")
            self.assertEqual(template.versions[0].items[0].title, "Boden")

    def test_type_inspection_settings_support_partial_changes(self):
        self.apply(self.preview("type_create", {"name": "Wippe", "requires_operational_inspection": False}))
        with self.app.app_context():
            equipment_type = PlaygroundEquipmentType.query.one()
            type_id = equipment_type.id
            self.assertFalse(equipment_type.requires_operational_inspection)
            self.assertTrue(equipment_type.requires_visual_inspection)
        self.apply(self.preview("type_edit", {"requires_annual_inspection": False}, type_id=type_id))
        with self.app.app_context():
            equipment_type = PlaygroundEquipmentType.query.one()
            self.assertTrue(equipment_type.active)
            self.assertTrue(equipment_type.requires_visual_inspection)
            self.assertFalse(equipment_type.requires_operational_inspection)
            self.assertFalse(equipment_type.requires_annual_inspection)

    def test_playground_revisions(self):
        self.apply(
            self.preview(
                "playground_create",
                {"name": "Platz", "economic_unit_erp_id": 7, "change_reason": "Erfassung"},
            )
        )
        with self.app.app_context():
            playground_id = Playground.query.one().id
        self.apply(self.preview("playground_edit", {"name": "Platz 2"}, playground_id=playground_id))
        with self.app.app_context():
            self.assertEqual(Playground.query.one().name, "Platz 2")
        self.apply(self.preview("type_create", {"name": "Wippe"}))
        with self.app.app_context():
            equipment_type = PlaygroundEquipmentType.query.one().id
        self.apply(
            self.preview(
                "equipment_create",
                {
                    "identifier": "W1",
                    "equipment_type_id": equipment_type,
                    "name": "Wippe",
                    "requires_operational_inspection": False,
                    "change_reason": "Neu",
                },
                playground_id=playground_id,
            )
        )
        with self.app.app_context():
            equipment_id = PlaygroundEquipment.query.one().id
        self.apply(
            self.preview(
                "equipment_edit",
                {"name": "Kleine Wippe", "change_reason": "Umbenannt"},
                playground_id=playground_id,
                equipment_id=equipment_id,
            )
        )
        with self.app.app_context():
            self.assertEqual(PlaygroundEquipment.query.one().name, "Kleine Wippe")
            device = PlaygroundEquipment.query.one()
            self.assertTrue(device.requires_visual_inspection)
            self.assertFalse(device.requires_operational_inspection)
            self.assertTrue(device.requires_annual_inspection)
        self.apply(
            self.preview(
                "equipment_edit",
                {"requires_operational_inspection": True, "requires_annual_inspection": False, "change_reason": "Änderung"},
                playground_id=playground_id,
                equipment_id=equipment_id,
            )
        )
        with self.app.app_context():
            device = PlaygroundEquipment.query.one()
            self.assertTrue(device.requires_visual_inspection)
            self.assertTrue(device.requires_operational_inspection)
            self.assertFalse(device.requires_annual_inspection)

    def test_file_roundtrip(self):
        result = self.service.run(
            "view",
            {
                "action": "template_export",
                "ids": {"template_id": self.template_id, "version_id": self.version_id},
                "fields": {"file_format": "csv"},
            },
        )
        self.assertIn(b"Standsicherheit", base64.b64decode(result["content_base64"]))
        upload = {"filename": "test.csv", "content_base64": result["content_base64"]}
        handle = self.service.run("upload", upload)
        with self.assertRaises(Rejected):
            self.service.run("upload", {**upload, "upload_id": handle["upload_id"], "offset": 1})
        self.apply(self.preview("template_revision", template_id=self.template_id))
        with self.app.app_context():
            draft_id = next(
                v.id for v in SafetyInspectionTemplate.query.one().versions if v.status == "draft"
            )
        imported = self.service.run(
            "view",
            {
                "action": "template_import",
                "file_upload": handle["upload_id"],
                "ids": {"template_id": self.template_id, "version_id": draft_id},
            },
        )
        self.assertEqual(imported["Ergebnis"]["items"][0]["title"], "Standsicherheit")

    def test_icon_upload_and_removal(self):
        image = BytesIO()
        Image.new("RGB", (4, 4), "red").save(image, format="PNG")
        upload = self.service.run(
            "upload", {"filename": "rot.png", "content_base64": base64.b64encode(image.getvalue()).decode()}
        )
        command = {
            "action": "category_create",
            "fields": {"name": "Symbol"},
            "file_upload": upload["upload_id"],
        }
        self.apply(self.service.run("card", command))
        with self.app.app_context():
            category_id = SafetyInspectionCategory.query.filter_by(name="Symbol").one().id
        icon = {"action": "category_icon", "ids": {"category_id": category_id}}
        picture = self.service.run("view", icon)
        self.assertTrue(base64.b64decode(picture["content_base64"]).startswith(b"\x89PNG"))
        self.apply(self.preview("category_edit", {"remove_icon": True}, category_id=category_id))
        self.assertIn("Kein Symbol", self.service.run("view", icon)["Ergebnis"])

    def test_protocol_and_correction(self):
        with self.app.app_context():
            job = db.session.get(SafetyInspectionJob, self.job_id)
            job.status = "completed"
            db.session.commit()
        self.apply(self.preview("protocol_create", job_id=self.job_id))
        self.apply(self.preview("protocol_create", {"correction_reason": "Ergänzung"}, job_id=self.job_id))
        with self.app.app_context():
            protocol = SafetyInspectionProtocol.query.filter_by(version_number=2).one()
            ids = {"job_id": self.job_id, "protocol_id": protocol.id}
            self.assertEqual(
                Path(protocol.document_filename).parts[:2], ("safety_inspection_protocols", "machma")
            )
            copies = DmsDocument.query.filter_by(entity_type="safety_protocol").all()
            self.assertEqual(len(copies), 2)
            for copy in copies:
                self.assertEqual(
                    Path(copy.storage_name).parts[:3], ("dms_documents", "safety_protocols", copy.id)
                )
                self.assertTrue(document_path(copy).read_bytes().startswith(b"%PDF-"))
        download = self.service.run("view", {"action": "protocol_pdf", "ids": ids})
        self.assertTrue(base64.b64decode(download["content_base64"]).startswith(b"%PDF"))
        with patch("app.dms_service.retry_latest_document") as archive:
            self.assertTrue(self.apply(self.preview("protocol_archive", **ids))["Speicherung"])
            archive.assert_called_once_with("safety_protocol", ids["protocol_id"])

    def test_existing_web_storage_and_rollback(self):
        self.service.run("catalog", {})
        with self.app.test_request_context():
            document = register_generated_pdf(
                "safety_protocol_building", "safety_protocol", 150, "Pruefung.pdf", b"%PDF-1.4", {}
            )
            path = document_path(document)
            self.assertEqual(
                Path(document.storage_name).parts, ("dms_documents", document.id, "Pruefung.pdf")
            )
            db.session.rollback()
            self.assertFalse(path.exists())

    def test_isolated_commission_photos(self):
        image = BytesIO()
        Image.new("RGB", (4, 4), "red").save(image, format="PNG")
        commission = SimpleNamespace(public_id=str(uuid4()))
        with self.app.app_context():
            g.isolated_inspection_storage = True
            copy = store_commission_photo_bytes(commission, image.getvalue(), "Mangel.png")
        with self.app.app_context():
            for name in (copy.storage_name, copy.thumbnail_storage_name):
                self.assertEqual(Path(name).parts[:2], ("safety_commissions", commission.public_id))
                self.assertTrue(commission_photo_path(name).is_file())
            web = store_commission_photo_bytes(commission, image.getvalue(), "Mangel.png")
            self.assertEqual(Path(web.storage_name).parts[0], commission.public_id)

    def test_component_publication_refreshes_playground_after_approval(self):
        with self.app.app_context():
            template = SafetyInspectionTemplate.query.one()
            template.usage = "component"
            site = Playground(name="Spielplatz", economic_unit_erp_id=7, created_by_user_id=self.manager_id)
            db.session.add(site)
            db.session.commit()
            site_id = site.id
        self.apply(self.preview("play_plan_create", {
            "name": "Sichtkontrolle", "template_id": self.template_id, "schedule_id": self.schedule_id,
            "inspection_kind": "visual", "fallback_user_id": self.craftsman_id,
        }, playground_id=site_id))
        self.apply(self.preview("template_revision", template_id=self.template_id))
        with self.app.app_context():
            template = SafetyInspectionTemplate.query.one()
            version = next(item for item in template.versions if item.status == "draft")
            version.items[0].title = "Prüfvorgabe über MachMa!"
            db.session.commit()
            version_id = version.id
        card = self.preview("template_publish", template_id=self.template_id, version_id=version_id)
        self.assertIn("Spielplatzprüfungen", card["display"]["Vorschau"]["Ziel"])
        with self.app.app_context():
            self.assertEqual(SafetyInspectionJob.query.filter_by(playground_id=site_id).first().scope_version, 1)
        self.assertTrue(self.apply(card)["Speicherung"])
        with self.app.app_context():
            job = SafetyInspectionJob.query.filter_by(playground_id=site_id).first()
            self.assertEqual(job.scope_version, 2)
            self.assertEqual(job.results[0].item_title, "Prüfvorgabe über MachMa!")
            self.assertEqual(db.session.get(SafetyInspectionJob, self.job_id).template_version_id, self.version_id)

    def test_block_changes_and_labels(self):
        with self.app.app_context():
            SafetyInspectionTemplate.query.one().usage = "component"
            db.session.commit()
        self.apply(self.preview("inspection_labels", {"annual": "Jahresprüfung"}))
        self.apply(
            self.preview(
                "block_create",
                {
                    "placement": "before",
                    "position_index": 1,
                    "inspection_kind": "visual",
                    "template_id": self.template_id,
                    "target": "all",
                },
            )
        )
        with self.app.app_context():
            block_id = PlaygroundInspectionBlock.query.one().id
        self.apply(self.preview("block_edit", {"placement": "after"}, block_id=block_id))
        with self.app.app_context():
            self.assertEqual(PlaygroundInspectionBlock.query.one().placement, "after")
        self.apply(self.preview("block_remove", block_id=block_id))
        with self.app.app_context():
            self.assertEqual(PlaygroundInspectionBlock.query.count(), 0)

    def test_worker_rechecks_scope(self):
        worker = Worker(self.service, 1)
        message = Envelope(method="catalog", token="test", payload={}).model_dump_json()
        with patch.object(worker.verifier, "verify_token") as verify:
            verify.return_value.scopes = self.service.identity.scopes
            with self.assertRaises(Rejected):
                asyncio.run(worker.process(message))

    def test_large_results_and_actor_isolation(self):
        store = self.service.session
        page = store.deliver(("a",), {"Wert": "Ö" * 25000})
        with self.assertRaises(Rejected):
            store.page(("b",), page["result_id"], page["offset"])
        next_page = store.page(("a",), page["result_id"], page["offset"])
        self.assertIn("Ö", next_page["JSON-Abschnitt"])
        self.assertGreater(next_page["offset"], page["offset"])

    def test_worker_rejects_non_production_config_before_database_access(self):
        with (
            patch("app.Flask", return_value=self.app),
            patch("app.db.init_app") as connect,
            self.assertRaises(RuntimeError),
        ):
            create_app(require_wattnu=True)
        connect.assert_not_called()

    def test_group_create_generate_and_protected_delete(self):
        self.apply(
            self.preview(
                "group_create",
                {
                    "name": "Beispiel",
                    "template_id": self.template_id,
                    "schedule_id": self.schedule_id,
                    "object_level": "building",
                    "target_ids": [7, 8],
                    "fallback_user_id": self.craftsman_id,
                },
            )
        )
        with self.app.app_context():
            group_id = SafetyInspectionGroup.query.filter_by(name="Beispiel").one().id
        self.apply(self.preview("group_generate", group_id=group_id))
        self.apply(self.preview("group_reset", group_id=group_id))
        self.apply(self.preview("group_delete", group_id=group_id))
        with self.assertRaises(Rejected):
            self.apply(self.preview("group_delete", group_id=self.group_id))
        with self.app.app_context():
            self.assertEqual(SafetyInspectionGroup.query.one().id, self.group_id)

    def test_choices_candidates_and_import(self):
        choices = self.service.run("view", {"action": "choices"})
        self.assertIn(self.craftsman_id, [user["id"] for user in choices["Handwerker"]])
        report = self.service.run("view", {"action": "report"})
        self.assertTrue(report["Dateiname"].endswith(".xlsx"))
        upload = self.service.run(
            "upload",
            {
                "filename": "test.csv",
                "content_base64": base64.b64encode(b"Objekttyp;IdNum\nWirtschaftseinheit;7").decode(),
            },
        )
        result = self.service.run(
            "view",
            {
                "action": "surcharge_import",
                "file_upload": upload["upload_id"],
                "ids": {"template_id": self.template_id},
                "fields": {"default_minutes": 5},
            },
        )
        self.assertEqual(result["Importvorschau"]["items"][0]["minutes"], 5)
        for action in ("surcharge_save", "surcharge_delete"):
            fields = {"target": ["economic_unit:7"]}
            if action == "surcharge_save":
                fields["minutes"] = [5]
            self.apply(self.preview(action, fields, template_id=self.template_id))
        self.assertIn(
            "Ergebnis",
            self.service.run(
                "view",
                {
                    "action": "candidates",
                    "fields": {"object_level": "building"},
                },
            ),
        )

    def test_mixed_bulk_and_single_edits(self):
        self.apply(
            self.preview(
                "template_bulk",
                {
                    "template_ids": [self.template_id],
                    "requires_duration": True,
                    "minutes_by_template": {str(self.template_id): 42},
                },
            )
        )
        self.apply(
            self.preview("template_time", {"time_allowance_minutes": 32}, template_id=self.template_id)
        )
        self.apply(
            self.preview("template_not_present", {"allow_not_present": "no"}, template_id=self.template_id)
        )
        with self.app.app_context():
            template = SafetyInspectionTemplate.query.one()
            self.assertEqual(template.time_allowance_minutes, 32)
            self.assertTrue(template.requires_duration)
            self.assertFalse(template.allow_not_present)

    def test_bulk_playground_card_and_changed_selection(self):
        with self.app.app_context():
            SafetyInspectionTemplate.query.one().usage = "component"
            site = Playground(name="Spielplatz", economic_unit_erp_id=7, created_by_user_id=self.manager_id)
            db.session.add(site)
            db.session.commit()
            site_id = site.id
        plan = dict(
            first_period_start=date.today().isoformat(),
            schedule_id=self.schedule_id,
            template_id=self.template_id,
            fallback_user_id=self.craftsman_id,
        )
        fields = {"scope": "all", "plans": {"visual": plan, "annual": dict(plan, automatic_archive=False)}}
        command = {"action": "play_plan_bulk", "fields": fields}
        view = self.service.run("view", command)
        self.assertEqual(view["Ziel"]["Sammelanlage"]["Neue Prüfpläne"], 2)
        card = self.preview("play_plan_bulk", fields)
        with self.app.app_context():
            self.assertEqual(SafetyInspectionGroup.query.filter_by(playground_id=site_id).count(), 0)
            db.session.add(Playground(name="Neu", economic_unit_erp_id=8, created_by_user_id=self.manager_id))
            db.session.commit()
        with self.assertRaisesRegex(Rejected, "Zwischenzeitliche"):
            self.apply(card)
        fields.update(scope="selected", playground_ids=[site_id])
        card = self.preview("play_plan_bulk", fields)
        self.assertTrue(self.apply(card)["Speicherung"])
        with self.assertRaises(Rejected):
            self.apply(card)
        with self.app.app_context():
            plans = {p.inspection_kind: p for p in SafetyInspectionGroup.query.filter_by(playground_id=site_id)}
            self.assertTrue(plans["visual"].automatic_archive)
            self.assertFalse(plans["annual"].automatic_archive)
            self.assertEqual(SafetyInspectionGroup.query.count(), 3)
            self.assertGreater(SafetyInspectionJob.query.filter_by(playground_id=site_id).count(), 0)
            self.assertEqual(AuditLog.query.filter_by(action="machma_mcp.inspection").count(), 1)
        with self.assertRaisesRegex(Rejected, "Keine neuen"):
            self.preview("play_plan_bulk", fields)
        for invalid in ({"schedule_id": True}, {"active": False}, {"first_period_start": "heute"},
                        {"automatic_archive": "false"}, {"fallback_user_id": -1}):
            with self.assertRaises(Rejected):
                self.preview("play_plan_bulk", dict(fields, plans={"annual": {**plan, **invalid}}))

    def test_rebuild_uses_the_native_preview_and_never_uses_user_tokens(self):
        with self.assertRaises(Rejected):
            self.preview("playgrounds_rebuild", {"preview_token": "extern", "reason": "A"})
        with self.assertRaisesRegex(Rejected, "keine offenen"):
            self.preview("playgrounds_rebuild", {"reason": "Test"})
        self.apply(
            self.preview(
                "playground_create",
                {"name": "Platz", "economic_unit_erp_id": 7, "change_reason": "Erfassung"},
            )
        )
        with self.app.app_context():
            playground_id = Playground.query.one().id
            SafetyInspectionTemplate.query.one().usage = "component"
            db.session.commit()
        self.apply(
            self.preview(
                "play_plan_create",
                {
                    "name": "Sichtkontrolle",
                    "template_id": self.template_id,
                    "schedule_id": self.schedule_id,
                    "inspection_kind": "visual",
                    "fallback_user_id": self.craftsman_id,
                },
                playground_id=playground_id,
            )
        )
        preview = self.preview("playgrounds_rebuild", {"reason": "Test"})
        self.assertGreater(preview["display"]["Vorschau"]["Ziel"]["Neuerstellung"]["job_count"], 0)
        fields = {"scope": "all", "inspector_id": self.craftsman_id, "include_open_jobs": True}
        assignment = self.preview("playground_assign", fields)
        self.assertTrue(
            assignment["display"]["Vorschau"]["Ziel"]["Offene Aufträge (begonnene bleiben erhalten)"]
        )
        self.assertTrue(self.apply(preview)["Speicherung"])
        with self.assertRaisesRegex(Rejected, "Zwischenzeitliche"):
            self.apply(assignment)
        self.assertTrue(self.apply(self.preview("playground_assign", fields))["Speicherung"])
