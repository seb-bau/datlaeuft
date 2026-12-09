import ast
from datetime import date, datetime, time, timedelta, timezone
import importlib
import importlib.util
import os
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import Mock, patch

from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from flask import Flask
from flask_jwt_extended import JWTManager, create_access_token
from flask_sqlalchemy import SQLAlchemy
from icalendar import Calendar
from jinja2 import DictLoader
from werkzeug.datastructures import MultiDict
import sqlalchemy as sa
from sqlalchemy.engine import make_url


class MobileAppointmentFeaturesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = Path(__file__).resolve().parents[1]
        cls.db = SQLAlchemy()
        cls.app = Flask(__name__)
        database_url = os.environ.get("DATLAEUFT_TEST_DATABASE_URL", "sqlite://")
        database = make_url(database_url)
        if database.get_backend_name() != "sqlite" and not (database.database or "").startswith("datlaeuft_test_"):
            raise ValueError("Für diese Tests ist eine eigene Testdatenbank erforderlich.")
        cls.app.config.update(
            SQLALCHEMY_DATABASE_URI=database_url,
            TESTING=True, JWT_SECRET_KEY="mobile-appointment-test-secret-at-least-thirty-two-characters",
        )
        cls.db.init_app(cls.app)
        cls.package_name = "_mobile_appointment_features_test_app"
        package = types.ModuleType(cls.package_name)
        package.__path__ = [str(cls.root / "app")]
        extensions = types.ModuleType(cls.package_name + ".extensions")
        extensions.db = cls.db
        extensions.jwt = JWTManager(cls.app)
        modules = {cls.package_name: package, extensions.__name__: extensions}
        real_modules = {
            "models", "extensions", "settings", "utils", "blacklist", "email_templates", "email_layout",
            "mail_service", "workflow_notifications", "appointment_service", "appointment_calendar", "appointments",
            "commission_object_history", "commission_related", "commission_workflow_service",
            "mobile_transaction", "push_preferences", "api",
        }
        for source_name in real_modules - {"extensions"}:
            source = ast.parse((cls.root / "app" / (source_name + ".py")).read_text())
            for node in ast.walk(source):
                if isinstance(node, ast.ImportFrom) and node.level == 1 and node.module not in real_modules:
                    name = cls.package_name + "." + node.module
                    module = modules.setdefault(name, types.ModuleType(name))
                    for item in node.names:
                        setattr(module, item.name, Mock())
        module_patch = patch.dict(sys.modules, modules)
        module_patch.start()
        cls.addClassCleanup(module_patch.stop)
        for name in ("models", "settings", "appointment_calendar", "workflow_notifications", "appointments", "mobile_transaction", "api"):
            setattr(cls, name, importlib.import_module(cls.package_name + "." + name))
        cls.app.register_blueprint(cls.api.api_bp)
        cls.app.register_blueprint(cls.appointments.appointments_bp)
        cls.app.jinja_loader = DictLoader({"appointments/result.html": "{{ state }}"})
        cls.tables = [model.__table__ for model in (
            cls.models.AppSetting, cls.models.BlacklistEntry, cls.models.User, cls.models.Commission,
            cls.models.CommissionPosition, cls.models.TicketMirror, cls.models.WorkflowNotification,
            cls.models.TimeTaskTemplate, cls.models.TimeEntry,
            cls.models.AppointmentWindow, cls.models.CommissionAppointmentRequest, cls.models.CommissionAppointmentProposal,
        )] + [cls.models.user_commission_visibility]

    def setUp(self):
        context = self.app.app_context()
        context.push()
        self.addCleanup(context.pop)
        self.addCleanup(self.db.session.remove)
        with self.db.engine.begin() as connection:
            if connection.dialect.name in {"mysql", "mariadb"}:
                connection.execute(sa.text("SET FOREIGN_KEY_CHECKS=0"))
            self.db.metadata.drop_all(connection, tables=self.tables)
            self.db.metadata.create_all(connection, tables=self.tables)
            if connection.dialect.name in {"mysql", "mariadb"}:
                connection.execute(sa.text("SET FOREIGN_KEY_CHECKS=1"))
        self.user = self.models.User(email="worker@example.invalid", display_name="Hausmeister Müller", craftsman_erp_id=100)
        self.other_user = self.models.User(email="other@example.invalid", display_name="Kollegin", craftsman_erp_id=101)
        self.db.session.add_all([self.user, self.other_user])
        self.db.session.commit()
        settings = self.settings.settings
        keys = self.settings.SettingKeys
        for definition, value in ((keys.SMTP_HOST, "smtp.example.invalid"), (keys.SMTP_SENDER, "app@example.invalid"), (keys.APPOINTMENT_TIMEZONE, "Europe/Berlin")):
            settings.set(definition, value)
        self.db.session.commit()
        self.client = self.app.test_client()
        self.send = self.start_patch(patch.object(self.workflow_notifications, "send_email", return_value=None))
        self.start_patch(patch.object(self.appointments, "notify_tenant", return_value=True))
        self.start_patch(patch.object(self.appointments, "notify_assigned_user"))
        self.next_id = 100

    def start_patch(self, item):
        result = item.start()
        self.addCleanup(item.stop)
        return result

    def headers(self, user=None):
        return {"Authorization": "Bearer " + create_access_token(identity=str((user or self.user).id))}

    def commission(self, **values):
        self.next_id += 1
        defaults = {
            "erp_id": self.next_id, "erp_idnum": f"A-{self.next_id}", "user": self.user,
            "craftsman_erp_id": self.user.craftsman_erp_id, "title": "Reparatur", "local_status": "in_progress",
            "company_code_erp_id": 1, "company_code_code": "01", "building_erp_id": 1000,
            "building_idnum": "B-1", "use_unit_id": 2000, "use_unit_idnum": "W-1",
            "license_agreement_id": 3000, "license_agreement_idnum": "V-1", "apartment_address": "Teststraße 1",
        }
        item = self.models.Commission(**(defaults | values))
        self.db.session.add(item)
        self.db.session.commit()
        return item

    def manual_appointment(self, commission, **values):
        return self.client.post(f"/api/commissions/{commission.id}/appointments/accepted", headers=self.headers(), json={"date": "2027-01-15", "time": "10:30", **values})

    def test_order_details_expose_the_creator_when_known(self):
        creator = self.models.User(email="office@example.invalid", display_name="Sachbearbeitung Weber")
        created = self.commission(created_by=creator, local_official=self.other_user, source="web")
        imported = self.commission(local_official=self.other_user, source="wowiport")

        for commission, expected_name in ((created, creator.display_name), (imported, None)):
            with self.subTest(commission_id=commission.id):
                response = self.client.get(f"/api/commissions/{commission.id}", headers=self.headers())
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json["item"]["created_by_name"], expected_name)
                self.assertEqual(response.json["item"]["assigned_user"]["display_name"], self.user.display_name)

    def test_canceled_orders_are_visible_in_all_and_canceled_filters_with_read_only_details(self):
        canceled = self.commission(local_status="canceled")
        active = self.commission()
        deleted = self.commission(local_status="deleted")
        soft_deleted = self.commission(deleted_at=self.models.utc_now())
        foreign = self.commission(local_status="canceled", user=self.other_user)
        for status, expected in (("", {active.id, canceled.id}), ("canceled", {canceled.id}), ("active", {active.id})):
            response = self.client.get("/api/commissions", query_string={"scope": "mine", "status": status}, headers=self.headers())
            self.assertEqual(response.status_code, 200, response.json)
            self.assertEqual({item["id"] for item in response.json["items"]}, expected)
        detail = self.client.get(f"/api/commissions/{canceled.id}", headers=self.headers())
        self.assertEqual(detail.status_code, 200, detail.json)
        self.assertFalse(detail.json["item"]["can_edit"])
        self.assertEqual(self.client.post(f"/api/commissions/{canceled.id}/start", headers=self.headers()).status_code, 403)
        for commission, status in ((deleted, 404), (soft_deleted, 404), (foreign, 403)):
            self.assertEqual(self.client.get(f"/api/commissions/{commission.id}", headers=self.headers()).status_code, status)

    def test_administrator_sees_all_assigned_and_external_orders_without_visibility_selections(self):
        self.user.is_admin = True
        own = self.commission()
        colleague = self.commission(user=self.other_user)
        external = self.commission(user=None)
        inactive_user = self.models.User(email="inactive@example.invalid", display_name="Inaktiv", is_active_flag=False)
        inactive = self.commission(user=inactive_user)
        self.assertEqual(self.user.visible_commission_users, [])
        response = self.client.get("/api/commissions?scope=all", headers=self.headers())
        self.assertEqual(response.status_code, 200)
        self.assertEqual({item["id"] for item in response.json["items"]}, {own.id, colleague.id, external.id, inactive.id})
        for commission in (colleague, external, inactive):
            with self.subTest(commission_id=commission.id):
                response = self.client.get(f"/api/commissions/{commission.id}", headers=self.headers())
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json["item"]["id"], commission.id)
        mine = self.client.get("/api/commissions?scope=mine", headers=self.headers())
        self.assertEqual([item["id"] for item in mine.json["items"]], [own.id])

    def test_administrator_can_filter_any_craftsman_without_visibility_selections(self):
        self.user.is_admin = True
        self.commission()
        colleague = self.commission(user=self.other_user)
        users = self.client.get("/api/commissions/users", headers=self.headers())
        self.assertEqual({item["id"] for item in users.json["items"]}, {self.user.id, self.other_user.id})
        response = self.client.get(f"/api/commissions?scope=all&user_id={self.other_user.id}", headers=self.headers())
        self.assertEqual(response.status_code, 200)
        self.assertEqual([item["id"] for item in response.json["items"]], [colleague.id])

    def test_administrator_reads_colleagues_time_entries_and_related_orders(self):
        self.user.is_admin = True
        own = self.commission()
        colleague = self.commission(user=self.other_user)
        entry = self.models.TimeEntry(commission=colleague, user=self.other_user, minutes=30)
        self.db.session.add(entry)
        self.db.session.commit()
        response = self.client.get(f"/api/commissions/{colleague.id}/time", headers=self.headers())
        self.assertEqual(response.status_code, 200)
        self.assertEqual([item["id"] for item in response.json["items"]], [entry.id])
        related = self.client.get(f"/api/commissions/{own.id}/related", headers=self.headers())
        self.assertEqual(related.status_code, 200)
        self.assertEqual([item["commission"]["id"] for item in related.json["items"]], [colleague.id])
        self.assertTrue(related.json["items"][0]["direct_access"])

    def test_administrator_craftsman_filter_rejects_invalid_and_oversized_ids(self):
        self.user.is_admin = True
        self.db.session.commit()
        for value in ("abc", "0", "-1", "9223372036854775808", "²", "9" * 5000):
            with self.subTest(value=value[:20]):
                response = self.client.get("/api/commissions", query_string={"scope": "all", "user_id": value}, headers=self.headers())
                self.assertEqual(response.status_code, 400)

    def test_administrator_does_not_expose_deleted_orders_or_another_users_pending_order(self):
        self.user.is_admin = True
        deleted = self.commission(local_status="deleted", user=self.other_user)
        pending = self.commission(approval_state="pending", created_by_user_id=self.other_user.id, user=self.other_user)
        own_pending = self.commission(approval_state="pending", created_by_user_id=self.user.id, user=self.other_user)
        response = self.client.get("/api/commissions?scope=all", headers=self.headers())
        self.assertEqual([item["id"] for item in response.json["items"]], [own_pending.id])
        self.assertEqual(self.client.get(f"/api/commissions/{deleted.id}", headers=self.headers()).status_code, 404)
        self.assertEqual(self.client.get(f"/api/commissions/{pending.id}", headers=self.headers()).status_code, 403)
        self.assertFalse(self.api.can_edit_commission(own_pending, self.user))

    def test_regular_users_can_edit_orders_of_selected_colleagues(self):
        own = self.commission()
        colleague = self.commission(user=self.other_user)
        external = self.commission(user=None)
        unselected_user = self.models.User(
            email="unselected@example.invalid", display_name="Weiterer Handwerker", craftsman_erp_id=102,
        )
        unselected = self.commission(user=unselected_user)
        headers = self.headers()
        colleague_path = f"/api/commissions/{colleague.id}"
        response = self.client.get("/api/commissions?scope=all", headers=headers)
        self.assertEqual([item["id"] for item in response.json["items"]], [own.id])
        self.assertEqual(self.client.get(colleague_path, headers=headers).status_code, 403)
        filtered = self.client.get(f"/api/commissions?scope=all&user_id={self.other_user.id}", headers=headers)
        self.assertEqual(filtered.status_code, 403)
        self.user.visible_commission_users = [self.other_user]
        self.db.session.commit()
        response = self.client.get("/api/commissions?scope=all", headers=headers)
        self.assertEqual(
            {item["id"]: item["can_edit"] for item in response.json["items"]},
            {own.id: True, colleague.id: True},
        )
        detail = self.client.get(colleague_path, headers=headers)
        self.assertEqual(detail.status_code, 200)
        self.assertTrue(detail.json["item"]["can_edit"])
        self.assertFalse(detail.json["item"]["is_own"])
        for order in (external, unselected):
            path = f"/api/commissions/{order.id}"
            self.assertEqual(self.client.get(path, headers=headers).status_code, 403)
            completion = self.client.post(f"{path}/complete", headers=headers, json={"completed": True})
            self.assertEqual(completion.status_code, 403)

        self.user.visible_commission_users = []
        self.db.session.commit()
        completion = self.client.post(f"{colleague_path}/complete", headers=headers, json={"completed": True})
        self.assertEqual(completion.status_code, 403)

    def test_representative_can_accept_and_complete_a_selected_colleagues_order(self):
        self.user.visible_commission_users = [self.other_user]
        commission = self.commission(
            user=self.other_user, craftsman_erp_id=self.other_user.craftsman_erp_id,
            local_status="waiting_for_acceptance",
        )
        path = f"/api/commissions/{commission.id}"
        headers = self.headers()

        accepted = self.client.post(f"{path}/start", headers=headers)
        self.assertEqual(accepted.status_code, 202, accepted.json)
        self.assertEqual(accepted.json["item"]["local_status"], "in_progress")

        completed = self.client.post(
            f"{path}/complete", headers=headers,
            json={"completed": True, "confirm_missing_material": True},
        )
        self.assertEqual(completed.status_code, 202, completed.json)
        self.assertEqual(completed.json["item"]["local_status"], "done")
        self.assertEqual(completed.json["item"]["assigned_user"]["id"], self.other_user.id)
        self.assertEqual(commission.completion_submitted_by_user_id, self.user.id)

    def test_order_awaiting_approval_stays_read_only_for_its_creator_with_visibility(self):
        self.user.visible_commission_users = [self.other_user]
        commission = self.commission(
            user=self.other_user, created_by=self.user, approval_state="pending",
            local_status="waiting_for_approval",
        )
        path = f"/api/commissions/{commission.id}"
        headers = self.headers()
        detail = self.client.get(path, headers=headers)
        self.assertEqual(detail.status_code, 200)
        self.assertFalse(detail.json["item"]["can_edit"])
        self.assertEqual(self.client.post(f"{path}/start", headers=headers).status_code, 403)

    def process(self):
        self.db.session.commit()
        self.workflow_notifications.process_workflow_notification_batch()

    def calendar(self):
        self.assertIsNotNone(self.send.call_args, [(item.state, item.last_error) for item in self.models.WorkflowNotification.query.all()])
        message = self.send.call_args.args[0]
        attachment = next(message.iter_attachments())
        self.assertEqual(attachment.get_filename(), "termin.ics")
        self.assertEqual(attachment.get_param("method"), "REQUEST")
        calendar = Calendar.from_ical(attachment.get_payload(decode=True))
        self.assertEqual(str(calendar["METHOD"]), "REQUEST")
        return calendar.walk("VEVENT")[0]

    def test_preference_defaults_on_and_is_persisted_per_user(self):
        path = "/api/me/appointment-preferences"
        self.assertEqual(self.client.get(path, headers=self.headers()).json["preferences"], {"calendar_email_enabled": True})
        self.assertEqual(self.client.patch(path, headers=self.headers(), json={"calendar_email_enabled": False}).status_code, 200)
        self.db.session.expire_all()
        self.assertFalse(self.client.get(path, headers=self.headers()).json["preferences"]["calendar_email_enabled"])
        self.assertTrue(self.client.get(path, headers=self.headers(self.other_user)).json["preferences"]["calendar_email_enabled"])
        self.assertEqual(self.client.get(path).status_code, 401)
        for value in (None, "true", 1, {}, []):
            self.assertEqual(self.client.patch(path, headers=self.headers(), json={"calendar_email_enabled": value}).status_code, 400)

    def test_manual_appointment_creates_one_timed_invitation_after_commit(self):
        commission = self.commission()
        self.assertEqual(self.manual_appointment(commission).status_code, 201)
        self.send.assert_not_called()
        self.assertEqual(self.manual_appointment(commission).status_code, 409)
        self.process()
        event = self.calendar()
        self.assertEqual(str(event["ATTENDEE"]), "mailto:worker@example.invalid")
        self.assertEqual(event.decoded("DTSTART"), datetime(2027, 1, 15, 9, 30, tzinfo=timezone.utc))
        self.assertEqual(event.decoded("DTEND") - event.decoded("DTSTART"), timedelta(minutes=60))
        self.process()
        self.assertEqual(self.send.call_count, 1)

    def test_date_only_manual_appointment_uses_an_all_day_event(self):
        commission = self.commission()
        self.assertEqual(self.manual_appointment(commission, time=None).status_code, 201)
        self.process()
        event = self.calendar()
        self.assertEqual(event.decoded("DTSTART"), date(2027, 1, 15))
        self.assertEqual(event.decoded("DTEND"), date(2027, 1, 16))

    def test_reentering_the_same_appointment_discards_the_previous_pending_invitation(self):
        commission = self.commission()
        self.assertEqual(self.manual_appointment(commission).status_code, 201)
        commission.accepted_appointment_from = None
        self.db.session.commit()
        self.assertEqual(self.manual_appointment(commission).status_code, 201)
        self.process()
        self.assertEqual(self.send.call_count, 1)
        self.assertEqual(sorted(item.state for item in self.models.WorkflowNotification.query.all()), ["discarded", "sent"])

    def test_tenant_acceptance_preserves_local_timezone_and_does_not_duplicate(self):
        commission = self.commission()
        token = "test-tenant-token"
        appointment = self.models.CommissionAppointmentRequest(
            commission=commission, recipient_email="tenant@example.invalid", token_hash=self.appointments.public_token_hash(token),
            expires_at=self.models.utc_now() + timedelta(days=1),
        )
        proposal = self.models.CommissionAppointmentProposal(
            appointment_request=appointment, proposed_date=date(2027, 6, 10), start_time=time(10), end_time=time(12), window_name="Vormittag",
        )
        self.db.session.add_all([appointment, proposal])
        self.db.session.commit()
        for _ in range(2):
            response = self.client.post(f"/termine/{token}", data={"action": "accept", "proposal_id": proposal.id})
            self.assertEqual(response.status_code, 200)
        self.process()
        event = self.calendar()
        self.assertEqual(event.decoded("DTSTART"), datetime(2027, 6, 10, 8, tzinfo=timezone.utc))
        self.assertEqual(event.decoded("DTEND"), datetime(2027, 6, 10, 10, tzinfo=timezone.utc))
        self.assertEqual(self.send.call_count, 1)

    def test_disabled_preference_does_not_queue_and_enabling_does_not_send_old_appointments(self):
        self.user.appointment_calendar_email_enabled = False
        commission = self.commission()
        self.assertEqual(self.manual_appointment(commission).status_code, 201)
        self.assertEqual(self.models.WorkflowNotification.query.count(), 0)
        self.user.appointment_calendar_email_enabled = True
        self.process()
        self.send.assert_not_called()

    def test_pending_invitation_is_discarded_when_disabled_or_appointment_cancelled(self):
        for disabled in (True, False):
            commission = self.commission()
            self.user.appointment_calendar_email_enabled = True
            self.db.session.commit()
            self.assertEqual(self.manual_appointment(commission).status_code, 201)
            if disabled:
                self.user.appointment_calendar_email_enabled = False
            else:
                commission.accepted_appointment_from = None
            self.process()
        self.send.assert_not_called()
        self.assertEqual({item.state for item in self.models.WorkflowNotification.query.all()}, {"discarded"})

    def test_mobile_transaction_rolls_back_invitation_together_with_appointment(self):
        commission = self.commission()
        token = self.mobile_transaction.current_mobile_transaction.set({"user_id": self.user.id, "operation_id": "rollback-test"})
        try:
            self.assertEqual(self.manual_appointment(commission).status_code, 201)
            self.assertEqual(self.models.WorkflowNotification.query.count(), 1)
            self.db.session.rollback()
        finally:
            self.mobile_transaction.current_mobile_transaction.reset(token)
        self.assertEqual(self.models.WorkflowNotification.query.count(), 0)
        self.assertIsNone(self.db.session.get(self.models.Commission, commission.id).accepted_appointment_from)

    def test_mutual_calendar_copies_between_three_users_do_not_cascade_or_repeat(self):
        third = self.models.User(email="third@example.invalid", display_name="Dritter Kollege", craftsman_erp_id=102)
        self.db.session.add(third)
        self.db.session.flush()
        users = [self.user, self.other_user, third]
        for owner in users:
            owner.appointment_calendar_copy_user_ids = [candidate.id for candidate in users if candidate.id != owner.id]
        self.db.session.commit()
        commissions = []
        for owner in users:
            commission = self.commission(user=owner, craftsman_erp_id=owner.craftsman_erp_id)
            commissions.append(commission)
            response = self.client.post(f"/api/commissions/{commission.id}/appointments/accepted", headers=self.headers(owner), json={"date": "2027-01-15", "time": "10:30"})
            self.assertEqual(response.status_code, 201, response.json)
        self.assertEqual(self.models.WorkflowNotification.query.count(), 9)
        self.process()
        self.assertEqual(self.send.call_count, 9)
        self.assertEqual({row.state for row in self.models.WorkflowNotification.query.all()}, {"sent"})
        messages = [call.args[0] for call in self.send.call_args_list]
        expected = {user.email for user in users}
        for commission in commissions:
            matching = [message for message in messages if commission.erp_idnum in str(message["Subject"])]
            self.assertEqual(len(matching), 3)
            self.assertEqual({str(message["To"]) for message in matching}, expected)
            events = [Calendar.from_ical(next(message.iter_attachments()).get_payload(decode=True)).walk("VEVENT")[0] for message in matching]
            self.assertEqual(len({str(event["UID"]) for event in events}), 1)
            for message, event in zip(matching, events):
                self.assertEqual(str(event["ATTENDEE"]), "mailto:" + str(message["To"]))
                self.assertEqual(str(event["ATTENDEE"].params["RSVP"]), "FALSE")
                self.assertEqual(str(message["Auto-Submitted"]), "auto-generated")
        self.process()
        self.assertEqual(self.send.call_count, 9)
        self.assertEqual(self.models.WorkflowNotification.query.count(), 9)

    def test_calendar_copies_use_only_the_original_owners_direct_recipients(self):
        third = self.models.User(email="third@example.invalid", display_name="Dritter Kollege")
        self.db.session.add(third)
        self.db.session.flush()
        self.user.appointment_calendar_copy_user_ids = [self.user.id, self.other_user.id, self.other_user.id]
        self.other_user.appointment_calendar_copy_user_ids = [third.id]
        self.other_user.appointment_calendar_email_enabled = False
        commission = self.commission()
        self.assertEqual(self.manual_appointment(commission).status_code, 201)
        self.process()
        self.assertEqual(self.send.call_count, 2)
        self.assertEqual({str(call.args[0]["To"]) for call in self.send.call_args_list}, {self.user.email, self.other_user.email})
        copy = next(row for row in self.models.WorkflowNotification.query.all() if row.payload.get("recipient_user_id") == self.other_user.id)
        self.assertTrue(copy.payload["body"].startswith(f"Kalenderkopie: Termin von {self.user.display_name}.\n\n"))

    def test_calendar_copies_are_generated_for_tenant_acceptance_only_once(self):
        self.user.appointment_calendar_copy_user_ids = [self.other_user.id]
        commission = self.commission()
        token = "copy-tenant-token"
        appointment = self.models.CommissionAppointmentRequest(
            commission=commission, recipient_email="tenant@example.invalid", token_hash=self.appointments.public_token_hash(token),
            expires_at=self.models.utc_now() + timedelta(days=1),
        )
        proposal = self.models.CommissionAppointmentProposal(appointment_request=appointment, proposed_date=date(2027, 6, 10), start_time=time(10), end_time=time(12), window_name="Vormittag")
        self.db.session.add_all([appointment, proposal])
        self.db.session.commit()
        for _ in range(2):
            self.assertEqual(self.client.post(f"/termine/{token}", data={"action": "accept", "proposal_id": proposal.id}).status_code, 200)
        self.process()
        self.assertEqual(self.send.call_count, 2)
        self.assertEqual({str(call.args[0]["To"]) for call in self.send.call_args_list}, {self.user.email, self.other_user.email})
        for call in self.send.call_args_list:
            event = Calendar.from_ical(next(call.args[0].iter_attachments()).get_payload(decode=True)).walk("VEVENT")[0]
            self.assertEqual(event.decoded("DTSTART"), datetime(2027, 6, 10, 8, tzinfo=timezone.utc))

    def test_pending_calendar_copies_recheck_recipients_before_sending(self):
        original_email = self.other_user.email
        for change in ("removed", "inactive", "invalid"):
            with self.subTest(change=change):
                self.other_user.is_active_flag = True
                self.other_user.email = original_email
                self.user.appointment_calendar_copy_user_ids = [self.other_user.id]
                commission = self.commission()
                self.assertEqual(self.manual_appointment(commission).status_code, 201)
                if change == "removed":
                    self.user.appointment_calendar_copy_user_ids = []
                elif change == "inactive":
                    self.other_user.is_active_flag = False
                else:
                    self.other_user.email = "invalid"
                self.process()
                rows = self.models.WorkflowNotification.query.filter_by(commission_id=commission.id).all()
                self.assertEqual(sorted(row.state for row in rows), ["discarded", "sent"])
        self.assertEqual(self.send.call_count, 3)
        self.assertEqual({str(call.args[0]["To"]) for call in self.send.call_args_list}, {self.user.email})

    def test_prepared_calendar_copies_do_not_send_to_an_old_email_address(self):
        self.user.appointment_calendar_copy_user_ids = [self.other_user.id]
        commission = self.commission()
        self.assertEqual(self.manual_appointment(commission).status_code, 201)
        copy = next(row for row in self.models.WorkflowNotification.query.all() if row.payload.get("recipient_user_id"))
        recipient, content = self.appointment_calendar.appointment_calendar_content(copy)
        copy.payload = {**copy.payload, "recipient": recipient, **content}
        self.other_user.email = "changed@example.invalid"
        self.process()
        self.assertEqual(copy.state, "discarded")
        self.assertEqual(self.send.call_count, 1)

    def test_failed_calendar_copy_retries_without_resending_successful_recipients(self):
        self.user.appointment_calendar_copy_user_ids = [self.other_user.id]
        commission = self.commission()
        self.assertEqual(self.manual_appointment(commission).status_code, 201)
        def send(message, **kwargs):
            if str(message["To"]) == self.other_user.email:
                raise RuntimeError("Verbindung abgelehnt") from ConnectionRefusedError()
        self.send.side_effect = send
        self.process()
        self.assertEqual(self.send.call_count, 2)
        copy = next(row for row in self.models.WorkflowNotification.query.all() if row.payload.get("recipient_user_id"))
        self.assertEqual(copy.state, "failed")
        copy.available_at = self.models.utc_now() - timedelta(seconds=1)
        self.send.side_effect = None
        self.process()
        self.assertEqual(copy.state, "sent")
        self.assertEqual(self.send.call_count, 3)
        self.assertEqual(str(self.send.call_args.args[0]["To"]), self.other_user.email)

    def test_calendar_copy_preferences_are_validated_and_preserved_for_older_forms(self):
        calendar = self.appointment_calendar
        data = MultiDict([("appointment_calendar_preferences_present", "1"), ("appointment_calendar_email_enabled", "on"), ("appointment_calendar_copy_user_ids", str(self.other_user.id)), ("appointment_calendar_copy_user_ids", str(self.other_user.id)), ("appointment_calendar_copy_user_ids", str(self.user.id))])
        calendar.save_user_appointment_calendar_preferences(self.user, data)
        self.db.session.commit()
        self.assertEqual(self.user.appointment_calendar_copy_user_ids, [self.other_user.id])
        calendar.save_user_appointment_calendar_preferences(self.user, MultiDict())
        self.assertEqual(self.user.appointment_calendar_copy_user_ids, [self.other_user.id])
        context = calendar.user_appointment_calendar_context(self.user)
        self.assertEqual([user.id for user in context["appointment_calendar_users"]], [self.other_user.id])
        for value in ("invalid", "-1", "999999"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                calendar.save_user_appointment_calendar_preferences(self.user, MultiDict([("appointment_calendar_preferences_present", "1"), ("appointment_calendar_copy_user_ids", value)]))
        self.other_user.is_active_flag = False
        with self.assertRaises(ValueError):
            calendar.save_user_appointment_calendar_preferences(self.user, data)
        self.db.session.rollback()
        calendar.save_user_appointment_calendar_preferences(self.user, MultiDict([("appointment_calendar_preferences_present", "1")]))
        self.assertEqual(self.user.appointment_calendar_copy_user_ids, [])
        self.assertFalse(self.user.appointment_calendar_email_enabled)

    def test_calendar_copy_addresses_are_deduplicated_case_insensitively(self):
        duplicate = self.models.User(id=9999, email=self.other_user.email.upper(), display_name="Zweites Konto")
        own_address = self.models.User(id=9998, email=self.user.email.upper(), display_name="Eigene Adresse")
        self.user.appointment_calendar_copy_user_ids = [self.other_user.id, duplicate.id, own_address.id]
        with patch.object(self.appointment_calendar.User, "query", Mock()) as query:
            query.filter.return_value.order_by.return_value.all.return_value = [self.other_user, duplicate, own_address]
            self.assertEqual(self.appointment_calendar.appointment_calendar_copy_users(self.user), [self.other_user])

    def test_calendar_copies_are_rolled_back_with_a_mobile_transaction(self):
        self.user.appointment_calendar_copy_user_ids = [self.other_user.id]
        commission = self.commission()
        token = self.mobile_transaction.current_mobile_transaction.set({"user_id": self.user.id, "operation_id": "copy-rollback-test"})
        try:
            self.assertEqual(self.manual_appointment(commission).status_code, 201)
            self.assertEqual(self.models.WorkflowNotification.query.count(), 2)
            self.db.session.rollback()
        finally:
            self.mobile_transaction.current_mobile_transaction.reset(token)
        self.assertEqual(self.models.WorkflowNotification.query.count(), 0)
        self.send.assert_not_called()

    def test_related_orders_are_classified_without_duplicates_with_regular_access(self):
        anchor = self.commission()
        self.user.visible_commission_users = [self.other_user]
        self.db.session.commit()
        contract = self.commission(user=self.other_user, created_by=self.user, source="web")
        unit = self.commission(user=self.other_user, license_agreement_id=3001, license_agreement_idnum="V-2")
        building = self.commission(user=self.other_user, license_agreement_id=None, license_agreement_idnum=None, use_unit_id=None, use_unit_idnum=None)
        unrelated = self.commission(building_erp_id=1001, building_idnum="B-2", use_unit_id=2001, use_unit_idnum="W-2", license_agreement_id=3002, license_agreement_idnum="V-3")
        result = self.client.get(f"/api/commissions/{anchor.id}/related", headers=self.headers())
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json["total"], 3)
        self.assertEqual(result.json["counts"], {"license_agreement": 1, "use_unit": 1, "building": 1})
        self.assertEqual({item["commission"]["id"]: item["relationship"] for item in result.json["items"]}, {contract.id: "license_agreement", unit.id: "use_unit", building.id: "building"})
        for item in result.json["items"]:
            self.assertTrue(item["direct_access"])
            self.assertTrue(item["commission"]["can_edit"])
        detail = self.client.get(f"/api/commissions/{anchor.id}/related/{contract.id}", headers=self.headers())
        self.assertEqual(detail.status_code, 200)
        self.assertEqual(detail.json["item"]["created_by_name"], self.user.display_name)
        self.assertEqual(self.client.get(f"/api/commissions/{anchor.id}/related/{unrelated.id}", headers=self.headers()).status_code, 404)
        self.assertFalse(detail.json["item"]["can_edit"])

    def test_related_orders_do_not_grant_access_to_unselected_colleagues(self):
        anchor = self.commission()
        own = self.commission()
        colleague = self.commission(user=self.other_user)
        external = self.commission(user=None, assignment_type="external")
        for scope in ("mine", "all"):
            result = self.client.get(f"/api/commissions/{anchor.id}/related?scope={scope}", headers=self.headers()).json
            self.assertEqual(result["total"], 1)
            self.assertEqual(result["counts"], {"license_agreement": 1})
            self.assertEqual([item["commission"]["id"] for item in result["items"]], [own.id])
        for hidden in (colleague, external):
            self.assertEqual(self.client.get(f"/api/commissions/{anchor.id}/related/{hidden.id}", headers=self.headers()).status_code, 404)
        self.assertEqual(self.client.get(f"/api/commissions/{colleague.id}/related", headers=self.headers()).status_code, 403)

    def test_related_scope_mine_keeps_colleagues_out_for_workers_and_administrators(self):
        anchor = self.commission()
        own = self.commission()
        colleague = self.commission(user=self.other_user)
        self.user.visible_commission_users = [self.other_user]
        self.db.session.commit()
        for is_admin in (False, True):
            self.user.is_admin = is_admin
            self.db.session.commit()
            mine = self.client.get(f"/api/commissions/{anchor.id}/related?scope=mine", headers=self.headers()).json
            self.assertEqual([item["commission"]["id"] for item in mine["items"]], [own.id])
            all_items = self.client.get(f"/api/commissions/{anchor.id}/related?scope=all", headers=self.headers()).json
            self.assertEqual({item["commission"]["id"] for item in all_items["items"]}, {own.id, colleague.id})
        self.assertEqual(self.client.get(f"/api/commissions/{anchor.id}/related?scope=unknown", headers=self.headers()).status_code, 400)

    def test_related_orders_respect_revoked_and_inactive_colleague_access(self):
        anchor = self.commission()
        colleague = self.commission(user=self.other_user)
        self.user.visible_commission_users = [self.other_user]
        self.db.session.commit()
        path = f"/api/commissions/{anchor.id}/related"
        self.assertEqual(self.client.get(path, headers=self.headers()).json["total"], 1)
        self.other_user.is_active_flag = False
        self.db.session.commit()
        self.assertEqual(self.client.get(path, headers=self.headers()).json["total"], 0)
        self.assertEqual(self.client.get(f"{path}/{colleague.id}", headers=self.headers()).status_code, 404)
        self.other_user.is_active_flag = True
        self.user.visible_commission_users = []
        self.db.session.commit()
        self.assertEqual(self.client.get(path, headers=self.headers()).json["total"], 0)
        self.assertEqual(self.client.get(f"{path}/{colleague.id}", headers=self.headers()).status_code, 404)

    def test_related_orders_hide_pending_deleted_and_unpublished_orders(self):
        anchor = self.commission()
        for values in ({"approval_state": "pending"}, {"deleted_at": self.models.utc_now()}, {"local_status": "deleted"}, {"erp_idnum": None}):
            hidden = self.commission(**values)
            self.assertEqual(self.client.get(f"/api/commissions/{anchor.id}/related/{hidden.id}", headers=self.headers()).status_code, 404)
        result = self.client.get(f"/api/commissions/{anchor.id}/related", headers=self.headers()).json
        self.assertEqual(result["total"], 0)

    def test_related_orders_only_include_active_orders_in_lists_counts_and_details(self):
        anchor = self.commission()
        active = [self.commission(local_status=status) for status in ("waiting_for_acceptance", "open", "in_progress")]
        inactive_values = [
            {"local_status": status} for status in (
                "recorded", "waiting_for_approval", "done", "canceled", "completion_review", "tenant_charge_review", "awaiting_invoice",
            )
        ] + [{"status_id": status_id} for status_id in (9, 10, 11)] + [{"completed_at": self.models.utc_now()}]
        for values in inactive_values:
            hidden = self.commission(**values)
            self.assertEqual(self.client.get(f"/api/commissions/{anchor.id}/related/{hidden.id}", headers=self.headers()).status_code, 404)
        result = self.client.get(f"/api/commissions/{anchor.id}/related", headers=self.headers()).json
        self.assertEqual({item["commission"]["id"] for item in result["items"]}, {item.id for item in active})
        self.assertEqual(result["total"], 3)
        self.assertEqual(result["counts"], {"license_agreement": 3})

    def test_number_fallback_is_company_scoped_and_does_not_match_conflicting_ids(self):
        anchor = self.commission(building_erp_id=None, use_unit_id=None, license_agreement_id=None)
        same = self.commission()
        self.commission(company_code_erp_id=2, company_code_code="02")
        result = self.client.get(f"/api/commissions/{anchor.id}/related", headers=self.headers()).json
        self.assertEqual([item["commission"]["id"] for item in result["items"]], [same.id])
        anchor.building_erp_id, anchor.use_unit_id, anchor.license_agreement_id = 9997, 9998, 9999
        self.db.session.commit()
        self.assertEqual(self.client.get(f"/api/commissions/{anchor.id}/related", headers=self.headers()).json["total"], 0)

    def test_related_pagination_only_counts_active_visible_orders(self):
        anchor = self.commission()
        for _ in range(21):
            self.commission(local_status="done", completed_at=self.models.utc_now())
            self.commission(user=self.other_user)
            self.commission()
        open_order = self.commission()
        result = self.client.get(f"/api/commissions/{anchor.id}/related", headers=self.headers()).json
        self.assertEqual(result["total"], 22)
        self.assertEqual(result["pages"], 2)
        self.assertEqual(len(result["items"]), 20)
        self.assertEqual(result["items"][0]["commission"]["id"], open_order.id)
        second = self.client.get(f"/api/commissions/{anchor.id}/related?page=2", headers=self.headers()).json
        self.assertEqual(len(second["items"]), 2)


