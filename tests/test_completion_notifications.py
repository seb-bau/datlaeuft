import ast
import importlib
import importlib.util
import json
import os
import sys
import types
import unittest
from datetime import datetime, timedelta, timezone
from email import policy
from email.parser import BytesParser
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event
from unittest.mock import Mock, patch

from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from flask import Flask
from flask_sqlalchemy import SQLAlchemy
import sqlalchemy as sa
from sqlalchemy.engine import make_url


class CompletionNotificationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = Path(__file__).resolve().parents[1]
        cls.db = SQLAlchemy()
        cls.app = Flask(__name__)
        cls.app.config.update(SQLALCHEMY_DATABASE_URI="sqlite://", TESTING=True)
        cls.db.init_app(cls.app)
        cls.package_name = "_completion_notification_test_app"
        package = types.ModuleType(cls.package_name)
        package.__path__ = [str(cls.root / "app")]
        extensions = types.ModuleType(cls.package_name + ".extensions")
        extensions.db = cls.db
        module_patch = patch.dict(sys.modules, {cls.package_name: package, extensions.__name__: extensions})
        module_patch.start()
        cls.addClassCleanup(module_patch.stop)
        cls.models = importlib.import_module(cls.package_name + ".models")
        cls.notifications = importlib.import_module(cls.package_name + ".completion_notifications")
        cls.status_service = importlib.import_module(cls.package_name + ".process_info_service")
        cls.mail_service = importlib.import_module(cls.package_name + ".mail_service")
        cls.settings = importlib.import_module(cls.package_name + ".settings")
        cls.templates = importlib.import_module(cls.package_name + ".email_templates")
        cls.tables = [model.__table__ for model in (
            cls.models.AppSetting, cls.models.User, cls.models.Commission,
            cls.models.CommissionPosition, cls.models.CommissionCompletionNotification,
        )]

    def setUp(self):
        context = self.app.app_context()
        context.push()
        self.addCleanup(context.pop)
        self.addCleanup(self.db.session.remove)
        self.db.metadata.drop_all(self.db.engine, tables=self.tables)
        self.db.metadata.create_all(self.db.engine, tables=self.tables)
        self.now = datetime(2026, 11, 12, 12, tzinfo=timezone.utc)
        self.creator = self.models.User(email="creator@example.invalid", display_name="Erstellende Sachbearbeitung")
        self.assigned = self.models.User(email="assigned@example.invalid", display_name="Aktuelle Sachbearbeitung")
        self.craftsman = self.models.User(email="craftsman@example.invalid", display_name="Ausführender Handwerker")
        self.db.session.add_all([self.creator, self.assigned, self.craftsman])
        for definition, value in (
            (self.settings.SettingKeys.SMTP_HOST, "smtp.example.invalid"),
            (self.settings.SettingKeys.SMTP_SENDER, "app@example.invalid"),
            (self.settings.SettingKeys.PUBLIC_BASE_URL, "https://app.example.invalid"),
        ):
            self.settings.settings.set(definition, value)
        self.db.session.commit()
        sending = patch.object(self.notifications, "send_email")
        self.send_email = sending.start()
        self.addCleanup(sending.stop)

    def commission(self, **values):
        defaults = {
            "source": "web", "created_by": self.creator, "local_official": self.assigned,
            "user": self.craftsman, "local_status": "completion_review", "status_id": 7,
            "status_code": "Accepted", "erp_idnum": "A-100", "title": "Wasserhahn reparieren",
            "completion_successful": False, "completion_reason": "Ersatzteil fehlt.",
            "completion_submitted_at": self.now, "completion_submitted_by": self.craftsman,
            "notify_on_completion": False,
        }
        defaults.update(values)
        commission = self.models.Commission(**defaults)
        self.db.session.add(commission)
        self.db.session.commit()
        return commission

    def process(self):
        return self.notifications.process_completion_notification_batch()

    def send_status(self, commission, recipients=None, **values):
        with patch.object(self.status_service, "commission_notification_emails", return_value=recipients or [self.creator.email]):
            self.status_service.send_commission_status_email(
                commission,
                event_name="Auftrag abgelehnt" if commission.rejected_at else "Auftrag nicht erfolgreich abgeschlossen",
                reason=commission.completion_reason,
                submitted_by_name=self.craftsman.display_name,
                **values,
            )

    def test_status_and_review_mail_share_delivery_for_both_failure_types_in_either_order(self):
        for rejected in (False, True):
            for status_first in (False, True):
                with self.subTest(rejected=rejected, status_first=status_first):
                    commission = self.commission(rejected_at=self.now if rejected else None)
                    self.send_email.reset_mock()
                    if status_first:
                        self.send_status(commission)
                    self.process()
                    if not status_first:
                        self.send_status(commission)
                    self.process()
                    self.send_email.assert_called_once()
                    self.assertEqual(str(self.send_email.call_args.args[0]["To"]), self.creator.email)
                    item = self.models.CommissionCompletionNotification.query.filter_by(commission_id=commission.id).one()
                    self.assertEqual(item.state, "sent")
                    self.assertEqual(item.payload["sent_recipients"], [self.creator.email])

    def test_different_official_and_creator_still_receive_their_own_mail_in_either_order(self):
        for status_first in (False, True):
            with self.subTest(status_first=status_first):
                commission = self.commission(rejected_at=self.now)
                self.send_email.reset_mock()
                if status_first:
                    self.send_status(commission, [self.assigned.email])
                self.process()
                if not status_first:
                    self.send_status(commission, [self.assigned.email])
                self.process()
                messages = {str(call.args[0]["To"]): str(call.args[0]["Subject"]) for call in self.send_email.call_args_list}
                self.assertEqual(self.send_email.call_count, 2)
                self.assertIn("abgelehnt", messages[self.assigned.email])
                self.assertIn("nicht abgeschlossen", messages[self.creator.email])

    def test_overlapping_recipient_lists_and_case_differences_do_not_send_again(self):
        commission = self.commission(rejected_at=self.now)
        self.process()
        self.send_status(commission, [self.creator.email.upper(), self.assigned.email, self.assigned.email.upper()])
        self.send_status(commission, [self.creator.email, self.assigned.email])
        self.assertEqual(self.send_email.call_count, 2)
        self.assertEqual(str(self.send_email.call_args.args[0]["To"]), self.assigned.email)
        item = self.models.CommissionCompletionNotification.query.one()
        self.assertEqual(set(item.payload["sent_recipients"]), {self.creator.email, self.assigned.email})

    def test_failed_status_mail_does_not_suppress_the_review_mail_or_duplicate_its_retry(self):
        commission = self.commission(rejected_at=self.now)
        self.send_email.side_effect = RuntimeError("SMTP nicht erreichbar")
        with self.assertRaises(RuntimeError):
            self.send_status(commission)
        self.db.session.rollback()
        self.send_email.side_effect = None
        self.send_email.reset_mock()
        self.process()
        self.send_status(commission)
        self.send_email.assert_called_once()

    def test_status_mail_can_recover_a_failed_review_delivery_without_a_second_mail(self):
        commission = self.commission(rejected_at=self.now)
        self.send_email.side_effect = RuntimeError("SMTP nicht erreichbar")
        with self.assertLogs(self.app.logger, level="ERROR"):
            self.process()
        self.send_email.side_effect = None
        self.send_email.reset_mock()
        self.send_status(commission)
        item = self.models.CommissionCompletionNotification.query.one()
        item.available_at = self.now - timedelta(days=1)
        self.db.session.commit()
        self.process()
        self.send_email.assert_called_once()
        self.assertEqual(item.state, "sent")

    def test_a_later_report_to_the_same_person_is_a_new_notification(self):
        commission = self.commission(rejected_at=self.now)
        self.send_status(commission)
        self.process()
        commission.completion_submitted_at = self.now + timedelta(days=1)
        commission.rejected_at = commission.completion_submitted_at
        self.db.session.commit()
        self.send_status(commission)
        self.process()
        self.assertEqual(self.send_email.call_count, 2)
        self.assertEqual(self.models.CommissionCompletionNotification.query.filter_by(state="sent").count(), 2)

    def test_old_queued_status_does_not_send_or_claim_the_current_report(self):
        commission = self.commission(rejected_at=self.now)
        self.send_status(commission, report_submitted_at=(self.now - timedelta(days=1)).isoformat())
        self.send_email.assert_not_called()
        self.assertEqual(self.models.CommissionCompletionNotification.query.count(), 0)
        self.process()
        self.send_email.assert_called_once()

    def test_mobile_status_queue_captures_the_persisted_report_timestamp(self):
        commission = self.commission(rejected_at=self.now)
        sa.orm.attributes.set_committed_value(commission, "completion_submitted_at", self.now + timedelta(microseconds=123456))
        source = ast.parse((self.root / "app/api.py").read_text())
        function = next(node for node in source.body if isinstance(node, ast.FunctionDef) and node.name == "send_commission_status_notification")
        deferred = Mock(return_value=True)
        namespace = {
            "Commission": self.models.Commission, "db": self.db,
            "ensure_utc": self.notifications.ensure_utc, "mobile_transaction_active": lambda: True,
            "defer_mobile_delivery": deferred,
        }
        exec(compile(ast.Module(body=[function], type_ignores=[]), "api.py", "exec"), namespace)
        namespace[function.name](commission, event_name="Auftrag abgelehnt", reason="Nicht zuständig", submitted_by_name="Handwerker")
        self.assertEqual(deferred.call_args.args[1]["report_submitted_at"], self.now.isoformat())

    def test_previously_sent_review_payloads_are_respected_without_new_receipt_fields(self):
        commission = self.commission(rejected_at=self.now)
        item = self.notifications.completion_report_notification(commission)
        item.state = "sent"
        item.payload = self.notifications.completion_notification_payload(commission, incomplete=True)
        self.db.session.commit()
        self.send_status(commission)
        self.send_email.assert_not_called()
        self.send_status(commission, [self.assigned.email])
        self.send_email.assert_called_once()
        self.assertEqual(str(self.send_email.call_args.args[0]["To"]), self.assigned.email)

    def test_deduplicated_report_mail_keeps_debug_redirection_for_smtp_and_mailgun(self):
        self.settings.settings.set(self.settings.SettingKeys.SMTP_DEBUG_RECIPIENT, "debug@example.invalid")
        self.settings.settings.set(self.settings.SettingKeys.SMTP_SENDER_NAME, "MachMa!")
        self.settings.settings.set(self.settings.SettingKeys.SMTP_ENVELOPE_SENDER, "bounces@example.invalid")
        for provider in ("smtp", "mailgun"):
            with self.subTest(provider=provider):
                self.settings.settings.set(self.settings.SettingKeys.MAIL_PROVIDER, provider)
                self.settings.settings.set(self.settings.SettingKeys.MAILGUN_DOMAIN, "mg.example.invalid")
                self.settings.settings.set(self.settings.SettingKeys.MAILGUN_API_KEY, "test-key")
                self.db.session.commit()
                commission = self.commission(rejected_at=self.now)
                with patch.object(self.notifications, "send_email", self.mail_service.send_email), \
                        patch.object(self.mail_service.smtplib, "SMTP") as smtp, \
                        patch.object(self.mail_service.requests, "post") as http:
                    http.return_value = Mock(status_code=200)
                    http.return_value.json.return_value = {"id": "<test@example.invalid>"}
                    self.send_status(commission)
                    self.process()
                    if provider == "smtp":
                        transport = smtp.return_value.__enter__.return_value.send_message
                        transport.assert_called_once()
                        message = transport.call_args.args[0]
                        self.assertEqual(transport.call_args.kwargs["to_addrs"], ["debug@example.invalid"])
                        self.assertEqual(transport.call_args.kwargs["from_addr"], "bounces@example.invalid")
                        http.assert_not_called()
                    else:
                        http.assert_called_once()
                        self.assertEqual(http.call_args.kwargs["data"], [("to", "debug@example.invalid")])
                        message = BytesParser(policy=policy.default).parsebytes(http.call_args.kwargs["files"]["message"][1])
                        smtp.assert_not_called()
                    self.assertEqual(str(message["To"]), "debug@example.invalid")
                    self.assertTrue(str(message["Subject"]).startswith("[DEBUG] "))
                    self.assertEqual(message["From"].addresses[0].display_name, "MachMa!")

    def test_incomplete_report_notifies_the_creator_with_reason_and_link_without_opt_in(self):
        commission = self.commission()
        self.assertEqual(self.process(), 1)
        self.send_email.assert_called_once()
        message = self.send_email.call_args.args[0]
        self.assertEqual(str(message["To"]), self.creator.email)
        self.assertNotEqual(str(message["To"]), self.assigned.email)
        self.assertIn("nicht abgeschlossen", str(message["Subject"]))
        body = message.get_body(preferencelist=("plain",)).get_content()
        self.assertIn(commission.completion_reason, body)
        self.assertIn(self.craftsman.display_name, body)
        self.assertIn(f"https://app.example.invalid/admin/commissions/{commission.id}", body)
        item = self.models.CommissionCompletionNotification.query.one()
        self.assertEqual(item.state, "sent")

    def test_incomplete_report_is_not_restricted_to_web_orders_or_successful_erp_sync(self):
        for source, state in (("ios", "pending"), ("wowiport", "failed")):
            self.commission(source=source, erp_sync_state=state)
        self.assertEqual(self.process(), 2)
        self.assertEqual(self.send_email.call_count, 2)

    def test_repeated_worker_rounds_do_not_send_duplicate_notifications(self):
        self.commission()
        self.assertEqual(self.process(), 1)
        self.assertEqual(self.process(), 0)
        self.send_email.assert_called_once()

    def test_resolved_reviews_do_not_queue_or_deliver_outdated_notifications(self):
        commission = self.commission()
        self.assertEqual(self.notifications.ensure_completion_notifications(), 1)
        commission.review_resolved_at = self.now
        commission.review_resolution = "acknowledged"
        self.db.session.commit()
        self.assertEqual(self.process(), 1)
        self.send_email.assert_not_called()
        self.assertEqual(self.models.CommissionCompletionNotification.query.one().state, "discarded")
        self.commission(erp_idnum="A-200", review_resolved_at=self.now, review_resolution="reissued")
        self.assertEqual(self.notifications.ensure_completion_notifications(), 0)

    def test_a_later_incomplete_report_on_the_same_order_has_its_own_notification(self):
        commission = self.commission()
        self.process()
        commission.completion_submitted_at = self.now + timedelta(days=1)
        commission.completion_reason = "Weiterhin kein Zugang."
        self.db.session.commit()
        self.assertEqual(self.process(), 1)
        self.assertEqual(self.send_email.call_count, 2)
        items = self.models.CommissionCompletionNotification.query.all()
        self.assertEqual(len(items), 2)
        self.assertNotEqual(items[0].notification_key, items[1].notification_key)

    def test_a_successful_completion_can_be_notified_after_an_incomplete_report(self):
        commission = self.commission(erp_id=100)
        self.process()
        commission.local_status = "done"
        commission.status_id = 9
        commission.completion_successful = True
        commission.notify_on_completion = True
        self.db.session.commit()
        self.assertEqual(self.process(), 1)
        self.assertEqual(self.send_email.call_count, 2)
        self.assertIn("abgeschlossen", str(self.send_email.call_args.args[0]["Subject"]))
        self.assertEqual(self.models.CommissionCompletionNotification.query.count(), 2)

    def test_successful_completion_still_requires_opt_in(self):
        self.commission(erp_id=100, local_status="done", status_id=9, completion_successful=True)
        self.assertEqual(self.process(), 0)
        self.send_email.assert_not_called()

    def test_incomplete_report_never_sends_a_success_email_from_a_stale_erp_status(self):
        self.commission(erp_id=100, status_id=9, notify_on_completion=True)
        self.assertEqual(self.process(), 1)
        self.send_email.assert_called_once()
        self.assertIn("nicht abgeschlossen", str(self.send_email.call_args.args[0]["Subject"]))

    def test_failed_mail_is_retried_with_the_existing_notification(self):
        self.commission()
        self.send_email.side_effect = RuntimeError("SMTP nicht erreichbar")
        with self.assertLogs(self.app.logger, level="ERROR"):
            self.assertEqual(self.process(), 1)
        item = self.models.CommissionCompletionNotification.query.one()
        self.assertEqual(item.state, "failed")
        item.available_at = self.now - timedelta(days=1)
        self.db.session.commit()
        self.send_email.side_effect = None
        self.assertEqual(self.process(), 1)
        self.assertEqual(item.state, "sent")
        self.assertEqual(self.models.CommissionCompletionNotification.query.count(), 1)

    def test_missing_creator_address_is_retried_instead_of_notifying_another_official(self):
        self.commission(created_by=None)
        with self.assertLogs(self.app.logger, level="ERROR"):
            self.assertEqual(self.process(), 1)
        self.send_email.assert_not_called()
        item = self.models.CommissionCompletionNotification.query.one()
        self.assertEqual(item.state, "failed")
        self.assertIn("anlegenden Sachbearbeiter", item.last_error)

    def test_superseded_incomplete_notification_is_discarded(self):
        commission = self.commission()
        self.notifications.ensure_completion_notifications()
        self.db.session.commit()
        commission.completion_submitted_at = self.now + timedelta(days=1)
        commission.completion_reason = "Neue Meldung"
        self.db.session.commit()
        self.assertEqual(self.process(), 2)
        self.send_email.assert_called_once()
        self.assertEqual(self.models.CommissionCompletionNotification.query.filter_by(state="discarded").count(), 1)

    def test_notification_limit_advances_past_previously_queued_reports(self):
        self.commission()
        self.commission()
        self.assertEqual(self.notifications.ensure_completion_notifications(limit=1), 1)
        self.db.session.commit()
        self.assertEqual(self.notifications.ensure_completion_notifications(limit=1), 1)
        self.db.session.commit()
        self.assertEqual(self.models.CommissionCompletionNotification.query.count(), 2)

    def test_incomplete_template_is_available_for_preview_and_editing(self):
        content = self.templates.render_email_value(
            "incomplete", self.templates.EMAIL_TEMPLATES["incomplete"], self.templates.EXAMPLE_CONTEXT,
        )
        self.assertIn("nicht abgeschlossen", content["subject"])
        self.assertIn("Ersatzteil fehlt.", content["body"])


