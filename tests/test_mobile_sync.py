import importlib
import io
import json
import os
import sys
import tempfile
import types
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from threading import Event
from unittest.mock import Mock, patch
from uuid import uuid4

from flask import Flask, abort, jsonify, request, url_for
from flask_jwt_extended import JWTManager, create_access_token, get_jwt_identity
from flask_sqlalchemy import SQLAlchemy
from jinja2 import Environment, FileSystemLoader
from sqlalchemy import text
from sqlalchemy.engine import make_url


class MobileSynchronizationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.directory.cleanup)
        cls.db = SQLAlchemy()
        cls.app = Flask(__name__)
        database_url = os.environ.get("DATLAEUFT_TEST_DATABASE_URL", "sqlite:///" + str(Path(cls.directory.name) / "mobile.sqlite"))
        database = make_url(database_url)
        if database.get_backend_name() != "sqlite" and not (database.database or "").startswith("datlaeuft_test_"):
            raise ValueError("Für diese Tests ist eine eigene Testdatenbank erforderlich.")
        cls.app.config.update(SQLALCHEMY_DATABASE_URI=database_url, JWT_SECRET_KEY="mobile-test-secret-at-least-thirty-two-characters", TESTING=True)
        cls.db.init_app(cls.app)
        JWTManager(cls.app)
        cls.package_name = "_mobile_sync_test_app"
        package = types.ModuleType(cls.package_name)
        package.__path__ = [str(Path(__file__).resolve().parents[1] / "app")]
        extensions = types.ModuleType(cls.package_name + ".extensions")
        extensions.db = cls.db
        api = types.ModuleType(cls.package_name + ".api")

        def current_user():
            user = cls.db.session.get(cls.models.User, int(get_jwt_identity()))
            if user is None or not user.is_active_flag:
                abort(401)
            return user

        def viewable(commission_id, user):
            commission = cls.db.session.get(cls.models.Commission, commission_id)
            if commission is None or commission.deleted_at is not None or commission.local_status == "deleted":
                abort(404)
            if commission.user_id != user.id:
                abort(403)
            return commission

        api.current_api_user = current_user
        api.viewable_commission = viewable
        api.can_edit_commission = lambda commission, user: commission.user_id == user.id
        cls.module_patch = patch.dict(sys.modules, {cls.package_name: package, extensions.__name__: extensions, api.__name__: api})
        cls.module_patch.start()
        cls.addClassCleanup(cls.module_patch.stop)
        cls.models = importlib.import_module(cls.package_name + ".models")
        cls.transactions = importlib.import_module(cls.package_name + ".mobile_transaction")
        cls.sync = importlib.import_module(cls.package_name + ".mobile_sync")
        cls.app.register_blueprint(cls.sync.mobile_sync_bp)
        cls.app.add_url_rule("/admin/sync-health", endpoint="admin.sync_health", view_func=lambda: "")
        cls.app.add_url_rule("/admin/commissions/<int:commission_id>", endpoint="admin.commission_detail", view_func=lambda commission_id: "")

        @cls.app.get("/api/commissions/<int:commission_id>")
        def detail(commission_id):
            commission = viewable(commission_id, current_user())
            return jsonify(item={"id": commission.id, "local_status": commission.local_status, "assigned_user": {"id": commission.user_id}, "can_edit": True, "is_actionable": True, "accepted_appointment_comment": commission.accepted_appointment_comment})

        @cls.app.post("/api/commissions/<int:commission_id>/time")
        def create_time(commission_id):
            user = current_user()
            viewable(commission_id, user)
            data = request.get_json()
            entry = cls.models.TimeEntry(user_id=user.id, commission_id=commission_id, minutes=data["minutes"])
            cls.db.session.add(entry)
            cls.transactions.commit_mobile_changes()
            if data.get("fail_after_commit"):
                return jsonify(message="Abgelehnt"), 422
            if data.get("raise_after_commit"):
                raise RuntimeError("Abbruch")
            if data.get("delivery"):
                cls.transactions.defer_mobile_delivery("commission_status", {"commission_id": commission_id, "event_name": "Test", "reason": "Test", "submitted_by_name": "Test"})
            if data.get("file"):
                path = Path(cls.directory.name) / "upload.jpg"
                path.write_bytes(b"photo")
                cls.transactions.track_mobile_files(path)
                if data.get("fail_file"):
                    return jsonify(message="Abgelehnt"), 422
            return jsonify(item={"id": entry.id, "minutes": entry.minutes}), 201

        @cls.app.post("/api/commissions/<int:commission_id>/start")
        def start(commission_id):
            commission = viewable(commission_id, current_user())
            if commission.local_status != "waiting_for_acceptance":
                return jsonify(message="Auftrag schon bearbeitet."), 409
            commission.local_status = "in_progress"
            cls.transactions.commit_mobile_changes()
            return jsonify(item={"id": commission.id, "local_status": commission.local_status})

        @cls.app.post("/api/commissions/<int:commission_id>/complete")
        def complete(commission_id):
            commission = viewable(commission_id, current_user())
            if commission.local_status != "in_progress":
                return jsonify(message="Auftrag schon bearbeitet."), 409
            body = request.get_json()
            commission.local_status = "done"
            commission.completion_successful = body["completed"]
            commission.completion_reason = body.get("reason")
            commission.completion_submitted_at = cls.sync.utc_now()
            cls.transactions.commit_mobile_changes()
            return jsonify(item={"id": commission.id, "local_status": commission.local_status}), 202

        @cls.app.post("/api/commissions/simple")
        def existing_simple_commission():
            cls.db.session.rollback()
            return jsonify(item={"id": 10})

        @cls.app.post("/api/commissions/<int:commission_id>/materials")
        def material(commission_id):
            commission = viewable(commission_id, current_user())
            quantity = request.get_json()["quantity"]
            stock = (commission.raw_payload or {}).get("stock", 10)
            if stock < quantity:
                return jsonify(message="Nicht genügend Bestand."), 409
            commission.raw_payload = {"stock": stock - quantity}
            cls.transactions.commit_mobile_changes()
            return jsonify(item={"id": 20, "quantity": quantity})

        @cls.app.post("/api/commissions/<int:commission_id>/photos")
        def photo(commission_id):
            user = current_user()
            viewable(commission_id, user)
            content = request.files["photo"].read()
            cls.db.session.add(cls.models.TimeEntry(user_id=user.id, commission_id=commission_id, minutes=1))
            cls.transactions.commit_mobile_changes()
            return jsonify(item={"id": 50, "content": content.hex(), "caption": request.form["caption"]}), 201

        @cls.app.get("/api/commissions/<int:commission_id>/time")
        def times(commission_id):
            viewable(commission_id, current_user())
            return jsonify(items=[{"id": entry.id, "minutes": entry.minutes} for entry in cls.models.TimeEntry.query.filter_by(commission_id=commission_id).all()])

        @cls.app.get("/api/commissions/<int:commission_id>/completion-check")
        def completion_check(commission_id):
            commission = viewable(commission_id, current_user())
            if commission.local_status == "canceled":
                abort(403)
            return jsonify(ready=True)

        @cls.app.post("/api/commissions/<int:commission_id>/infos/read")
        def read_infos(commission_id):
            commission = viewable(commission_id, current_user())
            commission.raw_payload = {"read": request.get_json()["items"]}
            cls.transactions.commit_mobile_changes()
            return jsonify(total=0, by_commission={})

        cls.tables = [model.__table__ for model in (
            cls.models.User, cls.models.Commission, cls.models.TimeEntry,
            cls.models.MobileSyncOperation, cls.models.MobileSyncDelivery, cls.models.MobileSyncReport, cls.models.MobileSyncConflict,
            cls.models.ErpOutboxOperation, cls.models.ProcessInfo,
        )]
        cls.tables.extend([cls.models.ExternalCraftsman.__table__, cls.models.AuditLog.__table__])

    def setUp(self):
        self.context = self.app.app_context()
        self.context.push()
        self.addCleanup(self.context.pop)
        self.addCleanup(self.db.session.remove)
        with self.db.engine.begin() as connection:
            if connection.dialect.name in {"mysql", "mariadb"}:
                connection.execute(text("SET FOREIGN_KEY_CHECKS=0"))
            self.db.metadata.drop_all(connection, tables=self.tables)
            self.db.metadata.create_all(connection, tables=self.tables)
            if connection.dialect.name in {"mysql", "mariadb"}:
                connection.execute(text("SET FOREIGN_KEY_CHECKS=1"))
        self.db.session.add_all([self.models.User(id=1, email="one@example.invalid", display_name="One"), self.models.User(id=2, email="two@example.invalid", display_name="Two")])
        self.db.session.add(self.models.Commission(id=10, user_id=1, erp_id=100, erp_idnum="100", local_status="waiting_for_acceptance"))
        self.db.session.commit()
        self.headers = {"Authorization": "Bearer " + create_access_token(identity="1")}
        self.client = self.app.test_client()
        self.base = {"path": "/api/commissions/10", "query": [], "value": {"local_status": "waiting_for_acceptance", "assigned_user": {"id": 1}, "can_edit": True, "is_actionable": True, "accepted_appointment_from": None, "accepted_appointment_to": None, "accepted_appointment_comment": None, "accepted_appointment_is_manual": None, "accepted_appointment_has_time": None}}

    def operation(self, **values):
        result = {"id": str(uuid4()), "path": "/api/commissions/10/time", "method": "POST", "body": {"minutes": 60}, "base": self.base}
        result.update(values)
        return result

    def post(self, operation):
        return self.client.post("/api/mobile/offline-operations", json=operation, headers=self.headers)

    def test_synchronization_reports_are_replaced_and_cleared_per_device_and_account(self):
        url = "/api/mobile/synchronization-report"
        device = str(uuid4())
        second_device = str(uuid4())
        entry = {
            "module": "commissions", "title": "Zeitbuchung", "entity_id": 10,
            "created_at": "2026-11-23T09:00:00+01:00", "error": "Der Auftragsstand wurde geändert.",
            "error_code": "conflict", "details": {"body": "technical details"},
        }
        report = {
            "device_id": device, "app_version": "2.1.0", "app_build": "57",
            "total_entries": 1, "entries": [entry], "user_id": 2,
        }
        self.assertEqual(self.client.put(url, json=report).status_code, 401)
        self.assertEqual(self.client.put(url, headers=self.headers, json=report).status_code, 200)
        model = self.models.MobileSyncReport
        stored = self.db.session.get(model, (1, device))
        self.assertIsNotNone(stored)
        self.assertEqual((stored.app_version, stored.app_build), ("2.1.0", "57"))
        self.assertEqual(stored.entries[0]["created_at"], "2026-11-23T08:00:00+00:00")
        self.assertNotIn("details", stored.entries[0])
        self.assertIsNone(self.db.session.get(model, (2, device)))

        other = {"Authorization": "Bearer " + create_access_token(identity="2")}
        self.assertEqual(self.client.put(url, headers=other, json=report).status_code, 200)
        self.assertEqual(self.client.put(url, headers=self.headers, json={**report, "device_id": second_device}).status_code, 200)
        pending = {**entry, "module": "inspections", "title": "Prüfergebnis", "error": None}
        updated = {**report, "app_build": "58", "entries": [pending]}
        self.assertEqual(self.client.put(url, headers=self.headers, json=updated).status_code, 200)
        self.db.session.expire_all()
        stored = self.db.session.get(model, (1, device))
        self.assertEqual(stored.app_build, "58")
        self.assertEqual(stored.entries[0]["error"], "")
        self.assertEqual(stored.entries[0]["error_code"], "")
        self.assertEqual(model.query.count(), 3)

        invalid = {**updated, "entries": [{**pending, "module": "entire_queue"}]}
        self.assertEqual(self.client.put(url, headers=self.headers, json=invalid).status_code, 400)
        cleared = {**report, "entries": [], "total_entries": 0}
        for _ in range(2):
            self.assertEqual(self.client.put(url, headers=self.headers, json=cleared).status_code, 200)
        self.assertEqual(model.query.count(), 2)
        self.assertIsNotNone(self.db.session.get(model, (2, device)))
        self.assertIsNotNone(self.db.session.get(model, (1, second_device)))

    def test_inspection_detail_issues_are_cleared_per_user_and_job_without_touching_device_reports(self):
        reports = importlib.import_module(self.package_name + ".mobile_sync_reports")
        model = self.models.MobileSyncReport
        device = str(uuid4())
        reports.store_mobile_sync_report(1, {
            "device_id": device, "app_version": "2.1.0", "app_build": "57",
            "total_entries": 1, "entries": [{"module": "inspections", "title": "Prüfergebnis", "entity_id": 10}],
        })
        reports.update_inspection_detail_issues(1, [10, 11], {10, 11})
        reports.update_inspection_detail_issues(1, [10], {10})
        reports.update_inspection_detail_issues(2, [10], {10})
        self.assertEqual(model.query.count(), 4)
        reports.update_inspection_detail_issues(1, [10], set())
        self.assertEqual(model.query.count(), 3)
        self.assertEqual(self.db.session.get(model, (1, device)).entries[0]["title"], "Prüfergebnis")
        outstanding = {
            (row.user_id, row.entries[0]["entity_id"])
            for row in model.query.all() if row.device_id != device
        }
        self.assertEqual(outstanding, {(1, 11), (2, 10)})

    def test_report_request_details_keep_statuses_but_exclude_queries_and_other_payload(self):
        device = str(uuid4())
        url = "/api/mobile/synchronization-report"
        entry = {
            "module": "commissions", "title": "Daten konnten nicht aktualisiert werden", "error": "Bitte prüfen",
            "requests": [
                {"method": "GET", "path": "/api/time-tasks/search?query=private#fragment", "http_status": 404, "body": "private"},
                {"method": "POST", "path": "/api/mobile/offline-data", "http_status": None},
            ],
            "total_requests": 25,
        }
        report = {"device_id": device, "app_version": "2.1.0", "app_build": "58", "total_entries": 1, "entries": [entry]}
        self.assertEqual(self.client.put(url, headers=self.headers, json=report).status_code, 200)
        stored = self.db.session.get(self.models.MobileSyncReport, (1, device))
        expected = [
            {"method": "GET", "path": "/api/time-tasks/search", "http_status": 404},
            {"method": "POST", "path": "/api/mobile/offline-data", "http_status": None},
        ]
        self.assertEqual(stored.entries[0]["requests"], expected)
        self.assertEqual(stored.entries[0]["total_requests"], 25)
        invalid_requests = [
            "invalid", {}, [None], expected * 11,
            [{"method": "GET", "path": "https://example.invalid/api/commissions", "http_status": 404}],
            [{"method": "TRACE", "path": "/api/commissions", "http_status": 404}],
            [{"method": "GET", "path": "/api/commissions\n", "http_status": 404}],
            *[[{"method": "GET", "path": "/api/commissions", "http_status": value}] for value in (True, 99, 600, "404", 404.5)],
        ]
        for requests in invalid_requests:
            with self.subTest(requests=requests):
                invalid = {**report, "entries": [{**entry, "requests": requests}]}
                self.assertEqual(self.client.put(url, headers=self.headers, json=invalid).status_code, 400)
        for count in (True, -1, 1, 2**31):
            invalid = {**report, "entries": [{**entry, "total_requests": count}]}
            self.assertEqual(self.client.put(url, headers=self.headers, json=invalid).status_code, 400)
        self.db.session.expire_all()
        self.assertEqual(self.db.session.get(self.models.MobileSyncReport, (1, device)).entries[0]["requests"], expected)
        self.assertEqual(self.client.put(url, headers=self.headers, json={**report, "entries": [{**entry, "requests": [], "total_requests": 0}]}).status_code, 200)

    def test_sync_report_fragment_supports_old_reports_and_escapes_request_paths(self):
        directory = Path(__file__).resolve().parents[1] / "app" / "templates"
        environment = Environment(loader=FileSystemLoader(directory), autoescape=True)
        entry = {"module": "commissions", "title": "Lesebestätigung", "entity_id": 10,
                 "time_label": "02.12.2026 10:00", "error": "Bitte prüfen", "error_code": "rejected"}
        devices = [
            {"id": "legacy", "app_version": "1.8.2", "app_build": "81", "reported_at": "02.12.2026", "total_entries": 1, "entries": [entry]},
            {"id": "current", "app_version": "2.1.0", "app_build": "58", "reported_at": "02.12.2026", "total_entries": 1,
             "entries": [{**entry, "requests": [{"method": "POST", "path": "/api/<script>alert(1)</script>", "http_status": 409},
                                               {"method": "GET", "path": "/api/commissions", "http_status": None}], "total_requests": 22}]},
        ]
        page = environment.get_template("admin/_mobile_sync_reports.html").render(mobile_sync_users=[{"name": "Test", "devices": devices}])
        self.assertIn("App-Version 1.8.2", page)
        self.assertIn("Lesebestätigung", page)
        self.assertIn("HTTP 409", page)
        self.assertIn("HTTP-Status nicht erfasst", page)
        self.assertIn("2 von 22 Anfragen", page)
        self.assertNotIn("<script>", page)
        self.assertIn("&lt;script&gt;", page)

    def test_snapshot_invalid_resources_do_not_prevent_valid_reads_or_bypass_the_allowlist(self):
        resources = [
            {"path": "/api/commissions/10"}, {"path": "/admin/users"},
            {"path": "/api/commissions/10", "query": [{"name": "q", "value": None}]},
            "invalid", {"path": "/api/commissions/10/time"},
        ]
        with patch.object(self.sync, "dispatch", wraps=self.sync.dispatch) as dispatch:
            response = self.client.post("/api/mobile/offline-data", json={"resources": resources}, headers=self.headers)
        self.assertEqual(response.status_code, 200)
        items = response.json["items"]
        self.assertEqual([item["status"] for item in items], [200, 400, 400, 400, 200])
        self.assertEqual(items[0]["payload"]["item"]["id"], 10)
        self.assertEqual(items[-1]["payload"], {"items": []})
        self.assertEqual([call.args[0] for call in dispatch.call_args_list], ["/api/commissions/10", "/api/commissions/10/time"])
        for index in (1, 2, 3):
            self.assertEqual((items[index]["index"], items[index]["payload"]["code"]), (index, "invalid_resource"))
        self.assertEqual(self.models.TimeEntry.query.count(), 0)
        self.assertEqual(self.db.session.get(self.models.Commission, 10).local_status, "waiting_for_acceptance")

    def test_snapshot_invalid_envelopes_do_not_dispatch_any_resource(self):
        for body in (["invalid"], {}, {"resources": []}, {"resources": [{"path": "/api/commissions/10"}] * 31}):
            with self.subTest(body=body), patch.object(self.sync, "dispatch") as dispatch:
                response = self.client.post("/api/mobile/offline-data", json=body, headers=self.headers)
                self.assertEqual(response.status_code, 400)
                dispatch.assert_not_called()

    def test_retry_returns_receipt_without_duplicate_booking(self):
        operation = self.operation()
        first = self.post(operation)
        second = self.post(operation)
        self.assertEqual(first.status_code, 200, first.json)
        self.assertEqual(second.json, first.json)
        self.assertEqual(self.models.TimeEntry.query.count(), 1)
        self.assertEqual(self.models.MobileSyncOperation.query.count(), 1)

    def test_operation_id_cannot_be_reused_for_changed_data(self):
        operation = self.operation()
        self.assertEqual(self.post(operation).status_code, 200)
        operation["body"]["minutes"] = 120
        self.assertEqual(self.post(operation).status_code, 409)
        self.assertEqual(self.models.TimeEntry.query.count(), 1)

    def test_rejection_rolls_back_even_after_inner_commit(self):
        response = self.post(self.operation(body={"minutes": 60, "fail_after_commit": True}))
        self.assertEqual(response.status_code, 422)
        self.assertEqual(self.models.TimeEntry.query.count(), 0)
        self.assertEqual(self.models.MobileSyncOperation.query.count(), 0)

    def test_existing_order_returned_after_inner_rollback_still_receives_confirmation(self):
        operation = self.operation(path="/api/commissions/simple", body={})
        operation.pop("base")
        result = self.post(operation)
        self.assertEqual(result.status_code, 200, result.json)
        self.assertEqual(self.models.MobileSyncOperation.query.count(), 1)
        self.assertEqual(self.post(operation).json, result.json)

    def test_exception_rolls_back_even_after_inner_commit(self):
        with self.assertLogs(self.app.logger, level="ERROR"):
            response = self.post(self.operation(body={"minutes": 60, "raise_after_commit": True}))
        self.assertEqual(response.status_code, 503)
        self.assertEqual(self.models.TimeEntry.query.count(), 0)

    def test_server_change_is_reported_without_overwriting(self):
        commission = self.db.session.get(self.models.Commission, 10)
        commission.local_status = "done"
        self.db.session.commit()
        response = self.post(self.operation())
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json["code"], "conflict")
        self.assertEqual(self.models.TimeEntry.query.count(), 0)

    def test_conflict_snapshots_survive_rollback_render_safely_and_resolve_on_success(self):
        commission = self.db.session.get(self.models.Commission, 10)
        commission.local_status = "done"
        self.db.session.commit()
        operation = self.operation(body={"minutes": 60, "note": "<script>alert(1)</script>" + "x" * 5000, "secret_field": "discard-this"})
        operation["base"]["value"]["assigned_user"]["display_name"] = "<script>alert(2)</script>"
        for _ in range(2):
            response = self.post(operation)
            self.assertEqual((response.status_code, response.json["code"]), (409, "conflict"))
        model = self.models.MobileSyncConflict
        row = self.db.session.get(model, (1, operation["id"]))
        self.assertEqual((model.query.count(), row.attempts), (1, 2))
        self.assertEqual(row.details["base"]["local_status"], "waiting_for_acceptance")
        self.assertEqual(row.details["current"]["local_status"], "done")
        self.assertTrue(row.details["truncated"])
        self.assertLessEqual(len(row.details["local"]["note"]), 1001)
        self.assertNotIn("secret_field", row.details["local"])
        self.assertIsNone(self.db.session.get(model, (2, operation["id"])))
        self.assertEqual(self.models.MobileSyncOperation.query.count(), 0)
        self.assertEqual(self.models.TimeEntry.query.count(), 0)
        conflicts = importlib.import_module(self.package_name + ".mobile_sync_conflicts")
        with self.app.test_request_context("/admin/sync-health?conflict_state=unconfirmed"):
            context = conflicts.mobile_sync_conflict_context()
            environment = Environment(loader=FileSystemLoader(Path(__file__).resolve().parents[1] / "app/templates"), autoescape=True)
            page = environment.get_template("admin/_mobile_sync_conflicts.html").render(mobile_sync_conflicts=context, url_for=url_for)
            self.assertEqual(context["pagination"].total, 1)
            self.assertIn("Wartet auf Annahme", page)
            self.assertIn("Erledigt", page)
            self.assertIn("Erfolg nicht bestätigt", page)
            self.assertIn(operation["id"], page)
            self.assertNotIn("<script>", page)
            self.assertIn("table-warning", page)
        operation["base"]["value"] = self.sync.normalized_value("/api/commissions/10", self.client.get("/api/commissions/10", headers=self.headers).json)
        self.assertEqual(self.post(operation).status_code, 200)
        self.assertEqual(self.post(operation).status_code, 200)
        self.db.session.expire_all()
        row = self.db.session.get(model, (1, operation["id"]))
        self.assertIsNotNone(row.resolved_at)
        self.assertEqual(row.details["base"]["local_status"], "waiting_for_acceptance")
        self.assertEqual(self.models.TimeEntry.query.count(), 1)
        row.resolved_at = None
        self.db.session.commit()
        with self.app.test_request_context("/admin/sync-health?conflict_state=resolved"):
            context = conflicts.mobile_sync_conflict_context()
            self.assertEqual(context["pagination"].total, 1)
            self.assertTrue(context["items"][0]["confirmed"])
        with self.app.test_request_context("/admin/sync-health?conflict_state=unconfirmed"):
            self.assertEqual(conflicts.mobile_sync_conflict_context()["pagination"].total, 0)
        last_seen = conflicts.ensure_utc(row.last_seen_at)
        with patch.object(conflicts, "utc_now", side_effect=[last_seen - timedelta(seconds=1), self.sync.utc_now()]):
            conflicts.store_mobile_sync_conflict(
                1, operation["id"], 10, "POST", operation["path"], "/api/commissions/10",
                {"local_status": "open"}, row.details["current"], operation["body"],
            )
        row = self.db.session.get(model, (1, operation["id"]))
        self.assertIsNotNone(row.resolved_at)
        self.assertEqual(row.details["base"]["local_status"], "waiting_for_acceptance")
        self.assertEqual(conflicts.ensure_utc(row.last_seen_at), last_seen)
        commission = self.db.session.get(self.models.Commission, 10)
        commission.local_status = "in_progress"
        self.db.session.commit()
        next_operation = self.operation(predecessor_id=operation["id"])
        next_operation["base"]["value"]["local_status"] = "waiting_for_acceptance"
        self.assertEqual(self.post(next_operation).status_code, 409)
        next_row = self.db.session.get(model, (1, next_operation["id"]))
        self.assertEqual(next_row.details["predecessor_id"], operation["id"])
        self.assertEqual(next_row.details["submitted_base"]["local_status"], "waiting_for_acceptance")
        self.assertEqual(next_row.details["base"]["local_status"], "done")

    def test_conflict_migration_preserves_existing_orders_and_roundtrips(self):
        from alembic.migration import MigrationContext
        from alembic.operations import Operations

        path = Path(__file__).resolve().parents[1] / "migrations/versions/1f7c9a2d4b68_mobile_sync_conflicts.py"
        spec = importlib.util.spec_from_file_location("mobile_sync_conflict_migration", path)
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        self.assertEqual(migration.down_revision, "e06ab8c2d435")
        self.db.session.rollback()
        table = self.models.MobileSyncConflict.__table__
        with self.db.engine.begin() as connection:
            original = connection.execute(text("SELECT id, erp_id, local_status FROM commission ORDER BY id")).all()
            table.drop(connection)
            with Operations.context(MigrationContext.configure(connection)):
                migration.upgrade()
                connection.execute(table.insert(), {
                    "user_id": 1, "operation_id": str(uuid4()), "commission_id": 10,
                    "method": "POST", "path": "/api/commissions/10/complete", "base_path": "/api/commissions/10",
                    "details": {"base": {"local_status": "in_progress"}, "current": {"local_status": "done"}},
                    "first_seen_at": self.sync.utc_now(), "last_seen_at": self.sync.utc_now(), "attempts": 1,
                })
                self.assertEqual(connection.execute(table.select()).one().details["current"]["local_status"], "done")
                self.assertEqual(connection.execute(text("SELECT id, erp_id, local_status FROM commission ORDER BY id")).all(), original)
                migration.downgrade()
                migration.upgrade()
            self.assertEqual(connection.execute(table.select()).all(), [])
            self.assertEqual(connection.execute(text("SELECT id, erp_id, local_status FROM commission ORDER BY id")).all(), original)

    def test_own_previous_change_can_be_followed_by_booking(self):
        start = self.operation(path="/api/commissions/10/start", body={})
        self.assertEqual(self.post(start).status_code, 200)
        response = self.post(self.operation(predecessor_id=start["id"]))
        self.assertEqual(response.status_code, 200, response.json)
        self.assertEqual(self.models.TimeEntry.query.count(), 1)

    def test_missing_predecessor_blocks_booking(self):
        response = self.post(self.operation(predecessor_id=str(uuid4())))
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json["code"], "dependency_pending")
        self.assertEqual(self.models.TimeEntry.query.count(), 0)

    def test_comparison_stand_is_required(self):
        operation = self.operation(path="/api/commissions/10/start", body={})
        operation.pop("base")
        self.assertEqual(self.post(operation).status_code, 409)
        self.assertEqual(self.models.TimeEntry.query.count(), 0)

    def test_unlisted_paths_cannot_be_dispatched(self):
        for path in ["https://example.invalid/api/commissions/10/time", "/api/inventory/transfer", "/api/commissions/10/../../admin", "/api/mobile/offline-operations"]:
            self.assertEqual(self.post(self.operation(path=path)).status_code, 400)

    def test_snapshot_obeys_permissions(self):
        self.headers = {"Authorization": "Bearer " + create_access_token(identity="2")}
        response = self.client.post("/api/mobile/offline-data", json={"resources": [{"path": "/api/commissions/10", "query": []}]}, headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["items"][0]["status"], 403)
        self.assertNotIn("item", response.json["items"][0]["payload"] or {})
        self.assertEqual(response.json["items"][0]["payload"]["code"], "commission_unavailable")

    def test_subresource_errors_distinguish_an_unavailable_parent_from_an_unavailable_resource(self):
        url = "/api/mobile/offline-data"
        resource = {"path": "/api/commissions/10/completion-check", "query": []}
        commission = self.db.session.get(self.models.Commission, 10)
        for status in ("canceled", "deleted"):
            commission.local_status = status
            self.db.session.commit()
            response = self.client.post(url, json={"resources": [resource]}, headers=self.headers)
            item = response.json["items"][0]
            self.assertEqual((item["status"], item["payload"]["code"]), (403, "resource_unavailable") if status == "canceled" else (404, "commission_unavailable"))
        commission.local_status = "open"
        commission.user_id = 2
        self.db.session.commit()
        response = self.client.post(url, json={"resources": [resource]}, headers=self.headers)
        self.assertEqual(response.json["items"][0]["payload"]["code"], "commission_unavailable")
        self.assertEqual(response.json["items"][0]["status"], 403)

    def test_canceled_orders_can_acknowledge_visible_infos_without_accepting_bookings(self):
        commission = self.db.session.get(self.models.Commission, 10)
        commission.local_status = "canceled"
        commission.review_resolved_at = self.sync.utc_now()
        self.db.session.commit()
        operation = self.operation(path="/api/commissions/10/infos/read", body={"items": [{"id": "info", "version": 1}]})
        operation.pop("base")
        response = self.post(operation)
        self.assertEqual(response.status_code, 200, response.json)
        self.assertEqual(self.post(operation).json, response.json)
        self.assertEqual(commission.raw_payload, {"read": [{"id": "info", "version": 1}]})
        booking = self.post(self.operation())
        self.assertEqual((booking.status_code, booking.json["code"]), (409, "commission_closed"))

    def test_late_rejection_is_acknowledged_only_after_its_reason_is_preserved(self):
        commission = self.db.session.get(self.models.Commission, 10)
        commission.local_status = "canceled"
        commission.status_id = 10
        commission.erp_sync_state = "synced"
        commission.completion_reason = "Stornierung aus dem Büro"
        commission.review_resolved_at = self.sync.utc_now()
        self.db.session.commit()
        operation = self.operation(path="/api/commissions/10/reject", body={"reason": "  Nicht zuständig.  "}, predecessor_id=str(uuid4()))
        other_headers = {"Authorization": "Bearer " + create_access_token(identity="2")}
        self.assertEqual(self.client.post("/api/mobile/offline-operations", json=operation, headers=other_headers).status_code, 403)
        blank = {**operation, "body": {"reason": " "}}
        self.assertEqual(self.post(blank).status_code, 400)
        original_audit = self.sync.audit

        def interrupted_audit(*args, **kwargs):
            original_audit(*args, **kwargs)
            raise RuntimeError("Speicherung unterbrochen")

        with patch.object(self.sync, "audit", side_effect=interrupted_audit), self.assertLogs(self.app.logger, level="ERROR"):
            self.assertEqual(self.post(operation).status_code, 503)
        self.assertEqual(self.models.AuditLog.query.count(), 0)
        self.assertEqual(self.models.MobileSyncOperation.query.count(), 0)
        response = self.post(operation)
        self.assertEqual(response.status_code, 200, response.json)
        self.assertTrue(response.json["superseded"])
        self.assertNotIn("already_applied", response.json)
        self.assertEqual(response.json["payload"]["item"]["local_status"], "canceled")
        self.assertEqual(self.post(operation).json, response.json)
        entry = self.models.AuditLog.query.one()
        self.assertEqual((entry.action, entry.entity_type, entry.entity_id, entry.actor_user_id), ("commission.reject.superseded", "commission", "10", 1))
        self.assertEqual(entry.metadata_json, {"reason": "Nicht zuständig.", "operation_id": operation["id"], "local_status": "canceled"})
        self.assertEqual(self.models.MobileSyncOperation.query.count(), 1)
        self.assertEqual(self.models.ErpOutboxOperation.query.count(), 0)
        self.assertEqual(self.models.MobileSyncDelivery.query.count(), 0)
        self.db.session.refresh(commission)
        self.assertEqual((commission.local_status, commission.status_id, commission.erp_sync_state, commission.completion_reason), ("canceled", 10, "synced", "Stornierung aus dem Büro"))
        self.assertEqual(self.post({**operation, "body": {"reason": "Anderer Grund"}}).status_code, 409)
        booking = self.post(self.operation())
        self.assertEqual((booking.status_code, booking.json["code"]), (409, "commission_closed"))
        commission.local_status = "completion_review"
        self.db.session.commit()
        reviewed = self.post({**operation, "id": str(uuid4())})
        self.assertEqual((reviewed.status_code, reviewed.json["code"]), (409, "commission_closed"))
        self.assertEqual(self.models.AuditLog.query.count(), 1)
        self.assertEqual(self.models.TimeEntry.query.count(), 0)

    def test_delivery_is_atomic_and_not_created_again_on_retry(self):
        operation = self.operation(body={"minutes": 60, "delivery": True})
        self.assertEqual(self.post(operation).status_code, 200)
        self.assertEqual(self.post(operation).status_code, 200)
        self.assertEqual(self.models.MobileSyncDelivery.query.count(), 1)

    def test_failed_upload_files_are_removed(self):
        response = self.post(self.operation(body={"minutes": 60, "file": True, "fail_file": True}))
        self.assertEqual(response.status_code, 422)
        self.assertFalse((Path(self.directory.name) / "upload.jpg").exists())

    def test_successful_upload_files_remain(self):
        response = self.post(self.operation(body={"minutes": 60, "file": True}))
        self.assertEqual(response.status_code, 200)
        self.assertTrue((Path(self.directory.name) / "upload.jpg").exists())
        (Path(self.directory.name) / "upload.jpg").unlink()

    def test_receipts_are_scoped_to_the_user(self):
        operation = self.operation()
        self.assertEqual(self.post(operation).status_code, 200)
        self.headers = {"Authorization": "Bearer " + create_access_token(identity="2")}
        response = self.post(operation)
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.models.TimeEntry.query.count(), 1)

    def test_material_is_not_booked_twice(self):
        operation = self.operation(path="/api/commissions/10/materials", body={"quantity": 3})
        self.assertEqual(self.post(operation).status_code, 200)
        self.assertEqual(self.post(operation).status_code, 200)
        self.db.session.expire_all()
        self.assertEqual(self.db.session.get(self.models.Commission, 10).raw_payload["stock"], 7)

    def test_concurrent_retries_create_only_one_booking(self):
        operation = self.operation()
        def submit():
            with self.app.test_client() as client:
                return client.post("/api/mobile/offline-operations", json=operation, headers=self.headers).status_code
        with ThreadPoolExecutor(max_workers=2) as executor:
            statuses = list(executor.map(lambda _: submit(), range(2)))
        for status in statuses:
            if status == 503:
                self.assertEqual(self.post(operation).status_code, 200)
            else:
                self.assertEqual(status, 200)
        self.db.session.expire_all()
        self.assertEqual(self.models.TimeEntry.query.count(), 1)
        self.assertEqual(self.models.MobileSyncOperation.query.count(), 1)

    def test_receipt_query_does_not_expose_other_users(self):
        operation = self.operation()
        self.assertEqual(self.post(operation).status_code, 200)
        response = self.client.get("/api/mobile/offline-operations/" + operation["id"], headers=self.headers)
        self.assertEqual(response.status_code, 200)
        other = {"Authorization": "Bearer " + create_access_token(identity="2")}
        response = self.client.get("/api/mobile/offline-operations/" + operation["id"], headers=other)
        self.assertEqual(response.status_code, 404)

    def test_numeric_versions_allow_json_number_roundtrips(self):
        self.assertTrue(self.sync.same_value({"quantity": 1.0}, {"quantity": 1}))
        self.assertFalse(self.sync.same_value({"can_edit": True}, {"can_edit": 1}))

    def test_additive_booking_does_not_require_unchanged_parent(self):
        commission = self.db.session.get(self.models.Commission, 10)
        commission.local_status = "in_progress"
        self.db.session.commit()
        operation = self.operation()
        operation.pop("base")
        self.assertEqual(self.post(operation).status_code, 200)
        self.assertEqual(self.models.TimeEntry.query.count(), 1)

    def test_booking_waits_for_erp_confirmation_and_can_retry(self):
        commission = self.db.session.get(self.models.Commission, 10)
        commission.erp_idnum = None
        self.db.session.commit()
        operation = self.operation()
        response = self.post(operation)
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json["code"], "awaiting_erp")
        self.assertEqual(self.models.MobileSyncOperation.query.count(), 0)
        commission.erp_idnum = "100"
        self.db.session.commit()
        self.assertEqual(self.post(operation).status_code, 200)
        self.assertEqual(self.models.TimeEntry.query.count(), 1)

    def test_additive_booking_still_waits_for_its_predecessor(self):
        operation = self.operation(predecessor_id=str(uuid4()))
        operation.pop("base")
        response = self.post(operation)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json["code"], "dependency_pending")
        self.assertEqual(self.models.TimeEntry.query.count(), 0)

    def test_same_start_from_two_devices_creates_a_receipt_for_both(self):
        tablet = self.operation(path="/api/commissions/10/start", body={})
        phone = self.operation(path=tablet["path"], body={})
        self.assertEqual(self.post(tablet).status_code, 200)
        response = self.post(phone)
        self.assertEqual(response.status_code, 200, response.json)
        self.assertTrue(response.json["already_applied"])
        self.assertEqual(self.post(phone).json, response.json)
        close = self.operation(path="/api/commissions/10/complete", body={"completed": True}, predecessor_id=phone["id"])
        self.assertEqual(self.post(close).status_code, 200)
        self.assertEqual(self.models.MobileSyncOperation.query.count(), 3)

    def test_completion_requires_the_same_result_to_be_reconciled(self):
        commission = self.db.session.get(self.models.Commission, 10)
        commission.local_status = "in_progress"
        self.db.session.commit()
        self.base["value"]["local_status"] = "in_progress"
        body = {"completed": True, "reason": "Erledigt"}
        path = "/api/commissions/10/complete"
        self.assertEqual(self.post(self.operation(path=path, body=body)).status_code, 200)
        response = self.post(self.operation(path=path, body=body))
        self.assertEqual(response.status_code, 200, response.json)
        self.assertTrue(response.json["already_applied"])
        for different in ({**body, "reason": "Andere Angaben"}, {**body, "tenant_charge": True}, {**body, "completed": False}):
            response = self.post(self.operation(path=path, body=different))
            self.assertEqual(response.status_code, 409)
        self.assertEqual(self.models.MobileSyncOperation.query.count(), 2)

    def test_fresh_baseline_wins_over_historical_receipt(self):
        start = self.operation(path="/api/commissions/10/start", body={})
        self.assertEqual(self.post(start).status_code, 200)
        commission = self.db.session.get(self.models.Commission, 10)
        commission.accepted_appointment_comment = "Neuer Termin"
        self.db.session.commit()
        self.base["value"].update(local_status="in_progress", accepted_appointment_comment="Neuer Termin")
        result = self.post(self.operation(predecessor_id=start["id"]))
        self.assertEqual(result.status_code, 200, result.json)

    def test_unrelated_appointment_does_not_prevent_start(self):
        commission = self.db.session.get(self.models.Commission, 10)
        commission.accepted_appointment_comment = "Neuer Termin"
        self.db.session.commit()
        response = self.post(self.operation(path="/api/commissions/10/start", body={}))
        self.assertEqual(response.status_code, 200, response.json)

    def test_removed_and_closed_orders_have_terminal_results(self):
        commission = self.db.session.get(self.models.Commission, 10)
        for status, expected in (("canceled", (409, "commission_closed")), ("deleted", (404, "commission_unavailable"))):
            commission.local_status = status
            self.db.session.commit()
            response = self.post(self.operation())
            self.assertEqual((response.status_code, response.json["code"]), expected)
        commission.local_status = "completion_review"
        commission.review_resolved_at = self.sync.utc_now()
        self.db.session.commit()
        response = self.post(self.operation())
        self.assertEqual((response.status_code, response.json["code"]), (409, "commission_closed"))
        self.assertEqual(self.models.MobileSyncOperation.query.count(), 0)

    def test_identical_unseen_booking_from_second_device_requires_confirmation(self):
        first_device, second_device = str(uuid4()), str(uuid4())
        first = self.post(self.operation(device_id=first_device))
        self.assertEqual(first.status_code, 200, first.json)
        second = self.operation(device_id=second_device)
        conflict = self.post(second)
        self.assertEqual((conflict.status_code, conflict.json["code"]), (409, "duplicate_booking"))
        self.assertEqual(self.models.TimeEntry.query.count(), 1)
        second["confirm_duplicate"] = True
        confirmed = self.post(second)
        self.assertEqual(confirmed.status_code, 200, confirmed.json)
        self.assertEqual(self.post(second).json, confirmed.json)
        later = self.operation(device_id=first_device, known_booking_ids=[confirmed.json["payload"]["item"]["id"]])
        self.assertEqual(self.post(later).status_code, 200)
        self.assertEqual(self.models.TimeEntry.query.count(), 3)

    def test_order_does_not_hold_same_users_other_order(self):
        if self.db.engine.dialect.name == "sqlite":
            self.skipTest("SQLite sperrt Schreibtransaktionen datenbankweit.")
        self.db.session.add(self.models.Commission(id=11, user_id=1, erp_id=101, erp_idnum="101", local_status="in_progress"))
        self.db.session.commit()
        first = self.operation()
        second = self.operation(path="/api/commissions/11/time")
        first.pop("base")
        second.pop("base")
        waiting, release = Event(), Event()
        dispatch = self.sync.dispatch

        def blocked_dispatch(path, method="GET", **options):
            if path == first["path"] and method == "POST":
                waiting.set()
                if not release.wait(12):
                    raise TimeoutError()
            return dispatch(path, method, **options)

        def submit(operation):
            with self.app.test_client() as client:
                return client.post("/api/mobile/offline-operations", json=operation, headers=self.headers)

        with patch.object(self.sync, "dispatch", side_effect=blocked_dispatch), ThreadPoolExecutor(max_workers=2) as executor:
            paused = executor.submit(submit, first)
            try:
                self.assertTrue(waiting.wait(5))
                other = executor.submit(submit, second).result(timeout=5)
                self.assertEqual(other.status_code, 200, other.json)
            finally:
                release.set()
            self.assertEqual(paused.result(timeout=5).status_code, 200)

    def test_server_issues_and_retries_are_scoped_to_user(self):
        self.db.session.add(self.models.Commission(id=11, user_id=2))
        self.db.session.flush()
        for user_id, commission_id in [(1, 10), (2, 11)]:
            self.db.session.add(self.models.ErpOutboxOperation(commission_id=commission_id, operation_type="create_commission", idempotency_key=str(uuid4()), state="failed", last_error=f"ERP {user_id}", available_at=self.sync.utc_now() + timedelta(hours=1)))
            self.db.session.add(self.models.ProcessInfo(id=str(uuid4()), process_erp_id=commission_id, sender_user_id=user_id, direction="craftsman", body="Text", erp_body="Text", state="uncertain", last_error=f"Info {user_id}"))
        self.db.session.commit()
        response = self.client.get("/api/mobile/delivery-issues", headers=self.headers)
        messages = [item["message"] for item in response.json["items"]]
        self.assertEqual(len(messages), 2)
        self.assertTrue(any("ERP 1" in message for message in messages))
        self.assertTrue(any("Info 1" in message for message in messages))
        self.assertFalse(any("ERP 2" in message or "Info 2" in message for message in messages))
        self.assertEqual(self.client.post("/api/mobile/delivery-issues/retry", headers=self.headers).status_code, 200)
        self.db.session.expire_all()
        own = self.models.ErpOutboxOperation.query.filter_by(commission_id=10).one()
        other = self.models.ErpOutboxOperation.query.filter_by(commission_id=11).one()
        self.assertLess(own.available_at, other.available_at)

    def test_message_delivery_survives_service_commits(self):
        service = types.ModuleType(self.package_name + ".process_info_service")
        def write(info_id):
            self.assertEqual(info_id, "message")
            row = self.db.session.get(self.models.MobileSyncDelivery, "delivery")
            self.assertEqual(row.state, "processing")
            self.db.session.commit()
        service.write_outgoing_info = Mock(side_effect=write)
        self.db.session.add(self.models.MobileSyncDelivery(id="delivery", user_id=1, kind="process_info", payload={"info_id": "message"}))
        self.db.session.commit()
        with patch.dict(sys.modules, {service.__name__: service}):
            self.assertEqual(self.sync.process_mobile_deliveries(), 1)
            self.assertEqual(self.sync.process_mobile_deliveries(), 0)
        service.write_outgoing_info.assert_called_once_with("message")
        row = self.db.session.get(self.models.MobileSyncDelivery, "delivery")
        self.assertEqual(row.state, "sent")
        self.assertEqual(row.payload, {})

    def test_failed_message_delivery_is_retained_for_retry(self):
        service = types.ModuleType(self.package_name + ".process_info_service")
        service.write_outgoing_info = Mock(side_effect=RuntimeError("Wowiport nicht erreichbar"))
        self.db.session.add(self.models.MobileSyncDelivery(id="delivery", user_id=1, kind="process_info", payload={"info_id": "message"}))
        self.db.session.commit()
        with patch.dict(sys.modules, {service.__name__: service}), self.assertLogs(self.app.logger, level="ERROR") as logs:
            self.assertEqual(self.sync.process_mobile_deliveries(), 1)
        self.assertIn("mobile_delivery_failed delivery_id=delivery", "\n".join(logs.output))
        row = self.db.session.get(self.models.MobileSyncDelivery, "delivery")
        self.assertEqual(row.state, "failed")
        self.assertEqual(row.attempts, 1)
        self.assertEqual(row.payload, {"info_id": "message"})
        self.assertEqual(row.error, "Wowiport nicht erreichbar")

    def test_status_delivery_passes_the_original_report_timestamp_and_accepts_legacy_payloads(self):
        service = types.ModuleType(self.package_name + ".process_info_service")
        service.send_commission_status_email = Mock()
        for index, timestamp in enumerate(("2026-12-11T09:00:00+00:00", None)):
            payload = {"commission_id": 10, "event_name": "Auftrag abgelehnt", "reason": "Nicht zuständig", "submitted_by_name": "Handwerker"}
            if timestamp is not None:
                payload["report_submitted_at"] = timestamp
            self.db.session.add(self.models.MobileSyncDelivery(id=f"status-{index}", user_id=1, kind="commission_status", payload=payload))
            self.db.session.commit()
            with patch.dict(sys.modules, {service.__name__: service}):
                self.assertEqual(self.sync.process_mobile_deliveries(), 1)
            self.assertEqual(service.send_commission_status_email.call_args.kwargs, {key: value for key, value in payload.items() if key != "commission_id"})
            self.assertEqual(self.db.session.get(self.models.MobileSyncDelivery, f"status-{index}").state, "sent")

    def test_interrupted_delivery_is_reclaimed_after_lease_expires(self):
        service = types.ModuleType(self.package_name + ".process_info_service")
        service.write_outgoing_info = Mock()
        self.db.session.add(self.models.MobileSyncDelivery(id="delivery", user_id=1, kind="process_info", payload={"info_id": "message"}, state="processing", available_at=self.sync.utc_now() - timedelta(seconds=1)))
        self.db.session.commit()
        with patch.dict(sys.modules, {service.__name__: service}):
            self.assertEqual(self.sync.process_mobile_deliveries(), 1)
        service.write_outgoing_info.assert_called_once_with("message")
        self.assertEqual(self.db.session.get(self.models.MobileSyncDelivery, "delivery").state, "sent")

    def test_multipart_retries_preserve_binary_photo_and_metadata(self):
        content = bytes([0, 255, 128, 13, 10, 1, 2])
        raw = b'--sample\r\nContent-Disposition: form-data; name="caption"\r\n\r\nFoto\r\n--sample\r\nContent-Disposition: form-data; name="photo"; filename="foto.jpg"\r\nContent-Type: image/jpeg\r\n\r\n' + content + b'\r\n--sample--\r\n'
        operation = self.operation(path="/api/commissions/10/photos", body={}, content_type="multipart/form-data; boundary=sample")
        operation.pop("base")
        def submit():
            return self.client.post("/api/mobile/offline-operations", data={"operation": json.dumps(operation), "request_body": (io.BytesIO(raw), "request.bin")}, headers=self.headers)
        first = submit()
        self.assertEqual(first.status_code, 200, first.json)
        self.assertEqual(first.json["payload"]["item"]["content"], content.hex())
        self.assertEqual(first.json["payload"]["item"]["caption"], "Foto")
        self.assertEqual(submit().json, first.json)
        self.assertEqual(self.models.TimeEntry.query.count(), 1)


if __name__ == "__main__":
    unittest.main()
