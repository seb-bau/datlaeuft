import importlib
import importlib.util
import sys
import unittest
from datetime import date
from decimal import Decimal
from email import policy
from email.parser import BytesParser
from hashlib import sha256
from io import BytesIO
from unittest.mock import Mock, patch

import test_invoice_tenant_billing as fixtures
from pypdf import PdfReader


class ExternalChargeTests(unittest.TestCase):
    login = fixtures.InvoiceTenantBillingTests.login
    start_patch = fixtures.InvoiceTenantBillingTests.start_patch
    image = fixtures.InvoiceTenantBillingTests.image
    form = fixtures.InvoiceTenantBillingTests.form
    post_order = fixtures.InvoiceTenantBillingTests.post_order
    draft = fixtures.InvoiceTenantBillingTests.draft
    draft_form = fixtures.InvoiceTenantBillingTests.draft_form
    pdf = fixtures.InvoiceTenantBillingTests.pdf
    upload = fixtures.InvoiceTenantBillingTests.upload
    queue = fixtures.InvoiceTenantBillingTests.queue
    prepare_stationery = fixtures.InvoiceTenantBillingTests.prepare_stationery

    @classmethod
    def setUpClass(cls):
        fixtures.InvoiceTenantBillingTests.setUpClass.__func__(cls)
        cls.tables.append(cls.models.ExternalCharge.__table__)
        cls.charges = cls.external_charges
        cls.letters = importlib.import_module(cls.package_name + ".tenant_charge_letter")
        sys.modules.pop(cls.package_name + ".external_charge_deletion", None)
        cls.deletion = importlib.import_module(cls.package_name + ".external_charge_deletion")
        guard = sys.modules[cls.package_name + ".auth"].invoice_required
        for endpoint in ("invoices", "invoice_responsibility", "invoice_delete", "invoice_finalize", "invoice_mark_sent"):
            view = cls.app.view_functions["admin." + endpoint]
            cls.app.view_functions["admin." + endpoint] = guard(view.__wrapped__)

    def setUp(self):
        fixtures.InvoiceTenantBillingTests.setUp(self)
        self.start_patch(patch.object(self.charges, "WowiportService", return_value=self.remote))
        dms = sys.modules[self.package_name + ".dms_service"]
        self.start_patch(patch.object(dms, "invoice_archive_documents", side_effect=lambda identity: self.models.DmsDocument.query.filter_by(entity_type="invoice", entity_id=identity).filter(self.models.DmsDocument.invoice_version.is_not(None)), create=True))
        self.reviewer.can_manage_invoices = True
        self.db.session.commit()

    def create_charge(self):
        response = self.client.post("/admin/invoices/recharges/new", data={
            "agreement_id": self.agreement.erp_id, "person_id": self.party["person_id"],
        })
        self.assertEqual(response.status_code, 302, response.data[:1000])
        return self.models.Invoice.query.filter_by(invoice_kind="external_charge").order_by(self.models.Invoice.id.desc()).first()

    def save_charge(self, invoice, **changes):
        values = {"supplier_name": "Putzier", "invoice_number": "RE306039", "invoice_date": "2026-12-01",
                  "gross_amount": "150,24", "charge_amount": "50,00", "purpose": "Nachbestellte Schlüssel",
                  "revision": invoice.external_charge.revision, **changes}
        return self.client.post(f"/admin/invoices/recharges/{invoice.id}", data=values)

    def ready_charge(self):
        item = self.create_charge()
        self.save_charge(item, pdf=(BytesIO(self.pdf("FREMDRECHNUNG 150,24")), "putzier.pdf"), action="ready")
        self.assertEqual(item.status, "finalized")
        return item

    def payment(self):
        return {"method": "bank_transfer", "source": "wowiport", "iban": "DE89370400440532013000", "bic": ""}

    def letter_form(self):
        return {"person_id": self.party["person_id"], "purpose": "Nachbestellte Schlüssel", "due_date": "2099-01-01",
                "caseworker_name": "Sachbearbeitung", "closing": "Mit freundlichen Grüßen\n{sig}",
                "payment_method": "bank_transfer", "revision": 0}

    def test_partial_charge_uses_tenant_company_without_allocating_or_creating_an_invoice(self):
        before = self.company.invoice_counter
        item = self.ready_charge()
        self.assertEqual(item.company_code_id, self.company.id)
        self.assertEqual(item.recipient_name, self.party["name"])
        self.assertIsNone(item.invoice_number)
        self.assertEqual(item.reference_number, "RE306039")
        self.assertEqual(item.total_gross, Decimal("50.00"))
        self.assertEqual(item.external_charge.gross_amount, Decimal("150.24"))
        self.assertEqual(item.positions, [])
        self.assertEqual(item.commission_links, [])
        self.assertEqual(self.company.invoice_counter, before)
        self.assertEqual(self.issuer.invoice_counter, 0)
        self.assertIsNone(item.dms_document_id)
        self.assertEqual(self.client.post(f"/admin/invoices/{item.id}/finalize").status_code, 409)
        with self.assertRaises(self.invoice_service.InvoiceFinalizationError):
            self.invoice_service.finalize_invoice(item, self.creator)
        self.assertEqual(self.client.get(f"/admin/invoices/{item.id}").status_code, 302)
        overview = self.client.get("/admin/invoices?responsible=all")
        self.assertEqual(overview.status_code, 200)
        self.assertIn(b"RE306039", overview.data)
        self.assertIn(b"Weiterbelastung", overview.data)

    def test_missing_fields_can_be_saved_but_not_released_and_pdf_is_required(self):
        item = self.create_charge()
        self.save_charge(item, supplier_name="", gross_amount="", charge_amount="")
        self.assertEqual(item.status, "draft")
        response = self.save_charge(item, action="ready")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(item.status, "draft")
        self.assertIn("PDF", response.get_data(as_text=True))
        self.save_charge(item, pdf=(BytesIO(self.pdf()), "source.pdf"), charge_amount="200", action="ready")
        self.assertEqual(item.status, "draft")
        self.assertIsNone(item.document_filename)

    def test_dms_fields_are_optional_and_invalid_values_remain_empty(self):
        mapping = {field: field for field in self.charges.IMPORT_FIELDS}
        self.settings.settings.set(self.settings.SettingKeys.DMS_RECHARGE_IMPORT_FIELDS, mapping)
        self.assertEqual(self.charges.imported_values({}), {})
        self.assertEqual(self.charges.imported_values({"invoice_date": "31.02.2026", "gross_amount": "NaN", "supplier_name": ["a", "b"]}), {})
        values = self.charges.imported_values({"invoice_date": "01.12.2026", "gross_amount": "1.150,24", "invoice_number": "RE306039"})
        self.assertEqual(values["invoice_date"], date(2026, 12, 1))
        self.assertEqual(values["gross_amount"], Decimal("1150.24"))
        self.assertNotIn("supplier_name", values)

    def test_dms_import_with_no_mapped_fields_keeps_pdf_and_manual_values(self):
        item = self.create_charge()
        self.save_charge(item, supplier_name="Manueller Rechnungssteller", invoice_number="", invoice_date="", gross_amount="", charge_amount="")
        content = self.pdf("DMS ORIGINAL")
        module = sys.modules[self.package_name + ".dms_service"]
        with patch.object(module, "connection", return_value=("example.d-velop.cloud", "key", "repo"), create=True), patch.object(self.charges, "CloudDmsClient") as client:
            client.return_value.import_invoice_source.return_value = (content, {})
            response = self.client.post(f"/admin/invoices/recharges/{item.id}", data={"action": "import", "source_dms_id": "JI00566366", "revision": item.external_charge.revision})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(item.external_charge.supplier_name, "Manueller Rechnungssteller")
        self.assertIsNone(item.invoice_date)
        self.assertIsNone(item.external_charge.invoice_number)
        self.assertEqual(item.external_charge.source_dms_id, "JI00566366")
        self.assertIsNone(item.dms_document_id)
        response = self.client.get(f"/admin/invoices/recharges/{item.id}/source")
        self.assertEqual(response.data, content)
        response.close()
        page = self.client.get(f"/admin/invoices/recharges/{item.id}")
        self.assertEqual(page.status_code, 200)
        self.assertIn(b"Original im DMS", page.data)
        self.assertEqual(sha256(content).hexdigest(), item.document_sha256)

    def test_same_foreign_number_can_be_used_for_multiple_tenants_and_charge_records(self):
        first = self.ready_charge()
        second = self.ready_charge()
        self.assertNotEqual(first.id, second.id)
        self.assertEqual(first.reference_number, second.reference_number)
        self.assertEqual(self.models.ExternalCharge.query.count(), 2)

    def test_shared_letter_keeps_supplier_reference_partial_amount_and_original_pdf(self):
        item = self.ready_charge()
        original_hash = item.document_sha256
        with patch.object(self.letters, "tenant_letter_payment", return_value=self.payment()):
            response = self.client.post(f"/admin/invoices/{item.id}/tenant-charge", data=self.letter_form())
            self.assertEqual(response.status_code, 302, response.data[:1000])
            response = self.client.get(f"/admin/invoices/{item.id}/tenant-charge/document")
        self.assertEqual(response.status_code, 200)
        pages = PdfReader(BytesIO(response.data)).pages
        text = pages[0].extract_text()
        for value in ("Putzier", "RE306039", "01.12.2026", "Teilbetrag", "50,00 EUR", "Testgenossenschaft eG"):
            self.assertIn(value, text)
        self.assertIn("FREMDRECHNUNG", pages[-1].extract_text())
        self.assertEqual(item.document_sha256, original_hash)
        self.assertNotIn("factur-x.xml", PdfReader(BytesIO(response.data)).attachments)
        self.assertEqual(self.client.post(f"/admin/invoices/{item.id}/abschluss").status_code, 302)
        self.assertEqual(self.client.get(f"/admin/invoices/{item.id}/abschluss").location, f"/admin/invoices/{item.id}/tenant-charge?complete=1")

    def test_gmbh_tenant_gets_gmbh_letter_and_always_retains_original_when_attachments_omitted(self):
        self.company.tenant_billing_issuer = None
        self.company.seller_name = "Testbetrieb GmbH"
        self.company.tenant_charge_letter_enabled = True
        self.db.session.commit()
        item = self.ready_charge()
        with patch.object(self.letters, "tenant_letter_payment", return_value=self.payment()):
            self.client.post(f"/admin/invoices/{item.id}/tenant-charge", data=self.letter_form())
            response = self.client.post(f"/admin/invoices/{item.id}/delivery/complete", data={"mode": "print", "without_attachments": "on"})
        self.assertEqual(response.status_code, 200, response.data[:1000])
        text = "\n".join(page.extract_text() for page in PdfReader(BytesIO(response.data)).pages)
        self.assertIn("Testbetrieb GmbH", text)
        self.assertIn("FREMDRECHNUNG", text)
        self.assertIsNotNone(item.completed_at)

    def test_frozen_charge_rejects_changes_and_stale_draft_does_not_overwrite(self):
        item = self.create_charge()
        self.save_charge(item)
        self.assertEqual(self.save_charge(item, revision=0, supplier_name="Veraltet").status_code, 200)
        self.assertEqual(item.external_charge.supplier_name, "Putzier")
        self.save_charge(item, pdf=(BytesIO(self.pdf()), "source.pdf"), action="ready")
        self.assertEqual(self.save_charge(item, supplier_name="Geändert").status_code, 200)
        self.assertEqual(item.external_charge.supplier_name, "Putzier")

    def test_recharge_permissions_and_withdrawal_do_not_create_cancellation_invoice(self):
        item = self.ready_charge()
        self.creator.can_manage_invoices = False
        self.db.session.commit()
        self.assertEqual(self.client.get(f"/admin/invoices/recharges/{item.id}").status_code, 403)
        self.creator.can_manage_invoices = True
        self.db.session.commit()
        self.assertEqual(self.client.post(f"/admin/invoices/recharges/{item.id}/withdraw", data={"reason": "Doppelte Erfassung"}).status_code, 302)
        self.assertEqual(item.status, "canceled")
        self.assertEqual(self.models.Invoice.query.count(), 1)
        self.assertIsNone(item.cancellation_invoice)

    def test_email_preview_names_supplier_and_partial_charge_and_send_requires_letter(self):
        item = self.ready_charge()
        preview = self.client.get(f"/admin/invoices/{item.id}/delivery/preview?recipient=tenant@example.invalid")
        self.assertEqual(preview.status_code, 200, preview.data)
        self.assertIn("Putzier", preview.json["subject"])
        self.assertIn("RE306039", preview.json["body"])
        self.assertIn("50,00 EUR", preview.json["body"])
        response = self.queue(item)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(self.models.WorkflowNotification.query.count(), 0)

    def test_email_worker_sends_frozen_letter_and_source_pdf_before_completing_charge(self):
        item = self.ready_charge()
        with patch.object(self.letters, "tenant_letter_payment", return_value=self.payment()):
            self.client.post(f"/admin/invoices/{item.id}/tenant-charge", data=self.letter_form())
            response = self.queue(item, complete_invoice=True)
        self.assertEqual(response.status_code, 202, response.data)
        self.assertIsNone(item.completed_at)
        self.assertEqual(self.workflow.process_workflow_notification_batch(limit=1), 1)
        message = self.mail.call_args.args[0]
        content = next(message.iter_attachments()).get_payload(decode=True)
        pages = PdfReader(BytesIO(content)).pages
        self.assertIn("Putzier", pages[0].extract_text())
        self.assertIn("50,00 EUR", pages[0].extract_text())
        self.assertIn("FREMDRECHNUNG", pages[-1].extract_text())
        self.db.session.refresh(item)
        self.assertIsNotNone(item.completed_at)
        self.assertIsNone(item.invoice_number)

    def test_automatic_copies_use_only_recharge_recipients_for_every_delivery_mode(self):
        self.company.invoice_delivery_recipients = ["invoice-only@example.invalid"]
        self.company.external_charge_delivery_recipients = ["charges@example.invalid", "second@example.invalid"]
        self.issuer.external_charge_delivery_recipients = ["other-company@example.invalid"]
        self.db.session.commit()
        for mode in ("direct", "print", "dms"):
            with self.subTest(mode=mode):
                item = self.ready_charge()
                with patch.object(self.letters, "tenant_letter_payment", return_value=self.payment()):
                    self.client.post(f"/admin/invoices/{item.id}/tenant-charge", data=self.letter_form())
                    page = self.client.get(f"/admin/invoices/{item.id}/delivery/complete")
                    self.assertEqual(page.status_code, 200)
                    self.assertIn(b"Die Weiterbelastung wird", page.data)
                    for recipient in self.company.external_charge_delivery_recipients:
                        self.assertIn(recipient.encode(), page.data)
                    self.assertNotIn(b"invoice-only@example.invalid", page.data)
                    self.assertNotIn(b"other-company@example.invalid", page.data)
                    if mode == "direct":
                        response = self.queue(item, recipient="tenant@example.invalid", complete_invoice=True)
                    else:
                        with patch.object(self.dispatch, "queue_invoice_dispatch") as dispatch:
                            response = self.client.post(f"/admin/invoices/{item.id}/delivery/complete", data={"mode": mode})
                        if mode == "dms":
                            self.assertEqual(dispatch.call_args.args[2:4], ("dms", "postal"))
                    self.assertEqual(response.status_code, 200 if mode == "print" else 202, response.data[:1000])
                    if mode == "print":
                        self.assertEqual(self.client.post(f"/admin/invoices/{item.id}/delivery/complete", data={"mode": mode}).status_code, 200)
                copies = [notification for notification in self.models.WorkflowNotification.query.all()
                          if notification.payload.get("invoice_id") == item.id and notification.payload.get("automatic_copy")]
                self.assertEqual({notification.payload["recipient"] for notification in copies}, {"charges@example.invalid", "second@example.invalid"})
                self.assertEqual(len(copies), 2)
                self.assertTrue(all("Weiterbelastung" in notification.payload["subject"] for notification in copies))
                self.mail.reset_mock()
                self.workflow.process_workflow_notification_batch()
                expected = {"charges@example.invalid", "second@example.invalid"}
                if mode == "direct":
                    expected.add("tenant@example.invalid")
                self.assertEqual({str(call.args[0]["To"]) for call in self.mail.call_args_list}, expected)
                for call in self.mail.call_args_list:
                    content = next(call.args[0].iter_attachments()).get_payload(decode=True)
                    pages = PdfReader(BytesIO(content)).pages
                    self.assertIn("Putzier", pages[0].extract_text())
                    self.assertIn("FREMDRECHNUNG", pages[-1].extract_text())

    def test_empty_recharge_recipients_do_not_fall_back_to_invoice_or_other_company_recipients(self):
        self.company.invoice_delivery_recipients = ["invoice-only@example.invalid"]
        self.issuer.external_charge_delivery_recipients = ["other-company@example.invalid"]
        for recipients in (None, []):
            with self.subTest(recipients=recipients):
                self.company.external_charge_delivery_recipients = recipients
                self.db.session.commit()
                item = self.ready_charge()
                with patch.object(self.letters, "tenant_letter_payment", return_value=self.payment()):
                    self.client.post(f"/admin/invoices/{item.id}/tenant-charge", data=self.letter_form())
                    page = self.client.get(f"/admin/invoices/{item.id}/delivery/complete")
                    self.assertEqual(page.status_code, 200)
                    self.assertIn(b"keine automatischen Empf", page.data)
                    self.assertNotIn(b"invoice-only@example.invalid", page.data)
                    response = self.client.post(f"/admin/invoices/{item.id}/delivery/complete", data={"mode": "print"})
                self.assertEqual(response.status_code, 200, response.data[:1000])
                self.assertEqual(self.models.WorkflowNotification.query.count(), 0)
                self.assertIsNotNone(item.completed_at)

    def test_source_pdf_is_checked_and_deleted_with_the_draft(self):
        item = self.create_charge()
        self.save_charge(item, pdf=(BytesIO(self.pdf()), "source.pdf"))
        path = self.invoice_document.resolve_invoice_document_path(item.document_filename)
        self.assertTrue(path.is_file())
        self.client.post(f"/admin/invoices/{item.id}/delete")
        self.assertFalse(path.exists())
        self.assertEqual(self.models.ExternalCharge.query.count(), 0)

    def dms_job(self, item, identity, status):
        job = self.models.DmsDocument(
            id=identity, document_type="external_charge", entity_type="invoice", entity_id=item.id,
            filename="weiterbelastung.pdf", storage_name=f"{identity}.pdf", sha256="a" * 64,
            context={}, status=status, available_at=self.models.utc_now(), created_at=self.models.utc_now(),
        )
        self.db.session.add(job)
        return job

    def test_invoice_users_can_delete_unnumbered_charges_in_every_status_and_remove_only_their_local_pdf(self):
        counter = self.company.invoice_counter
        other = self.ready_charge()
        other_path = self.invoice_document.resolve_invoice_document_path(other.document_filename)
        for status in ("draft", "finalized", "completed", "canceled"):
            with self.subTest(status=status):
                self.login(self.creator)
                item = self.ready_charge()
                item.status = "finalized" if status == "completed" else status
                if status == "completed":
                    item.completed_at = self.models.utc_now()
                    item.completion_mode = "print"
                self.db.session.commit()
                identity = item.id
                path = self.invoice_document.resolve_invoice_document_path(item.document_filename)
                self.login(self.reviewer)
                self.assertFalse(self.reviewer.is_admin)
                page = self.client.get(f"/admin/invoices/recharges/{identity}")
                self.assertEqual(page.status_code, 200)
                self.assertIn("Weiterbelastung löschen".encode(), page.data)
                response = self.client.post(f"/admin/invoices/{identity}/delete")
                self.assertEqual(response.status_code, 302)
                self.assertIsNone(self.db.session.get(self.models.Invoice, identity))
                self.assertIsNone(self.db.session.get(self.models.ExternalCharge, identity))
                self.assertFalse(path.exists())
                self.assertTrue(other_path.is_file())
                self.assertIsNotNone(self.db.session.get(self.models.Invoice, other.id))
                self.assertEqual(self.company.invoice_counter, counter)
                self.assertEqual(self.client.get(f"/admin/invoices/recharges/{identity}").status_code, 404)

    def test_deletion_requires_invoice_permission_and_protects_pool_numbers_even_for_drafts(self):
        item = self.ready_charge()
        identity = item.id
        self.creator.can_manage_invoices = False
        self.db.session.commit()
        self.assertEqual(self.client.post(f"/admin/invoices/{identity}/delete").status_code, 403)
        self.assertIsNotNone(self.db.session.get(self.models.Invoice, identity))
        self.login(self.reviewer)
        item.invoice_number = "POOL-2026-001"
        for status in ("draft", "finalized", "canceled"):
            with self.subTest(status=status):
                item.status = status
                self.db.session.commit()
                self.assertFalse(item.can_delete)
                self.assertEqual(self.client.post(f"/admin/invoices/{identity}/delete").status_code, 302)
                self.assertIsNotNone(self.db.session.get(self.models.Invoice, identity))
                page = self.client.get(f"/admin/invoices/recharges/{identity}")
                self.assertNotIn("Weiterbelastung löschen".encode(), page.data)

    def test_deletion_discards_pending_mail_and_dms_jobs_and_keeps_archived_document_history(self):
        self.set_deletion_admin()
        item = self.ready_charge()
        other = self.ready_charge()
        notifications = [self.workflow.enqueue_notification(f"charge-delete-{state}", "invoice_delivery", payload={
            "invoice_id": item.id, "document_filename": item.document_filename, "document_sha256": item.document_sha256,
        }) for state in ("pending", "failed", "uncertain", "sent")]
        for notification, state in zip(notifications, ("pending", "failed", "uncertain", "sent")):
            notification.state = state
        untouched = self.workflow.enqueue_notification("other-charge", "invoice_delivery", payload={"invoice_id": other.id})
        pending = self.dms_job(item, "pending-document", "pending")
        archived = self.dms_job(item, "archived-document", "archived")
        archived.dms_document_id = "remote-archive-id"
        other_job = self.dms_job(other, "other-document", "pending")
        self.db.session.commit()
        self.assertEqual(self.client.post(f"/admin/invoices/{item.id}/delete").status_code, 302)
        self.assertEqual([notification.state for notification in notifications], ["discarded", "discarded", "discarded", "sent"])
        self.assertEqual(untouched.state, "pending")
        self.assertEqual(pending.status, "cancelled")
        self.assertEqual(archived.status, "archived")
        self.assertEqual(archived.dms_document_id, "remote-archive-id")
        self.assertEqual(other_job.status, "pending")
        for notification in notifications:
            self.assertFalse(self.delivery.invoice_delivery_is_current(notification))

    def test_deletion_waits_for_an_active_email_or_dms_worker_and_keeps_queued_jobs_unchanged(self):
        for transport in ("mail", "dms"):
            with self.subTest(transport=transport):
                item = self.ready_charge()
                identity = item.id
                notification = self.workflow.enqueue_notification(f"active-{transport}", "invoice_delivery", payload={"invoice_id": identity})
                notification.state = "sending" if transport == "mail" else "pending"
                document = self.dms_job(item, f"active-{transport}-document", "processing" if transport == "dms" else "pending")
                self.db.session.commit()
                self.assertEqual(self.client.post(f"/admin/invoices/{identity}/delete").status_code, 302)
                self.assertIsNotNone(self.db.session.get(self.models.Invoice, identity))
                self.assertEqual(notification.state, "sending" if transport == "mail" else "pending")
                self.assertEqual(document.status, "processing" if transport == "dms" else "pending")
                notification.state, document.status = "sent", "archived"
                self.db.session.commit()
                self.assertEqual(self.client.post(f"/admin/invoices/{identity}/delete").status_code, 302)
                self.assertIsNone(self.db.session.get(self.models.Invoice, identity))

    def test_mailgun_worker_sends_charge_pdf_and_caseworker_copy_without_smtp_and_obeys_debug_completion(self):
        specification = importlib.util.spec_from_file_location(self.package_name + ".mailgun_integration", self.root / "app/mail_service.py")
        mail = importlib.util.module_from_spec(specification)
        specification.loader.exec_module(mail)
        for definition, value in (
            (self.settings.SettingKeys.SMTP_HOST, ""),
            (self.settings.SettingKeys.MAIL_PROVIDER, "mailgun"),
            (self.settings.SettingKeys.MAILGUN_DOMAIN, "mg.example.invalid"),
            (self.settings.SettingKeys.MAILGUN_API_KEY, "test-domain-key"),
        ):
            self.settings.settings.set(definition, value)
        self.db.session.commit()
        for debug in (False, True):
            with self.subTest(debug=debug):
                self.settings.settings.set(self.settings.SettingKeys.SMTP_DEBUG_RECIPIENT, "debug@example.invalid" if debug else "")
                self.db.session.commit()
                item = self.ready_charge()
                with patch.object(self.letters, "tenant_letter_payment", return_value=self.payment()):
                    self.client.post(f"/admin/invoices/{item.id}/tenant-charge", data=self.letter_form())
                    response = self.queue(item, complete_invoice=True)
                self.assertEqual(response.status_code, 202, response.data)
                response = Mock(status_code=200)
                response.json.return_value = {"id": "<queued@example.invalid>"}
                with patch.object(self.workflow, "send_email", mail.send_email), patch.object(mail.requests, "post", return_value=response) as http, patch.object(mail.smtplib, "SMTP") as smtp:
                    self.assertEqual(self.workflow.process_workflow_notification_batch(limit=1), 1)
                smtp.assert_not_called()
                http.assert_called_once()
                expected = ["debug@example.invalid"] if debug else ["office@example.invalid", self.creator.email]
                self.assertEqual(http.call_args.kwargs["data"], [("to", address) for address in expected])
                message = BytesParser(policy=policy.default).parsebytes(http.call_args.kwargs["files"]["message"][1])
                content = next(message.iter_attachments()).get_payload(decode=True)
                self.assertIn("FREMDRECHNUNG", PdfReader(BytesIO(content)).pages[-1].extract_text())
                self.db.session.refresh(item)
                self.assertEqual(item.completed_at is None, debug)

    def set_deletion_admin(self, value="administrator@example.invalid"):
        self.settings.settings.set(self.settings.SettingKeys.EXTERNAL_CHARGE_DELETION_ADMIN_EMAIL, value)
        self.db.session.commit()

    def archived_charge(self):
        item = self.ready_charge()
        document = self.dms_job(item, "archived-charge", "archived")
        document.dms_document_id = "DMS-123456"
        document.hostname, document.repository_id = "archive.example.invalid", "repository-1"
        self.db.session.commit()
        return item, document

    def deletion_notice(self):
        return self.models.WorkflowNotification.query.filter_by(kind="external_charge_deleted").one()

    def test_archived_deletion_queues_one_frozen_mail_and_worker_sends_it_after_the_invoice_is_gone(self):
        self.set_deletion_admin()
        item, document = self.archived_charge()
        item.external_charge.source_dms_id = "SOURCE-DO-NOT-DELETE"
        item.dms_archive_status, item.dms_document_id = "archived", document.dms_document_id
        second = self.dms_job(item, "second-version", "archived")
        second.dms_document_id = document.dms_document_id
        second.hostname, second.repository_id = document.hostname, document.repository_id
        self.db.session.commit()
        identity = item.id
        self.assertEqual(self.client.post(f"/admin/invoices/{identity}/delete").status_code, 302)
        self.assertIsNone(self.db.session.get(self.models.Invoice, identity))
        notice = self.deletion_notice()
        self.assertEqual(notice.state, "pending")
        self.assertEqual(len(notice.payload["dms_documents"]), 1)
        self.assertEqual(notice.payload["recipient"], "administrator@example.invalid")
        for value in ("DMS-123456", "archive.example.invalid", "repository-1", "RE306039", "Putzier", self.creator.display_name, "keine Löschberechtigung", "manuell im DMS"):
            self.assertIn(value, notice.payload["body"])
        self.assertNotIn("SOURCE-DO-NOT-DELETE", notice.payload["body"])
        self.assertEqual(document.status, "archived")
        self.assertEqual(document.dms_document_id, "DMS-123456")
        self.set_deletion_admin("other-admin@example.invalid")
        self.assertTrue(self.workflow.notification_is_current(notice))
        self.assertEqual(self.workflow.process_workflow_notification_batch(limit=1), 1)
        self.assertEqual(notice.state, "sent")
        self.assertEqual(str(self.mail.call_args.args[0]["To"]), "administrator@example.invalid")
        self.assertIn("DMS-123456", self.mail.call_args.args[0].get_body(preferencelist=("plain",)).get_content())
        self.assertEqual(self.client.post(f"/admin/invoices/{identity}/delete").status_code, 404)
        self.assertEqual(self.models.WorkflowNotification.query.filter_by(kind="external_charge_deleted").count(), 1)

    def test_no_mail_without_both_an_archived_document_and_a_document_number(self):
        for case in ("no_document", "source_only", "no_number", "not_archived", "unknown_number"):
            with self.subTest(case=case):
                item = self.ready_charge()
                if case == "source_only":
                    item.external_charge.source_dms_id = "SOURCE-123"
                elif case != "no_document":
                    document = self.dms_job(item, f"document-{case}", "pending" if case == "not_archived" else "archived")
                    document.dms_document_id = None if case == "no_number" else "unknown" if case == "unknown_number" else "DMS-NOT-ARCHIVED"
                self.db.session.commit()
                identity = item.id
                self.assertEqual(self.client.post(f"/admin/invoices/{identity}/delete").status_code, 302)
                self.assertIsNone(self.db.session.get(self.models.Invoice, identity))
                self.assertEqual(self.models.WorkflowNotification.query.filter_by(kind="external_charge_deleted").count(), 0)

    def test_missing_or_invalid_admin_address_keeps_the_archived_charge_and_its_files(self):
        item, document = self.archived_charge()
        path = self.invoice_document.resolve_invoice_document_path(item.document_filename)
        for value in ("", "not-an-address"):
            with self.subTest(value=value):
                definition = self.settings.SettingKeys.EXTERNAL_CHARGE_DELETION_ADMIN_EMAIL
                self.settings.settings.set(definition, "")
                self.models.AppSetting.query.filter_by(key=definition.key).one().value_text = value
                self.db.session.commit()
                response = self.client.post(f"/admin/invoices/{item.id}/delete")
                self.assertEqual(response.status_code, 302)
                self.assertIsNotNone(self.db.session.get(self.models.Invoice, item.id))
                self.assertTrue(path.is_file())
                self.assertEqual(document.status, "archived")
                self.assertEqual(self.models.WorkflowNotification.query.filter_by(kind="external_charge_deleted").count(), 0)
        self.set_deletion_admin()
        self.client.post(f"/admin/invoices/{item.id}/delete")
        self.assertEqual(self.deletion_notice().state, "pending")

    def test_archive_history_and_legacy_archive_numbers_are_included_but_unconfirmed_ids_are_not(self):
        item = self.ready_charge()
        item.dms_archive_status, item.dms_document_id = "archived", "LEGACY-1"
        item.dvelop_document_id, item.archived_at = "LEGACY-2", self.models.utc_now()
        document = self.dms_job(item, "uploaded-document", "failed")
        document.dms_document_id, document.archived_at = "UPLOADED-3", self.models.utc_now()
        unconfirmed = self.dms_job(item, "unconfirmed-document", "failed")
        unconfirmed.dms_document_id = "UNCONFIRMED-4"
        self.db.session.commit()
        self.set_deletion_admin()
        self.client.post(f"/admin/invoices/{item.id}/delete")
        self.assertEqual({entry["id"] for entry in self.deletion_notice().payload["dms_documents"]}, {"LEGACY-1", "LEGACY-2", "UPLOADED-3"})

    def test_regular_invoice_deletion_does_not_queue_an_admin_mail(self):
        invoice = self.draft("invoice")
        document = self.dms_job(invoice, "regular-invoice", "archived")
        document.dms_document_id = "REGULAR-123"
        self.db.session.commit()
        self.client.post(f"/admin/invoices/{invoice.id}/delete")
        self.assertIsNone(self.db.session.get(self.models.Invoice, invoice.id))
        self.assertEqual(self.models.WorkflowNotification.query.filter_by(kind="external_charge_deleted").count(), 0)

    def test_deletion_and_mail_queue_roll_back_together_on_an_outbox_failure(self):
        self.set_deletion_admin()
        item, document = self.archived_charge()
        identity = item.id
        path = self.invoice_document.resolve_invoice_document_path(item.document_filename)
        with patch.object(self.deletion, "WorkflowNotification", side_effect=RuntimeError("outbox unavailable")):
            with self.assertRaises(RuntimeError):
                self.client.post(f"/admin/invoices/{identity}/delete")
        self.db.session.rollback()
        self.assertIsNotNone(self.db.session.get(self.models.Invoice, identity))
        self.assertTrue(path.is_file())
        self.assertEqual(document.status, "archived")
        self.assertEqual(self.models.WorkflowNotification.query.filter_by(kind="external_charge_deleted").count(), 0)

    def test_admin_address_validation_and_partial_settings_forms_keep_the_saved_address(self):
        self.set_deletion_admin()
        definition = self.settings.SettingKeys.EXTERNAL_CHARGE_DELETION_ADMIN_EMAIL
        for value in ("invalid", "admin@example.invalid, other@example.invalid", "Name <admin@example.invalid>", "admin@example.invalid\nBcc: other@example.invalid"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    self.settings.settings.set(definition, value)
        self.settings.settings.set_from_form(definition, None)
        self.db.session.commit()
        self.assertEqual(self.settings.settings.get(definition), "administrator@example.invalid")

    def test_deletion_notice_obeys_global_debug_and_mailgun_after_record_deletion(self):
        self.set_deletion_admin()
        item, document = self.archived_charge()
        self.client.post(f"/admin/invoices/{item.id}/delete")
        for definition, value in (
            (self.settings.SettingKeys.SMTP_HOST, ""),
            (self.settings.SettingKeys.SMTP_DEBUG_RECIPIENT, "debug@example.invalid"),
            (self.settings.SettingKeys.MAIL_PROVIDER, "mailgun"),
            (self.settings.SettingKeys.MAILGUN_DOMAIN, "mg.example.invalid"),
            (self.settings.SettingKeys.MAILGUN_API_KEY, "test-domain-key"),
        ):
            self.settings.settings.set(definition, value)
        self.db.session.commit()
        specification = importlib.util.spec_from_file_location(self.package_name + ".deletion_mail_integration", self.root / "app/mail_service.py")
        mail = importlib.util.module_from_spec(specification)
        specification.loader.exec_module(mail)
        response = Mock(status_code=200)
        response.json.return_value = {"id": "<queued@example.invalid>"}
        with patch.object(self.workflow, "send_email", mail.send_email), patch.object(mail.requests, "post", return_value=response) as http, patch.object(mail.smtplib, "SMTP") as smtp:
            self.assertEqual(self.workflow.process_workflow_notification_batch(limit=1), 1)
        smtp.assert_not_called()
        self.assertEqual(http.call_args.kwargs["data"], [("to", "debug@example.invalid")])
        message = BytesParser(policy=policy.default).parsebytes(http.call_args.kwargs["files"]["message"][1])
        self.assertTrue(str(message["Subject"]).startswith("[DEBUG]"))
        self.assertIn("DMS-123456", message.get_body(preferencelist=("plain",)).get_content())
        self.assertEqual(self.deletion_notice().state, "sent")

    def test_notice_is_not_persisted_if_deletion_fails_after_outbox_insertion(self):
        self.set_deletion_admin()
        item, document = self.archived_charge()
        identity = item.id
        path = self.invoice_document.resolve_invoice_document_path(item.document_filename)
        with patch.object(self.deletion, "audit", side_effect=RuntimeError("audit unavailable")):
            with self.assertRaises(RuntimeError):
                self.client.post(f"/admin/invoices/{identity}/delete")
        self.db.session.rollback()
        self.assertIsNotNone(self.db.session.get(self.models.Invoice, identity))
        self.assertTrue(path.is_file())
        self.assertEqual(self.models.WorkflowNotification.query.filter_by(kind="external_charge_deleted").count(), 0)

    def test_deletion_notice_can_retry_a_confirmed_transport_rejection_after_record_deletion(self):
        self.set_deletion_admin()
        item, document = self.archived_charge()
        self.client.post(f"/admin/invoices/{item.id}/delete")
        notice = self.deletion_notice()
        error = RuntimeError("Die E-Mail wurde abgelehnt.")
        error.__cause__ = ValueError("rejected")
        self.mail.side_effect = error
        self.assertEqual(self.workflow.process_workflow_notification_batch(limit=1), 1)
        self.assertEqual(notice.state, "failed")
        self.mail.side_effect = None
        notice.available_at = self.models.utc_now()
        self.db.session.commit()
        self.assertEqual(self.workflow.process_workflow_notification_batch(limit=1), 1)
        self.assertEqual(notice.state, "sent")
        self.assertEqual(self.mail.call_count, 2)