@unittest.skipUnless(os.environ.get("DATLAEUFT_TEST_DATABASE_URL"), "Für die gleichzeitigen Versandtests ist MariaDB erforderlich.")
class CompletionNotificationConcurrencyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        CompletionNotificationTests.setUpClass.__func__(cls)

    def test_parallel_senders_share_one_delivery_receipt(self):
        database_url = os.environ["DATLAEUFT_TEST_DATABASE_URL"]
        if not (make_url(database_url).database or "").startswith("datlaeuft_test_"):
            raise ValueError("Für diese Tests ist eine eigene Testdatenbank erforderlich.")
        app = Flask(__name__ + "_concurrency")
        app.config.update(SQLALCHEMY_DATABASE_URI=database_url, TESTING=True)
        self.db.init_app(app)
        metadata = sa.MetaData()
        for model in (self.models.Commission, self.models.CommissionCompletionNotification):
            sa.Table(model.__tablename__, metadata, *[
                sa.Column(column.name, column.type, primary_key=column.primary_key, nullable=column.nullable,
                          server_default=column.server_default.arg if column.server_default is not None else None)
                for column in model.__table__.columns
            ])
        metadata.tables["commission_completion_notification"].append_constraint(sa.UniqueConstraint("commission_id", "notification_key"))
        with app.app_context():
            with self.db.engine.begin() as connection:
                connection.execute(sa.text("SET FOREIGN_KEY_CHECKS=0"))
                metadata.drop_all(connection)
                metadata.create_all(connection)
                connection.execute(sa.text("SET FOREIGN_KEY_CHECKS=1"))
            commission = self.models.Commission(local_status="completion_review", completion_submitted_at=datetime.now(timezone.utc), completion_successful=False)
            self.db.session.add(commission)
            self.db.session.commit()
            commission_id = commission.id
        barrier = Barrier(2)

        def send():
            from email.message import EmailMessage

            with app.app_context():
                commission = self.db.session.get(self.models.Commission, commission_id)
                barrier.wait(timeout=10)
                item = self.notifications.completion_report_notification(commission)
                message = EmailMessage()
                message["To"] = "office@example.invalid"
                message.set_content("Auftrag abgelehnt")
                self.notifications.send_report_email(item, message, smtp_host="smtp.example.invalid", smtp_port=25)
                self.db.session.remove()

        with patch.object(self.notifications, "send_email", side_effect=lambda *args, **kwargs: Event().wait(0.1)) as smtp:
            with ThreadPoolExecutor(max_workers=2) as executor:
                futures = [executor.submit(send) for _ in range(2)]
                for future in futures:
                    future.result(timeout=20)
            smtp.assert_called_once()
        with app.app_context():
            item = self.models.CommissionCompletionNotification.query.one()
            self.assertEqual(item.payload["sent_recipients"], ["office@example.invalid"])
            self.db.session.remove()


