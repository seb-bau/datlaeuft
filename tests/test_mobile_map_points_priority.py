from datetime import datetime, timezone
from io import BytesIO
import importlib.util
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from alembic.migration import MigrationContext
from alembic.operations import Operations
from flask import Flask, g
from flask_jwt_extended import create_access_token
from PIL import Image
import sqlalchemy as sa
from sqlalchemy.dialects import mysql

from app import create_app
from app.commission_priority import sync_commission_priority
from app.extensions import db
from app.models import AuditLog, Commission, MapPoint, User
from app.mobile_sync import normalized_value


class MobileMapPointsPriorityTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        flask_app = Flask("app", instance_path=directory.name, instance_relative_config=True)
        with patch("app.Flask", return_value=flask_app), patch("app.configure_logging"):
            self.app = create_app()
        self.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False, JWT_SECRET_KEY="mobile-map-priority-tests-at-least-thirty-two-characters")
        @self.app.before_request
        def reset_request_users():
            g.pop("api_user", None)
            g.pop("_login_user", None)

        context = self.app.app_context()
        context.push()
        self.addCleanup(context.pop)
        self.addCleanup(db.session.remove)
        db.create_all()
        self.admin = User(email="admin@example.invalid", display_name="Verwaltung", is_admin=True)
        self.worker = User(email="worker@example.invalid", display_name="Außendienst Müller", craftsman_erp_id=100)
        self.other = User(email="other@example.invalid", display_name="Kollegin", craftsman_erp_id=101)
        db.session.add_all([self.admin, self.worker, self.other])
        db.session.commit()
        self.client = self.app.test_client()
        self.login(self.admin)

    def login(self, user):
        with self.client.session_transaction() as session:
            session["_user_id"] = str(user.id)
            session["_fresh"] = True
        g.pop("_login_user", None)

    def headers(self, user=None):
        return {"Authorization": "Bearer " + create_access_token(identity=str((user or self.worker).id))}

    def point_data(self, **changes):
        return {"title": "Ladestation", "description": "Für den Außendienst verfügbar", "latitude": "51,614", "longitude": "7.529", "active": "yes", **changes}

    def logo(self, color="blue"):
        output = BytesIO()
        Image.new("RGB", (40, 30), color).save(output, "PNG")
        output.seek(0)
        return output

    def create_point(self, **changes):
        response = self.client.post("/admin/map-points/new", data=self.point_data(**changes))
        self.assertEqual(response.status_code, 302, response.data)
        return MapPoint.query.order_by(MapPoint.id.desc()).first()

    def commission(self, **changes):
        item = Commission(erp_id=100, erp_idnum="A-100", title="Rohrbruch", local_status="in_progress", user=self.worker, is_high_priority=True, **changes)
        db.session.add(item)
        db.session.commit()
        return item

    def test_map_point_crud_and_own_logos_are_available_to_authenticated_mobile_users(self):
        item = self.create_point(logo=(self.logo(), "logo.png"))
        self.assertEqual(self.client.get("/admin/map-points").status_code, 200)
        self.assertEqual(self.client.get(f"/admin/map-points/{item.id}/edit").status_code, 200)
        self.assertEqual(self.client.get("/api/map-points").status_code, 401)
        response = self.client.get("/api/map-points", headers=self.headers())
        point = response.json["items"][0]
        self.assertEqual((point["title"], point["latitude"], point["longitude"]), ("Ladestation", 51.614, 7.529))
        self.assertNotIn("logo_data", point)
        logo_path = point["logo_path"]
        self.assertEqual(self.client.get(logo_path).status_code, 401)
        logo = self.client.get(logo_path, headers=self.headers())
        self.assertEqual((logo.status_code, logo.mimetype), (200, "image/png"))
        self.assertEqual(logo.headers["Cache-Control"], "private, max-age=86400")
        response = self.client.post(f"/admin/map-points/{item.id}/edit", data=self.point_data(title="Neue Ladestation", logo=(self.logo("red"), "neu.png")))
        self.assertEqual(response.status_code, 302)
        updated = self.client.get("/api/map-points", headers=self.headers()).json["items"][0]
        self.assertNotEqual(updated["logo_path"], logo_path)
        self.assertEqual(self.client.get(logo_path, headers=self.headers()).status_code, 404)
        self.client.post(f"/admin/map-points/{item.id}/edit", data=self.point_data(active=""))
        self.assertEqual(self.client.get("/api/map-points", headers=self.headers()).json["items"], [])
        self.assertEqual(self.client.get(updated["logo_path"], headers=self.headers()).status_code, 404)
        response = self.client.post(f"/admin/map-points/{item.id}/delete")
        self.assertEqual(response.status_code, 302)
        self.assertIsNone(db.session.get(MapPoint, item.id))
        self.assertEqual(AuditLog.query.filter_by(action="map_point.delete").one().actor_user_id, self.admin.id)

    def test_map_point_administration_requires_an_administrator_and_rejects_bad_coordinates_and_logos(self):
        self.login(self.worker)
        self.assertEqual(self.client.get("/admin/map-points").status_code, 403)
        self.assertEqual(self.client.post("/admin/map-points/new", data=self.point_data()).status_code, 403)
        self.login(self.admin)
        for changes in ({"latitude": "nan"}, {"longitude": "inf"}, {"latitude": "91"}, {"longitude": "-181"}, {"title": " "}, {"logo": (BytesIO(b"<svg></svg>"), "logo.svg")}, {"logo": (BytesIO(b"x" * 1_048_577), "gross.png")}):
            with self.subTest(changes=list(changes)):
                response = self.client.post("/admin/map-points/new", data=self.point_data(**changes))
                self.assertEqual(response.status_code, 400, response.data)
        self.assertEqual(MapPoint.query.count(), 0)
        point = self.create_point()
        self.login(self.worker)
        for suffix in ("edit", "delete"):
            self.assertEqual(self.client.post(f"/admin/map-points/{point.id}/{suffix}", data=self.point_data()).status_code, 403)

    def test_map_points_are_included_in_offline_snapshots_and_logo_can_be_removed(self):
        item = self.create_point(logo=(self.logo(), "logo.png"))
        response = self.client.post("/api/mobile/offline-data", headers=self.headers(), json={"resources": [{"path": "/api/map-points"}]})
        self.assertEqual(response.status_code, 200, response.data)
        self.assertIn("Ladestation", response.get_data(as_text=True))
        self.client.post(f"/admin/map-points/{item.id}/edit", data=self.point_data(remove_logo="yes"))
        point = self.client.get("/api/map-points", headers=self.headers()).json["items"][0]
        self.assertIsNone(point["logo_path"])

    def test_priority_removal_is_audited_once_with_actor_and_timestamp_and_survives_erp_sync(self):
        item = self.commission()
        before = datetime.now(timezone.utc)
        for _ in range(2):
            response = self.client.post(f"/api/commissions/{item.id}/priority", headers=self.headers(), json={"priority": "normal"})
            self.assertEqual(response.status_code, 200, response.data)
            self.assertFalse(response.json["item"]["is_high_priority"])
        db.session.refresh(item)
        self.assertFalse(item.is_high_priority)
        self.assertTrue(item.priority_is_manual)
        entry = AuditLog.query.filter_by(action="commission.priority.mobile").one()
        self.assertEqual(entry.actor_user_id, self.worker.id)
        self.assertEqual(entry.entity_id, str(item.id))
        self.assertGreaterEqual(entry.created_at.replace(tzinfo=timezone.utc), before)
        self.assertEqual(entry.metadata_json["previous_priority"], "high")
        service = Mock()
        self.assertFalse(sync_commission_priority(item, service))
        service.get_priority_ticket_rows.assert_not_called()
        history = self.client.get(f"/api/commissions/{item.id}/history", headers=self.headers())
        entry = next(entry for entry in history.json["items"] if entry["action"] == "commission.priority.mobile")
        self.assertEqual((entry["title"], entry["actor_name"]), ("Hohe Priorität entfernt", self.worker.display_name))

    def test_priority_cannot_be_raised_and_foreign_or_closed_orders_cannot_be_changed(self):
        item = self.commission()
        path = f"/api/commissions/{item.id}/priority"
        self.assertEqual(self.client.post(path, headers=self.headers(), json={"priority": "high"}).status_code, 400)
        self.assertEqual(self.client.post(path, headers=self.headers(self.other), json={"priority": "normal"}).status_code, 403)
        item.local_status = "canceled"
        db.session.commit()
        self.assertEqual(self.client.post(path, headers=self.headers(), json={"priority": "normal"}).status_code, 403)
        self.assertEqual(AuditLog.query.filter_by(action="commission.priority.mobile").count(), 0)

    def test_offline_priority_replay_is_idempotent_and_conflicts_preserve_the_server_change(self):
        item = self.commission()
        path = f"/api/commissions/{item.id}"
        payload = self.client.get(path, headers=self.headers()).json
        operation = {"id": str(uuid4()), "path": path + "/priority", "method": "POST", "body": {"priority": "normal"}, "base": {"path": path, "value": normalized_value(path, payload)}}
        first = self.client.post("/api/mobile/offline-operations", headers=self.headers(), json=operation)
        self.assertEqual(first.status_code, 200, first.data)
        replay = self.client.post("/api/mobile/offline-operations", headers=self.headers(), json=operation)
        self.assertEqual(replay.json, first.json)
        self.assertEqual(AuditLog.query.filter_by(action="commission.priority.mobile").count(), 1)
        item.is_high_priority = True
        db.session.commit()
        operation["id"] = str(uuid4())
        operation["base"]["value"]["is_high_priority"] = False
        conflict = self.client.post("/api/mobile/offline-operations", headers=self.headers(), json=operation)
        self.assertEqual((conflict.status_code, conflict.json["code"]), (409, "conflict"))
        db.session.refresh(item)
        self.assertTrue(item.is_high_priority)

    def test_migration_round_trip_and_mysql_logo_storage(self):
        path = Path(__file__).resolve().parents[1] / "migrations/versions/df59a7b1c324_mobile_map_points.py"
        spec = importlib.util.spec_from_file_location("map_points_migration", path)
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        engine = sa.create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        with engine.begin() as connection, patch.object(migration, "op", Operations(MigrationContext.configure(connection))):
            migration.upgrade()
            self.assertIn("map_point", sa.inspect(connection).get_table_names())
            migration.downgrade()
            self.assertNotIn("map_point", sa.inspect(connection).get_table_names())
        self.assertEqual(MapPoint.__table__.c.logo_data.type.compile(dialect=mysql.dialect()), "MEDIUMBLOB")
