from datetime import date
from decimal import Decimal
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from flask import Flask
from pypdf import PdfWriter

from app.dms_client import CloudDmsClient, DmsError
from app.dms_service import invoice_version_target
from app.extensions import db
from app.external_charges import imported_values
from app.invoice_document import register_invoice_archive_pdf
from app.models import DmsProfile, ExternalCharge, Invoice, User, WowiCompanyCode
from app.settings import SettingKeys, settings


class ExternalChargeDmsTests(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.app = Flask("app", instance_path=directory.name)
        self.app.config["SQLALCHEMY_DATABASE_URI"] = "sqlite://"
        db.init_app(self.app)
        context = self.app.app_context()
        context.push()
        self.addCleanup(context.pop)
        self.addCleanup(db.session.remove)
        db.create_all()
        output = BytesIO()
        writer = PdfWriter()
        writer.add_blank_page(width=595, height=842)
        writer.write(output)
        self.pdf = output.getvalue()

    def client(self):
        client = CloudDmsClient.__new__(CloudDmsClient)
        client._rest_adapter = Mock()
        client._rest_adapter.root = "https://dms.example.invalid/"
        client._rest_adapter.url = "https://dms.example.invalid/dms/r/repository/"
        client._rest_adapter.request.return_value.content = self.pdf
        client._document_details = Mock(return_value={
            "id": "JI00566366", "category": "unrelated-category",
            "_links": {"mainblobcontent": {"href": "/dms/r/repository/o2/JI00566366/content"}},
        })
        return client

    def test_import_loads_pdf_from_any_category_even_without_properties(self):
        client = self.client()
        content, values = client.import_invoice_source("JI00566366")
        self.assertEqual(content, self.pdf)
        self.assertEqual(values, {})
        client._rest_adapter.request.assert_called_once_with("GET", "https://dms.example.invalid/dms/r/repository/o2/JI00566366/content")
        self.assertEqual(imported_values(values), {})

    def test_import_accepts_single_values_and_numeric_gross_but_ignores_ambiguous_values(self):
        client = self.client()
        client._document_details.return_value["sourceProperties"] = [
            {"key": "supplier", "values": [{"value": "Putzier"}]},
            {"key": "gross", "value": 150.24},
            {"key": "number", "value": "RE306039"},
            {"key": "date", "values": ["01.12.2026"]},
            {"key": "service", "values": ["a", "b"]},
        ]
        settings.set(SettingKeys.DMS_RECHARGE_IMPORT_FIELDS, {
            "supplier_name": "supplier", "gross_amount": "gross", "invoice_number": "number",
            "invoice_date": "date", "service_date": "service",
        })
        _, properties = client.import_invoice_source("JI00566366")
        self.assertEqual(imported_values(properties), {
            "supplier_name": "Putzier", "gross_amount": Decimal("150.24"),
            "invoice_number": "RE306039", "invoice_date": date(2026, 12, 1),
        })

    def test_import_rejects_other_document_links_invalid_pdf_and_excessive_size(self):
        client = self.client()
        client._document_details.return_value["_links"]["mainblobcontent"]["href"] = "/dms/r/repository/o2/OTHER/content"
        with self.assertRaises(DmsError):
            client.import_invoice_source("JI00566366")
        client = self.client()
        client._rest_adapter.request.return_value.content = b"Not a PDF"
        with self.assertRaises(ValueError):
            client.import_invoice_source("JI00566366")
        client = self.client()
        with patch("app.invoice_attachments.MAX_INVOICE_ATTACHMENT_BYTES", 10), self.assertRaises(DmsError):
            client.import_invoice_source("JI00566366")

    def test_outgoing_archive_is_separate_from_imported_source_and_uses_foreign_reference(self):
        user = User(email="caseworker@example.invalid", display_name="Sachbearbeitung", can_manage_invoices=True)
        company = WowiCompanyCode(erp_id=2, code="02", name="Test eG")
        invoice = Invoice(
            company_code=company, company_code_erp_id=2, company_code_code="02", created_by=user, responsible_user=user,
            invoice_kind="external_charge", status="finalized", invoice_date=date(2026, 12, 1),
            document_filename="invoice_documents/external/source.pdf", document_sha256=sha256(self.pdf).hexdigest(),
            total_gross=50, external_charge=ExternalCharge(supplier_name="Putzier", invoice_number="RE306039", gross_amount=150.24,
                                                        source_dms_id="JI00566366"),
        )
        db.session.add(invoice)
        db.session.commit()
        settings.set(SettingKeys.DMS_ENABLED, True)
        settings.set(SettingKeys.DMS_HOSTNAME, "dms.example.invalid")
        settings.set(SettingKeys.DMS_API_KEY, "test-key")
        settings.set(SettingKeys.DMS_REPOSITORY, "repository")
        schema = {"id": "letters", "name": "Mieteranschreiben", "fields": []}
        settings.set(SettingKeys.DMS_METADATA, {"hostname": "dms.example.invalid", "repository_id": "repository", "categories": {"letters": schema}})
        db.session.add(DmsProfile(document_type="external_charge", category_id="letters", key_property_id="", mappings={}))
        first = register_invoice_archive_pdf(invoice, self.pdf)
        db.session.flush()
        self.assertEqual(first.document_type, "external_charge")
        self.assertEqual(first.invoice_version, 1)
        self.assertEqual(first.context["invoice_number"], "RE306039")
        self.assertEqual(first.context["total_gross"], "50.00")
        self.assertEqual(first.status, "pending")
        self.assertIsNone(first.dms_document_id)
        self.assertIsNone(invoice_version_target(first))
        first.status, first.dms_document_id = "archived", "OUTGOING-1"
        second = register_invoice_archive_pdf(invoice, self.pdf + b"\n")
        db.session.flush()
        self.assertEqual(invoice_version_target(second)[0], "OUTGOING-1")
        self.assertEqual(invoice.external_charge.source_dms_id, "JI00566366")
        self.assertIsNone(invoice.invoice_number)
        self.assertEqual(company.invoice_counter, 0)
        db.session.rollback()
        self.assertFalse(Path(self.app.instance_path, first.storage_name).exists())
