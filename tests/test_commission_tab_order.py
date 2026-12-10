import json
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from flask import Flask
from lxml import html

from app import create_app
from app.extensions import db
from app.models import AppSetting, AuditLog, User
from app.settings import DEFAULT_COMMISSION_DETAIL_TAB_ORDER, SettingKeys, all_definitions, settings


class CommissionTabOrderTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        flask_app = Flask("app", instance_path=directory.name, instance_relative_config=True)
        with patch("app.Flask", return_value=flask_app), patch("app.configure_logging"):
            self.app = create_app()
        self.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
        context = self.app.app_context()
        context.push()
        self.addCleanup(context.pop)
        self.addCleanup(db.session.remove)
        db.create_all()
        admin = User(email="admin@example.invalid", display_name="Administrator", is_admin=True)
        worker = User(email="worker@example.invalid", display_name="Sachbearbeiter")
        db.session.add_all([admin, worker])
        db.session.commit()
        self.admin_id, self.worker_id = admin.id, worker.id
        self.client = self.app.test_client()
        self.definition = SettingKeys.MOBILE_COMMISSION_DETAIL_TAB_ORDER
        self.default = list(DEFAULT_COMMISSION_DETAIL_TAB_ORDER)
        self.custom = ["infos", "order", "materials", "time", "history", "photos"]

    def login(self, user_id):
        with self.client.session_transaction() as session:
            session["_user_id"] = str(user_id)
            session["_fresh"] = True

    def form(self):
        excluded = {
            SettingKeys.COMMISSION_TENANT_CHARGE_TYPE_IDS.key,
            SettingKeys.TENANT_TICKET_WRITEBACK_EXCLUDED_SOURCE_IDS.key,
        }
        return {
            definition.key: settings._serialize(settings.get(definition), definition.value_type)
            for definition in all_definitions()
            if not definition.secret and definition.key not in excluded
        }

    def post(self, form):
        with patch("app.admin.configure_logging"):
            return self.client.post("/admin/settings", data=form)

    def test_public_config_supplies_the_requested_default_without_new_tables(self):
        response = self.client.get("/api/mobile/config")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["commission_detail_tab_order"], self.default)
        self.assertTrue(response.json["password_login_enabled"])

    def test_admin_can_save_a_custom_order_and_all_clients_receive_it(self):
        self.login(self.admin_id)
        page = html.fromstring(self.client.get("/admin/settings").data)
        rows = page.xpath("//*[@data-commission-tab-order]//li")
        self.assertEqual([row.get("data-tab-id") for row in rows], self.default)
        self.assertEqual([row.xpath(".//*[@data-tab-title]/text()")[0] for row in rows],
                         ["Auftrag", "Zeit", "Infos", "Fotos", "Lager", "Verlauf"])
        self.assertTrue(rows[0].xpath('.//button[@data-tab-order-move="up"][@disabled]'))
        self.assertTrue(rows[-1].xpath('.//button[@data-tab-order-move="down"][@disabled]'))
        self.assertFalse(page.xpath('//textarea[@name=$key]', key=self.definition.key))
        form = self.form()
        form[self.definition.key] = json.dumps(self.custom)
        self.assertEqual(self.post(form).status_code, 302)
        self.assertEqual(settings.get(self.definition), self.custom)
        self.assertEqual(AuditLog.query.filter_by(action="settings.update").count(), 1)
        anonymous = self.app.test_client()
        self.assertEqual(anonymous.get("/api/mobile/config").json["commission_detail_tab_order"], self.custom)
        page = html.fromstring(self.client.get("/admin/settings").data)
        saved = page.xpath('//*[@data-tab-order-value]/@value')[0]
        self.assertEqual(json.loads(saved), self.custom)

    def test_invalid_submissions_roll_back_the_entire_settings_form(self):
        self.login(self.admin_id)
        settings.set(self.definition, self.custom)
        db.session.commit()
        for value in ("", "broken json", "null", "{}", '["order"]', json.dumps(self.default[:-1] + ["order"]),
                      json.dumps(self.default + ["unknown"]), json.dumps(self.default[:-1] + [17])):
            with self.subTest(value=value):
                form = self.form()
                form[self.definition.key] = value
                form[SettingKeys.PASSWORD_LOGIN_ENABLED.key] = "false"
                response = self.post(form)
                self.assertEqual(response.status_code, 302)
                self.assertEqual(settings.get(self.definition), self.custom)
                self.assertTrue(settings.get(SettingKeys.PASSWORD_LOGIN_ENABLED))
                with self.client.session_transaction() as session:
                    messages = session.pop("_flashes", [])
                self.assertTrue(any(category == "danger" and "Auftragsreiter" in message for category, message in messages))
        self.assertEqual(AuditLog.query.filter_by(action="settings.update").count(), 0)

    def test_service_rejects_duplicate_missing_unknown_and_non_string_ids(self):
        for value in (None, {}, self.default[:-1], self.default[:-1] + ["order"], self.default + ["unknown"],
                      self.default[:-1] + [["history"]], self.default[:-1] + [True]):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    settings.set(self.definition, value)
                self.assertEqual(settings.get(self.definition), self.default)

    def test_corrupt_storage_returns_all_tabs_and_keeps_settings_page_available(self):
        self.login(self.admin_id)
        settings.set(self.definition, self.custom)
        db.session.commit()
        for value in ("broken json", "null", "{}", '["order"]', json.dumps(self.default[:-1] + ["order"])):
            with self.subTest(value=value):
                row = AppSetting.query.filter_by(key=self.definition.key).one()
                row.value_text = value
                db.session.commit()
                self.assertEqual(self.client.get("/api/mobile/config").json["commission_detail_tab_order"], self.default)
                page = html.fromstring(self.client.get("/admin/settings").data)
                self.assertEqual(page.xpath('//*[@data-tab-id]/@data-tab-id'), self.default)

    def test_older_forms_preserve_the_saved_order_when_the_field_is_absent(self):
        self.login(self.admin_id)
        settings.set(self.definition, self.custom)
        db.session.commit()
        form = self.form()
        form.pop(self.definition.key)
        self.assertEqual(self.post(form).status_code, 302)
        self.assertEqual(settings.get(self.definition), self.custom)

    def test_non_admin_cannot_read_or_change_global_settings(self):
        self.login(self.worker_id)
        self.assertEqual(self.client.get("/admin/settings").status_code, 403)
        response = self.post({self.definition.key: json.dumps(self.custom)})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(settings.get(self.definition), self.default)
