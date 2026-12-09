import importlib
from hashlib import sha256
from io import BytesIO
from html.parser import HTMLParser
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from flask import render_template
from pypdf import PdfReader, PdfWriter
from weasyprint import HTML

import test_invoice_payments as fixtures


class InvoiceDeliveryTests(unittest.TestCase):
    login = fixtures.InvoicePaymentTests.login
    start_patch = fixtures.InvoicePaymentTests.start_patch
    image = fixtures.InvoicePaymentTests.image
    form = fixtures.InvoicePaymentTests.form
    post_order = fixtures.InvoicePaymentTests.post_order
    draft = fixtures.InvoicePaymentTests.draft
    draft_form = fixtures.InvoicePaymentTests.draft_form
    pdf_text = fixtures.InvoicePaymentTests.pdf_text
    complete_draft = fixtures.InvoicePaymentTests.complete_draft

    @classmethod
    def setUpClass(cls):
        fixtures.InvoicePaymentTests.setUpClass.__func__(cls)
        for name in ("invoice_correspondence", "invoice_delivery", "invoice_dms_dispatch"):
            sys.modules.pop(cls.package_name + "." + name, None)
        cls.delivery = importlib.import_module(cls.package_name + ".invoice_delivery")
        cls.dispatch = importlib.import_module(cls.package_name + ".invoice_dms_dispatch")
        cls.templates = importlib.import_module(cls.package_name + ".email_templates")
        cls.tables.append(cls.models.DmsDocument.__table__)
        cls.app.register_blueprint(cls.delivery.invoice_delivery_bp)
        sys.modules.pop(cls.package_name + ".dms_client", None)
        sys.modules.pop(cls.package_name + ".external_charges", None)
        cls.external_charges = importlib.import_module(cls.package_name + ".external_charges")
        cls.app.register_blueprint(cls.external_charges.external_charges_bp)
        cls.app.register_blueprint(cls.document_articles.document_articles_bp)
        guard = sys.modules[cls.package_name + ".auth"].invoice_required
        view = cls.app.view_functions["admin.invoice_document"]
        cls.app.view_functions["admin.invoice_document"] = guard(view.__wrapped__)

    def setUp(self):
        fixtures.InvoicePaymentTests.setUp(self)
        root = Path(self.directory_path.name)
        self.app.config["INVOICE_ATTACHMENT_DIR"] = str(root / "invoice_attachments")
        self.start_patch(patch.object(self.app, "instance_path", str(root / "instance")))
        self.start_patch(patch.object(self.delivery, "WowiportService", return_value=self.remote))
        self.archive = self.start_patch(patch.object(sys.modules[self.package_name + ".dms_service"], "register_generated_pdf", Mock(), create=True))
        self.start_patch(patch.object(importlib.import_module(self.package_name + ".dms_context"), "invoice_context", return_value={}))
        self.official = self.db.session.get(self.models.WowiResponsibleOfficial, 901)
        self.official.person_erp_id = 9901
        self.official.name = "Sachbearbeitung Beispiel"
        self.db.session.commit()
        self.remote.get_responsible_official.return_value = {"Id": 901, "Person": {"Id": 9901, "FirstEmailCommunication": {"Content": "office@example.invalid"}}}

    def pdf(self, text="ANLAGE", pages=1):
        return HTML(string="<html><body>" + "".join(f'<p style="break-before: page">{text} {index + 1}</p>' for index in range(pages)) + "</body></html>").write_pdf()

    def upload(self, invoice, files=None):
        files = files or [(self.pdf(), "anlage.pdf")]
        return self.client.post(f"/admin/invoices/{invoice.id}/attachments", data={"files": [(BytesIO(data), name) for data, name in files]}, content_type="multipart/form-data")

    def rendered_invoice(self, with_attachments=False):
        invoice = self.complete_draft()
        if with_attachments:
            self.assertEqual(self.upload(invoice, [(self.pdf("ANHANG A", 2), "a.pdf"), (self.pdf("ANHANG B"), "b.pdf")]).status_code, 201)
        self.prepare_stationery()
        result = self.invoice_document.create_invoice_document(invoice)
        invoice.status = "finalized"
        invoice.document_filename = result.pdf_storage_name
        invoice.document_sha256 = result.pdf_sha256
        self.db.session.commit()
        return invoice

    def prepare_stationery(self):
        stationery = Path(self.app.instance_path) / "invoice_stationery" / "briefbogen.pdf"
        stationery.parent.mkdir(parents=True, exist_ok=True)
        writer = PdfWriter()
        writer.add_blank_page(width=595.28, height=841.89)
        with stationery.open("wb") as output:
            writer.write(output)
        self.company.invoice_stationery_filename = stationery.name
        self.db.session.commit()

    def queue(self, invoice, token=None, recipient="office@example.invalid", **values):
        return self.client.post(f"/admin/invoices/{invoice.id}/delivery/send", json={"recipient": recipient, "request_id": token or str(uuid4()), **values})

    def test_multiple_attachments_are_ordered_previewed_and_appended_without_saving_the_form(self):
        invoice = self.draft("invoice")
        response = self.upload(invoice, [(self.pdf("ERSTE ANLAGE", 2), "erste.pdf"), (self.pdf("ZWEITE ANLAGE"), "zweite.pdf")])
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual([(item["name"], item["pages"]) for item in response.json["items"]], [("erste.pdf", 2), ("zweite.pdf", 1)])
        preview = self.client.post(f"/admin/invoices/{invoice.id}/preview", data=self.draft_form())
        self.assertEqual(preview.status_code, 200, preview.data[:500])
        pages = PdfReader(BytesIO(preview.data)).pages
        self.assertEqual(len(pages), 5)
        self.assertIn("Ungespeicherte Reparatur", pages[0].extract_text())
        self.assertEqual(pages[1].extract_text(), "")
        self.assertIn("ERSTE ANLAGE 1", pages[2].extract_text())
        self.assertIn("ERSTE ANLAGE 2", pages[3].extract_text())
        self.assertIn("ZWEITE ANLAGE 1", pages[4].extract_text())
        self.db.session.expire_all()
        self.assertIsNone(invoice.invoice_number)
        self.assertEqual(invoice.recipient_name, "Gespeicherter Empfänger")
        self.assertEqual(self.models.InvoiceAttachment.query.count(), 2)

    def test_attachment_count_is_not_limited_and_invalid_batches_leave_no_files_or_rows(self):
        invoice = self.draft("invoice")
        raw = self.pdf()
        response = self.upload(invoice, [(raw, f"anlage-{index}.pdf") for index in range(35)])
        self.assertEqual(response.status_code, 201)
        self.assertEqual(len(response.json["items"]), 35)
        other = self.draft("invoice")
        response = self.upload(other, [(raw, "gueltig.pdf"), (b"Keine PDF", "defekt.pdf")])
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.models.InvoiceAttachment.query.filter_by(invoice_id=other.id).count(), 0)
        self.assertEqual(len(list(Path(self.app.config["INVOICE_ATTACHMENT_DIR"]).rglob("*.pdf"))), 35)

    def test_encrypted_empty_oversized_and_non_pdf_files_are_rejected(self):
        invoice = self.draft("invoice")
        empty = BytesIO()
        PdfWriter().write(empty)
        encrypted = PdfWriter()
        encrypted.add_blank_page(width=100, height=100)
        encrypted.encrypt("passwort")
        protected = BytesIO()
        encrypted.write(protected)
        for raw, name in ((empty.getvalue(), "leer.pdf"), (protected.getvalue(), "geschuetzt.pdf"), (self.pdf(), "datei.txt")):
            with self.subTest(name=name):
                self.assertEqual(self.upload(invoice, [(raw, name)]).status_code, 400)
        with patch.object(self.invoice_attachments, "MAX_INVOICE_ATTACHMENT_BYTES", 10):
            self.assertEqual(self.upload(invoice).status_code, 400)
        self.assertEqual(self.models.InvoiceAttachment.query.count(), 0)

    def test_removing_an_attachment_deletes_its_file_and_checks_the_invoice_boundary(self):
        invoice = self.draft("invoice")
        self.upload(invoice)
        attachment = self.models.InvoiceAttachment.query.one()
        path = self.invoice_attachments.invoice_attachment_path(attachment)
        other = self.draft("invoice")
        self.assertEqual(self.client.delete(f"/admin/invoices/{other.id}/attachments/{attachment.id}").status_code, 404)
        self.assertEqual(self.client.get(f"/admin/invoices/{other.id}/attachments/{attachment.id}").status_code, 404)
        response = self.client.get(f"/admin/invoices/{invoice.id}/attachments/{attachment.id}")
        self.assertEqual(response.status_code, 200)
        response.close()
        self.assertEqual(self.client.delete(f"/admin/invoices/{invoice.id}/attachments/{attachment.id}").status_code, 200)
        self.assertFalse(path.exists())
        self.assertEqual(self.models.InvoiceAttachment.query.count(), 0)

    def test_finalized_attachments_are_readable_and_immutable_and_require_invoice_permissions(self):
        invoice = self.rendered_invoice(with_attachments=True)
        attachment = invoice.pdf_attachments[0]
        self.assertEqual(self.upload(invoice).status_code, 409)
        self.assertEqual(self.client.delete(f"/admin/invoices/{invoice.id}/attachments/{attachment.id}").status_code, 409)
        response = self.client.get(f"/admin/invoices/{invoice.id}/attachments/{attachment.id}")
        self.assertEqual(response.status_code, 200)
        response.close()
        self.creator.can_manage_invoices = False
        self.db.session.commit()
        self.login(self.creator)
        for path in (f"/admin/invoices/{invoice.id}/attachments", f"/admin/invoices/{invoice.id}/document?only_invoice=1", f"/admin/invoices/{invoice.id}/delivery/preview?recipient=office@example.invalid"):
            self.assertEqual(self.client.get(path).status_code, 403)
        self.assertEqual(self.models.InvoiceAttachment.query.count(), 2)

    def test_final_pdf_contains_all_pages_and_embedded_zugferd_xml(self):
        invoice = self.rendered_invoice(with_attachments=True)
        data = self.delivery.final_invoice_pdf(invoice)
        reader = PdfReader(BytesIO(data))
        self.assertEqual(len(reader.pages), 5)
        self.assertEqual(reader.pages[1].extract_text(), "")
        self.assertIn("ANHANG A 1", reader.pages[2].extract_text())
        self.assertIn("ANHANG B 1", reader.pages[4].extract_text())
        xml = reader.attachments["factur-x.xml"][0]
        self.assertIn(invoice.invoice_number.encode(), xml)
        self.assertIn(b"TypeCode>58<", xml)
        self.assertEqual(self.archive.call_args.args[4], data)

    def test_corrupt_attachments_prevent_finalization_instead_of_silently_omitting_pages(self):
        invoice = self.complete_draft()
        invoice.invoice_number = None
        self.db.session.commit()
        self.prepare_stationery()
        self.upload(invoice)
        attachment = self.models.InvoiceAttachment.query.one()
        self.invoice_attachments.invoice_attachment_path(attachment).write_bytes(self.pdf("VERAENDERT"))
        response = self.client.post(f"/admin/invoices/{invoice.id}/preview", data=self.draft_form())
        self.assertEqual(response.status_code, 400)
        self.assertIn("verändert", response.json["error"])
        self.assertEqual(self.client.post(f"/admin/invoices/{invoice.id}/finalize").status_code, 302)
        self.db.session.expire_all()
        self.assertEqual(invoice.status, "draft")
        self.assertIsNone(invoice.invoice_number)
        self.assertIsNone(invoice.document_filename)

    def test_finalization_persists_the_complete_pdf_and_prevents_further_uploads(self):
        invoice = self.complete_draft()
        invoice.invoice_number = None
        self.db.session.commit()
        self.prepare_stationery()
        self.assertEqual(self.upload(invoice).status_code, 201)
        response = self.client.post(f"/admin/invoices/{invoice.id}/finalize")
        self.assertEqual(response.status_code, 302)
        self.db.session.expire_all()
        self.assertEqual(invoice.status, "finalized")
        reader = PdfReader(BytesIO(self.delivery.final_invoice_pdf(invoice)))
        self.assertEqual(len(reader.pages), 3)
        self.assertEqual(reader.pages[1].extract_text(), "")
        self.assertIn("ANLAGE", reader.pages[2].extract_text())
        self.assertIn("factur-x.xml", reader.attachments)
        self.assertEqual(self.upload(invoice).status_code, 409)

    def test_deleting_a_draft_removes_its_attachment_files(self):
        invoice = self.draft("invoice")
        self.upload(invoice)
        path = self.invoice_attachments.invoice_attachment_path(invoice.pdf_attachments[0])
        self.assertEqual(self.client.post(f"/admin/invoices/{invoice.id}/delete").status_code, 302)
        self.assertFalse(path.exists())
        self.assertEqual(self.models.InvoiceAttachment.query.count(), 0)

    def test_numbered_invoice_cannot_be_deleted_and_keeps_its_document_and_attachments(self):
        invoice = self.rendered_invoice(with_attachments=True)
        identity, number = invoice.id, invoice.invoice_number
        path = self.invoice_document.resolve_invoice_document_path(invoice.document_filename)
        attachment_path = self.invoice_attachments.invoice_attachment_path(invoice.pdf_attachments[0])
        counter = self.company.invoice_counter
        self.assertTrue(number)
        self.assertFalse(invoice.can_delete)
        self.assertEqual(self.client.post(f"/admin/invoices/{identity}/delete").status_code, 302)
        self.assertEqual(self.db.session.get(self.models.Invoice, identity).invoice_number, number)
        self.assertTrue(path.is_file())
        self.assertTrue(attachment_path.is_file())
        self.assertEqual(self.company.invoice_counter, counter)

    def test_outlook_delivery_is_removed(self):
        invoice = self.rendered_invoice()
        self.assertEqual(self.client.get(f"/admin/invoices/{invoice.id}/delivery/draft.eml").status_code, 404)
        self.assertEqual(self.client.post(f"/admin/invoices/{invoice.id}/delivery/complete", data={"mode": "outlook"}).status_code, 400)
        self.assertIsNone(invoice.completed_at)

    def test_direct_delivery_uses_the_template_free_address_and_idempotent_request(self):
        invoice = self.rendered_invoice(with_attachments=True)
        definition = self.templates.email_template_definition("invoice_tenant_charge")
        self.settings.settings.set(definition, {"subject": "Belastung {{ invoice_number }}", "body": "An {{ recipient_name }}: {{ invoice_recipient_name }} – {{ total_gross }} {{ currency }}"})
        self.settings.settings.set(self.settings.SettingKeys.SMTP_SENDER, "Testbetrieb <app@example.invalid>")
        self.db.session.commit()
        preview = self.client.get(f"/admin/invoices/{invoice.id}/delivery/preview?recipient=office@example.invalid")
        self.assertEqual(preview.status_code, 200, preview.data)
        self.assertEqual(preview.json["recipient"], "office@example.invalid")
        self.assertEqual(preview.json["subject"], f"Belastung {invoice.invoice_number}")
        self.assertIn("11,90 EUR", preview.json["body"])
        token = str(uuid4())
        queued = self.queue(invoice, token)
        self.assertEqual(queued.status_code, 202, queued.data)
        self.assertEqual(self.queue(invoice, token).status_code, 200)
        self.assertEqual(self.models.WorkflowNotification.query.count(), 1)
        self.assertEqual(self.workflow.process_workflow_notification_batch(limit=1), 1)
        message = self.mail.call_args.args[0]
        self.assertEqual(str(message["From"]), "Testbetrieb <app@example.invalid>")
        self.assertEqual(str(message["To"]), "office@example.invalid")
        self.assertEqual(str(message["Cc"]), self.creator.email)
        self.assertEqual(str(message["Subject"]), preview.json["subject"])
        self.assertIn("11,90 EUR", message.get_body(preferencelist=("plain",)).get_content())
        self.assertEqual(list(message.iter_attachments())[0].get_content(), self.delivery.final_invoice_pdf(invoice))
        status = self.client.get(f"/admin/invoices/{invoice.id}/delivery/status").json["item"]
        self.assertEqual(status["state"], "sent")
        self.assertEqual(self.models.AuditLog.query.filter_by(action="invoice.mail_sent").count(), 1)
        self.assertEqual(self.workflow.process_workflow_notification_batch(limit=1), 0)
        self.mail.assert_called_once()

    def test_delivery_requires_finalization_a_valid_email_and_a_matching_invoice_file(self):
        draft = self.draft("invoice")
        self.assertEqual(self.queue(draft).status_code, 409)
        invoice = self.rendered_invoice()
        for recipient in ("", None, 42, "keine-adresse", "User <user@example.invalid>", "one@example.invalid,two@example.invalid", "one@example.invalid\r\nBcc: two@example.invalid"):
            with self.subTest(recipient=recipient):
                self.assertEqual(self.queue(invoice, recipient=recipient).status_code, 400)
        path = self.delivery.resolve_invoice_document_path(invoice.document_filename)
        path.write_bytes(self.pdf("ANDERE RECHNUNG"))
        self.assertEqual(self.queue(invoice).status_code, 400)
        self.assertEqual(self.models.WorkflowNotification.query.count(), 0)
        self.remote.get_responsible_official.assert_not_called()
        self.mail.assert_not_called()

    def test_edited_mail_body_is_sent_literally_with_the_invoice_without_changing_the_template(self):
        invoice = self.rendered_invoice(with_attachments=True)
        preview_url = f"/admin/invoices/{invoice.id}/delivery/preview?recipient=office@example.invalid"
        preview = self.client.get(preview_url).json
        template = self.templates.get_email_template("invoice_tenant_charge")
        body = "Guten Tag,\r\n\r\nBitte mit Vorgang 42 abgleichen.\r\n<b>Zusatzinfo</b> & {{ invoice_number }}\r\n"
        normalized = body.replace("\r\n", "\n")
        queued = self.queue(invoice, body=body)
        self.assertEqual(queued.status_code, 202, queued.data)
        notification = self.db.session.get(self.models.WorkflowNotification, queued.json["id"])
        self.assertEqual(notification.payload["body"], normalized)
        self.assertEqual(notification.payload["subject"], preview["subject"])
        self.assertEqual(self.templates.get_email_template("invoice_tenant_charge"), template)
        self.assertEqual(self.client.get(preview_url).json["body"], preview["body"])
        self.settings.settings.set(self.templates.email_template_definition("invoice_tenant_charge"), {"subject": "Neuer Standardbetreff", "body": "Neue Standardnachricht"})
        self.db.session.commit()
        self.assertEqual(self.workflow.process_workflow_notification_batch(limit=1), 1)
        message = self.mail.call_args.args[0]
        self.assertEqual(str(message["Subject"]), preview["subject"])
        self.assertEqual(message.get_body(preferencelist=("plain",)).get_content(), normalized)
        html = message.get_body(preferencelist=("html",)).get_content()
        self.assertIn("&lt;b&gt;Zusatzinfo&lt;/b&gt; &amp; {{ invoice_number }}", html)
        self.assertNotIn("<b>Zusatzinfo</b>", html)
        self.assertEqual(list(message.iter_attachments())[0].get_content(), self.delivery.final_invoice_pdf(invoice))
        self.mail.assert_called_once()

    def test_mail_body_validation_rejects_invalid_values_before_queuing(self):
        invoice = self.rendered_invoice()
        for body in (None, False, 42, [], {}, "x" * 250001, "Text\x00Zusatz"):
            with self.subTest(body_type=type(body).__name__):
                response = self.queue(invoice, body=body)
                self.assertEqual(response.status_code, 400, response.data)
                self.assertIn("Mailtext", response.json["message"])
        self.assertEqual(self.models.WorkflowNotification.query.count(), 0)
        self.remote.get_responsible_official.assert_not_called()
        self.mail.assert_not_called()

    def test_explicit_empty_mail_body_is_not_replaced_by_the_template(self):
        invoice = self.rendered_invoice()
        queued = self.queue(invoice, body="")
        self.assertEqual(queued.status_code, 202, queued.data)
        self.assertEqual(self.db.session.get(self.models.WorkflowNotification, queued.json["id"]).payload["body"], "")
        self.assertEqual(self.workflow.process_workflow_notification_batch(limit=1), 1)
        self.assertEqual(self.mail.call_args.args[0].get_body(preferencelist=("plain",)).get_content().strip(), "")

    def test_edited_body_retries_keep_the_original_message_and_reject_different_content(self):
        invoice = self.rendered_invoice()
        token = str(uuid4())
        first = self.queue(invoice, token, body="Individuelle Hinweise\r\nZweite Zeile")
        self.assertEqual(first.status_code, 202, first.data)
        retry = self.queue(invoice, token, body="Individuelle Hinweise\nZweite Zeile")
        self.assertEqual(retry.status_code, 200, retry.data)
        self.assertEqual(retry.json["id"], first.json["id"])
        changed = self.queue(invoice, token, body="Nachträgliche Änderung")
        self.assertEqual(changed.status_code, 400, changed.data)
        self.assertIn("anderen Text", changed.json["message"])
        item = self.db.session.get(self.models.WorkflowNotification, first.json["id"])
        with patch.object(self.delivery, "enqueue_notification", return_value=item):
            conflict = self.queue(invoice, body="Gleichzeitig anderer Text")
        self.assertEqual(conflict.status_code, 400, conflict.data)
        self.assertEqual(self.models.WorkflowNotification.query.count(), 1)
        self.assertEqual(item.payload["body"], "Individuelle Hinweise\nZweite Zeile")
        self.assertEqual(self.models.AuditLog.query.filter_by(action="invoice.mail_queued").count(), 1)
        self.mail.assert_not_called()

    def test_a_queued_invoice_is_not_sent_after_its_document_changes(self):
        invoice = self.rendered_invoice()
        self.assertEqual(self.queue(invoice).status_code, 202)
        invoice.document_sha256 = "f" * 64
        self.db.session.commit()
        self.workflow.process_workflow_notification_batch(limit=1)
        self.assertEqual(self.models.WorkflowNotification.query.one().state, "discarded")
        self.mail.assert_not_called()

    def test_uncertain_smtp_results_are_visible_and_are_not_sent_twice(self):
        invoice = self.rendered_invoice()
        self.queue(invoice)
        self.mail.side_effect = RuntimeError("SMTP-Ergebnis unklar")
        with self.assertLogs(self.app.logger, level="ERROR"):
            self.workflow.process_workflow_notification_batch(limit=1)
        status = self.client.get(f"/admin/invoices/{invoice.id}/delivery/status").json["item"]
        self.assertEqual(status["state"], "uncertain")
        self.assertIn("SMTP-Ergebnis unklar", status["message"])
        self.workflow.process_workflow_notification_batch(limit=1)
        self.mail.assert_called_once()

    def test_wizard_direct_delivery_closes_the_invoice_after_smtp_and_blocks_duplicate_dispatch(self):
        invoice = self.rendered_invoice()
        self.assertEqual(self.queue(invoice, complete_invoice=True).status_code, 202)
        self.db.session.refresh(invoice)
        self.assertIsNone(invoice.completed_at)
        self.assertEqual(self.queue(invoice, complete_invoice=True).status_code, 409)
        url = f"/admin/invoices/{invoice.id}/delivery/complete"
        self.assertEqual(self.client.post(url, data={"mode": "print"}).status_code, 409)
        self.workflow.process_workflow_notification_batch(limit=1)
        self.db.session.refresh(invoice)
        self.assertIsNotNone(invoice.completed_at)
        self.assertEqual(invoice.completion_mode, "direct")
        self.assertEqual(self.models.AuditLog.query.filter_by(action="invoice.complete").count(), 1)
        self.assertEqual(self.queue(invoice, complete_invoice=True).status_code, 409)
        self.mail.assert_called_once()

    def test_wizard_debug_delivery_keeps_the_invoice_open(self):
        invoice = self.rendered_invoice()
        self.mail.return_value = "debug@example.invalid"
        self.assertEqual(self.queue(invoice, complete_invoice=True).status_code, 202)
        self.workflow.process_workflow_notification_batch(limit=1)
        self.db.session.refresh(invoice)
        self.assertIsNone(invoice.completed_at)
        self.assertTrue(self.client.get(f"/admin/invoices/{invoice.id}/delivery/status?complete=1").json["item"]["test_delivery"])

    def test_postal_option_uses_the_actor_and_sets_the_channel_without_a_separate_flag(self):
        invoice = self.rendered_invoice()
        invoice.responsible_user = self.reviewer
        self.db.session.commit()
        url = f"/admin/invoices/{invoice.id}/delivery/complete"
        authors = []
        with patch.object(self.dispatch, "queue_invoice_dispatch", side_effect=lambda item, content, mode, channel, actor: authors.append(actor.id)) as queue:
            response = self.client.post(url, data={"mode": "dms"})
        self.assertEqual(response.status_code, 202, response.data)
        _, content, mode, channel, _ = queue.call_args.args
        self.assertEqual(content, self.delivery.final_invoice_pdf(invoice))
        self.assertEqual((mode, channel), ("dms", "postal"))
        self.assertEqual(authors, [self.creator.id])
        self.assertIsNone(invoice.completed_at)
        self.assertEqual(self.models.WorkflowNotification.query.count(), 0)
        self.mail.assert_not_called()

    def test_removed_portal_and_combined_dispatch_actions_are_rejected(self):
        invoice = self.rendered_invoice()
        url = f"/admin/invoices/{invoice.id}/delivery/complete"
        with patch.object(self.dispatch, "queue_invoice_dispatch") as queue:
            for mode in ("print", "dms"):
                response = self.client.post(url, data={"mode": mode, "portal": "on"})
                self.assertEqual(response.status_code, 400, response.data)
            self.assertEqual(self.client.post(url, data={"mode": "print", "postal": "on"}).status_code, 400)
            for values in ({"portal": True}, {"postal": True}):
                self.assertEqual(self.queue(invoice, complete_invoice=True, **values).status_code, 400)
        queue.assert_not_called()
        self.assertIsNone(invoice.completed_at)
        self.assertEqual(self.models.WorkflowNotification.query.count(), 0)

    def test_no_dispatch_archives_without_postal_or_portal_flags(self):
        invoice = self.rendered_invoice()
        url = f"/admin/invoices/{invoice.id}/delivery/complete"
        with patch.object(self.dispatch, "queue_invoice_dispatch") as queue:
            response = self.client.post(url, data={"mode": "print"})
        self.assertEqual(response.status_code, 200, response.data[:500])
        queue.assert_not_called()
        self.assertEqual(self.archive.call_args.args[4], response.data)
        self.assertEqual(invoice.completion_mode, "print")

    def test_invoice_archive_and_dispatch_preflight_use_the_same_tenant_profile(self):
        invoice = self.rendered_invoice()
        self.settings.settings.set(self.settings.SettingKeys.DMS_ENABLED, True)
        self.db.session.commit()
        service = sys.modules[self.package_name + ".dms_service"]
        profile = {"schema": {"fields": []}, "mappings": {}, "key_property_id": ""}
        self.archive.return_value = Mock(status="pending")
        with (
            patch.object(service, "connection", return_value=("dms.example.invalid", "key", "repository"), create=True),
            patch.object(service, "profile_snapshot", return_value=profile, create=True) as snapshot,
        ):
            for kind, document_type in (("invoice", "invoice"), ("cancellation", "cancellation_invoice")):
                for number in (None, "000123"):
                    with self.subTest(kind=kind, number=number):
                        invoice.invoice_kind = kind
                        invoice.tenant_billing_reference = None
                        invoice.recipient_license_agreement_idnum = number
                        self.db.session.commit()
                        expected = document_type if number else document_type + "_without_tenant"
                        self.archive.reset_mock()
                        self.invoice_document.register_invoice_archive_pdf(invoice, b"%PDF-1.4")
                        self.assertEqual(self.archive.call_args.args[0], expected)
                        self.archive.reset_mock()
                        snapshot.reset_mock()
                        self.dispatch.queue_invoice_dispatch(invoice, b"%PDF-1.4", "print", "archive", self.creator)
                        snapshot.assert_called_once_with(expected)
                        self.assertEqual(self.archive.call_args.args[0], expected)

    def test_paperwork_import_uses_exact_entra_ids_and_rejects_ambiguous_or_disabled_accounts(self):
        self.creator.entra_oid = str(uuid4())
        self.reviewer.entra_oid = str(uuid4())
        develop_id = str(uuid4())
        signer = {"oid": self.creator.entra_oid.upper(), "internal_id": develop_id, "d3id": "annamuster", "is_enabled": True}
        entries = [
            signer,
            {"oid": self.reviewer.entra_oid, "internal_id": str(uuid4()), "d3id": "anderer", "is_enabled": True},
            {"oid": self.reviewer.entra_oid, "internal_id": str(uuid4()), "d3id": "anderer", "is_enabled": False},
            {"email": self.reviewer.email, "oid": str(uuid4()), "internal_id": str(uuid4()), "d3id": "anderer", "is_enabled": True},
        ]
        with self.assertRaisesRegex(ValueError, "vollständige"):
            self.dispatch.import_paperwork_signers({"data": entries, "total": 5})
        self.assertEqual(self.dispatch.import_paperwork_signers({"data": entries, "total": 4}), (1, 1))
        self.assertEqual(self.dispatch.resolve_paperwork_signer(self.creator), f"manual_annamuster_{develop_id}_")
        self.assertIsNone(self.reviewer.paperwork_user_id)
        self.creator.entra_oid = str(uuid4())
        with self.assertRaisesRegex(ValueError, "Entra-Konto hat sich geändert"):
            self.dispatch.resolve_paperwork_signer(self.creator)

    def test_manual_paperwork_mapping_requires_both_ids_and_preserves_the_legacy_separator(self):
        develop_id = str(uuid4())
        for d3id in (None, "anna_muste", "laengeralszehn"):
            with self.subTest(d3id=d3id), self.assertRaisesRegex(ValueError, "d3Id"):
                self.dispatch.save_paperwork_signer(self.creator, develop_id, d3id)
        self.dispatch.save_paperwork_signer(self.creator, develop_id, "annamuster")
        self.db.session.flush()
        with self.assertRaisesRegex(ValueError, "bereits einem anderen"):
            self.dispatch.save_paperwork_signer(self.reviewer, develop_id, "anderer")
        self.assertEqual(self.dispatch.resolve_paperwork_signer(self.creator), f"manual_annamuster_{develop_id}_")

    def test_postal_queue_writes_only_the_legacy_marker_of_the_user_completing_the_wizard(self):
        invoice = self.rendered_invoice()
        self.archive.reset_mock()
        invoice.responsible_user = self.creator
        invoice.cover_letter_title = "Brieftext"
        invoice.cover_letter_text = "Guten Tag."
        actor_id = str(uuid4())
        system_user_id = str(uuid4())
        self.reviewer.can_manage_invoices = True
        self.dispatch.save_paperwork_signer(self.creator, str(uuid4()), "auftrag")
        self.dispatch.save_paperwork_signer(self.reviewer, actor_id, "versand")
        keys = self.settings.SettingKeys
        for key, value in (
            (keys.DMS_ENABLED, True), (keys.DMS_POSTAL_PROPERTY, "postal"), (keys.DMS_PORTAL_PROPERTY, "portal"),
            (keys.DMS_POSTAL_SYSTEM_USER_ID, system_user_id),
            (keys.DMS_POSTAL_ALTERNATE_SIGNER_PROPERTY, "alternate"),
        ):
            self.settings.settings.set(key, value)
        self.db.session.commit()
        self.login(self.reviewer)
        service = sys.modules[self.package_name + ".dms_service"]
        self.archive.return_value = Mock(status="pending")
        profile = {
            "schema": {"fields": [{"id": "postal", "dataType": "STRING"}]}, "mappings": {}, "key_property_id": "",
        }
        with (
            patch.object(service, "connection", return_value=("dms.example.invalid", "key", "repository"), create=True),
            patch.object(service, "profile_snapshot", return_value=profile, create=True),
        ):
            url = f"/admin/invoices/{invoice.id}/delivery/complete"
            selection = {"mode": "dms"}
            response = self.client.post(url, data=selection)
            self.assertEqual(response.status_code, 400, response.data)
            self.assertIn("Signaturanker", response.json["message"])
            self.archive.assert_not_called()
            invoice.cover_letter_text += "\n{sig}"
            self.db.session.commit()
            response = self.client.post(url, data=selection)
        self.assertEqual(response.status_code, 202, response.data)
        self.assertEqual(self.archive.call_args.kwargs["invoice_dispatch"], {
            "actor_user_id": self.reviewer.id, "mode": "dms", "channel": "postal", "flag_property": "postal",
            "properties": {"postal": "Ja", "property_remark1": f"manual_versand_{actor_id}_"},
            "system_user_id": system_user_id, "alternate_signer_property": "alternate",
        })
        self.mail.assert_not_called()

    def test_wizard_print_download_finishes_with_the_letter_and_original_attachments(self):
        invoice = self.rendered_invoice(with_attachments=True)
        invoice.cover_letter_title = "Ausfertigung zum Drucken"
        invoice.cover_letter_text = "Bitte die Rechnung bearbeiten."
        self.db.session.commit()
        url = f"/admin/invoices/{invoice.id}/delivery/complete"
        response = self.client.post(url, data={"mode": "print"})
        self.assertEqual(response.status_code, 200, response.data[:500])
        reader = PdfReader(BytesIO(response.data))
        self.assertEqual(len(reader.pages), 7)
        self.assertIn("Ausfertigung zum Drucken", reader.pages[0].extract_text())
        self.assertEqual(reader.pages[1].extract_text(), "")
        self.assertEqual(reader.pages[3].extract_text(), "")
        self.assertIn("ANHANG B", reader.pages[-1].extract_text())
        self.assertIn("factur-x.xml", reader.attachments)
        self.db.session.refresh(invoice)
        self.assertEqual(invoice.completion_mode, "print")
        self.assertEqual(self.client.post(url, data={"mode": "print"}).status_code, 200)
        self.assertEqual(self.models.AuditLog.query.filter_by(action="invoice.complete").count(), 1)
        self.mail.assert_not_called()

    def test_invoice_only_view_keeps_all_invoice_pages_and_xml_without_changing_the_full_pdf(self):
        invoice = self.rendered_invoice(with_attachments=True)
        invoice.positions[0].description = "\n".join(f"Abgerechnete Leistung Nummer {index}" for index in range(100))
        result = self.invoice_document.create_invoice_document(invoice)
        invoice.document_filename = result.pdf_storage_name
        invoice.document_sha256 = result.pdf_sha256
        invoice.cover_letter_title = "Zusätzliches Anschreiben"
        invoice.cover_letter_text = "Bitte beachten."
        self.db.session.commit()
        original = self.delivery.final_invoice_pdf(invoice)
        self.archive.reset_mock()
        response = self.client.get(f"/admin/invoices/{invoice.id}/document?only_invoice=1")
        text = self.pdf_text(response)
        reader = PdfReader(BytesIO(response.data))
        self.assertGreater(len(reader.pages), 1)
        self.assertEqual(len(reader.pages), sum(bool(page.extract_text().strip()) for page in PdfReader(BytesIO(original)).pages[:-3]))
        self.assertIn("Leistung Nummer 99", text)
        self.assertNotIn("Zusätzliches Anschreiben", text)
        self.assertNotIn("ANHANG", text)
        self.assertEqual(reader.attachments["factur-x.xml"], PdfReader(BytesIO(original)).attachments["factur-x.xml"])
        self.assertEqual(self.delivery.final_invoice_pdf(invoice), original)
        self.assertFalse(invoice.delivery_without_attachments)
        self.archive.assert_not_called()

    def test_without_attachments_keeps_the_letter_in_email_and_archive_and_remains_effective(self):
        invoice = self.rendered_invoice(with_attachments=True)
        invoice.cover_letter_title = "Begleitendes Anschreiben"
        invoice.cover_letter_text = "Bitte bearbeiten."
        self.company.invoice_delivery_recipients = ["copy@example.invalid"]
        self.db.session.commit()
        original = self.delivery.final_invoice_pdf(invoice)
        response = self.queue(invoice, complete_invoice=True, without_attachments=True)
        self.assertEqual(response.status_code, 202, response.data)
        self.db.session.refresh(invoice)
        self.assertTrue(invoice.delivery_without_attachments)
        archived = PdfReader(BytesIO(self.archive.call_args.args[4]))
        self.assertEqual(len(archived.pages), 3)
        self.assertIn("Begleitendes Anschreiben", archived.pages[0].extract_text())
        self.workflow.process_workflow_notification_batch()
        self.assertEqual(self.mail.call_count, 2)
        for call in self.mail.call_args_list:
            reader = PdfReader(BytesIO(next(call.args[0].iter_attachments()).get_payload(decode=True)))
            self.assertEqual(len(reader.pages), 3)
            self.assertIn("Begleitendes Anschreiben", reader.pages[0].extract_text())
            self.assertNotIn("ANHANG", "\n".join(page.extract_text() for page in reader.pages))
            self.assertEqual(reader.attachments["factur-x.xml"], PdfReader(BytesIO(original)).attachments["factur-x.xml"])
        invoice.cover_letter_text = "Spätere Änderung des Anschreibens"
        self.db.session.commit()
        response = self.client.get(f"/admin/invoices/{invoice.id}/document")
        self.assertEqual(len(PdfReader(BytesIO(response.data)).pages), 3)
        self.assertNotIn("ANHANG", self.pdf_text(response))
        self.assertEqual(self.delivery.final_invoice_pdf(invoice, include_attachments=True), original)
        regenerated = self.invoice_document.create_invoice_document(invoice)
        self.assertEqual(len(PdfReader(BytesIO(self.archive.call_args.args[4])).pages), 3)
        self.assertEqual(len(PdfReader(self.delivery.resolve_invoice_document_path(regenerated.pdf_storage_name)).pages), 5)

    def test_print_queues_automatic_copies_once_even_when_the_download_is_retried(self):
        invoice = self.rendered_invoice(with_attachments=True)
        invoice.cover_letter_title = "Anschreiben"
        invoice.cover_letter_text = "Bitte beachten."
        self.company.invoice_delivery_recipients = ["first@example.invalid", "second@example.invalid"]
        self.company.external_charge_delivery_recipients = ["recharge-only@example.invalid"]
        self.db.session.commit()
        url = f"/admin/invoices/{invoice.id}/delivery/complete"
        for attempt in range(2):
            response = self.client.post(url, data={"mode": "print", "without_attachments": "on"})
            self.assertEqual(response.status_code, 200, response.data[:500])
        self.assertEqual(self.models.WorkflowNotification.query.count(), 2)
        self.workflow.process_workflow_notification_batch()
        self.assertEqual(self.mail.call_count, 2)
        self.assertEqual({str(call.args[0]["To"]) for call in self.mail.call_args_list}, {"first@example.invalid", "second@example.invalid"})
        self.assertEqual({str(call.args[0]["Cc"]) for call in self.mail.call_args_list}, {self.creator.email})
        self.assertEqual(invoice.completion_mode, "print")

    def test_email_copy_is_fixed_to_the_actor_and_deduplicated_with_the_recipient(self):
        invoice = self.rendered_invoice()
        self.reviewer.can_manage_invoices = True
        self.db.session.commit()
        self.login(self.reviewer)
        response = self.queue(invoice, recipient="office@example.invalid")
        self.assertEqual(response.status_code, 202, response.data)
        queued = self.db.session.get(self.models.WorkflowNotification, response.json["id"])
        self.assertEqual(queued.payload["cc"], self.reviewer.email)
        original_email = self.reviewer.email
        self.reviewer.email = "changed@example.invalid"
        self.db.session.commit()
        self.login(self.creator)
        self.workflow.process_workflow_notification_batch()
        self.assertEqual(str(self.mail.call_args.args[0]["Cc"]), original_email)
        self.mail.reset_mock()
        response = self.queue(invoice, recipient=self.creator.email)
        self.assertEqual(response.status_code, 202, response.data)
        self.workflow.process_workflow_notification_batch()
        self.assertIsNone(self.mail.call_args.args[0]["Cc"])

    def test_duplex_sections_start_on_front_pages_for_odd_and_even_lengths(self):
        plain = self.draft("invoice")
        attached = self.draft("invoice")
        self.assertEqual(self.upload(attached, [(self.pdf("ANHANG"), "anhang.pdf")]).status_code, 201)
        correspondence = importlib.import_module(self.package_name + ".invoice_correspondence")
        for letter_pages in (1, 2, 3):
            for invoice_pages in (1, 2, 3):
                for invoice in (plain, attached):
                    with self.subTest(letter_pages=letter_pages, invoice_pages=invoice_pages, attachments=invoice is attached):
                        content = self.invoice_attachments.append_invoice_attachments(invoice, self.pdf("RECHNUNG", invoice_pages))
                        package = correspondence.prepend_letter_pdf(content, self.pdf("ANSCHREIBEN", letter_pages))
                        pages = PdfReader(BytesIO(package)).pages
                        invoice_start = letter_pages + letter_pages % 2
                        self.assertIn("RECHNUNG 1", pages[invoice_start].extract_text())
                        if letter_pages % 2:
                            self.assertEqual(pages[letter_pages].extract_text(), "")
                        if invoice is attached:
                            attachment_start = invoice_start + invoice_pages + invoice_pages % 2
                            self.assertIn("ANHANG 1", pages[attachment_start].extract_text())
                            self.assertEqual(len(pages), attachment_start + 1)
                            if invoice_pages % 2:
                                self.assertEqual(pages[attachment_start - 1].extract_text(), "")
                        else:
                            self.assertEqual(len(pages), invoice_start + invoice_pages)

    def test_legacy_invoice_gets_one_separator_without_changing_the_frozen_pdf_or_xml(self):
        invoice = self.rendered_invoice(with_attachments=True)
        writer = PdfWriter(clone_from=PdfReader(BytesIO(self.delivery.final_invoice_pdf(invoice))))
        writer.remove_page(1, clean=True)
        output = BytesIO()
        writer.write(output)
        legacy = output.getvalue()
        path = self.delivery.resolve_invoice_document_path(invoice.document_filename)
        path.write_bytes(legacy)
        invoice.document_sha256 = sha256(legacy).hexdigest()
        self.db.session.commit()
        content = self.delivery.final_invoice_pdf(invoice)
        reader = PdfReader(BytesIO(content))
        self.assertEqual(len(reader.pages), 5)
        self.assertEqual(reader.pages[1].extract_text(), "")
        self.assertIn("ANHANG A 1", reader.pages[2].extract_text())
        self.assertEqual(reader.attachments["factur-x.xml"], PdfReader(BytesIO(legacy)).attachments["factur-x.xml"])
        self.assertEqual(self.invoice_attachments.invoice_pdf_with_duplex_separator(invoice, content), content)
        stripped = PdfReader(BytesIO(self.delivery.final_invoice_pdf(invoice, include_attachments=False)))
        self.assertEqual(len(stripped.pages), 1)
        self.assertEqual(path.read_bytes(), legacy)
        self.assertEqual(invoice.document_sha256, sha256(legacy).hexdigest())

    def test_work_reports_pad_the_invoice_only_when_no_manual_attachment_already_separates_it(self):
        plain = self.draft("invoice")
        attached = self.draft("invoice")
        self.assertEqual(self.upload(attached, [(self.pdf("ANHANG"), "anhang.pdf")]).status_code, 201)
        sys.modules.pop(self.package_name + ".work_report_document", None)
        with patch.object(sys.modules[self.package_name + ".performance_review_service"], "active_installed_material_movements", Mock(), create=True):
            reports = importlib.import_module(self.package_name + ".work_report_document")
        for invoice_pages in (1, 2):
            for invoice in (plain, attached):
                with self.subTest(invoice_pages=invoice_pages, attachments=invoice is attached):
                    content = self.invoice_attachments.append_invoice_attachments(invoice, self.pdf("RECHNUNG", invoice_pages))
                    writer = PdfWriter(clone_from=PdfReader(BytesIO(content)))
                    writer.add_attachment("factur-x.xml", b"<test>Rechnung</test>")
                    output = BytesIO()
                    writer.write(output)
                    with (
                        patch.object(reports, "invoice_work_report_groups", return_value=[(Mock(), [])]),
                        patch.object(reports, "create_work_report_pdf", return_value=BytesIO(self.pdf("ARBEITSNACHWEIS"))),
                    ):
                        package = reports.create_invoice_with_work_reports_pdf(invoice, "all", invoice_pdf=output.getvalue()).getvalue()
                    reader = PdfReader(BytesIO(package))
                    attachment_start = invoice_pages + invoice_pages % 2
                    self.assertIn("ANHANG" if invoice is attached else "ARBEITSNACHWEIS", reader.pages[attachment_start].extract_text())
                    self.assertEqual(len(reader.pages), attachment_start + (2 if invoice is attached else 1))
                    self.assertEqual(reader.attachments["factur-x.xml"][0], b"<test>Rechnung</test>")

    def test_company_settings_validate_and_persist_automatic_recipients(self):
        form = {
            "invoice_number_mask": "RE-<year>-<counter>", "invoice_counter_digits": "4",
            "offer_number_mask": "AN-<year>-<counter>", "offer_counter_digits": "4",
            "invoice_delivery_recipients": "Office@example.invalid\nsecond@example.invalid;office@example.invalid",
            "external_charge_delivery_recipients": "Charges@example.invalid;other@example.invalid,charges@example.invalid",
        }
        with self.app.test_request_context(method="POST", data=form):
            self.admin.save_company_code_invoice_form(self.company)
            self.db.session.commit()
        self.db.session.refresh(self.company)
        self.assertEqual(self.company.invoice_delivery_recipients, ["Office@example.invalid", "second@example.invalid"])
        self.assertEqual(self.company.external_charge_delivery_recipients, ["Charges@example.invalid", "other@example.invalid"])
        page = self.client.get(f"/admin/company-codes/{self.company.id}/invoicing")
        self.assertEqual(page.status_code, 200)
        self.assertIn(b'name="external_charge_delivery_recipients"', page.data)
        self.assertIn(b"Charges@example.invalid\nother@example.invalid", page.data)
        for field in ("invoice_delivery_recipients", "external_charge_delivery_recipients"):
            with self.subTest(field=field), self.app.test_request_context(method="POST", data={**form, field: "invalid"}):
                with self.assertRaisesRegex(ValueError, "E-Mail-Adresse"):
                    self.admin.save_company_code_invoice_form(self.company)
                self.db.session.rollback()
        self.assertEqual(self.company.invoice_delivery_recipients, ["Office@example.invalid", "second@example.invalid"])
        self.assertEqual(self.company.external_charge_delivery_recipients, ["Charges@example.invalid", "other@example.invalid"])
        with self.app.test_request_context(method="POST", data={**form, "external_charge_delivery_recipients": ""}):
            self.admin.save_company_code_invoice_form(self.company)
            self.db.session.commit()
        self.assertEqual(self.company.invoice_delivery_recipients, ["Office@example.invalid", "second@example.invalid"])
        self.assertEqual(self.company.external_charge_delivery_recipients, [])

    def test_postal_dispatch_queues_automatic_copies_with_the_selected_pdf(self):
        invoice = self.rendered_invoice(with_attachments=True)
        self.company.invoice_delivery_recipients = ["archive-copy@example.invalid"]
        self.db.session.commit()
        with patch.object(self.dispatch, "queue_invoice_dispatch") as queue:
            response = self.client.post(f"/admin/invoices/{invoice.id}/delivery/complete", data={"mode": "dms", "without_attachments": "on"})
        self.assertEqual(response.status_code, 202, response.data)
        self.assertEqual(queue.call_args.args[2:4], ("dms", "postal"))
        self.assertEqual(len(PdfReader(BytesIO(queue.call_args.args[1])).pages), 1)
        self.workflow.process_workflow_notification_batch()
        self.assertEqual(self.mail.call_args.args[0]["To"], "archive-copy@example.invalid")
        self.assertEqual(len(PdfReader(BytesIO(next(self.mail.call_args.args[0].iter_attachments()).get_payload(decode=True))).pages), 1)
        self.assertIsNone(invoice.completed_at)

    def test_send_request_cannot_be_reused_for_a_different_email_or_attachment_selection(self):
        invoice = self.rendered_invoice(with_attachments=True)
        token = str(uuid4())
        self.assertEqual(self.queue(invoice, token).status_code, 202)
        for values in ({"recipient": "other@example.invalid"}, {"without_attachments": True}):
            response = self.queue(invoice, token, **values)
            self.assertEqual(response.status_code, 400, response.data)
        self.assertEqual(self.models.WorkflowNotification.query.count(), 1)
        self.assertFalse(invoice.delivery_without_attachments)

    def test_invoice_editor_renders_attachment_and_mail_controls_without_nested_forms(self):
        invoice = self.rendered_invoice()
        with self.app.test_request_context():
            html = render_template("admin/invoice_draft.html", item=invoice, editable=False, task_templates=[], craft_activities=[], catalogue_items=[], position_source_labels={}, work_report_counts={}, has_billed_work_reports=False, has_any_work_reports=False)
        self.assertIn("Rechnung abschließen und versenden", html)
        self.assertIn("Rechnungs-PDF aufrufen", html)
        self.assertIn('data-bs-target="#invoiceCancelModal"', html)
        self.assertNotIn("PDF neu erzeugen", html)
        self.assertNotIn("In d.velop archivieren", html)
        self.assertNotIn('id="invoiceAttachmentForm"', html)
        delivery = self.client.get(f"/admin/invoices/{invoice.id}/delivery/complete").get_data(as_text=True)
        self.assertIn("Versand per E-Mail", delivery)
        self.assertIn("Versand per Poststelle", delivery)
        self.assertIn("Die Rechnung wird bei jeder Auswahl archiviert.", delivery)
        self.assertNotIn('name="postal"', delivery)
        self.assertNotIn('name="portal"', delivery)
        self.assertNotIn("Mieterportal", delivery)
        self.assertNotIn("Mieter-App", delivery)
        self.assertNotIn("Outlook", delivery)
        self.assertIn('type="email"', delivery)
        self.assertIn("ohne Anhänge versenden/archivieren", delivery)
        self.assertIn("Kein Versand</label>", delivery)
        self.assertIn('<textarea class="form-control mb-2" id="invoiceDeliveryBody"', delivery)
        self.assertIn("Die gespeicherte Vorlage bleibt unverändert.", delivery)
        invoice.status = "draft"
        with self.app.test_request_context():
            html = render_template("admin/invoice_draft.html", item=invoice, editable=True, task_templates=[], craft_activities=[], catalogue_items=[], position_source_labels={}, work_report_counts={}, has_billed_work_reports=False, has_any_work_reports=False)
        self.assertIn('id="invoiceAttachmentForm"', html)
        self.assertNotIn('id="invoiceDeliveryModal"', html)
        class FormParser(HTMLParser):
            depth = 0
            maximum_depth = 0

            def handle_starttag(self, tag, attributes):
                if tag == "form":
                    self.depth += 1
                    self.maximum_depth = max(self.maximum_depth, self.depth)

            def handle_endtag(self, tag):
                if tag == "form":
                    self.depth -= 1

        parser = FormParser()
        parser.feed(html)
        self.assertEqual(parser.maximum_depth, 1)
        self.assertEqual(parser.depth, 0)

    def test_final_invoice_pdf_and_zugferd_use_the_same_personal_phone_or_company_fallback(self):
        self.company.seller_phone = "02306 202-0"
        for phone, expected in (("02306 202-456", "02306 202-456"), (None, "02306 202-0")):
            with self.subTest(phone=phone):
                self.reviewer.phone = phone
                invoice = self.complete_draft()
                invoice.responsible_user = self.reviewer
                self.db.session.commit()
                self.prepare_stationery()
                result = self.invoice_document.create_invoice_document(invoice)
                content = self.invoice_document.resolve_invoice_document_path(result.pdf_storage_name).read_bytes()
                reader = PdfReader(BytesIO(content))
                self.assertIn(expected, "\n".join(page.extract_text() for page in reader.pages))
                xml = reader.attachments["factur-x.xml"][0]
                self.assertIn(expected.encode(), xml)