class AppointmentCalendarMigrationTests(unittest.TestCase):
    def test_calendar_copy_migration_preserves_existing_users_and_can_resume(self):
        root = Path(__file__).resolve().parents[1]
        path = root / "migrations/versions/4c8f2a6d9e71_appointment_calendar_copies.py"
        spec = importlib.util.spec_from_file_location("appointment_calendar_copy_migration", path)
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        database_url = os.environ.get("DATLAEUFT_TEST_DATABASE_URL", "sqlite://")
        database = make_url(database_url)
        if database.get_backend_name() != "sqlite" and not (database.database or "").startswith("datlaeuft_test_"):
            raise ValueError("Für diese Tests ist eine eigene Testdatenbank erforderlich.")
        engine = sa.create_engine(database_url)
        self.addCleanup(engine.dispose)
        with engine.begin() as connection:
            if connection.dialect.name in {"mysql", "mariadb"}:
                connection.execute(sa.text("SET FOREIGN_KEY_CHECKS=0"))
            connection.execute(sa.text("DROP TABLE IF EXISTS user_account"))
            connection.execute(sa.text("CREATE TABLE user_account (id INTEGER PRIMARY KEY, email VARCHAR(255), appointment_calendar_email_enabled BOOLEAN NOT NULL DEFAULT 1)"))
            if connection.dialect.name in {"mysql", "mariadb"}:
                connection.execute(sa.text("SET FOREIGN_KEY_CHECKS=1"))
            connection.execute(sa.text("INSERT INTO user_account VALUES (1, 'worker@example.invalid', 0)"))
            with Operations.context(MigrationContext.configure(connection)):
                migration.upgrade()
                self.assertIsNone(connection.execute(sa.text("SELECT appointment_calendar_copy_user_ids FROM user_account WHERE id=1")).scalar())
                connection.execute(sa.text("UPDATE user_account SET appointment_calendar_copy_user_ids='[2,3]' WHERE id=1"))
                migration.upgrade()
                value = connection.execute(sa.text("SELECT appointment_calendar_copy_user_ids FROM user_account WHERE id=1")).scalar()
                import json
                self.assertEqual(json.loads(value) if isinstance(value, str) else value, [2, 3])
                self.assertEqual(connection.execute(sa.text("SELECT appointment_calendar_email_enabled FROM user_account WHERE id=1")).scalar(), 0)
                migration.downgrade()
                self.assertEqual(connection.execute(sa.text("SELECT email FROM user_account WHERE id=1")).scalar(), "worker@example.invalid")
        script = ScriptDirectory(str(root / "migrations"))
        self.assertIn(migration.revision, {revision.revision for revision in script.iterate_revisions(script.get_current_head(), "base")})

    def test_migration_preserves_users_defaults_on_and_can_resume(self):
        root = Path(__file__).resolve().parents[1]
        path = root / "migrations/versions/b4d6f8a0c2e4_appointment_calendar_email.py"
        spec = importlib.util.spec_from_file_location("appointment_calendar_migration", path)
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        database_url = os.environ.get("DATLAEUFT_TEST_DATABASE_URL", "sqlite://")
        database = make_url(database_url)
        if database.get_backend_name() != "sqlite" and not (database.database or "").startswith("datlaeuft_test_"):
            raise ValueError("Für diese Tests ist eine eigene Testdatenbank erforderlich.")
        engine = sa.create_engine(database_url)
        self.addCleanup(engine.dispose)
        with engine.begin() as connection:
            if connection.dialect.name in {"mysql", "mariadb"}:
                connection.execute(sa.text("SET FOREIGN_KEY_CHECKS=0"))
            connection.execute(sa.text("DROP TABLE IF EXISTS user_account"))
            connection.execute(sa.text("CREATE TABLE user_account (id INTEGER PRIMARY KEY, email VARCHAR(255))"))
            if connection.dialect.name in {"mysql", "mariadb"}:
                connection.execute(sa.text("SET FOREIGN_KEY_CHECKS=1"))
            connection.execute(sa.text("INSERT INTO user_account VALUES (1, 'worker@example.invalid')"))
            with Operations.context(MigrationContext.configure(connection)):
                migration.upgrade()
                self.assertEqual(connection.execute(sa.text("SELECT appointment_calendar_email_enabled FROM user_account WHERE id = 1")).scalar(), 1)
                connection.execute(sa.text("UPDATE user_account SET appointment_calendar_email_enabled = 0 WHERE id = 1"))
                migration.upgrade()
                connection.execute(sa.text("INSERT INTO user_account (id, email) VALUES (2, 'new@example.invalid')"))
                self.assertEqual(connection.execute(sa.text("SELECT appointment_calendar_email_enabled FROM user_account ORDER BY id")).scalars().all(), [0, 1])
                migration.downgrade()
                self.assertEqual(connection.execute(sa.text("SELECT COUNT(*) FROM user_account")).scalar(), 2)
        script = ScriptDirectory(str(root / "migrations"))
        self.assertIn(migration.revision, {revision.revision for revision in script.iterate_revisions(script.get_current_head(), "base")})

