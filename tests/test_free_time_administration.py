from datetime import date, datetime
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from flask import Flask
from lxml import html

from app import create_app
from app.extensions import db
from app.models import AuditLog, Commission, TimeEntry, TimeTaskTemplate, User
from app.settings import SettingKeys, settings


class FreeTimeAdministrationTests(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        app = Flask("app", instance_path=directory.name, instance_relative_config=True)
        with patch("app.Flask", return_value=app), patch("app.configure_logging"):
            self.app = create_app()
        self.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
        context = self.app.app_context()
        context.push()
        self.addCleanup(context.pop)
        self.addCleanup(db.session.remove)
        db.create_all()
        self.administrator = User(email="admin@example.invalid", display_name="Administration", is_admin=True)
        self.worker = User(email="worker@example.invalid", display_name="Eigentümer", craftsman_erp_id=17)
        self.foreman = User(email="foreman@example.invalid", display_name="Vorarbeiter", is_foreman=True)
        self.task = TimeTaskTemplate(code="FREE", title="Freie Arbeiten", free_time_enabled=True)
        db.session.add_all([self.administrator, self.worker, self.foreman, self.task])
        db.session.commit()
        self.client = self.app.test_client()
        self.login(self.administrator)

    def login(self, user):
        with self.client.session_transaction() as session:
            session["_user_id"] = str(user.id)
            session["_fresh"] = True

    def entry(self):
        entry = TimeEntry(user=self.worker, task_template=self.task, service_date=date(2020, 1, 2),
                          created_at=datetime(2020, 1, 3, 10), minutes=45, work_minutes=45, note="Historische Buchung")
        db.session.add(entry)
        db.session.commit()
        return entry

    def test_admin_can_delete_old_free_entries_independently_of_mobile_policy_and_log_survives(self):
        entry = self.entry()
        identity = entry.id
        settings.set(SettingKeys.TIME_ALLOW_FREE_ENTRY_CHANGES, False)
        settings.set(SettingKeys.TIME_FREE_ENTRY_CHANGE_DAYS, 1)
        db.session.commit()
        response = self.client.post(f"/admin/free-time-entries/{identity}/delete")
        self.assertEqual(response.status_code, 302)
        self.assertIsNone(db.session.get(TimeEntry, identity))
        audit = AuditLog.query.filter_by(action="time.free.delete").one()
        self.assertEqual(audit.actor_user_id, self.administrator.id)
        self.assertEqual(audit.entity_id, str(identity))
        for key, value in {"source": "backend", "user_id": self.worker.id, "user_name": "Eigentümer", "minutes": 45,
                           "task_title": "Freie Arbeiten", "service_date": "2020-01-02", "note": "Historische Buchung"}.items():
            self.assertEqual(audit.metadata_json[key], value)
        self.assertEqual(self.client.post(f"/admin/free-time-entries/{identity}/delete").status_code, 404)
        self.assertEqual(AuditLog.query.filter_by(action="time.free.delete").count(), 1)

    def test_non_administrators_cannot_view_or_delete_any_free_time(self):
        entry = self.entry()
        for user in (self.worker, self.foreman):
            self.login(user)
            self.assertEqual(self.client.get("/admin/free-time-entries").status_code, 403)
            self.assertEqual(self.client.post(f"/admin/free-time-entries/{entry.id}/delete").status_code, 403)
        self.assertIsNotNone(db.session.get(TimeEntry, entry.id))

    def test_listing_filters_free_entries_and_preserves_order_bookings(self):
        free = self.entry()
        order = Commission(user=self.worker, title="Auftrag")
        linked = TimeEntry(commission=order, user=self.worker, service_date=free.service_date, minutes=60)
        db.session.add_all([order, linked])
        db.session.commit()
        response = self.client.get("/admin/free-time-entries?q=Historische&start=2020-01-01&end=2020-01-31")
        self.assertEqual(response.status_code, 200, response.data[:1000])
        page = html.fromstring(response.data)
        self.assertEqual(len(page.xpath("//form[contains(@action, '/delete')]")), 1)
        self.assertIn("Historische Buchung", response.get_data(as_text=True))
        self.assertEqual(self.client.post(f"/admin/free-time-entries/{linked.id}/delete").status_code, 404)
        self.assertIsNotNone(db.session.get(TimeEntry, linked.id))

    def test_delete_is_post_only_and_requires_csrf(self):
        entry = self.entry()
        path = f"/admin/free-time-entries/{entry.id}/delete"
        self.assertEqual(self.client.get(path).status_code, 405)
        self.app.config["WTF_CSRF_ENABLED"] = True
        self.assertEqual(self.client.post(path).status_code, 400)
        self.assertIsNotNone(db.session.get(TimeEntry, entry.id))
