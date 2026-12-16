from datetime import date, datetime, time, timedelta, timezone
from io import BytesIO
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4
from zoneinfo import ZoneInfo

from flask import Flask
from flask_jwt_extended import create_access_token
from openpyxl import Workbook
from PIL import Image

from app import create_app
from app.extensions import db
from app.models import (
    Commission,
    AuditLog,
    SafetyInspectionGroup,
    SafetyInspectionJob,
    SafetyInspectionProtocol,
    SafetyInspectionResult,
    SafetyInspectionSchedule,
    SafetyInspectionTemplate,
    SafetyInspectionCategory,
    SafetyInspectionTemplateItem,
    SafetyInspectionTimeSurcharge,
    TimeEntry,
    User,
    WowiBuilding,
    WowiEconomicUnit,
    WowiUseUnit,
)
from app.safety_inspection_document import SafetyInspectionDocumentError, SafetyInspectionValidationError
from app.safety_inspection_service import create_safety_inspection_template


class SafetyInspectionTimeTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        flask_app = Flask("app", instance_path=directory.name, instance_relative_config=True)
        with patch("app.Flask", return_value=flask_app), patch("app.configure_logging"):
            self.app = create_app()
        self.app.config.update(
            TESTING=True,
            WTF_CSRF_ENABLED=False,
            JWT_SECRET_KEY="inspection-time-test-secret-at-least-32-bytes",
        )

        with self.app.app_context():
            db.create_all()
            manager = User(email="manager@example.invalid", display_name="Administrator", is_admin=True)
            craftsman = User(email="worker@example.invalid", display_name="Max Mustermann", craftsman_erp_id=10)
            foreman = User(email="foreman@example.invalid", display_name="Vorarbeiter", is_foreman=True)
            db.session.add_all([manager, craftsman, foreman])
            template, version = create_safety_inspection_template("Spielplatzkontrolle", None, None, manager, 35)
            version.status = "published"
            item = SafetyInspectionTemplateItem(template_version=version, title="Standsicherheit", position_index=0)
            today = date.today()
            group = SafetyInspectionGroup(
                name="Spielplätze Nord",
                template=template,
                schedule=SafetyInspectionSchedule(name="Monatlich", created_by=manager),
                object_level="economic_unit",
                created_by=manager,
                first_period_start=today,
            )
            job = SafetyInspectionJob(
                group=group,
                template_version=version,
                assigned_user=craftsman,
                period_key="test-period",
                period_start=today,
                period_end=today,
                due_from=today,
                due_to=today,
                warning_on=today,
                missed_on=today,
                object_level="economic_unit",
                object_erp_id=7,
                economic_unit_erp_id=7,
                object_address="Beispielstraße 1",
            )
            job.results.append(SafetyInspectionResult(
                template_item=item,
                item_key=str(uuid4()),
                item_title=item.title,
                position_index=0,
                state="no_defect",
            ))
            db.session.add(job)
            db.session.flush()
            self.job_id = job.id
            self.template_id = template.id
            self.manager_id = manager.id
            self.craftsman_id = craftsman.id
            self.foreman_id = foreman.id
            db.session.commit()

        self.template_url = f"/admin/safety-inspections/templates/{self.template_id}"
        self.surcharge_url = self.template_url + "/time-surcharges"
        self.job_url = f"/admin/safety-inspections/jobs/{self.job_id}"
        self.api_url = f"/api/safety-inspections/{self.job_id}"
        self.client = self.app.test_client()

    def web_client(self, user_id):
        client = self.app.test_client()
        with client.session_transaction() as session:
            session["_user_id"] = str(user_id)
            session["_fresh"] = True
        return client

    def auth(self, user_id):
        with self.app.app_context():
            return {"Authorization": "Bearer " + create_access_token(identity=str(user_id))}

    def surcharge_manager(self):
        with self.app.app_context():
            unit = WowiEconomicUnit(erp_id=7, id_num="0007", name="Testanlage")
            building = WowiBuilding(erp_id=7, id_num="B7", economic_unit=unit, address="Testweg 7")
            db.session.add_all([
                unit, building, WowiUseUnit(erp_id=7, id_num="N7", building=building, economic_unit=unit),
                WowiEconomicUnit(erp_id=8, id_num="0008", name="Nebenhaus"),
                WowiEconomicUnit(erp_id=9, id_num="0009", name="Inaktiv", active=False),
            ])
            db.session.commit()
        return self.web_client(self.manager_id)

    def test_surcharge_survives_bulk_changes_and_is_frozen_on_completion(self):
        manager = self.surcharge_manager()
        self.assertIn(self.surcharge_url.encode(), manager.get(self.template_url).data)
        search = manager.get(self.surcharge_url, query_string={"q": "Testanlage"})
        self.assertIn(b'value="economic_unit:7"', search.data)
        data = {"action": "save", "target": "economic_unit:7", "minutes": "10"}
        self.assertEqual(manager.post(self.surcharge_url, data=data).status_code, 302)
        self.assertEqual(manager.post(self.surcharge_url, data=data).status_code, 302)
        self.assertEqual(manager.post("/admin/safety-inspections/templates/bulk", data={
            "template_ids": str(self.template_id), "time_allowance_minutes": "40",
        }).status_code, 302)
        self.assertIn(b"40 + 10 = 50 Min.", manager.get(self.surcharge_url).data)
        response = self.client.post(self.api_url + "/complete", json={}, headers=self.auth(self.craftsman_id))
        self.assertEqual(response.status_code, 200, response.json)
        self.assertEqual(manager.post(self.surcharge_url, data={**data, "minutes": "15"}).status_code, 302)
        self.assertEqual(manager.post(self.surcharge_url, data={"action": "delete", "target": "economic_unit:7"}).status_code, 302)
        with self.app.app_context():
            self.assertEqual(SafetyInspectionTimeSurcharge.query.count(), 0)
            entry = TimeEntry.query.one()
            self.assertEqual((entry.minutes, entry.work_minutes, entry.safety_inspection_job.time_surcharge_minutes), (50, 50, 10))
            logs = AuditLog.query.filter_by(action="safety_inspection.time_surcharge_updated").order_by(AuditLog.id).all()
            self.assertEqual([(log.metadata_json["previous_minutes"], log.metadata_json["minutes"]) for log in logs],
                             [(None, 10), (10, 15), (15, None)])
            self.assertTrue(all(log.actor_user_id == self.manager_id for log in logs))
        self.assertIn(b"10 Min. Objektzuschlag", manager.get(self.job_url).data)

    def test_surcharges_match_only_the_exact_template_object_type_and_id(self):
        manager = self.surcharge_manager()
        with self.app.app_context():
            other, _ = create_safety_inspection_template("Anderer Plan", None, None, db.session.get(User, self.manager_id), 20)
            other_url = f"/admin/safety-inspections/templates/{other.id}/time-surcharges"
            db.session.commit()
        self.assertEqual(manager.post(other_url, data={
            "action": "save", "target": "economic_unit:7", "minutes": "20",
        }).status_code, 302)
        self.assertEqual(manager.post(self.surcharge_url, data={
            "action": "save", "target": ["building:7", "use_unit:7", "economic_unit:8"], "minutes": ["1", "2", "3"],
        }).status_code, 302)
        response = self.client.post(self.api_url + "/complete", json={}, headers=self.auth(self.craftsman_id))
        self.assertEqual(response.status_code, 200, response.json)
        with self.app.app_context():
            self.assertEqual(TimeEntry.query.one().minutes, 35)
            self.assertIsNone(db.session.get(SafetyInspectionJob, self.job_id).time_surcharge_minutes)

    def test_surcharge_is_credited_once_for_replayed_offline_completion(self):
        manager = self.surcharge_manager()
        data = {"action": "save", "target": "economic_unit:7", "minutes": "12"}
        self.assertEqual(manager.post(self.surcharge_url, data=data).status_code, 302)
        occurred_at = datetime.combine(date.today() - timedelta(days=1), time(12), ZoneInfo("Europe/Berlin"))
        operation = {"operation_id": str(uuid4()), "job_id": self.job_id, "kind": "complete", "occurred_at": occurred_at.isoformat()}
        headers = self.auth(self.craftsman_id)
        path = self.api_url + "/offline-operations"
        response = self.client.post(path, json=operation, headers=headers)
        self.assertEqual(response.status_code, 200, response.json)
        manager.post(self.surcharge_url, data={**data, "minutes": "15"})
        self.assertEqual(self.client.post(path, json=operation, headers=headers).json, response.json)
        with self.app.app_context():
            entry = TimeEntry.query.one()
            self.assertEqual((entry.minutes, entry.work_minutes, entry.service_date), (47, 47, occurred_at.date()))

    def test_surcharges_validate_permissions_and_entire_batch_before_writing(self):
        manager = self.surcharge_manager()
        worker = self.web_client(self.craftsman_id)
        data = {"action": "save", "target": "economic_unit:7", "minutes": "10"}
        self.assertEqual(worker.get(self.surcharge_url).status_code, 403)
        self.assertEqual(worker.post(self.surcharge_url, data=data).status_code, 403)
        for invalid in (
            {"minutes": "0"}, {"minutes": "-5"}, {"minutes": "1.5"}, {"minutes": "2147483647"},
            {"target": "other:7"}, {"target": "economic_unit:999"}, {"target": "economic_unit:9"},
            {"target": ["economic_unit:7", "economic_unit:9"], "minutes": ["5", "10"]},
            {"target": ["economic_unit:7", "economic_unit:7"], "minutes": ["5", "10"]},
        ):
            with self.subTest(invalid=invalid):
                self.assertEqual(manager.post(self.surcharge_url, data={**data, **invalid}).status_code, 400)
        with self.app.app_context():
            self.assertEqual(SafetyInspectionTimeSurcharge.query.count(), 0)
            self.assertEqual(AuditLog.query.filter_by(action="safety_inspection.time_surcharge_updated").count(), 0)

    def test_surcharge_excel_preview_and_csv_validation_do_not_modify_the_plan(self):
        manager = self.surcharge_manager()
        objects = b"Objekttyp;IdNum\nWirtschaftseinheit;0007\nWirtschaftseinheit;0008"
        preview = manager.post(self.surcharge_url, data={
            "action": "preview", "file": (BytesIO(objects), "objekte.csv"), "default_minutes": "7",
        })
        self.assertEqual(preview.status_code, 200)
        self.assertEqual(preview.data.count(b"42 Min."), 2)
        group_import = manager.post("/admin/safety-inspections/groups/import-objects", data={
            "file": (BytesIO(objects), "objekte.csv"),
        })
        self.assertEqual(group_import.status_code, 200)
        self.assertEqual(len(group_import.json["items"]), 2)
        self.assertNotIn("minutes", group_import.json["items"][0])
        workbook = Workbook()
        sheet = workbook.active
        sheet.append(["Objekttyp", "IdNum", "Zuschlag"])
        sheet.append(["Wirtschaftseinheit", "0007", 15])
        sheet.append(["Gebäude", "B7", None])
        sheet.append(["Gebäude", "B7", 5])
        buffer = BytesIO()
        workbook.save(buffer)
        buffer.seek(0)
        preview = manager.post(self.surcharge_url, data={
            "action": "preview", "file": (buffer, "zeiten.xlsx"), "default_minutes": "5",
        })
        self.assertEqual(preview.status_code, 200)
        self.assertIn(b"2 Objekte", preview.data)
        self.assertIn(b"50 Min.", preview.data)
        self.assertIn(b"40 Min.", preview.data)
        self.assertIn(b'value="building:7"', preview.data)
        for rows in ("Wirtschaftseinheit;0007;5\nWirtschaftseinheit;0007;6", "Gebäude;B7;-1",
                     "Gebäude;B7;0", "Gebäude;B7;1.5", "Gebäude;Unbekannt;5"):
            content = ("Objekttyp;IdNum;Zuschlag\n" + rows).encode()
            response = manager.post(self.surcharge_url, data={"action": "preview", "file": (BytesIO(content), "zeiten.csv")})
            self.assertEqual(response.status_code, 400)
        with self.app.app_context():
            self.assertEqual(SafetyInspectionTimeSurcharge.query.count(), 0)
        data = {"action": "save", "target": ["economic_unit:7", "building:7"], "minutes": ["15", "5"]}
        self.assertEqual(manager.post(self.surcharge_url, data=data).status_code, 302)
        with self.app.app_context():
            self.assertEqual({rule.object_type: rule.minutes for rule in SafetyInspectionTimeSurcharge.query.all()},
                             {"economic_unit": 15, "building": 5})

    def test_surcharge_rejects_overflow_and_can_be_removed_after_object_deactivation(self):
        manager = self.surcharge_manager()
        data = {"action": "save", "target": "economic_unit:7", "minutes": "1"}
        self.assertEqual(manager.post(self.surcharge_url, data=data).status_code, 302)
        response = manager.post("/admin/safety-inspections/templates/bulk", data={
            "template_ids": str(self.template_id), "time_allowance_minutes": str(2**31 - 1), "requires_duration": "yes",
        })
        self.assertEqual(response.status_code, 400)
        manager.post(self.template_url + "/time-allowance", data={"time_allowance_minutes": str(2**31 - 1)})
        with self.app.app_context():
            template = db.session.get(SafetyInspectionTemplate, self.template_id)
            self.assertEqual(template.time_allowance_minutes, 35)
            self.assertFalse(template.requires_duration)
            WowiEconomicUnit.query.filter_by(erp_id=7).one().active = False
            db.session.commit()
        self.assertEqual(manager.post(self.surcharge_url, data=data).status_code, 400)
        self.assertEqual(manager.post(self.surcharge_url, data={"action": "delete", "target": data["target"]}).status_code, 302)
        with self.app.app_context():
            self.assertEqual(SafetyInspectionTimeSurcharge.query.count(), 0)

    def test_category_icons_are_uploaded_normalized_replaced_and_removed(self):
        manager = self.web_client(self.manager_id)
        source = BytesIO()
        Image.new("RGB", (600, 300), "green").save(source, "JPEG")
        source.seek(0)
        response = manager.post("/admin/safety-inspections/categories", data={"name": "Pumpen", "icon": (source, "pump.jpg")})
        self.assertEqual(response.status_code, 302)
        with self.app.app_context():
            category = SafetyInspectionCategory.query.filter_by(name="Pumpen").one()
            category_id, version = category.id, category.icon_version
        path = f"/api/safety-inspections/categories/{category_id}/icon"
        self.assertEqual(self.client.get(path).status_code, 401)
        response = self.client.get(path, headers=self.auth(self.craftsman_id))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "image/png")
        self.assertIn("no-store", response.headers["Cache-Control"])
        with Image.open(BytesIO(response.data)) as image:
            self.assertEqual(image.size, (256, 128))
        listing = self.client.get("/api/safety-inspections/categories", headers=self.auth(self.craftsman_id))
        self.assertIn({"id": category_id, "name": "Pumpen"}, listing.json["items"])
        source = BytesIO()
        Image.new("RGBA", (20, 20), "blue").save(source, "PNG")
        source.seek(0)
        manager.post("/admin/safety-inspections/categories", data={"category_id": category_id, "name": "Pumpen", "icon": (source, "pump.png")})
        with self.app.app_context():
            self.assertNotEqual(db.session.get(SafetyInspectionCategory, category_id).icon_version, version)
        manager.post("/admin/safety-inspections/categories", data={"category_id": category_id, "name": "Pumpen", "remove_icon": "yes"})
        self.assertEqual(self.client.get(path, headers=self.auth(self.craftsman_id)).status_code, 204)
        self.assertEqual(self.client.get("/api/safety-inspections/categories/999999/icon", headers=self.auth(self.craftsman_id)).status_code, 404)

    def test_category_icon_validation_and_management_permissions_preserve_existing_data(self):
        manager = self.web_client(self.manager_id)
        manager.post("/admin/safety-inspections/categories", data={"name": "Pumpen"})
        with self.app.app_context():
            category_id = SafetyInspectionCategory.query.filter_by(name="Pumpen").one().id
        for data in (b"invalid", b"x" * 1_048_577):
            response = manager.post("/admin/safety-inspections/categories", data={
                "category_id": category_id, "name": "Nicht speichern", "icon": (BytesIO(data), "invalid.png"),
            }, follow_redirects=True)
            self.assertIn("Symbol".encode(), response.data)
            with self.app.app_context():
                self.assertEqual(db.session.get(SafetyInspectionCategory, category_id).name, "Pumpen")
        worker = self.web_client(self.craftsman_id)
        self.assertEqual(worker.post("/admin/safety-inspections/categories", data={"name": "Verboten"}).status_code, 403)
        self.assertEqual(worker.get(f"/admin/safety-inspections/categories/{category_id}/icon").status_code, 403)

    def test_bulk_changes_update_only_selected_fields_and_templates_and_audit_each_change(self):
        with self.app.app_context():
            manager = db.session.get(User, self.manager_id)
            other, _ = create_safety_inspection_template("Zweiter Plan", None, None, manager, 45)
            untouched, _ = create_safety_inspection_template("Unverändert", None, None, manager, 50)
            category = SafetyInspectionCategory(name="Pumpen")
            db.session.add(category)
            db.session.flush()
            other_id, untouched_id, category_id = other.id, untouched.id, category.id
            old_category_id = untouched.category_id
            db.session.commit()
        manager = self.web_client(self.manager_id)
        path = "/admin/safety-inspections/templates/bulk"
        self.assertIn(b"Unver", manager.get(path).data)
        response = manager.post(path, data={
            "template_ids": [str(self.template_id), str(other_id)], "category_id": str(category_id),
            "requires_duration": "yes", "time_allowance_minutes": "", "active": "no",
        })
        self.assertEqual(response.status_code, 302)
        with self.app.app_context():
            for template_id, minutes in ((self.template_id, 35), (other_id, 45)):
                template = db.session.get(SafetyInspectionTemplate, template_id)
                self.assertEqual(template.category_id, category_id)
                self.assertTrue(template.requires_duration)
                self.assertTrue(template.active)
                self.assertEqual(template.time_allowance_minutes, minutes)
            template = db.session.get(SafetyInspectionTemplate, untouched_id)
            self.assertEqual(template.category_id, old_category_id)
            self.assertFalse(template.requires_duration)
            entries = AuditLog.query.filter_by(action="safety_inspection.template_bulk_updated").all()
            self.assertEqual(len(entries), 2)
            self.assertTrue(all(entry.actor_user_id == self.manager_id for entry in entries))
        response = manager.post(path, data={"template_ids": [str(self.template_id)], "requires_duration": "no"})
        self.assertEqual(response.status_code, 302)
        with self.app.app_context():
            template = db.session.get(SafetyInspectionTemplate, self.template_id)
            self.assertEqual(template.category_id, category_id)
            self.assertFalse(template.requires_duration)
            self.assertEqual([version.status for version in template.versions], ["published"])

    def test_bulk_allowances_apply_shared_and_individual_minutes_only_to_selected_plans(self):
        with self.app.app_context():
            manager = db.session.get(User, self.manager_id)
            other, _ = create_safety_inspection_template("Zweiter Plan", None, None, manager, 45)
            other.requires_duration = True
            untouched, _ = create_safety_inspection_template("Dritter Plan", None, None, manager, 50)
            other_id, untouched_id = other.id, untouched.id
            db.session.commit()

        manager = self.web_client(self.manager_id)
        path = "/admin/safety-inspections/templates/bulk"
        page = manager.get(path).get_data(as_text=True)
        self.assertIn('name="time_allowance_minutes"', page)
        self.assertIn(f'name="time_allowance_minutes_{other_id}"', page)
        self.assertIn("45 Min.", page)
        data = {
            "template_ids": [str(self.template_id), str(other_id)],
            "time_allowance_minutes": "40",
            f"time_allowance_minutes_{self.template_id}": "",
            f"time_allowance_minutes_{other_id}": "55",
            f"time_allowance_minutes_{untouched_id}": "0",
        }
        self.assertEqual(manager.post(path, data=data).status_code, 302)
        replay = manager.post(path, data=data, follow_redirects=True)
        self.assertIn(b"0 von 2", replay.data)
        with self.app.app_context():
            self.assertEqual(db.session.get(SafetyInspectionTemplate, self.template_id).time_allowance_minutes, 40)
            other = db.session.get(SafetyInspectionTemplate, other_id)
            self.assertEqual(other.time_allowance_minutes, 55)
            self.assertTrue(other.requires_duration)
            self.assertEqual(db.session.get(SafetyInspectionTemplate, untouched_id).time_allowance_minutes, 50)
            entries = AuditLog.query.filter_by(action="safety_inspection.template_bulk_updated").all()
            self.assertEqual(len(entries), 2)
            self.assertEqual({entry.entity_id: entry.metadata_json for entry in entries}, {
                str(self.template_id): {"previous": {"time_allowance_minutes": 35}, "updated": {"time_allowance_minutes": 40}},
                str(other_id): {"previous": {"time_allowance_minutes": 45}, "updated": {"time_allowance_minutes": 55}},
            })

    def test_bulk_allowance_applies_to_open_jobs_and_clearing_it_preserves_booked_time(self):
        manager = self.web_client(self.manager_id)
        path = "/admin/safety-inspections/templates/bulk"
        selection = {"template_ids": [str(self.template_id)]}
        response = manager.post(path, data={
            **selection, "time_allowance_minutes": "", f"time_allowance_minutes_{self.template_id}": "42",
        })
        self.assertEqual(response.status_code, 302)
        response = self.client.post(self.api_url + "/complete", json={}, headers=self.auth(self.craftsman_id))
        self.assertEqual(response.status_code, 200, response.json)
        response = manager.post(path, data={**selection, "time_allowance_minutes": "0"})
        self.assertEqual(response.status_code, 302)
        with self.app.app_context():
            template = db.session.get(SafetyInspectionTemplate, self.template_id)
            self.assertIsNone(template.time_allowance_minutes)
            self.assertEqual([version.status for version in template.versions], ["published"])
            self.assertEqual(TimeEntry.query.one().minutes, 42)

    def test_bulk_allowances_reject_invalid_minutes_before_applying_other_changes(self):
        manager = self.web_client(self.manager_id)
        path = "/admin/safety-inspections/templates/bulk"
        selection = {"template_ids": [str(self.template_id)]}
        self.assertEqual(manager.post(path, data={**selection, "time_allowance_minutes": " "}).status_code, 400)
        for value in ("-1", "1.5", "abc", "2147483648", "00000000001"):
            with self.subTest(value=value):
                response = manager.post(path, data={**selection, "requires_duration": "yes", "time_allowance_minutes": value})
                self.assertEqual(response.status_code, 400)
                self.assertIn(b"in ganzen Minuten", response.data)
        response = manager.post(path, data={
            **selection, "time_allowance_minutes": "20", f"time_allowance_minutes_{self.template_id}": "-1",
        })
        self.assertEqual(response.status_code, 400)
        with self.app.app_context():
            template = db.session.get(SafetyInspectionTemplate, self.template_id)
            self.assertFalse(template.requires_duration)
            self.assertEqual(template.time_allowance_minutes, 35)
            self.assertEqual(AuditLog.query.filter_by(action="safety_inspection.template_bulk_updated").count(), 0)

    def test_bulk_changes_reject_invalid_selection_values_and_unprivileged_users_atomically(self):
        path = "/admin/safety-inspections/templates/bulk"
        manager = self.web_client(self.manager_id)
        for data in (
            {"requires_duration": "yes"},
            {"template_ids": [str(self.template_id)]},
            {"template_ids": [str(self.template_id), "999999"], "requires_duration": "yes"},
            {"template_ids": [str(self.template_id), "bad"], "requires_duration": "yes"},
            {"template_ids": [str(self.template_id)], "requires_duration": "bad"},
            {"template_ids": [str(self.template_id)], "category_id": "999999", "requires_duration": "yes"},
        ):
            self.assertEqual(manager.post(path, data=data).status_code, 400)
            with self.app.app_context():
                self.assertFalse(db.session.get(SafetyInspectionTemplate, self.template_id).requires_duration)
                self.assertEqual(AuditLog.query.filter_by(action="safety_inspection.template_bulk_updated").count(), 0)
        worker = self.web_client(self.craftsman_id)
        self.assertEqual(worker.get(path).status_code, 403)
        self.assertEqual(worker.post(path, data={"template_ids": [str(self.template_id)], "requires_duration": "yes"}).status_code, 403)

    def test_time_allowance_is_editable_on_a_published_detail_plan(self):
        manager = self.web_client(self.manager_id)
        page = manager.get(self.template_url).get_data(as_text=True)
        self.assertIn('name="time_allowance_minutes"', page)
        self.assertIn("Die aktuelle App fragt die Prüfzeit bei jedem Abschluss ab.", page)
        response = manager.post(self.template_url + "/time-allowance", data={"time_allowance_minutes": "45"})
        self.assertEqual(response.status_code, 302)
        invalid = manager.post(
            self.template_url + "/time-allowance", data={"time_allowance_minutes": "-5"}, follow_redirects=True,
        )
        self.assertIn("in ganzen Minuten".encode(), invalid.data)
        with self.app.app_context():
            template = db.session.get(SafetyInspectionTemplate, self.template_id)
            self.assertEqual(template.time_allowance_minutes, 45)
            self.assertEqual([version.status for version in template.versions], ["published"])

        manager.post(self.template_url + "/time-allowance", data={"time_allowance_minutes": "0"})
        with self.app.app_context():
            self.assertIsNone(db.session.get(SafetyInspectionTemplate, self.template_id).time_allowance_minutes)

    def test_offline_completion_credits_the_local_day_once_and_links_the_original_protocol(self):
        service_date = date.today() - timedelta(days=1)
        occurred_at = datetime.combine(service_date, time(0, 30), ZoneInfo("Europe/Berlin"))
        operation = {
            "operation_id": str(uuid4()),
            "job_id": self.job_id,
            "kind": "complete",
            "occurred_at": occurred_at.astimezone(timezone.utc).isoformat(),
        }
        self.assertNotEqual(occurred_at.astimezone(timezone.utc).date(), service_date)
        with self.app.app_context():
            commission = Commission(code="A-42", title="Auftrag", user_id=self.craftsman_id)
            db.session.add_all([
                TimeEntry(user_id=self.craftsman_id, service_date=service_date, minutes=5),
                TimeEntry(user_id=self.craftsman_id, service_date=service_date, minutes=10, commission=commission),
            ])
            db.session.commit()

        headers = self.auth(self.craftsman_id)
        response = self.client.post(self.api_url + "/offline-operations", json=operation, headers=headers)
        self.assertEqual(response.status_code, 200, response.json)
        replay = self.client.post(self.api_url + "/offline-operations", json=operation, headers=headers)
        self.assertEqual(replay.json, response.json)
        with self.app.app_context():
            entry = TimeEntry.query.filter_by(safety_inspection_job_id=self.job_id).one()
            self.assertEqual((entry.user_id, entry.service_date), (self.craftsman_id, service_date))
            self.assertEqual((entry.minutes, entry.work_minutes), (35, 35))
            self.assertEqual(entry.safety_inspection_protocol.version_number, 1)
            protocol_id = entry.safety_inspection_protocol_id

        summary = self.client.get("/api/my-time", query_string={"date": service_date.isoformat()}, headers=headers).json
        self.assertEqual(summary["recorded_minutes"], 50)
        inspection, order, free_time = summary["items"]
        self.assertEqual(inspection["safety_inspection"], {
            "id": self.job_id, "title": "Spielplätze Nord", "object_address": "Beispielstraße 1", "protocol_id": protocol_id,
        })
        self.assertFalse(inspection["is_free_time"])
        self.assertFalse(inspection["can_edit"])
        self.assertEqual(order["commission"]["number"], "A-42")
        self.assertTrue(free_time["is_free_time"])

        manager = self.web_client(self.manager_id)
        manager.post(self.job_url + "/protocols", data={"correction_reason": "Schreibfehler"})
        with self.app.app_context():
            job = db.session.get(SafetyInspectionJob, self.job_id)
            self.assertEqual(len(job.protocols), 2)
            correction_id = job.protocols[-1].id
        protocol_url = f"{self.job_url}/protocols/{protocol_id}"

        foreman = self.web_client(self.foreman_id)
        for path, duration in (
            ("/admin/performance-reviews?q=Spielplätze", b"35 Min."),
            (f"/admin/work-time-reports?user_id={self.craftsman_id}&anchor=" + service_date.isoformat(), b"0:35 Std."),
            (self.job_url, b"35 Min."),
        ):
            page = foreman.get(path)
            self.assertEqual(page.status_code, 200)
            self.assertIn(duration, page.data)
            self.assertIn(protocol_url.encode(), page.data)
        with foreman.get(protocol_url) as protocol:
            self.assertEqual(protocol.status_code, 200)
            self.assertTrue(protocol.data.startswith(b"%PDF"))
        self.assertEqual(foreman.get(f"{self.job_url}/protocols/{correction_id}").status_code, 403)
        self.assertEqual(foreman.post(self.job_url + "/protocols").status_code, 403)
        self.assertEqual(self.web_client(self.craftsman_id).get(self.job_url).status_code, 403)

        inspection_list = manager.get("/admin/safety-inspections/jobs?view=completed")
        self.assertIn(protocol_url.encode(), inspection_list.data)
        review = self.client.get("/api/review/time-entries?status=all", headers=self.auth(self.foreman_id))
        self.assertEqual(review.status_code, 200)
        self.assertEqual(review.json["items"][0]["safety_inspection"]["protocol_id"], protocol_id)

    def test_online_completion_credits_the_actual_performer(self):
        headers = self.auth(self.manager_id)
        response = self.client.post(self.api_url + "/complete", json={}, headers=headers)
        self.assertEqual(response.status_code, 200, response.json)
        replay = self.client.post(self.api_url + "/complete", json={}, headers=headers)
        self.assertEqual(replay.status_code, 409)
        with self.app.app_context():
            entry = TimeEntry.query.one()
            self.assertEqual(entry.user_id, self.manager_id)
            self.assertEqual(entry.minutes, 35)
            self.assertIsNotNone(entry.safety_inspection_protocol_id)

    def test_legacy_completion_without_allowance_creates_only_the_protocol(self):
        manager = self.surcharge_manager()
        self.assertEqual(manager.post(self.surcharge_url, data={
            "action": "save", "target": "economic_unit:7", "minutes": "5",
        }).status_code, 302)
        with self.app.app_context():
            db.session.get(SafetyInspectionTemplate, self.template_id).time_allowance_minutes = None
            db.session.commit()
        response = self.client.post(self.api_url + "/complete", json={}, headers=self.auth(self.craftsman_id))
        self.assertEqual(response.status_code, 200, response.json)
        with self.app.app_context():
            self.assertEqual(TimeEntry.query.count(), 0)
            self.assertEqual(len(db.session.get(SafetyInspectionJob, self.job_id).protocols), 1)
        self.assertEqual(self.web_client(self.foreman_id).get(self.job_url).status_code, 403)

    def test_failed_protocol_rolls_back_completion_and_time_credit(self):
        with patch("app.safety_inspection_document.create_safety_inspection_protocol", side_effect=SafetyInspectionDocumentError("Test")):
            with self.assertLogs(self.app.logger, level="ERROR"):
                response = self.client.post(self.api_url + "/complete", json={}, headers=self.auth(self.craftsman_id))
        self.assertEqual(response.status_code, 500)
        with self.app.app_context():
            self.assertEqual(TimeEntry.query.count(), 0)
            self.assertIsNone(db.session.get(SafetyInspectionJob, self.job_id).completed_at)

    def test_protocol_preconditions_are_user_errors_without_administrative_logs(self):
        manager = self.web_client(self.manager_id)
        with self.assertNoLogs(self.app.logger, level="WARNING"):
            response = manager.post(self.job_url + "/protocols")
        self.assertEqual(response.status_code, 302)
        with manager.session_transaction() as session:
            self.assertIn(("danger", "Ein Prüfprotokoll kann erst nach Abschluss der Prüfung erstellt werden."), session["_flashes"])
        with self.app.app_context():
            job = db.session.get(SafetyInspectionJob, self.job_id)
            job.status = "completed"
            db.session.add(SafetyInspectionProtocol(
                job=job, version_number=1, document_filename="vorhanden.pdf",
                document_sha256="a" * 64, created_by_user_id=self.manager_id,
            ))
            db.session.commit()
        with self.assertNoLogs(self.app.logger, level="WARNING"):
            response = manager.post(self.job_url + "/protocols")
        self.assertEqual(response.status_code, 302)
        with manager.session_transaction() as session:
            self.assertIn(("danger", "Für eine neue Protokollversion ist eine Korrekturbegründung erforderlich."), session["_flashes"])
        with self.app.app_context():
            self.assertEqual(SafetyInspectionProtocol.query.count(), 1)

    def test_protocol_document_failures_remain_administrative_errors(self):
        manager = self.web_client(self.manager_id)
        with patch("app.safety_inspection_protocol_admin.create_safety_inspection_protocol", side_effect=SafetyInspectionDocumentError("PDF-Testfehler")):
            with self.assertLogs(self.app.logger, level="ERROR") as captured:
                response = manager.post(self.job_url + "/protocols")
        self.assertEqual(response.status_code, 302)
        self.assertIn("PDF-Testfehler", captured.output[0])

    def test_protocol_validation_rolls_back_online_and_offline_completion_without_logging(self):
        for path, payload in (
            ("/complete", {}),
            ("/offline-operations", {"operation_id": str(uuid4()), "job_id": self.job_id, "kind": "complete"}),
        ):
            with self.subTest(path=path):
                with patch("app.safety_inspection_document.create_safety_inspection_protocol", side_effect=SafetyInspectionValidationError("Korrekturbegründung fehlt.")):
                    with self.assertNoLogs(self.app.logger, level="WARNING"):
                        response = self.client.post(self.api_url + path, json=payload, headers=self.auth(self.craftsman_id))
                self.assertEqual(response.status_code, 409, response.json)
                self.assertEqual(response.json["message"], "Korrekturbegründung fehlt.")
                with self.app.app_context():
                    self.assertEqual(TimeEntry.query.count(), 0)
                    self.assertIsNone(db.session.get(SafetyInspectionJob, self.job_id).completed_at)
                    self.assertEqual(SafetyInspectionProtocol.query.count(), 0)

    def test_actual_duration_is_required_and_replaces_the_allowance(self):
        manager = self.surcharge_manager()
        self.assertEqual(manager.post(self.surcharge_url, data={
            "action": "save", "target": "economic_unit:7", "minutes": "10",
        }).status_code, 302)
        manager.post(self.template_url + "/time-allowance", data={"time_allowance_minutes": "35", "requires_duration": "on"})
        headers = self.auth(self.craftsman_id)
        item = self.client.get(self.api_url, headers=headers).json["item"]
        self.assertEqual(item["suggested_duration_minutes"], 45)
        self.assertIsNone(item["duration_minutes"])
        self.assertEqual(self.client.post(self.api_url + "/complete", json={}, headers=headers).status_code, 409)
        for duration in (None, 0, -1, 1441, True, 2.5, "30"):
            response = self.client.post(self.api_url + "/complete", json={"duration_minutes": duration}, headers=headers)
            self.assertEqual(response.status_code, 409, response.json)
        with self.app.app_context():
            self.assertEqual(TimeEntry.query.count(), 0)
            self.assertIsNone(db.session.get(SafetyInspectionJob, self.job_id).completed_at)
        response = self.client.post(self.api_url + "/complete", json={"duration_minutes": 62}, headers=headers)
        self.assertEqual(response.status_code, 200, response.json)
        self.assertEqual(response.json["item"]["duration_minutes"], 62)
        with self.app.app_context():
            entry = TimeEntry.query.one()
            self.assertEqual((entry.minutes, entry.work_minutes, entry.user_id), (62, 62, self.craftsman_id))
        page = manager.get("/admin/performance-reviews?address=Beispielstraße&q=Spielplätze&address_sort=desc").get_data(as_text=True)
        self.assertIn("62 Min.", page)
        self.assertIn("Tatsächliche Prüfzeit", page)
        self.assertIn(self.job_url, page)
        self.assertNotIn("62 Min.", manager.get("/admin/performance-reviews?address=Andere Straße").get_data(as_text=True))

    def test_offline_actual_duration_credits_the_original_day_once(self):
        with self.app.app_context():
            db.session.get(SafetyInspectionTemplate, self.template_id).requires_duration = True
            db.session.commit()
        occurred_at = datetime.combine(date.today() - timedelta(days=1), time(12), ZoneInfo("Europe/Berlin"))
        operation = {"operation_id": str(uuid4()), "job_id": self.job_id, "kind": "complete",
                     "occurred_at": occurred_at.isoformat(), "duration_minutes": 73}
        headers = self.auth(self.craftsman_id)
        response = self.client.post(self.api_url + "/offline-operations", json=operation, headers=headers)
        self.assertEqual(response.status_code, 200, response.json)
        self.assertEqual(self.client.post(self.api_url + "/offline-operations", json=operation, headers=headers).json, response.json)
        operation["duration_minutes"] = 74
        self.assertEqual(self.client.post(self.api_url + "/offline-operations", json=operation, headers=headers).status_code, 409)
        with self.app.app_context():
            entry = TimeEntry.query.one()
            self.assertEqual((entry.minutes, entry.service_date), (73, occurred_at.date()))

    def test_flat_rate_suggests_the_total_online_and_offline_and_books_the_confirmed_value_once(self):
        manager = self.surcharge_manager()
        self.assertEqual(manager.post(self.surcharge_url, data={
            "action": "save", "target": "economic_unit:7", "minutes": "10",
        }).status_code, 302)
        headers = self.auth(self.craftsman_id)
        listing = self.client.get("/api/safety-inspections", headers=headers)
        detail = self.client.get(self.api_url, headers=headers)
        offline = self.client.post("/api/safety-inspections/offline-details", json={"ids": [self.job_id]}, headers=headers)
        for item in (listing.json["items"][0], detail.json["item"], offline.json["items"][0]):
            self.assertFalse(item["template"]["requires_duration"])
            self.assertEqual(item["suggested_duration_minutes"], 45)
            self.assertIsNone(item["duration_minutes"])
        response = self.client.post(self.api_url + "/complete", json={"duration_minutes": 45}, headers=headers)
        self.assertEqual(response.status_code, 200, response.json)
        self.assertEqual(response.json["item"]["duration_minutes"], 45)
        self.assertIsNone(response.json["item"]["suggested_duration_minutes"])
        with self.app.app_context():
            entry = TimeEntry.query.one()
            self.assertEqual((entry.minutes, entry.work_minutes), (45, 45))

    def test_flat_rate_can_be_edited_and_validates_whole_minutes(self):
        headers = self.auth(self.craftsman_id)
        self.assertEqual(self.client.get(self.api_url, headers=headers).json["item"]["suggested_duration_minutes"], 35)
        for duration in (None, 0, -1, 1441, True, 2.5, "30"):
            with self.subTest(duration=duration):
                response = self.client.post(self.api_url + "/complete", json={"duration_minutes": duration}, headers=headers)
                self.assertEqual(response.status_code, 409, response.json)
        response = self.client.post(self.api_url + "/complete", json={"duration_minutes": 62}, headers=headers)
        self.assertEqual(response.status_code, 200, response.json)
        with self.app.app_context():
            entry = TimeEntry.query.one()
            self.assertEqual((entry.minutes, entry.work_minutes, entry.safety_inspection_job.duration_minutes), (62, 62, 62))

    def test_without_allowance_there_is_no_suggestion_and_entered_minutes_are_booked(self):
        with self.app.app_context():
            db.session.get(SafetyInspectionTemplate, self.template_id).time_allowance_minutes = None
            db.session.commit()
        headers = self.auth(self.craftsman_id)
        item = self.client.get(self.api_url, headers=headers).json["item"]
        self.assertIsNone(item["suggested_duration_minutes"])
        response = self.client.post(self.api_url + "/complete", json={"duration_minutes": 1}, headers=headers)
        self.assertEqual(response.status_code, 200, response.json)
        with self.app.app_context():
            self.assertEqual(TimeEntry.query.one().minutes, 1)

    def test_offline_completion_rejects_empty_or_invalid_minutes_before_booking(self):
        headers = self.auth(self.craftsman_id)
        path = self.api_url + "/offline-operations"
        for value in (None, 0, False, 2.5, 1441):
            with self.subTest(value=value):
                operation = {"operation_id": str(uuid4()), "job_id": self.job_id, "kind": "complete", "duration_minutes": value}
                response = self.client.post(path, json=operation, headers=headers)
                self.assertEqual(response.status_code, 409, response.json)
        with self.app.app_context():
            self.assertIsNone(db.session.get(SafetyInspectionJob, self.job_id).completed_at)
            self.assertEqual(TimeEntry.query.count(), 0)
            self.assertEqual(SafetyInspectionProtocol.query.count(), 0)

    def test_offline_flat_rate_override_survives_later_surcharge_changes_and_replays(self):
        manager = self.surcharge_manager()
        headers = self.auth(self.craftsman_id)
        data = {"action": "save", "target": "economic_unit:7", "minutes": "10"}
        self.assertEqual(manager.post(self.surcharge_url, data=data).status_code, 302)
        self.assertEqual(self.client.get(self.api_url, headers=headers).json["item"]["suggested_duration_minutes"], 45)
        occurred_at = datetime.combine(date.today() - timedelta(days=1), time(12), ZoneInfo("Europe/Berlin"))
        operation = {"operation_id": str(uuid4()), "job_id": self.job_id, "kind": "complete",
                     "occurred_at": occurred_at.isoformat(), "duration_minutes": 38}
        self.assertEqual(manager.post(self.surcharge_url, data={**data, "minutes": "15"}).status_code, 302)
        path = self.api_url + "/offline-operations"
        response = self.client.post(path, json=operation, headers=headers)
        self.assertEqual(response.status_code, 200, response.json)
        self.assertEqual(self.client.post(path, json=operation, headers=headers).json, response.json)
        with self.app.app_context():
            entry = TimeEntry.query.one()
            self.assertEqual((entry.minutes, entry.work_minutes, entry.service_date), (38, 38, occurred_at.date()))
            self.assertEqual(entry.safety_inspection_job.duration_minutes, 38)
            self.assertIsNone(entry.safety_inspection_job.time_surcharge_minutes)

    def test_categories_can_be_created_assigned_after_publication_and_filtered(self):
        manager = self.web_client(self.manager_id)
        url = "/admin/safety-inspections/categories"
        self.assertEqual(manager.post(url, data={"name": "Spielplatz"}).status_code, 302)
        self.assertEqual(manager.post(url, data={"name": "Pumpenwartung"}).status_code, 302)
        with self.app.app_context():
            category_id = SafetyInspectionCategory.query.filter_by(name="Spielplatz").one().id
            other_id = SafetyInspectionCategory.query.filter_by(name="Pumpenwartung").one().id
        response = manager.post(self.template_url + "/category", data={"category_id": category_id})
        self.assertEqual(response.status_code, 302)
        headers = self.auth(self.craftsman_id)
        response = self.client.get("/api/safety-inspections", query_string={"category_id": category_id}, headers=headers)
        self.assertEqual(response.status_code, 200, response.json)
        self.assertEqual(response.json["items"][0]["template"]["category"], {"id": category_id, "name": "Spielplatz"})
        self.assertEqual(self.client.get("/api/safety-inspections", query_string={"category_id": other_id}, headers=headers).json["items"], [])
        self.assertEqual(self.client.get("/api/safety-inspections?category_id=abc", headers=headers).status_code, 400)
        self.assertEqual(self.web_client(self.craftsman_id).post(url, data={"name": "Verboten"}).status_code, 403)
        manager.post(url, data={"name": "spielplatz"})
        with self.app.app_context():
            self.assertEqual(SafetyInspectionCategory.query.count(), 3)
            self.assertEqual(db.session.get(SafetyInspectionTemplate, self.template_id).category_id, category_id)
        manager.post(self.template_url + "/category", data={"category_id": "999999"})
        with self.app.app_context():
            self.assertEqual(db.session.get(SafetyInspectionTemplate, self.template_id).category_id, category_id)

    def test_work_time_starts_with_weekly_totals_and_details_show_addresses(self):
        today = date.today()
        with self.app.app_context():
            other = User(email="second@example.invalid", display_name="Zweiter Handwerker", craftsman_erp_id=20)
            commission = Commission(code="A-42", apartment_address="Auftragsstraße 8", user_id=self.craftsman_id)
            db.session.add_all([other, commission])
            db.session.flush()
            db.session.add_all([
                TimeEntry(user_id=self.craftsman_id, commission=commission, service_date=today, minutes=90),
                TimeEntry(user=other, service_date=today, minutes=45),
            ])
            db.session.commit()
        foreman = self.web_client(self.foreman_id)
        page = foreman.get("/admin/work-time-reports").get_data(as_text=True)
        self.assertIn('value="week" selected', page)
        self.assertIn("1:30 Std.", page)
        self.assertIn("0:45 Std.", page)
        self.assertNotIn("Erfasste Zeiten", page)
        detail = foreman.get(f"/admin/work-time-reports?user_id={self.craftsman_id}").get_data(as_text=True)
        self.assertIn("Erfasste Zeiten", detail)
        self.assertIn("Auftragsstraße 8", detail)
        self.assertIn("table table-sm align-middle mb-0 datatable", detail)
        review = foreman.get("/admin/performance-reviews?status=all&address=Auftragsstraße&address_sort=asc").get_data(as_text=True)
        self.assertIn("Auftragsstraße 8", review)
        self.assertIn("A-42", review)
        filtered = foreman.get("/admin/performance-reviews?status=all&address=Andere Straße").get_data(as_text=True)
        self.assertNotIn("A-42", filtered)

    def test_wowiport_sync_imports_the_caseworkers_personal_extension(self):
        from app.object_directory import sync_responsible_official_directory
        from app.user_sync import extract_craftsman_phone
        from app.models import utc_now

        row = {"Id": 901, "Person": {"Id": 99, "FirstEmailCommunication": {"Content": "manager@example.invalid"},
               "FirstLandlinePhoneCommunication": {"Content": "+49 2306 123-456"}}}
        with self.app.app_context():
            sync_responsible_official_directory(None, utc_now(), rows=[row])
            db.session.flush()
            self.assertEqual(db.session.get(User, self.manager_id).phone, "+49 2306 123-456")
            self.assertIsNone(db.session.get(User, self.craftsman_id).phone)
            db.session.get(User, self.manager_id).exclude_from_wowiport_sync = True
            row["Person"]["FirstLandlinePhoneCommunication"]["Content"] = "02306 999-111"
            sync_responsible_official_directory(None, utc_now(), rows=[row])
            self.assertEqual(db.session.get(User, self.manager_id).phone, "+49 2306 123-456")
        self.assertEqual(extract_craftsman_phone({"Person": {"Communications": [
            {"CommunicationType": {"Id": 3}, "Content": "0171 2345678"},
            {"CommunicationType": {"Id": 1}, "Content": "02306 123-456"},
        ]}}), "02306 123-456")

    def test_performance_review_sorts_order_addresses_in_both_directions(self):
        with self.app.app_context():
            for code, address in (("LAST-ORDER", "Zweiter Weg 9"), ("FIRST-ORDER", "Am Markt 1")):
                commission = Commission(code=code, apartment_address=address, user_id=self.craftsman_id)
                db.session.add(TimeEntry(user_id=self.craftsman_id, commission=commission, service_date=date.today(), minutes=10))
            db.session.commit()
        foreman = self.web_client(self.foreman_id)
        for direction, first, last in (("asc", "FIRST-ORDER", "LAST-ORDER"), ("desc", "LAST-ORDER", "FIRST-ORDER")):
            page = foreman.get("/admin/performance-reviews", query_string={"status": "all", "address_sort": direction}).get_data(as_text=True)
            self.assertLess(page.index(first), page.index(last))
        searched = foreman.get("/admin/performance-reviews?status=all&q=Am Markt").get_data(as_text=True)
        self.assertIn("FIRST-ORDER", searched)
        self.assertNotIn("LAST-ORDER", searched)

