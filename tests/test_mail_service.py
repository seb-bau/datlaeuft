import importlib
import smtplib
import sys
import types
import unittest
from datetime import datetime, timezone
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from email.utils import parsedate_to_datetime
from pathlib import Path
from unittest.mock import Mock, patch

from flask import Flask
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy.exc import SQLAlchemyError


class MailServiceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = SQLAlchemy()
        cls.app = Flask(__name__)
        cls.app.config.update(SQLALCHEMY_DATABASE_URI="sqlite://", TESTING=True)
        cls.db.init_app(cls.app)
        cls.package_name = "_mail_service_test_app"
        package = types.ModuleType(cls.package_name)
        package.__path__ = [str(Path(__file__).resolve().parents[1] / "app")]
        extensions = types.ModuleType(cls.package_name + ".extensions")
        extensions.db = cls.db
        modules = patch.dict(sys.modules, {cls.package_name: package, extensions.__name__: extensions})
        modules.start()
        cls.addClassCleanup(modules.stop)
        cls.models = importlib.import_module(cls.package_name + ".models")
        cls.settings = importlib.import_module(cls.package_name + ".settings")
        cls.mail = importlib.import_module(cls.package_name + ".mail_service")

    def setUp(self):
        context = self.app.app_context()
        context.push()
        self.addCleanup(context.pop)
        self.addCleanup(self.db.session.remove)
        tables = [self.models.AppSetting.__table__, self.models.ExternalCraftsman.__table__]
        self.db.metadata.drop_all(self.db.engine, tables=tables)
        self.db.metadata.create_all(self.db.engine, tables=tables)
        self.smtp = smtplib.SMTP(local_hostname="localhost")
        self.smtp.ehlo_or_helo_if_needed = Mock()
        self.smtp.sendmail = Mock(return_value={})
        self.smtp.quit = Mock(return_value=(221, b"Bye"))
        self.smtp.close = Mock()
        smtp_patch = patch.object(self.mail.smtplib, "SMTP", return_value=self.smtp)
        self.smtp_factory = smtp_patch.start()
        self.addCleanup(smtp_patch.stop)
        http_patch = patch.object(self.mail.requests, "post")
        self.http = http_patch.start()
        self.http.return_value.status_code = 200
        self.http.return_value.json.return_value = {"id": "<queued@example.invalid>", "message": "Queued. Thank you."}
        self.addCleanup(http_patch.stop)

    def message(self):
        message = EmailMessage()
        message["From"] = "MachMa Handwerker <handwerker@example.invalid>"
        message["To"] = "tenant@example.invalid"
        message["Subject"] = "Information zu Ihrem Auftrag"
        message.set_content("Der Handwerker kümmert sich um Ihren Auftrag.")
        return message

    def set_debug(self, value, *, external=True):
        definition = self.settings.SettingKeys.SMTP_EXTERNAL_DEBUG_RECIPIENT if external else self.settings.SettingKeys.SMTP_DEBUG_RECIPIENT
        self.db.session.add(self.models.AppSetting(key=definition.key, value_text=value,
                                                   value_type="string", label="Debug", group="E-Mail"))
        self.db.session.commit()

    def configure_sender(self, name="MachMa! – Service, Lünen", envelope="bounces@example.invalid"):
        for definition, value in (
            (self.settings.SettingKeys.SMTP_SENDER_NAME, name),
            (self.settings.SettingKeys.SMTP_ENVELOPE_SENDER, envelope),
        ):
            self.settings.settings.set(definition, value)
        self.db.session.commit()

    def external_craftsman(self):
        self.db.session.add(self.models.ExternalCraftsman(craftsman_erp_id=900, display_name="Externe Firma",
                                                          email="external@example.invalid"))
        self.db.session.commit()

    def test_external_debug_redirects_known_external_recipients_including_copies(self):
        self.configure_sender()
        self.external_craftsman()
        self.set_debug("external-debug@example.invalid")
        for header in ("To", "Cc", "Bcc", "Resent-To", "Resent-Cc", "Resent-Bcc"):
            with self.subTest(header=header):
                message = self.message()
                if header == "To":
                    message.replace_header("To", "Externe Firma <EXTERNAL@example.invalid>")
                else:
                    message[header] = "EXTERNAL@example.invalid"
                message["Return-Receipt-To"] = "real-receipt@example.invalid"
                result, sent = self.send(message)
                self.assertEqual(result, "external-debug@example.invalid")
                self.assertEqual(str(sent["To"]), result)
                self.assertEqual(self.smtp.sendmail.call_args.args[1], [result])
                self.assertEqual(self.smtp.sendmail.call_args.args[0], "bounces@example.invalid")
                self.assertEqual(sent["From"].addresses[0].display_name, "MachMa! – Service, Lünen")
                self.assertFalse(any(name.lower() in {"cc", "bcc", "return-receipt-to"} or name.lower().startswith("resent-")
                                     for name in sent.keys()))

    def test_external_debug_can_identify_an_explicit_external_message_without_a_registered_address(self):
        self.configure_sender()
        self.set_debug("external-debug@example.invalid")
        result = self.mail.send_email(self.message(), smtp_host="smtp.example.invalid", smtp_port=25, external_craftsman=True)
        self.assertEqual(result, "external-debug@example.invalid")
        self.assertEqual(self.smtp.sendmail.call_args.args[1], [result])

    def test_external_debug_leaves_internal_and_tenant_messages_unchanged(self):
        self.configure_sender()
        self.external_craftsman()
        self.set_debug("external-debug@example.invalid")
        message = self.message()
        result, sent = self.send(message)
        self.assertIsNone(result)
        self.assertEqual(str(sent["To"]), "tenant@example.invalid")
        self.assertEqual(str(sent["Subject"]), str(message["Subject"]))
        self.assertEqual(self.smtp.sendmail.call_args.args[1], ["tenant@example.invalid"])

    def test_global_debug_has_priority_even_when_the_external_debug_value_is_invalid(self):
        self.configure_sender()
        self.set_debug("invalid-external-address")
        self.set_debug("global-debug@example.invalid", external=False)
        result, sent = self.send(self.message())
        self.assertEqual(result, "global-debug@example.invalid")
        self.assertEqual(str(sent["To"]), result)
        self.assertEqual(self.smtp.sendmail.call_args.args[1], [result])

    def test_invalid_external_debug_stops_smtp_and_cannot_be_saved_through_settings(self):
        self.configure_sender()
        self.set_debug("invalid-external-address")
        with self.assertRaises(RuntimeError):
            self.mail.send_email(self.message(), smtp_host="smtp.example.invalid", smtp_port=25, external_craftsman=True)
        self.smtp_factory.assert_not_called()
        with self.assertRaises(ValueError):
            self.settings.settings.set(self.settings.SettingKeys.SMTP_EXTERNAL_DEBUG_RECIPIENT, "invalid-external-address")

    def send(self, message):
        result = self.mail.send_email(message, smtp_host="smtp.example.invalid", smtp_port=2525)
        self.smtp_factory.assert_called_with("smtp.example.invalid", 2525, timeout=20)
        data = self.smtp.sendmail.call_args.args[2]
        return result, BytesParser(policy=policy.default).parsebytes(data)

    def assert_valid_headers(self, message):
        for name in ("Message-ID", "Date"):
            self.assertEqual(len(message.get_all(name)), 1)
            self.assertFalse(message[name].defects)
        self.assertRegex(str(message["Message-ID"]), r"^<[^\s<>@]+@[^\s<>@]+>$")
        self.assertIsNotNone(parsedate_to_datetime(str(message["Date"])).tzinfo)

    def test_smtp_sender_address_name_and_envelope_are_independent(self):
        self.configure_sender()
        self.settings.settings.set(self.settings.SettingKeys.SMTP_SENDER, "service@example.invalid")
        self.db.session.commit()
        message = self.message()
        message.replace_header("From", self.settings.settings.get(self.settings.SettingKeys.SMTP_SENDER))
        message["Sender"] = "original-envelope@example.invalid"
        message["Reply-To"] = "replies@example.invalid"
        before = message.as_bytes()
        _, sent = self.send(message)
        self.assertEqual(sent["From"].addresses[0].addr_spec, "service@example.invalid")
        self.assertEqual(sent["From"].addresses[0].display_name, "MachMa! – Service, Lünen")
        self.assertEqual(self.smtp.sendmail.call_args.args[0], "bounces@example.invalid")
        self.assertEqual(str(sent["Reply-To"]), "replies@example.invalid")
        self.assertNotIn("Return-Path", sent)
        self.assertEqual(message.as_bytes(), before)

    def test_sender_name_without_envelope_keeps_the_existing_envelope_address(self):
        self.configure_sender(envelope="")
        _, sent = self.send(self.message())
        self.assertEqual(sent["From"].addresses[0].display_name, "MachMa! – Service, Lünen")
        self.assertEqual(self.smtp.sendmail.call_args.args[0], "handwerker@example.invalid")

    def test_envelope_override_without_sender_name_keeps_the_legacy_from_header(self):
        self.configure_sender(name="")
        message = self.message()
        _, sent = self.send(message)
        self.assertEqual(str(sent["From"]), str(message["From"]))
        self.assertEqual(self.smtp.sendmail.call_args.args[0], "bounces@example.invalid")

    def test_empty_sender_options_restore_the_legacy_sender(self):
        self.configure_sender()
        for definition in (self.settings.SettingKeys.SMTP_SENDER_NAME, self.settings.SettingKeys.SMTP_ENVELOPE_SENDER):
            self.settings.settings.set_from_form(definition, "")
        self.db.session.commit()
        message = self.message()
        _, sent = self.send(message)
        self.assertEqual(str(sent["From"]), str(message["From"]))
        self.assertEqual(self.smtp.sendmail.call_args.args[0], "handwerker@example.invalid")

    def test_sender_options_are_retained_when_omitted_from_a_settings_form(self):
        self.configure_sender()
        for definition in (self.settings.SettingKeys.SMTP_SENDER_NAME, self.settings.SettingKeys.SMTP_ENVELOPE_SENDER):
            self.settings.settings.set_from_form(definition, None)
        self.db.session.commit()
        self.assertEqual(self.settings.settings.get(self.settings.SettingKeys.SMTP_SENDER_NAME), "MachMa! – Service, Lünen")
        self.assertEqual(self.settings.settings.get(self.settings.SettingKeys.SMTP_ENVELOPE_SENDER), "bounces@example.invalid")

    def test_invalid_sender_options_cannot_be_saved(self):
        for value in ("invalid", "Name <bounce@example.invalid>", "a@example.invalid,b@example.invalid", "bounce@example.invalid\r\n", "\tbounce@example.invalid"):
            with self.subTest(envelope=value), self.assertRaises(ValueError):
                self.settings.settings.set(self.settings.SettingKeys.SMTP_ENVELOPE_SENDER, value)
        for value in ("MachMa!\nBcc: other@example.invalid", "\rMachMa!", "MachMa!\x7f", "N" * 201):
            with self.subTest(name=value), self.assertRaises(ValueError):
                self.settings.settings.set(self.settings.SettingKeys.SMTP_SENDER_NAME, value)

    def test_sender_name_does_not_hide_an_ambiguous_from_address(self):
        self.configure_sender()
        message = self.message()
        message.replace_header("From", "first@example.invalid, second@example.invalid")
        duplicate = BytesParser(policy=policy.default).parsebytes(b"From: extra@example.invalid\n" + self.message().as_bytes())
        for item in (message, duplicate):
            with self.subTest(sender=item.get_all("From")), self.assertRaisesRegex(RuntimeError, "Absenderadresse") as caught:
                self.mail.send_email(item, smtp_host="smtp.example.invalid", smtp_port=25)
            self.assertIsInstance(caught.exception.__cause__, ValueError)
        self.smtp_factory.assert_not_called()
        self.http.assert_not_called()

    def test_invalid_stored_sender_options_block_both_transports(self):
        for provider in ("smtp", "mailgun"):
            if provider == "mailgun":
                self.configure_mailgun()
            for definition, value in (
                (self.settings.SettingKeys.SMTP_ENVELOPE_SENDER, "invalid"),
                (self.settings.SettingKeys.SMTP_SENDER_NAME, "MachMa!\nBcc: other@example.invalid"),
            ):
                with self.subTest(provider=provider, key=definition.key):
                    self.settings.settings.set(definition, "")
                    row = self.models.AppSetting.query.filter_by(key=definition.key).one()
                    row.value_text = value
                    self.db.session.commit()
                    with self.assertRaisesRegex(RuntimeError, "Versandkonfiguration"):
                        self.mail.send_email(self.message(), smtp_host="smtp.example.invalid", smtp_port=25)
                    self.smtp_factory.assert_not_called()
                    self.http.assert_not_called()
                    row.value_text = ""
                    self.db.session.commit()

    def test_missing_headers_are_added_to_smtp_data_without_changing_the_original(self):
        message = self.message()
        before = message.as_bytes()
        started = datetime.now(timezone.utc).replace(microsecond=0)
        result, sent = self.send(message)
        finished = datetime.now(timezone.utc)
        self.assertIsNone(result)
        self.assert_valid_headers(sent)
        self.assertTrue(str(sent["Message-ID"]).endswith("@example.invalid>"))
        self.assertTrue(started <= parsedate_to_datetime(str(sent["Date"])) <= finished)
        self.assertEqual(message.as_bytes(), before)
        self.assertEqual(str(sent["Subject"]), str(message["Subject"]))
        self.assertEqual(sent.get_content().splitlines(), message.get_content().splitlines())
        self.assertEqual(self.smtp.sendmail.call_args.args[:2], ("handwerker@example.invalid", ["tenant@example.invalid"]))

    def test_independent_messages_receive_different_message_ids(self):
        _, first = self.send(self.message())
        _, second = self.send(self.message())
        self.assertNotEqual(str(first["Message-ID"]), str(second["Message-ID"]))

    def test_existing_valid_ids_dates_and_reply_references_are_preserved(self):
        message = self.message()
        message["Message-ID"] = "<process-info-123-v2@example.invalid>"
        message["Date"] = "Mon, 16 Nov 2026 07:13:07 +0000"
        message["In-Reply-To"] = "<original@example.invalid>"
        message["References"] = "<original@example.invalid>"
        before = message.as_bytes()
        for _ in range(2):
            _, sent = self.send(message)
            self.assert_valid_headers(sent)
            for name in ("Message-ID", "Date", "In-Reply-To", "References"):
                self.assertEqual(str(sent[name]), str(message[name]))
        self.assertEqual(message.as_bytes(), before)

    def test_empty_and_malformed_message_ids_are_replaced(self):
        for value in ("", "not-an-id", "<bad id@example.invalid>", "<bad@example.invalid>>"):
            with self.subTest(value=value):
                message = self.message()
                message["Message-ID"] = value
                before = message.as_bytes()
                _, sent = self.send(message)
                self.assert_valid_headers(sent)
                self.assertTrue(str(sent["Message-ID"]).endswith("@example.invalid>"))
                self.assertEqual(message.as_bytes(), before)

    def test_empty_and_invalid_dates_are_replaced_without_changing_a_valid_message_id(self):
        for value in ("", "invalid date"):
            with self.subTest(value=value):
                message = self.message()
                message["Message-ID"] = "<stable@example.invalid>"
                message["Date"] = value
                _, sent = self.send(message)
                self.assert_valid_headers(sent)
                self.assertEqual(str(sent["Message-ID"]), "<stable@example.invalid>")

    def test_duplicate_message_ids_and_dates_are_replaced_by_single_valid_headers(self):
        data = self.message().as_bytes()
        message = BytesParser(policy=policy.default).parsebytes(
            b"Message-ID: <first@example.invalid>\nMessage-ID: <second@example.invalid>\n"
            b"Date: Mon, 16 Nov 2026 07:13:07 +0000\nDate: Mon, 16 Nov 2026 07:13:08 +0000\n" + data
        )
        before = message.as_bytes()
        _, sent = self.send(message)
        self.assert_valid_headers(sent)
        self.assertNotIn(str(sent["Message-ID"]), ("<first@example.invalid>", "<second@example.invalid>"))
        self.assertEqual(message.as_bytes(), before)

    def test_legacy_header_values_are_validated_before_sending(self):
        message = BytesParser().parsebytes(
            b"From: app@example.invalid\nTo: tenant@example.invalid\nMessage-ID: broken\nDate: invalid\n\nHello\n"
        )
        _, sent = self.send(message)
        self.assert_valid_headers(sent)

    def test_debug_redirection_retains_valid_headers_and_does_not_expose_original_recipients(self):
        self.configure_sender()
        self.db.session.add(self.models.AppSetting(
            key=self.settings.SettingKeys.SMTP_DEBUG_RECIPIENT.key,
            value_text="debug@example.invalid", value_type="string", label="Debug", group="SMTP",
        ))
        self.db.session.commit()
        message = self.message()
        message["Cc"] = "copy@example.invalid"
        message["Bcc"] = "hidden@example.invalid"
        message["Resent-From"] = "resent@example.invalid"
        message["Resent-To"] = "resent-recipient@example.invalid"
        message["Resent-Date"] = "Mon, 16 Nov 2026 07:13:07 +0000"
        message["Disposition-Notification-To"] = "receipt@example.invalid"
        message["Return-Receipt-To"] = "receipt@example.invalid"
        before = message.as_bytes()
        result, sent = self.send(message)
        self.assertEqual(result, "debug@example.invalid")
        self.assert_valid_headers(sent)
        self.assertEqual(str(sent["To"]), "debug@example.invalid")
        self.assertEqual(str(sent["Subject"]), "[DEBUG] Information zu Ihrem Auftrag")
        self.assertEqual(self.smtp.sendmail.call_args.args[1], ["debug@example.invalid"])
        self.assertEqual(self.smtp.sendmail.call_args.args[0], "bounces@example.invalid")
        self.assertEqual(sent["From"].addresses[0].display_name, "MachMa! – Service, Lünen")
        self.assertFalse(any(name.lower() in {"cc", "bcc", "disposition-notification-to", "return-receipt-to"}
                             or name.lower().startswith("resent-") for name in sent.keys()))
        self.assertEqual(message.as_bytes(), before)

    def test_normal_recipients_and_hidden_envelope_recipients_are_preserved(self):
        self.configure_sender()
        message = self.message()
        message["Cc"] = "copy@example.invalid"
        message["Bcc"] = "hidden@example.invalid"
        _, sent = self.send(message)
        self.assert_valid_headers(sent)
        self.assertEqual(self.smtp.sendmail.call_args.args[1], ["tenant@example.invalid", "hidden@example.invalid", "copy@example.invalid"])
        self.assertEqual(str(sent["Cc"]), "copy@example.invalid")
        self.assertNotIn("Bcc", sent)
        self.assertIn("Bcc", message)

    def test_multipart_body_and_attachments_survive_header_completion(self):
        message = self.message()
        message.add_alternative("<p>Ihr Termin wurde bestätigt.</p>", subtype="html")
        calendar = b"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nEND:VCALENDAR\r\n"
        message.add_attachment(calendar, maintype="text", subtype="calendar", filename="termin.ics")
        _, sent = self.send(message)
        self.assert_valid_headers(sent)
        self.assertEqual(sent.get_body(preferencelist=("plain",)).get_content().splitlines(),
                         message.get_body(preferencelist=("plain",)).get_content().splitlines())
        self.assertIn("Ihr Termin wurde bestätigt", sent.get_body(preferencelist=("html",)).get_content())
        attachment = next(sent.iter_attachments())
        self.assertEqual(attachment.get_filename(), "termin.ics")
        self.assertEqual(attachment.get_payload(decode=True), calendar)

    def test_database_failure_blocks_smtp_without_changing_the_message(self):
        self.configure_sender()
        message = self.message()
        before = message.as_bytes()
        with patch.object(self.db.engine, "connect", side_effect=SQLAlchemyError("unavailable")):
            with self.assertRaisesRegex(RuntimeError, "Debug-E-Mail-Einstellung"):
                self.mail.send_email(message, smtp_host="smtp.example.invalid", smtp_port=2525)
        self.smtp_factory.assert_not_called()
        self.assertEqual(message.as_bytes(), before)

    def test_invalid_debug_recipient_blocks_smtp(self):
        self.configure_sender()
        self.db.session.add(self.models.AppSetting(
            key=self.settings.SettingKeys.SMTP_DEBUG_RECIPIENT.key,
            value_text="not-an-address", value_type="string", label="Debug", group="SMTP",
        ))
        self.db.session.commit()
        with self.assertRaisesRegex(RuntimeError, "Debug-E-Mail-Einstellung"):
            self.mail.send_email(self.message(), smtp_host="smtp.example.invalid", smtp_port=2525)
        self.smtp_factory.assert_not_called()

    def test_transport_errors_are_reported_without_retrying(self):
        for error in (OSError("unavailable"), smtplib.SMTPDataError(550, b"rejected")):
            with self.subTest(error=type(error).__name__):
                self.smtp_factory.reset_mock()
                self.smtp_factory.side_effect = error
                with self.assertRaisesRegex(RuntimeError, "nicht versendet werden"):
                    self.mail.send_email(self.message(), smtp_host="smtp.example.invalid", smtp_port=2525)
                self.smtp_factory.assert_called_once()


    def configure_mailgun(self, region="eu"):
        for definition, value in (
            (self.settings.SettingKeys.MAIL_PROVIDER, "mailgun"),
            (self.settings.SettingKeys.MAILGUN_DOMAIN, "mg.example.invalid"),
            (self.settings.SettingKeys.MAILGUN_API_KEY, "test-domain-sending-key"),
            (self.settings.SettingKeys.MAILGUN_REGION, region),
        ):
            self.settings.settings.set(definition, value)
        self.db.session.commit()

    def send_mailgun(self, message, **values):
        result = self.mail.send_email(message, smtp_host="", smtp_port=25, **values)
        self.smtp_factory.assert_not_called()
        data = self.http.call_args.kwargs["files"]["message"][1]
        return result, BytesParser(policy=policy.default).parsebytes(data)

    def test_mailgun_regions_use_mime_and_preserve_hidden_recipients_attachments_and_headers(self):
        self.configure_sender()
        for region, host in (("eu", "api.eu.mailgun.net"), ("us", "api.mailgun.net"), ("au", "api.au.mailgun.net")):
            with self.subTest(region=region):
                self.configure_mailgun(region)
                self.http.reset_mock()
                message = self.message()
                message["Cc"] = "Kopie <copy@example.invalid>"
                message["Bcc"] = "hidden@example.invalid"
                message["Reply-To"] = "reply@example.invalid"
                message.add_alternative("<p>Ihr Termin wurde bestätigt.</p>", subtype="html")
                calendar = b"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nEND:VCALENDAR\r\n"
                message.add_attachment(calendar, maintype="text", subtype="calendar", filename="termin.ics")
                message.add_attachment(b"%PDF-test", maintype="application", subtype="pdf", filename="rechnung.pdf")
                before = message.as_bytes()
                result, sent = self.send_mailgun(message)
                self.assertIsNone(result)
                self.http.assert_called_once()
                self.assertEqual(self.http.call_args.args, (f"https://{host}/v3/mg.example.invalid/messages.mime",))
                values = self.http.call_args.kwargs
                self.assertEqual(values["auth"], ("api", "test-domain-sending-key"))
                self.assertEqual(values["data"], [("to", "tenant@example.invalid"), ("to", "copy@example.invalid"), ("to", "hidden@example.invalid")])
                self.assertEqual(values["timeout"], (10, 30))
                self.assertFalse(values["allow_redirects"])
                self.assert_valid_headers(sent)
                self.assertEqual(sent["From"].addresses[0].display_name, "MachMa! – Service, Lünen")
                self.assertEqual(sent["From"].addresses[0].addr_spec, "handwerker@example.invalid")
                self.assertNotIn("Return-Path", sent)
                self.assertNotIn("Bcc", sent)
                self.assertEqual(str(sent["Cc"]), "Kopie <copy@example.invalid>")
                self.assertEqual(str(sent["Reply-To"]), "reply@example.invalid")
                self.assertEqual(sent.get_body(preferencelist=("plain",)).get_content().splitlines(), message.get_body(preferencelist=("plain",)).get_content().splitlines())
                self.assertIn("Ihr Termin wurde bestätigt", sent.get_body(preferencelist=("html",)).get_content())
                self.assertEqual([(part.get_filename(), part.get_payload(decode=True)) for part in sent.iter_attachments()], [("termin.ics", calendar), ("rechnung.pdf", b"%PDF-test")])
                self.assertEqual(message.as_bytes(), before)

    def test_mailgun_global_debug_removes_all_real_delivery_and_receipt_recipients(self):
        self.configure_mailgun()
        self.configure_sender()
        self.set_debug("debug@example.invalid", external=False)
        self.set_debug("invalid-external-address")
        message = self.message()
        for header in ("Cc", "Bcc", "Resent-To", "Resent-Cc", "Resent-Bcc", "Disposition-Notification-To", "Return-Receipt-To"):
            message[header] = "real@example.invalid"
        message["Resent-Date"] = "Tue, 08 Dec 2026 10:00:00 +0100"
        message["Resent-From"] = "sender@example.invalid"
        before = message.as_bytes()
        result, sent = self.send_mailgun(message)
        self.assertEqual(result, "debug@example.invalid")
        self.assertEqual(self.http.call_args.kwargs["data"], [("to", result)])
        self.assertEqual(str(sent["To"]), result)
        self.assertEqual(str(sent["Subject"]), "[DEBUG] Information zu Ihrem Auftrag")
        self.assertEqual(sent["From"].addresses[0].display_name, "MachMa! – Service, Lünen")
        self.assertEqual(sent["From"].addresses[0].addr_spec, "handwerker@example.invalid")
        self.assertFalse(any(name.lower() in {"cc", "bcc", "disposition-notification-to", "return-receipt-to"} or name.lower().startswith("resent-") for name in sent.keys()))
        self.assertEqual(message.as_bytes(), before)

    def test_mailgun_external_debug_recognizes_every_recipient_header_and_explicit_external_mail(self):
        self.configure_mailgun()
        self.configure_sender()
        self.external_craftsman()
        self.set_debug("external-debug@example.invalid")
        for header in ("To", "Cc", "Bcc", "Resent-To", "Resent-Cc", "Resent-Bcc", None):
            with self.subTest(header=header):
                message = self.message()
                if header == "To":
                    message.replace_header(header, "EXTERNAL@example.invalid")
                elif header:
                    message[header] = "EXTERNAL@example.invalid"
                result, sent = self.send_mailgun(message, external_craftsman=header is None)
                self.assertEqual(result, "external-debug@example.invalid")
                self.assertEqual(self.http.call_args.kwargs["data"], [("to", result)])
                self.assertEqual(str(sent["To"]), result)
                self.assertEqual(sent["From"].addresses[0].display_name, "MachMa! – Service, Lünen")
                self.assertNotIn("Cc", sent)

    def test_mailgun_external_debug_does_not_redirect_internal_or_tenant_messages(self):
        self.configure_mailgun()
        self.configure_sender()
        self.set_debug("external-debug@example.invalid")
        result, sent = self.send_mailgun(self.message())
        self.assertIsNone(result)
        self.assertEqual(str(sent["To"]), "tenant@example.invalid")
        self.assertEqual(self.http.call_args.kwargs["data"], [("to", "tenant@example.invalid")])

    def test_mailgun_respects_resent_envelope_without_leaking_hidden_addresses(self):
        self.configure_mailgun()
        message = self.message()
        message["Resent-Date"] = "Tue, 08 Dec 2026 10:00:00 +0100"
        message["Resent-From"] = "sender@example.invalid"
        message["Resent-To"] = "resent@example.invalid"
        message["Resent-Bcc"] = "hidden@example.invalid"
        _, sent = self.send_mailgun(message)
        self.assertEqual(self.http.call_args.kwargs["data"], [("to", "resent@example.invalid"), ("to", "hidden@example.invalid")])
        self.assertNotIn("Resent-Bcc", sent)

    def test_mailgun_requires_its_credentials_but_no_smtp_host(self):
        self.configure_mailgun()
        self.assertIsNone(self.settings.email_configuration_error("", "app@example.invalid"))
        self.assertIn("Absenderadresse", self.settings.email_configuration_error("", ""))
        self.settings.settings.set(self.settings.SettingKeys.MAILGUN_API_KEY, "")
        self.db.session.commit()
        self.assertIn("Mailgun-API-Schlüssel", self.settings.email_configuration_error("", "app@example.invalid"))
        with self.assertRaises(RuntimeError):
            self.mail.send_email(self.message(), smtp_host="smtp.example.invalid", smtp_port=25)
        self.http.assert_not_called()
        self.smtp_factory.assert_not_called()

    def test_mailgun_invalid_debug_settings_fail_closed(self):
        self.configure_mailgun()
        self.set_debug("invalid-debug", external=False)
        with self.assertRaisesRegex(RuntimeError, "Debug-E-Mail-Einstellung"):
            self.send_mailgun(self.message())
        self.http.assert_not_called()
        self.smtp_factory.assert_not_called()

    def test_mailgun_database_failure_fails_closed(self):
        self.configure_mailgun()
        with patch.object(self.db.engine, "connect", side_effect=SQLAlchemyError("unavailable")):
            with self.assertRaisesRegex(RuntimeError, "Debug-E-Mail-Einstellung"):
                self.send_mailgun(self.message())
        self.http.assert_not_called()
        self.smtp_factory.assert_not_called()

    def test_mailgun_rejections_are_retryable_without_exposing_response_or_api_key(self):
        self.configure_mailgun()
        for status in (400, 401, 403, 429):
            with self.subTest(status=status):
                self.http.reset_mock()
                self.http.return_value.status_code = status
                self.http.return_value.text = "test-domain-sending-key sensitive response"
                with self.assertRaisesRegex(RuntimeError, f"HTTP {status}") as caught:
                    self.send_mailgun(self.message())
                self.assertIsInstance(caught.exception.__cause__, ValueError)
                self.assertNotIn("test-domain-sending-key", str(caught.exception))
                self.http.assert_called_once()
                self.smtp_factory.assert_not_called()

    def test_mailgun_ambiguous_responses_and_network_failures_never_trigger_fallback_or_safe_retry(self):
        self.configure_mailgun()
        for status, result in ((302, {}), (408, {}), (500, {}), (200, {}), (200, {"id": ""}), (200, [])):
            with self.subTest(status=status, result=result):
                self.http.reset_mock()
                self.http.return_value.status_code = status
                self.http.return_value.json.return_value = result
                with self.assertRaises(RuntimeError) as caught:
                    self.send_mailgun(self.message())
                self.assertNotIsInstance(caught.exception.__cause__, ValueError)
                self.http.assert_called_once()
                self.smtp_factory.assert_not_called()
        for error in (self.mail.requests.ReadTimeout("sensitive response"), self.mail.requests.ConnectionError("sensitive response")):
            with self.subTest(error=type(error).__name__):
                self.http.reset_mock()
                self.http.side_effect = error
                with self.assertRaises(RuntimeError) as caught:
                    self.send_mailgun(self.message())
                self.assertNotIsInstance(caught.exception.__cause__, ValueError)
                self.assertNotIn("sensitive response", str(caught.exception))
                self.http.assert_called_once()
                self.smtp_factory.assert_not_called()

    def test_mailgun_connect_timeout_is_known_not_to_have_submitted_the_message(self):
        self.configure_mailgun()
        self.http.side_effect = self.mail.requests.ConnectTimeout()
        with self.assertRaises(RuntimeError) as caught:
            self.send_mailgun(self.message())
        self.assertIsInstance(caught.exception.__cause__, ValueError)
        self.http.assert_called_once()
        self.smtp_factory.assert_not_called()

    def test_invalid_transport_settings_cannot_be_saved_and_a_stored_invalid_provider_blocks_delivery(self):
        for definition, value in (
            (self.settings.SettingKeys.MAIL_PROVIDER, "other"),
            (self.settings.SettingKeys.MAILGUN_REGION, "other"),
            (self.settings.SettingKeys.MAILGUN_DOMAIN, "https://mg.example.invalid"),
            (self.settings.SettingKeys.MAILGUN_DOMAIN, "mg.example.invalid/path"),
            (self.settings.SettingKeys.MAILGUN_API_KEY, "key internal"),
        ):
            with self.subTest(key=definition.key):
                with self.assertRaises(ValueError):
                    self.settings.settings.set(definition, value)
        self.configure_mailgun()
        self.db.session.query(self.models.AppSetting).filter_by(key=self.settings.SettingKeys.MAIL_PROVIDER.key).update({"value_text": "other"})
        self.db.session.commit()
        with self.assertRaises(RuntimeError):
            self.send_mailgun(self.message())
        self.http.assert_not_called()
        self.smtp_factory.assert_not_called()

    def test_mailgun_secret_and_provider_are_retained_when_omitted_from_a_settings_form(self):
        self.configure_mailgun()
        definition = self.settings.SettingKeys.MAILGUN_API_KEY
        self.settings.settings.set_from_form(definition, "")
        for item in (self.settings.SettingKeys.MAIL_PROVIDER, self.settings.SettingKeys.MAILGUN_REGION, self.settings.SettingKeys.MAILGUN_DOMAIN):
            self.settings.settings.set_from_form(item, None)
        self.db.session.commit()
        self.assertEqual(self.settings.settings.get(definition), "test-domain-sending-key")
        self.assertEqual(self.settings.settings.get(self.settings.SettingKeys.MAIL_PROVIDER), "mailgun")
        self.assertTrue(self.models.AppSetting.query.filter_by(key=definition.key).one().is_secret)


if __name__ == "__main__":
    unittest.main()
