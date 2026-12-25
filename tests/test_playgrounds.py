from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

from flask import Flask, g
from flask_jwt_extended import create_access_token
from pypdf import PdfReader
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError

from app import create_app
from app.extensions import db
from app.models import (
    AuditLog,
    BlacklistEntry,
    MobileSyncReport,
    Playground,
    PlaygroundEquipment,
    PlaygroundEquipmentProfile,
    PlaygroundEquipmentType,
    SafetyInspectionGroup,
    SafetyInspectionJob,
    SafetyInspectionResult,
    SafetyInspectionSchedule,
    SafetyInspectionTemplateItem,
    User,
    WowiEconomicUnit,
)
from app.playground_service import (
    generate_playground_inspections,
    lock_playground_scope,
    record_playground_change,
)
from app.safety_inspection_document import create_safety_inspection_protocol
from app.safety_inspection_service import (
    create_safety_inspection_template,
    generate_safety_inspection_jobs,
)


class PlaygroundTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        database_url = getattr(self, "database_url", None)
        if database_url:
            if not (make_url(database_url).database or "").startswith("datlaeuft_test_"):
                raise ValueError("Für diese Tests ist eine eigene Testdatenbank erforderlich.")
            Path(directory.name, "config.py").write_text(
                "SQLALCHEMY_DATABASE_URI = " + repr(database_url), encoding="utf-8"
            )
        application = Flask(
            "app", instance_path=directory.name, instance_relative_config=True
        )
        with (
            patch("app.Flask", return_value=application),
            patch("app.configure_logging"),
        ):
            self.app = create_app()
        self.app.config.update(
            TESTING=True,
            WTF_CSRF_ENABLED=False,
            JWT_SECRET_KEY="playground-tests-at-least-thirty-two-bytes",
        )
        self.context = self.app.app_context()
        self.context.push()
        self.addCleanup(self.context.pop)
        self.addCleanup(db.session.remove)
        if database_url:
            with db.engine.begin() as connection:
                connection.execute(text("SET FOREIGN_KEY_CHECKS=0"))
                try:
                    db.metadata.drop_all(connection)
                finally:
                    connection.execute(text("SET FOREIGN_KEY_CHECKS=1"))
        db.create_all()
        self.today = date.today()
        self.manager = User(
            email="manager@example.invalid",
            display_name="Verwaltung",
            is_admin=True,
            craftsman_erp_id=17,
        )
        self.reader = User(
            email="reader@example.invalid",
            display_name="Leser",
            can_review_safety_inspections=True,
        )
        self.unit = WowiEconomicUnit(
            erp_id=7001, id_num="WE-Test", name="Testanlage", active=True
        )
        db.session.add_all([self.manager, self.reader, self.unit])
        db.session.flush()
        self.playground = Playground(
            name="Testspielplatz",
            economic_unit_erp_id=self.unit.erp_id,
            created_by_user_id=self.manager.id,
        )
        self.equipment_type = PlaygroundEquipmentType(name="Testgerät")
        self.base = self.component("Flächenkontrolle", "Umfeld prüfen")
        self.device = self.component("Gerätekontrolle", "Verbindungen prüfen")
        db.session.add_all([self.playground, self.equipment_type])
        db.session.flush()
        db.session.add(
            PlaygroundEquipmentProfile(
                equipment_type=self.equipment_type,
                inspection_kind="visual",
                template=self.device,
            )
        )
        self.group = SafetyInspectionGroup(
            name="Test-Sichtkontrolle",
            playground=self.playground,
            inspection_kind="visual",
            object_level="playground",
            template=self.base,
            fallback_user=self.manager,
            created_by=self.manager,
            first_period_start=self.today,
            schedule=SafetyInspectionSchedule(
                name="Test-Wochenplan",
                frequency="weekly",
                interval_value=1,
                generation_mode="lead_days",
                generation_lead_days=0,
                created_by=self.manager,
            ),
        )
        db.session.add(self.group)
        db.session.commit()
        self.client = self.app.test_client()

    def component(self, name, title):
        template, version = create_safety_inspection_template(
            name, None, None, self.manager
        )
        template.usage = "component"
        version.status = "published"
        version.items.append(
            SafetyInspectionTemplateItem(title=title, position_index=0)
        )
        db.session.flush()
        return template

    def equipment(self, identifier, **fields):
        item = PlaygroundEquipment(
            playground=self.playground,
            equipment_type=self.equipment_type,
            identifier=identifier,
            name="Gerät " + identifier,
            status="active",
            installed_on=self.today,
            active_from=self.today,
            commissioning_reference="Dokumentierte Testabnahme",
            **fields,
        )
        db.session.add(item)
        db.session.flush()
        return item

    def generate(self):
        result = generate_playground_inspections(self.today)
        self.assertEqual(result["errors"], 0, self.group.last_generation_error)
        db.session.flush()
        return SafetyInspectionJob.query.filter_by(
            group_id=self.group.id, scope_key="regular"
        ).one()

    def auth(self, user=None):
        return {
            "Authorization": "Bearer "
            + create_access_token(identity=str((user or self.manager).id)),
            "X-WattNu-Playgrounds": "1",
        }

    def web(self, user=None):
        g.pop("_login_user", None)
        client = self.app.test_client()
        with client.session_transaction() as session:
            session["_user_id"] = str((user or self.manager).id)
            session["_fresh"] = True
        return client

    def test_multiple_identical_devices_keep_separate_results_and_generation_is_idempotent(
        self,
    ):
        first, second = self.equipment("A"), self.equipment("B")
        job = self.generate()
        self.assertEqual(len(job.results), 3)
        self.assertEqual(
            {value.equipment_id for value in job.results}, {None, first.id, second.id}
        )
        self.assertEqual(len({value.item_key for value in job.results}), 3)
        self.generate()
        self.assertEqual(SafetyInspectionJob.query.count(), 1)
        self.assertEqual(SafetyInspectionResult.query.count(), 3)
        self.assertIsNone(job.object_erp_id)

    def test_not_present_rules_follow_each_component_and_its_overrides(self):
        self.equipment("A")
        self.base.allow_not_present = False
        self.device.versions[0].items.append(
            SafetyInspectionTemplateItem(title="Befestigung", position_index=1, allow_not_present=False)
        )
        job = self.generate()
        self.assertEqual(
            {result.item_title: result.allow_not_present for result in job.results},
            {"Umfeld prüfen": False, "Verbindungen prüfen": True, "Befestigung": False},
        )

    def test_empty_playground_still_has_general_checks(self):
        self.assertEqual(len(self.generate().results), 1)

    def test_untouched_job_grows_without_replacing_existing_results(self):
        self.equipment("A")
        job = self.generate()
        original = [value.id for value in job.results]
        second = self.equipment("B")
        record_playground_change(
            self.playground, self.manager, "Neues Testgerät", second
        )
        self.assertEqual([value.id for value in job.results[:2]], original)
        self.assertEqual(len(job.results), 3)
        self.assertEqual(job.scope_version, 2)
        self.assertEqual(len(job.supplements), 0)

    def test_offline_preparation_freezes_scope_and_new_device_creates_one_supplement(
        self,
    ):
        self.equipment("A")
        job = self.generate()
        db.session.commit()
        original = deepcopy(job.scope_data)
        response = self.client.post(
            "/api/safety-inspections/offline-details",
            json={"ids": [job.id]},
            headers=self.auth(),
        )
        self.assertEqual(response.status_code, 200, response.json)
        self.assertEqual(response.json["items"][0]["playground"]["scope_version"], 1)
        self.assertIsNotNone(job.scope_locked_at)
        second = self.equipment("B")
        record_playground_change(self.playground, self.manager, "Neue Schaukel", second)
        db.session.flush()
        self.assertEqual(job.scope_data, original)
        self.assertEqual(len(job.supplements), 1)
        supplement = job.supplements[0]
        self.assertEqual(
            {value.equipment_id for value in supplement.results}, {None, second.id}
        )
        self.generate()
        self.assertEqual(len(job.supplements), 1)
        payload = self.client.get(
            f"/api/safety-inspections/{job.id}", headers=self.auth()
        ).json["item"]
        self.assertTrue(payload["playground"]["has_pending_supplements"])

    def test_offline_details_roll_back_and_retry_a_record_change(self):
        job = self.generate()
        db.session.commit()
        job_id = job.id
        attempts = 0

        def prepare(item):
            nonlocal attempts
            attempts += 1
            self.assertIsNone(item.scope_locked_at)
            lock_playground_scope(item)
            if attempts == 1:
                db.session.flush()
                raise OperationalError("UPDATE", {}, Exception(1020, "Testkonflikt"))

        with (
            patch("app.safety_inspection_api.lock_playground_scope", side_effect=prepare),
            self.assertLogs(self.app.logger, level="WARNING") as logs,
        ):
            response = self.client.post(
                "/api/safety-inspections/offline-details",
                json={"ids": [job_id, job_id, job_id + 1]}, headers=self.auth(),
            )
        self.assertEqual(response.status_code, 200, response.json)
        self.assertEqual(attempts, 2)
        self.assertEqual([item["id"] for item in response.json["items"]], [job_id])
        self.assertEqual(response.json["unavailable_ids"], [job_id + 1])
        self.assertIsNotNone(job.scope_locked_at)
        self.assertEqual(AuditLog.query.filter_by(action="playground.inspection_scope_prepared").count(), 1)
        self.assertEqual([record.levelname for record in logs.records], ["WARNING"])
        self.assertIn("1020", logs.output[0])
        self.assertIsNone(logs.records[0].exc_info)
        self.assertNotIn("message", response.json)
        self.assertEqual(MobileSyncReport.query.count(), 0)
        self.assertNotIn("Datenbankkonflikt 1020", self.web().get("/admin/sync-health").get_data(as_text=True))

    def test_offline_details_return_completed_job_silently_after_three_conflicts(self):
        job = self.generate()
        job.results[0].state = "no_defect"
        job.status = "completed"
        db.session.commit()
        error = OperationalError("SELECT ... FOR UPDATE", {}, Exception(1020, "Testkonflikt"))
        with (
            patch.object(db.Query, "with_for_update", side_effect=error) as query,
            self.assertLogs(self.app.logger, level="WARNING") as logs,
        ):
            response = self.client.post(
                "/api/safety-inspections/offline-details", json={"ids": [job.id]}, headers=self.auth()
            )
        self.assertEqual(query.call_count, 3)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(set(response.json), {"items", "unavailable_ids"})
        self.assertEqual(response.json["unavailable_ids"], [])
        self.assertEqual(response.json["items"][0]["status"], "completed")
        self.assertEqual(response.json["items"][0]["results"][0]["state"], "no_defect")
        self.assertIsNone(job.scope_locked_at)
        self.assertEqual([record.levelname for record in logs.records], ["WARNING"] * 3)
        self.assertEqual(MobileSyncReport.query.count(), 0)

    def test_offline_details_fallback_protects_unprepared_playground_scope(self):
        job = self.generate()
        db.session.commit()
        error = OperationalError("SELECT ... FOR UPDATE", {}, Exception(1020, "Testkonflikt"))
        with (
            patch.object(db.Query, "with_for_update", side_effect=error),
            self.assertLogs(self.app.logger, level="WARNING"),
        ):
            response = self.client.post(
                "/api/safety-inspections/offline-details", json={"ids": [job.id]}, headers=self.auth()
            )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json["items"][0]["can_edit"])
        self.assertIsNone(job.scope_locked_at)
        report = MobileSyncReport.query.one()
        self.assertEqual(report.user_id, self.manager.id)
        self.assertEqual(report.entries[0]["entity_id"], job.id)
        page = self.web().get("/admin/sync-health")
        self.assertEqual(page.status_code, 200)
        self.assertIn("Datenbankkonflikt 1020", page.get_data(as_text=True))
        self.assertIn("Backend · Stand", page.get_data(as_text=True))
        self.assertEqual(self.web(self.reader).get("/admin/sync-health").status_code, 403)
        response = self.client.post(
            "/api/safety-inspections/offline-details", json={"ids": [job.id]}, headers=self.auth()
        )
        self.assertTrue(response.json["items"][0]["can_edit"])
        self.assertIsNotNone(job.scope_locked_at)
        self.assertEqual(MobileSyncReport.query.count(), 0)
        self.assertNotIn("Datenbankkonflikt 1020", self.web().get("/admin/sync-health").get_data(as_text=True))
        with (
            patch.object(db.Query, "with_for_update", side_effect=error),
            self.assertLogs(self.app.logger, level="WARNING"),
        ):
            response = self.client.post(
                "/api/safety-inspections/offline-details", json={"ids": [job.id]}, headers=self.auth()
            )
        self.assertTrue(response.json["items"][0]["can_edit"])
        self.assertEqual(AuditLog.query.filter_by(action="playground.inspection_scope_prepared").count(), 1)
        self.assertEqual(MobileSyncReport.query.count(), 0)

    def test_offline_details_recheck_visibility_after_conflict(self):
        job = self.generate()
        db.session.commit()
        error = OperationalError("SELECT ... FOR UPDATE", {}, Exception(1020, "Testkonflikt"))
        with (
            patch(
                "app.safety_inspection_api.viewable_safety_inspection_user_ids",
                side_effect=[None, set(), set(), set()],
            ),
            patch.object(db.Query, "with_for_update", side_effect=error),
            self.assertLogs(self.app.logger, level="WARNING"),
        ):
            response = self.client.post(
                "/api/safety-inspections/offline-details", json={"ids": [job.id]}, headers=self.auth()
            )
        self.assertEqual(response.json, {"items": [], "unavailable_ids": [job.id]})
        self.assertIsNone(job.scope_locked_at)

    def test_offline_details_do_not_retry_other_database_errors(self):
        job = self.generate()
        db.session.commit()
        error = OperationalError("SELECT ... FOR UPDATE", {}, Exception(1054, "Unbekannte Spalte"))
        with (
            patch.object(db.Query, "all", side_effect=error) as query,
            self.assertRaises(OperationalError) as caught,
        ):
            self.client.post(
                "/api/safety-inspections/offline-details", json={"ids": [job.id]}, headers=self.auth()
            )
        self.assertIs(caught.exception, error)
        self.assertEqual(query.call_count, 1)

    def test_supplement_accepts_its_own_time_without_suggesting_the_main_allowance_twice(self):
        self.base.time_allowance_minutes = 35
        job = self.generate()
        db.session.commit()
        details = self.client.post(
            "/api/safety-inspections/offline-details", json={"ids": [job.id]}, headers=self.auth()
        )
        self.assertEqual(details.json["items"][0]["suggested_duration_minutes"], 35)
        device = self.equipment("A")
        record_playground_change(self.playground, self.manager, "Neues Gerät", device)
        db.session.flush()
        supplement = job.supplements[0]
        for result in supplement.results:
            result.state = "no_defect"
        db.session.commit()
        path = f"/api/safety-inspections/{supplement.id}"
        item = self.client.get(path, headers=self.auth()).json["item"]
        self.assertIsNone(item["suggested_duration_minutes"])
        response = self.client.post(
            path + "/complete",
            json={"scope_version": supplement.scope_version, "duration_minutes": 8},
            headers=self.auth(),
        )
        self.assertEqual(response.status_code, 200, response.json)
        self.assertEqual(supplement.time_entry.minutes, 8)
        self.assertIsNone(job.time_entry)

    def test_protocol_shows_berlin_time_across_midnight_and_dst_change(self):
        job = self.generate()
        job.results[0].state = "no_defect"
        job.results[0].checked_at = datetime(2026, 3, 28, 23, 55)
        job.status = "completed"
        job.completed_at = datetime(2026, 3, 29, 1, 5, tzinfo=timezone.utc)
        job.completed_by = self.manager

        protocol = create_safety_inspection_protocol(job, self.manager)
        pdf = PdfReader(Path(self.app.instance_path, protocol.document_filename))
        text = " ".join(page.extract_text() for page in pdf.pages)
        self.assertIn("29.03.2026 00:55", text)
        self.assertIn("29.03.2026 03:05", text)

    def test_closed_job_and_protocol_survive_inventory_change(self):
        self.equipment("A")
        job = self.generate()
        for result in job.results:
            result.state = "no_defect"
        db.session.commit()
        response = self.client.post(
            f"/api/safety-inspections/{job.id}/complete",
            json={"scope_version": 1},
            headers=self.auth(),
        )
        self.assertEqual(response.status_code, 200, response.json)
        original = deepcopy(job.scope_data)
        protocol = job.protocols[0]
        digest = protocol.document_sha256
        second = self.equipment("B")
        record_playground_change(
            self.playground, self.manager, "Neues Testgerät", second
        )
        self.assertEqual(job.status, "completed")
        self.assertEqual(job.scope_data, original)
        self.assertEqual(job.protocols[0].document_sha256, digest)
        self.assertEqual(len(job.supplements), 1)

    def test_status_alone_activates_a_planned_device_for_inspection(self):
        from app.models import AuditLog

        device = PlaygroundEquipment(
            playground=self.playground,
            equipment_type=self.equipment_type,
            identifier="A",
            name="Wippe",
            status="planned",
            location="Am Eingang",
            requires_annual_inspection=False,
        )
        db.session.add(device)
        job = self.generate()
        db.session.commit()
        self.assertEqual(len(job.results), 1)
        response = self.web().post(
            f"/admin/safety-inspections/playgrounds/{self.playground.id}/equipment/{device.id}",
            data={"revision": str(device.revision), "status": "active"},
        )
        self.assertEqual(response.status_code, 302, response.data)
        self.assertEqual(device.status, "active")
        self.assertEqual(device.location, "Am Eingang")
        self.assertFalse(device.requires_annual_inspection)
        self.assertIsNone(device.installed_on)
        self.assertIsNone(device.active_from)
        self.assertIsNone(device.inventory_recorded_on)
        self.assertIsNone(device.commissioning_reference)
        self.assertEqual(job.results[1].equipment_id, device.id)
        entry = AuditLog.query.filter_by(action="playground.inventory_changed").one()
        self.assertEqual(entry.metadata_json["reason"], "Status auf „In Betrieb“ gesetzt.")

    def test_active_device_can_be_created_with_only_its_basic_details(self):
        response = self.web().post(
            f"/admin/safety-inspections/playgrounds/{self.playground.id}/equipment/new",
            data={
                "identifier": "A",
                "name": "Wippe",
                "equipment_type_id": str(self.equipment_type.id),
                "status": "active",
            },
        )
        self.assertEqual(response.status_code, 302, response.data)
        device = PlaygroundEquipment.query.one()
        self.assertEqual(device.status, "active")
        self.assertIsNone(device.active_from)
        self.assertIsNone(device.installed_on)
        self.assertIsNone(device.commissioning_reference)
        self.assertEqual(SafetyInspectionJob.query.one().results[1].equipment_id, device.id)

    def test_activation_respects_optional_dates(self):
        manager = self.web()
        url = f"/admin/safety-inspections/playgrounds/{self.playground.id}/equipment/new"
        tomorrow = self.today + timedelta(days=1)
        fields = {
            "identifier": "A",
            "name": "Wippe",
            "equipment_type_id": str(self.equipment_type.id),
            "status": "active",
            "installed_on": tomorrow.isoformat(),
            "active_from": self.today.isoformat(),
        }
        response = manager.post(url, data=fields)
        self.assertIn("Das Freigabedatum darf nicht vor dem Einbau liegen.".encode(), response.data)
        self.assertIn(b'data-original-status="planned"', response.data)
        self.assertEqual(PlaygroundEquipment.query.count(), 0)
        fields["active_from"] = ""
        response = manager.post(url, data=fields)
        self.assertEqual(response.status_code, 302, response.data)
        job = SafetyInspectionJob.query.one()
        self.assertEqual(len(job.results), 1)
        generate_playground_inspections(tomorrow)
        self.assertEqual(len(job.results), 2)

    def test_future_release_is_included_only_when_effective(self):
        equipment = self.equipment("A")
        equipment.active_from = self.today + timedelta(days=2)
        job = self.generate()
        self.assertEqual(len(job.results), 1)
        generate_playground_inspections(self.today + timedelta(days=2))
        self.assertEqual(len(job.results), 2)

    def existing_equipment(self, identifier):
        equipment = self.equipment(identifier)
        equipment.status = "existing"
        equipment.installed_on = None
        equipment.active_from = None
        equipment.commissioning_reference = None
        equipment.inventory_recorded_on = self.today
        return equipment

    def activate_equipment(self, equipment, **fields):
        response = self.web().post(
            f"/admin/safety-inspections/playgrounds/{self.playground.id}/equipment/{equipment.id}",
            data={"revision": str(equipment.revision), "status": "active", **fields},
        )
        self.assertEqual(response.status_code, 302, response.data)
        self.assertEqual(equipment.status, "active")

    def test_existing_inventory_is_inspected_without_inventing_a_commissioning_date(self):
        equipment = self.existing_equipment("Bestand")
        job = self.generate()
        self.assertEqual(len(job.results), 2)
        self.assertEqual(job.results[1].equipment_id, equipment.id)
        self.assertIsNone(equipment.commissioning_reference)

    def completed_inventory(self):
        self.device.versions[0].items[0].photo_required_defect_urgent = False
        devices = [self.existing_equipment(str(index)) for index in range(5)]
        job = self.generate()
        for result in job.results:
            result.state = "no_defect"
            if result.equipment_id in {devices[0].id, devices[1].id}:
                result.state = "defect_info"
                result.note = "Beschichtung beschädigt"
        db.session.commit()
        response = self.client.post(
            f"/api/safety-inspections/{job.id}/complete",
            json={"scope_version": job.scope_version},
            headers=self.auth(),
        )
        self.assertEqual(response.status_code, 200, response.json)
        return job, devices

    def test_activating_existing_devices_after_completion_keeps_one_job(self):
        job, devices = self.completed_inventory()
        original = deepcopy(job.scope_data)
        digest = job.protocols[0].document_sha256
        defect_ids = {defect.id for defect in job.defects}
        self.assertEqual(len(defect_ids), 2)
        for device in devices:
            self.activate_equipment(device)
        self.generate()
        self.assertEqual(SafetyInspectionJob.query.count(), 1)
        self.assertEqual(job.status, "completed_with_defects")
        self.assertEqual(
            {defect.id for defect in job.defects if defect.status == "open"}, defect_ids
        )
        self.assertEqual(job.scope_data, original)
        self.assertEqual(job.protocols[0].document_sha256, digest)

    def cancel_supplements(self, supplements):
        client = self.web()
        for extra in supplements:
            response = client.post(
                f"/admin/safety-inspections/jobs/{extra.id}/cancel",
                data={"reason": "Bereits im Hauptauftrag geprüft"},
            )
            self.assertEqual(response.status_code, 302)
            self.assertEqual(extra.status, "canceled")

    def test_scheduled_run_does_not_bundle_canceled_activation_supplements(self):
        job, devices = self.completed_inventory()
        original = deepcopy(job.scope_data)
        digest = job.protocols[0].document_sha256
        defect_ids = {defect.id for defect in job.defects}
        for device in devices:
            device.status = "active"
            record_playground_change(self.playground, self.manager, "Frühere Aktivierung", device)
        db.session.commit()
        self.assertEqual(len(job.supplements), 5)
        self.cancel_supplements(job.supplements)

        for days in (1, 2):
            stats = generate_safety_inspection_jobs(run_date=self.today + timedelta(days=days))
            db.session.commit()
            self.assertEqual(stats["errors"], 0)
            self.assertEqual(stats["created"], 0)
        self.assertEqual(SafetyInspectionJob.query.count(), 6)
        self.assertTrue(all(extra.status == "canceled" for extra in job.supplements))
        self.assertEqual(job.scope_data, original)
        self.assertEqual(job.protocols[0].document_sha256, digest)
        self.assertEqual(
            {defect.id for defect in job.defects if defect.status == "open"}, defect_ids
        )
        next_week = self.today + timedelta(days=7)
        generate_safety_inspection_jobs(run_date=next_week)
        regular = SafetyInspectionJob.query.filter_by(period_start=next_week).one()
        self.assertEqual(regular.scope_key, "regular")
        self.assertCountEqual(
            [row.equipment_id for row in regular.results if row.equipment_id is not None],
            [device.id for device in devices],
        )

    def test_canceled_activations_do_not_hide_new_or_changed_devices(self):
        job, devices = self.completed_inventory()
        for device in devices[:2]:
            device.status = "active"
            record_playground_change(self.playground, self.manager, "Frühere Aktivierung", device)
        db.session.commit()
        self.cancel_supplements(job.supplements)
        devices[0].location = "Am Eingang"
        added = self.equipment("Neu")
        record_playground_change(self.playground, self.manager, "Standort geändert", devices[0])
        db.session.commit()
        self.generate()
        (extra,) = [item for item in job.supplements if item.status == "planned"]
        self.assertEqual(
            {row.equipment_id for row in extra.results}, {None, devices[0].id, added.id}
        )

    def test_canceled_move_is_not_treated_as_a_status_only_activation(self):
        job, devices = self.completed_inventory()
        moved, unchanged = devices[:2]
        self.activate_equipment(moved, location="Am Eingang")
        unchanged.status = "active"
        record_playground_change(self.playground, self.manager, "Frühere Aktivierung", unchanged)
        db.session.commit()
        self.assertEqual(len(job.supplements), 2)
        self.cancel_supplements(job.supplements)

        self.generate()
        (extra,) = [item for item in job.supplements if item.status == "planned"]
        self.assertEqual({row.equipment_id for row in extra.results}, {None, moved.id})

    def test_activating_existing_device_keeps_unstarted_results(self):
        device = self.existing_equipment("A")
        job = self.generate()
        db.session.commit()
        result_ids = [result.id for result in job.results]
        self.activate_equipment(device)
        self.generate()
        self.assertEqual([result.id for result in job.results], result_ids)
        self.assertFalse(any(result.excluded_reason for result in job.results))

    def test_activation_only_supplements_moved_or_newly_included_devices(self):
        unchanged = self.existing_equipment("A")
        moved = self.existing_equipment("B")
        added = self.existing_equipment("C")
        added.inventory_recorded_on = self.today + timedelta(days=1)
        job = self.generate()
        lock_playground_scope(job)
        db.session.commit()
        original = deepcopy(job.scope_data)
        self.activate_equipment(unchanged)
        self.assertEqual(len(job.supplements), 0)
        self.activate_equipment(moved, location="Am Eingang")
        self.activate_equipment(added)
        self.generate()
        self.assertEqual(job.scope_data, original)
        self.assertCountEqual(
            [
                result.equipment_id
                for extra in job.supplements
                for result in extra.results
                if result.equipment_id is not None
            ],
            [moved.id, added.id],
        )

    def test_period_start_deadline_is_not_shifted_to_the_end_of_the_year(self):
        self.group.due_at_period_start = True
        self.group.schedule.frequency = "yearly"
        job = self.generate()
        self.assertEqual(job.due_to, self.today)
        self.assertGreater(job.period_end, self.today)

    def test_short_and_annual_plan_use_their_own_configured_intervals(self):
        self.equipment("A")
        self.group.schedule.interval_value = 2
        db.session.add(PlaygroundEquipmentProfile(
            equipment_type=self.equipment_type, inspection_kind="annual", template=self.device,
        ))
        annual = SafetyInspectionGroup(
            name="Test-Hauptinspektion", playground=self.playground,
            inspection_kind="annual", object_level="playground", template=self.base,
            fallback_user=self.manager, created_by=self.manager,
            first_period_start=self.today, due_at_period_start=True,
            schedule=SafetyInspectionSchedule(
                name="Test-Jahresplan", frequency="yearly", interval_value=1,
                generation_mode="lead_days", generation_lead_days=0, created_by=self.manager,
            ),
        )
        db.session.add(annual)
        db.session.flush()
        stats = generate_playground_inspections(self.today)
        self.assertEqual(stats["errors"], 0)
        self.assertEqual(stats["created"], 2)
        short_job = SafetyInspectionJob.query.filter_by(group_id=self.group.id).one()
        annual_job = SafetyInspectionJob.query.filter_by(group_id=annual.id).one()
        self.assertEqual(short_job.period_end, self.today + timedelta(days=13))
        self.assertEqual(annual_job.due_to, self.today)
        self.assertEqual(len(short_job.results), 2)
        self.assertEqual(len(annual_job.results), 2)

    def test_delayed_generation_keeps_the_first_deadline(self):
        self.group.due_at_period_start = True
        self.group.schedule.frequency = "yearly"
        stats = generate_playground_inspections(self.today + timedelta(days=10))
        self.assertEqual(stats["errors"], 0)
        self.assertEqual(stats["created"], 1)
        self.assertEqual(SafetyInspectionJob.query.one().due_to, self.today)

    def test_removal_drops_device_checks_from_list_progress_and_offline_details(self):
        first, second = self.equipment("A"), self.equipment("B")
        job = self.generate()
        retained = [row.id for row in job.results if row.equipment_id != first.id]
        removed = job.results[1].item_key
        db.session.commit()
        path = "/api/safety-inspections"
        with self.app.app_context():
            self.assertEqual(self.client.get(path, headers=self.auth()).status_code, 200)
        self.assertIsNone(job.scope_locked_at)
        first.status, first.removed_on = "removed", self.today
        record_playground_change(self.playground, self.manager, "Abbau", first)
        db.session.commit()
        self.generate()
        self.assertEqual(job.scope_version, 2)
        self.assertEqual([row.id for row in job.results], retained)
        self.assertEqual([row.position_index for row in job.results], [0, 1])
        self.assertFalse(job.supplements)
        self.assertIsNone(SafetyInspectionResult.query.filter_by(item_key=removed).first())
        log = AuditLog.query.filter_by(action="playground.inspection_scope_updated").one()
        self.assertEqual(log.metadata_json["removed_items"], [removed])
        with self.app.app_context():
            summary, = self.client.get(path, headers=self.auth()).json["items"]
        details, = self.client.post(
            path + "/offline-details", json={"ids": [job.id]}, headers=self.auth()
        ).json["items"]
        self.assertEqual(summary["progress"], details["progress"])
        self.assertEqual(details["progress"]["result_count"], 2)
        self.assertEqual(details["progress"]["checked_count"], 0)
        self.assertEqual([row["id"] for row in details["results"]], retained)
        self.assertEqual([entry["id"] for entry in details["playground"]["equipment"]], [second.id])

    def test_replacing_device_checks_keeps_only_the_current_revision(self):
        device = self.equipment("A")
        job = self.generate()
        site_id = job.results[0].id
        old_key = job.results[1].item_key
        device.name = "Neue Schaukel"
        record_playground_change(self.playground, self.manager, "Austausch", device)
        db.session.commit()
        self.generate()
        site, current = job.results
        self.assertEqual(site.id, site_id)
        self.assertEqual(current.equipment_id, device.id)
        self.assertEqual(current.equipment_label, "A · Neue Schaukel")
        self.assertNotEqual(current.item_key, old_key)
        self.assertIsNone(current.excluded_reason)
        self.assertEqual(current.state, "not_checked")
        self.assertEqual(job.scope_version, 2)
        self.assertFalse(job.supplements)

    def test_scheduled_removal_takes_effect_on_the_removal_date(self):
        device = self.equipment("A")
        job = self.generate()
        device.status, device.removed_on = "removed", self.today + timedelta(days=1)
        record_playground_change(self.playground, self.manager, "Abbau geplant", device)
        db.session.commit()
        self.assertEqual([row.equipment_id for row in job.results], [None, device.id])
        self.assertEqual(generate_playground_inspections(device.removed_on)["errors"], 0)
        db.session.commit()
        self.assertEqual([row.equipment_id for row in job.results], [None])
        self.assertFalse(job.supplements)

    def test_removal_after_preparation_preserves_the_original_device_checks(self):
        device = self.equipment("A")
        job = self.generate()
        db.session.commit()
        before = [(row.id, row.item_key, row.state) for row in job.results]
        with self.app.app_context():
            response = self.client.post(
                "/api/safety-inspections/offline-details", json={"ids": [job.id]}, headers=self.auth()
            )
            self.assertEqual(response.status_code, 200)
        device.status, device.removed_on = "removed", self.today
        record_playground_change(self.playground, self.manager, "Abbau", device)
        db.session.commit()
        self.assertIsNotNone(job.scope_locked_at)
        self.assertEqual(
            [(row.id, row.item_key, row.state) for row in job.results], before
        )
        self.assertEqual(job.scope_version, 1)
        self.assertEqual([entry["id"] for entry in job.scope_data["equipment"]], [device.id])

    def test_removal_only_updates_the_unprepared_supplement(self):
        first = self.equipment("A")
        job = self.generate()
        lock_playground_scope(job)
        original = deepcopy(job.scope_data)
        second = self.equipment("B")
        third = self.equipment("C")
        record_playground_change(self.playground, self.manager, "Aufbau", second)
        db.session.commit()
        supplement, = job.supplements
        retained = [row.id for row in supplement.results if row.equipment_id != second.id]
        second.status, second.removed_on = "removed", self.today
        record_playground_change(self.playground, self.manager, "Abbau", second)
        db.session.commit()
        self.generate()
        self.assertEqual(job.scope_data, original)
        self.assertEqual([row.equipment_id for row in job.results], [None, first.id])
        self.assertEqual(job.supplements, [supplement])
        self.assertEqual([row.id for row in supplement.results], retained)
        self.assertEqual([row.equipment_id for row in supplement.results], [None, third.id])
        self.assertEqual(supplement.scope_version, 2)

    def test_inventory_removal_preserves_recorded_findings(self):
        first = self.equipment("A")
        job = self.generate()
        job.results[1].note = "Bereits dokumentierter Befund"
        db.session.commit()
        first.status, first.removed_on = "removed", self.today
        record_playground_change(self.playground, self.manager, "Abbau", first)
        db.session.commit()
        self.assertEqual(job.scope_version, 1)
        self.assertEqual(job.results[1].note, "Bereits dokumentierter Befund")
        self.assertIsNone(job.results[1].excluded_reason)

    def test_missing_component_fails_visibly_instead_of_skipping_a_device(self):
        self.equipment("A")
        PlaygroundEquipmentProfile.query.delete()
        db.session.flush()
        result = generate_playground_inspections(self.today)
        self.assertEqual(result["errors"], 1)
        self.assertIn("fehlt ein Prüfbaustein", self.group.last_generation_error)
        self.assertEqual(SafetyInspectionJob.query.count(), 0)

    def test_stale_offline_completion_preserves_saved_results(self):
        job = self.generate()
        job.results[0].state = "no_defect"
        db.session.commit()
        response = self.client.post(
            f"/api/safety-inspections/{job.id}/offline-operations",
            headers=self.auth(),
            json={
                "operation_id": str(uuid4()),
                "job_id": job.id,
                "kind": "complete",
                "scope_version": 999,
            },
        )
        self.assertEqual(response.status_code, 409)
        self.assertEqual(db.session.get(SafetyInspectionJob, job.id).status, "planned")
        self.assertEqual(job.results[0].state, "no_defect")

    def test_local_administration_pages_and_permissions(self):
        manager = self.web()
        for path in [
            "",
            "/new",
            f"/{self.playground.id}",
            f"/{self.playground.id}/edit",
            "/types",
            f"/{self.playground.id}/equipment/new",
            f"/{self.playground.id}/plans/new",
        ]:
            response = manager.get("/admin/safety-inspections/playgrounds" + path)
            self.assertEqual(response.status_code, 200, response.data[:200])
        self.assertEqual(
            self.web(self.reader)
            .get("/admin/safety-inspections/playgrounds/types")
            .status_code,
            403,
        )
        self.assertEqual(
            self.web(self.reader)
            .get("/admin/safety-inspections/playgrounds")
            .status_code,
            200,
        )
        g.pop("_login_user", None)
        self.assertEqual(
            self.client.get("/admin/safety-inspections/playgrounds").status_code, 302
        )

    def test_plan_forms_offer_active_users_and_preserve_the_selected_inspector(self):
        inspector = User(
            email="inspector@example.invalid",
            display_name="Anna Prüfer",
            craftsman_erp_id=18,
        )
        inactive = User(
            email="inactive@example.invalid",
            display_name="Inaktiv",
            craftsman_erp_id=19,
            is_active_flag=False,
        )
        blocked = User(
            email="blocked@example.invalid",
            display_name="Gesperrt",
            craftsman_erp_id=20,
        )
        db.session.add_all([inspector, inactive, blocked])
        db.session.flush()
        db.session.add(BlacklistEntry(
            target_type="user",
            target_id=blocked.id,
            name_snapshot=blocked.display_name,
        ))
        db.session.commit()
        manager = self.web()
        for plan_id in ("new", str(self.group.id)):
            with self.subTest(plan_id=plan_id):
                response = manager.get(
                    f"/admin/safety-inspections/playgrounds/{self.playground.id}/plans/{plan_id}"
                )
                self.assertEqual(response.status_code, 200)
                select = re.search(
                    r'<select\b[^>]*\bid="fallback_user_id"[^>]*>(.*?)</select>',
                    response.get_data(as_text=True),
                    re.DOTALL,
                )
                self.assertIsNotNone(select)
                self.assertEqual(
                    re.findall(r'<option value="(\d+)"', select.group(1)),
                    [str(inspector.id), str(self.reader.id), str(self.manager.id)],
                )
                if plan_id != "new":
                    self.assertRegex(
                        select.group(1),
                        rf'<option value="{self.manager.id}"\s+selected',
                    )

    def test_general_component_identifies_the_playground_plan_as_the_blocker(self):
        manager = self.web()
        path = f"/admin/safety-inspections/templates/{self.base.id}"
        self.assertIn("im Spielplatz-Prüfplan", manager.get(path).text)
        self.assertEqual(manager.post(path + "/delete").status_code, 302)
        self.assertIsNotNone(db.session.get(type(self.base), self.base.id))

    def test_template_component_is_protected_when_assigned_to_device_type(self):
        manager = self.web()
        path = f"/admin/safety-inspections/templates/{self.device.id}"
        self.assertIn("Gerätetyp", manager.get(path).text)
        response = manager.post(path + "/delete", follow_redirects=True)
        self.assertEqual(response.status_code, 200)
        self.assertIsNotNone(db.session.get(type(self.device), self.device.id))

    def test_device_component_is_protected_by_job_results_after_profile_removal(self):
        equipment = self.equipment("A")
        job = self.generate()
        PlaygroundEquipmentProfile.query.filter_by(template_id=self.device.id).delete()
        self.device.used_for_jobs = False
        db.session.commit()
        self.assertNotEqual(job.template_version.template_id, self.device.id)
        device_id = self.device.id
        path = f"/admin/safety-inspections/templates/{device_id}"
        manager = self.web()
        self.assertIn("Prüfauftrag enthält noch Prüfpunkte", manager.get(path).text)
        self.assertNotIn(path + "/delete", manager.get("/admin/safety-inspections/templates").text)
        self.assertEqual(manager.post(path + "/delete").status_code, 302)
        self.assertIsNotNone(db.session.get(type(self.device), device_id))
        result = SafetyInspectionResult.query.filter_by(equipment_id=equipment.id).one()
        self.assertEqual(result.template_item.template_version.template_id, device_id)

    def test_old_mobile_clients_keep_their_existing_list_compatible(self):
        self.generate()
        db.session.commit()
        headers = self.auth()
        headers.pop("X-WattNu-Playgrounds")
        legacy = self.client.get("/api/safety-inspections", headers=headers)
        self.assertEqual(legacy.status_code, 200)
        self.assertEqual(legacy.json["items"], [])
        current = self.client.get("/api/safety-inspections", headers=self.auth())
        self.assertEqual(current.status_code, 200, current.json)
        self.assertEqual(len(current.json["items"]), 1)

    def test_device_added_to_prepared_scope_can_be_checked_offline_without_claiming_supplement(
        self,
    ):
        job = self.generate()
        db.session.commit()
        self.client.post(
            "/api/safety-inspections/offline-details",
            json={"ids": [job.id]},
            headers=self.auth(),
        )
        item = self.equipment("A")
        record_playground_change(self.playground, self.manager, "Neues Gerät", item)
        db.session.commit()
        for result in job.results:
            response = self.client.post(
                f"/api/safety-inspections/{job.id}/offline-operations",
                headers=self.auth(),
                json={
                    "operation_id": str(uuid4()),
                    "job_id": job.id,
                    "kind": "result",
                    "result_id": result.id,
                    "state": "no_defect",
                    "version": result.version,
                },
            )
            self.assertEqual(response.status_code, 200, response.json)
        response = self.client.post(
            f"/api/safety-inspections/{job.id}/offline-operations",
            headers=self.auth(),
            json={
                "operation_id": str(uuid4()),
                "job_id": job.id,
                "kind": "complete",
                "scope_version": 1,
            },
        )
        self.assertEqual(response.status_code, 200, response.json)
        self.assertEqual(response.json["item"]["status"], "completed")
        self.assertTrue(response.json["item"]["playground"]["has_pending_supplements"])
        self.assertEqual(job.supplements[0].status, "planned")

    def test_admin_can_create_playground_plan_and_real_device_without_import(self):
        manager = self.web()
        response = manager.post(
            "/admin/safety-inspections/playgrounds/new",
            data={
                "name": "Weitere Testfläche",
                "economic_unit_erp_id": str(self.unit.erp_id),
                "active": "on",
            },
        )
        self.assertEqual(response.status_code, 302)
        playground = Playground.query.filter_by(name="Weitere Testfläche").one()
        response = manager.post(
            f"/admin/safety-inspections/playgrounds/{playground.id}/plans/new",
            data={
                "name": "Weiterer Prüfplan",
                "inspection_kind": "visual",
                "template_id": str(self.base.id),
                "schedule_id": str(self.group.schedule_id),
                "fallback_user_id": str(self.reader.id),
                "first_period_start": self.today.isoformat(),
                "active": "on",
            },
        )
        self.assertEqual(response.status_code, 302, response.data)
        response = manager.post(
            f"/admin/safety-inspections/playgrounds/{playground.id}/equipment/new",
            data={
                "identifier": "TEST-1",
                "name": "Weiteres Testgerät",
                "equipment_type_id": str(self.equipment_type.id),
                "status": "active",
                "installed_on": self.today.isoformat(),
                "active_from": self.today.isoformat(),
                "commissioning_reference": "Testabnahme",
                "change_reason": "Testeinbau",
            },
        )
        self.assertEqual(response.status_code, 302, response.data)
        job = SafetyInspectionJob.query.filter_by(playground_id=playground.id).one()
        self.assertEqual(job.assigned_user_id, self.reader.id)
        self.assertEqual(job.assignment_source, "direct")
        self.assertEqual(len(job.results), 2)
        self.assertEqual(job.results[1].equipment.identifier, "TEST-1")
        response = manager.post(
            f"/admin/safety-inspections/playgrounds/{playground.id}/generate"
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            SafetyInspectionJob.query.filter_by(playground_id=playground.id).count(),
            1,
        )

    def test_stale_equipment_editor_cannot_overwrite_a_newer_revision(self):
        equipment = self.equipment("A")
        equipment.revision = 3
        db.session.commit()
        response = self.web().post(
            f"/admin/safety-inspections/playgrounds/{self.playground.id}/equipment/{equipment.id}",
            data={
                "revision": "2",
                "identifier": "A",
                "name": "Überschrieben",
                "change_reason": "Veraltete Bearbeitung",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("zwischenzeitlich geändert".encode(), response.data)
        self.assertNotEqual(
            db.session.get(PlaygroundEquipment, equipment.id).name, "Überschrieben"
        )