class CompletionNotificationMigrationTests(unittest.TestCase):
    def test_upgrade_preserves_successful_delivery_and_allows_distinct_reports(self):
        root = Path(__file__).resolve().parents[1]
        path = root / "migrations/versions/d3f5a7c9e1b2_incomplete_commission_notifications.py"
        spec = importlib.util.spec_from_file_location("incomplete_notification_migration", path)
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        database_url = os.environ.get("DATLAEUFT_TEST_DATABASE_URL", "sqlite://")
        database = make_url(database_url)
        if database.get_backend_name() != "sqlite" and not (database.database or "").startswith("datlaeuft_test_"):
            raise ValueError("Für diese Tests ist eine eigene Testdatenbank erforderlich.")
        engine = sa.create_engine(database_url)
        self.addCleanup(engine.dispose)
        metadata = sa.MetaData()
        sa.Table("commission", metadata, sa.Column("id", sa.Integer, primary_key=True))
        old = sa.Table(
            "commission_completion_notification", metadata,
            sa.Column("id", sa.Integer, primary_key=True),
            sa.Column("commission_id", sa.Integer, sa.ForeignKey("commission.id")),
            sa.Column("state", sa.String(30)),
            sa.Column("payload", sa.JSON),
            sa.UniqueConstraint("commission_id", name="uq_commission_completion_notification"),
        )
        with engine.begin() as connection:
            if connection.dialect.name in {"mysql", "mariadb"}:
                connection.execute(sa.text("SET FOREIGN_KEY_CHECKS=0"))
            metadata.drop_all(connection)
            metadata.create_all(connection)
            if connection.dialect.name in {"mysql", "mariadb"}:
                connection.execute(sa.text("SET FOREIGN_KEY_CHECKS=1"))
            connection.execute(metadata.tables["commission"].insert().values(id=1))
            connection.execute(old.insert().values(id=1, commission_id=1, state="sent", payload={"subject": "Erledigt"}))
            migration.op = Operations(MigrationContext.configure(connection))
            migration.upgrade()
            current = sa.Table(old.name, sa.MetaData(), autoload_with=connection)
            item = connection.execute(sa.select(current)).one()
            self.assertEqual(item.notification_key, "completion")
            payload = json.loads(item.payload) if isinstance(item.payload, str) else item.payload
            self.assertEqual(payload, {"subject": "Erledigt"})
            connection.execute(current.insert(), [
                {"commission_id": 1, "notification_key": "incomplete:first", "state": "sent"},
                {"commission_id": 1, "notification_key": "incomplete:second", "state": "pending"},
            ])
            self.assertEqual(connection.scalar(sa.select(sa.func.count()).select_from(current)), 3)
            with self.assertRaises(sa.exc.IntegrityError), connection.begin_nested():
                connection.execute(current.insert().values(commission_id=1, notification_key="incomplete:first"))
            migration.downgrade()
            self.assertEqual(connection.scalar(sa.select(sa.func.count()).select_from(old)), 1)
            columns = {column["name"] for column in sa.inspect(connection).get_columns(old.name)}
            self.assertNotIn("notification_key", columns)
            self.assertNotIn("report_submitted_at", columns)
        scripts = ScriptDirectory(str(root / "migrations"))
        self.assertIn(migration.revision, {item.revision for item in scripts.walk_revisions()})
        self.assertEqual(len(scripts.get_heads()), 1)


if __name__ == "__main__":
    unittest.main()

