from datetime import date, timedelta
from io import BytesIO
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
import unittest

from flask import template_rendered
from pypdf import PdfReader
from weasyprint import HTML
from alembic.migration import MigrationContext
from alembic.operations import Operations
import sqlalchemy as sa
from sqlalchemy.dialects import mysql

from app.extensions import db
from app.models import CraftActivity, Invoice, TicketAiAssignmentRule, TicketAiJob, TicketMirror, WowiCompanyCode, utc_now
from app.settings import SettingKeys, settings
from app.ticket_ai_service import claim_ticket_ai
from app.safety_inspection_document import document_context
from app.invoice_delivery import completion_package
from app.invoice_correspondence import cover_letter_context, cover_letter_values
import test_mobile_map_points_priority as mobile_fixtures
import test_commission_followup as duplicate_fixtures


class BackendWorkflowTests(unittest.TestCase):
    setUp = mobile_fixtures.MobileMapPointsPriorityTests.setUp
    login = mobile_fixtures.MobileMapPointsPriorityTests.login
    logo = mobile_fixtures.MobileMapPointsPriorityTests.logo

    def company(self, **changes):
        item = WowiCompanyCode(erp_id=50, code="50", name="Beispiel eG", seller_name="Beispiel eG",
                               seller_street="Musterstraße 1", seller_postal_code="44532", seller_town="Lünen",
                               seller_iban="DE89370400440532013000", **changes)
        db.session.add(item)
        db.session.commit()
        return item

    def capture(self, path):
        contexts = []
        def capture_template(sender, template, context, **extra):
            contexts.append(context)
        with template_rendered.connected_to(capture_template, self.app):
            response = self.client.get(path)
        self.assertEqual(response.status_code, 200, response.data[:600])
        return contexts[-1]

    def test_ticket_filters_restore_for_the_user_and_reset_without_persisting_the_page(self):
        self.capture("/admin/tickets?owner=all&state=all&q=Termin&page=3")
        db.session.expire_all()
        new_client = self.app.test_client()
        with new_client.session_transaction() as session:
            session["_user_id"] = str(self.admin.id)
            session["_fresh"] = True
        self.client = new_client
        restored = self.capture("/admin/tickets")
        self.assertEqual(restored["search_text"], "Termin")
        self.assertEqual(restored["selected_owners"], ["all"])
        self.assertEqual(restored["selected_state"], "all")
        self.assertNotIn("page", self.admin.web_list_preferences["tickets"]["filters"])
        self.worker.is_foreman = True
        db.session.commit()
        self.login(self.worker)
        other = self.capture("/admin/tickets")
        self.assertEqual(other["search_text"], "")
        self.assertEqual(other["selected_owners"], ["mine"])
        self.login(self.admin)
        cleared = self.capture("/admin/tickets?reset=1")
        self.assertEqual(cleared["search_text"], "")
        self.assertEqual(cleared["selected_state"], "open")

    def test_invoice_filters_and_column_search_are_persistent_and_user_scoped(self):
        initial = self.capture("/admin/invoices?creator=mine&responsible=all&status=sent")
        state = {"time": 123, "start": 50, "length": 50, "search": {"search": "Schlüssel"}, "columns": [{"search": {"search": "Firma"}}]}
        response = self.client.post("/admin/invoices/table-state", json={"state": state, "version": initial["table_version"]})
        self.assertEqual(response.status_code, 200)
        db.session.expire_all()
        restored = self.capture("/admin/invoices")
        self.assertEqual((restored["creator_filter"], restored["responsible_filter"], restored["status_filter"]), ("mine", "all", "sent"))
        self.assertEqual(restored["table_state"], state)
        changed = self.capture("/admin/invoices?creator=all&responsible=all&status=sent")
        self.assertEqual(changed["table_state"], {**state, "start": 0})
        self.assertEqual(self.client.post("/admin/invoices/table-state", json={"state": state, "version": initial["table_version"]}).status_code, 409)
        self.worker.can_manage_invoices = True
        db.session.commit()
        self.login(self.worker)
        other = self.capture("/admin/invoices")
        self.assertIsNone(other["table_state"])
        self.assertEqual(other["responsible_filter"], "mine")
        self.login(self.other)
        self.assertEqual(self.client.post("/admin/invoices/table-state", json={"state": state}).status_code, 403)
        self.login(self.admin)
        self.assertEqual(self.client.post("/admin/invoices/table-state", json=[]).status_code, 400)
        self.assertEqual(self.client.post("/admin/invoices/table-state", json={"state": {"value": "x" * 65000}}).status_code, 400)
        cleared = self.capture("/admin/invoices?reset=1")
        self.assertIsNone(cleared["table_state"])
        self.assertEqual(cleared["status_filter"], "active")
        self.assertEqual(self.client.post("/admin/invoices/table-state", json={"state": state}).status_code, 409)
        self.assertIsNone(self.capture("/admin/invoices")["table_state"])
        self.assertEqual(self.client.post("/admin/invoices/table-state", json={"state": state, "version": cleared["table_version"]}).status_code, 200)

    def test_rule_edits_allow_an_explicit_worker_without_an_automatic_craft_mapping(self):
        craft = CraftActivity(erp_id=500, name="Installation", active=True, app_enabled=True)
        db.session.add(craft)
        db.session.commit()
        values = {"name": "Schlüssel", "condition_text": "Schlüssel fehlt", "target_user_id": self.worker.id,
                  "target_craft_activity_id": craft.id, "target_assignment_type": "internal",
                  "enforcement_mode": "force", "priority": "100", "active": "on"}
        response = self.client.post("/admin/ticket-settings/assignment-rules/save", data=values)
        self.assertEqual(response.status_code, 302)
        rule = TicketAiAssignmentRule.query.one()
        self.assertEqual(rule.target_user_id, self.worker.id)
        response = self.client.post("/admin/ticket-settings/assignment-rules/save", data={**values, "rule_id": rule.id, "name": "Schlüssel geändert"})
        self.assertEqual(response.status_code, 302)
        db.session.refresh(rule)
        self.assertEqual(rule.name, "Schlüssel geändert")
        self.worker.is_active_flag = False
        db.session.commit()
        self.client.post("/admin/ticket-settings/assignment-rules/save", data={**values, "rule_id": rule.id, "name": "Ungültig"})
        db.session.refresh(rule)
        self.assertEqual(rule.name, "Schlüssel geändert")

    def test_regeneration_changes_only_one_ticket_and_prioritizes_its_manual_job(self):
        for key, value in ((SettingKeys.OPENAI_ENABLED, True), (SettingKeys.OPENAI_API_KEY, "test-key"), (SettingKeys.OPENAI_MODEL, "test-model"), (SettingKeys.TICKET_AI_PREFETCH_ENABLED, True)):
            settings.set(key, value)
        target = TicketMirror(erp_id=1001, source_signature="target", ai_state="ready", ai_title="Alter Vorschlag", ai_input_hash="old")
        other = TicketMirror(erp_id=1002, source_signature="other", ai_state="ready", ai_title="Unverändert", ai_input_hash="other-hash")
        automatic = TicketMirror(erp_id=1003, source_signature="automatic", ai_state="queued")
        db.session.add_all([target, other, automatic])
        db.session.flush()
        db.session.add(TicketAiJob(ticket_id=automatic.id, source_signature="automatic", automatic=True, available_at=utc_now() - timedelta(hours=1)))
        db.session.commit()
        response = self.client.post(f"/admin/tickets/{target.id}/regenerate")
        self.assertEqual(response.status_code, 302)
        db.session.refresh(other)
        self.assertEqual((other.ai_state, other.ai_title, other.ai_input_hash), ("ready", "Unverändert", "other-hash"))
        self.assertIsNone(db.session.get(TicketAiJob, other.id))
        claim = claim_ticket_ai()
        self.assertEqual(claim.ticket_id, target.id)
        self.assertIsNotNone(db.session.get(TicketAiJob, automatic.id))

    def free_recipient(self, company):
        return {"recipient_mode": "company", "company_code_id": company.id, "recipient_name": "Musterfirma GmbH",
                "recipient_street": "Firmenweg 8", "recipient_postal_code": "44534", "recipient_town": "Lünen",
                "recipient_country_code": "DE", "recipient_email": "firma@example.invalid"}

    def test_company_charge_has_a_free_address_and_a_complete_letter_package(self):
        company = self.company()
        values = self.free_recipient(company)
        response = self.client.post("/admin/invoices/recharges/new", data=values)
        self.assertEqual(response.status_code, 302)
        item = Invoice.query.one()
        self.assertIsNone(item.tenant_billing_reference)
        self.assertIsNone(item.recipient_person_erp_id)
        self.assertEqual(item.recipient_type, "business")
        source_pdf = HTML(string="<p>FREMDRECHNUNG 150,24</p>").write_pdf()
        response = self.client.post(f"/admin/invoices/recharges/{item.id}", data={**values,
            "revision": item.external_charge.revision, "supplier_name": "Lieferfirma", "invoice_number": "F-123",
            "invoice_date": "2026-12-01", "gross_amount": "150,24", "charge_amount": "50,00",
            "purpose": "Schlüssel {zusätzlich}", "pdf": (BytesIO(source_pdf), "original.pdf"), "action": "ready"})
        self.assertEqual(response.status_code, 302)
        db.session.refresh(item)
        self.assertEqual(item.status, "finalized")
        with self.assertRaisesRegex(ValueError, "Anschreiben"):
            completion_package(item, source_pdf)
        defaults = cover_letter_values(item)
        context = cover_letter_context(item, defaults["title"], defaults["text"])
        self.assertEqual(context["invoice_number"], "F-123")
        self.assertEqual(context["amount"], "50,00")
        response = self.client.post(f"/admin/invoices/{item.id}/abschluss", data={"title": defaults["title"], "text": defaults["text"]})
        self.assertEqual(response.status_code, 302)
        self.assertIn("/delivery/complete", response.location)
        package = completion_package(item, source_pdf)
        text = "\n".join(page.extract_text() for page in PdfReader(BytesIO(package)).pages)
        for expected in ("Musterfirma GmbH", "Firmenweg 8", "F-123", "50,00", "FREMDRECHNUNG 150,24"):
            self.assertIn(expected, text)
        self.assertEqual(company.invoice_counter, 0)
        self.assertIsNone(item.invoice_number)
        downloaded = self.client.post(f"/admin/invoices/{item.id}/delivery/complete", data={"mode": "print"})
        self.assertEqual(downloaded.status_code, 200, downloaded.data[:500])
        self.assertIn("Musterfirma GmbH", PdfReader(BytesIO(downloaded.data)).pages[0].extract_text())
        self.assertIsNotNone(item.completed_at)

    def test_free_company_recipient_requires_an_address_and_an_active_issuer(self):
        company = self.company(active=False)
        values = self.free_recipient(company)
        self.client.post("/admin/invoices/recharges/new", data=values)
        self.assertEqual(Invoice.query.count(), 0)
        company.active = True
        db.session.commit()
        self.client.post("/admin/invoices/recharges/new", data={**values, "recipient_name": ""})
        self.assertEqual(Invoice.query.count(), 0)

    def test_company_logo_is_validated_scoped_and_embedded_in_protocol_pdf(self):
        company = self.company()
        form = {"invoice_number_mask": "<year>-<counter>", "invoice_counter_digits": "5",
                "offer_number_mask": "<year>-ANG-<counter>", "offer_counter_digits": "5"}
        path = f"/admin/company-codes/{company.id}/invoicing"
        response = self.client.post(path, data={**form, "inspection_logo": (self.logo(), "logo.png")})
        self.assertEqual(response.status_code, 302)
        db.session.refresh(company)
        self.assertTrue(company.inspection_logo_data.startswith(b"\x89PNG"))
        version = company.inspection_logo_version
        self.assertEqual(self.client.get(f"/admin/company-codes/{company.id}/inspection-logo/{version}").status_code, 200)
        self.client.post(path, data={**form, "inspection_logo": (BytesIO(b"kein Bild"), "logo.png")})
        db.session.refresh(company)
        self.assertEqual(company.inspection_logo_version, version)
        today = date(2026, 12, 7)
        job = SimpleNamespace(results=[], company_code_erp_id=company.erp_id, template_version=SimpleNamespace(
            template=SimpleNamespace(name="Prüfung", legal_reference=""), version_number=1),
            group=SimpleNamespace(name="Technik"), playground_id=None, parent_job_id=None, object_level="building",
            period_start=today, period_end=today, due_from=today, due_to=today, completed_at=utc_now(),
            completed_by=self.admin, assigned_user=self.worker, department=None, public_id="LOGO-1",
            object_title="Haus 1", object_address="Hausweg 1", object_idnum="H-1", completed_note=None)
        context = document_context(job, 1, None)
        self.assertTrue(context["inspection_logo"].startswith("data:image/png;base64,"))
        html = self.app.jinja_env.get_template("admin/safety_inspection_protocol_pdf.html").render(**context)
        pdf = PdfReader(BytesIO(HTML(string=html).write_pdf()))
        self.assertGreater(len(list(pdf.pages[0].images)), 0)
        job.company_code_erp_id = 99999
        self.assertIsNone(document_context(job, 1, None)["inspection_logo"])
        self.client.post(path, data={**form, "remove_inspection_logo": "on"})
        db.session.refresh(company)
        self.assertIsNone(company.inspection_logo_data)
        self.login(self.worker)
        self.assertEqual(self.client.get(f"/admin/company-codes/{company.id}/inspection-logo/{version}").status_code, 403)


class DuplicateCommissionTests(unittest.TestCase):
    login = duplicate_fixtures.CommissionFollowupTests.login
    start_patch = duplicate_fixtures.CommissionFollowupTests.start_patch
    image = duplicate_fixtures.CommissionFollowupTests.image
    setUp = duplicate_fixtures.CommissionFollowupTests.setUp
    view = duplicate_fixtures.CommissionFollowupTests.view

    @classmethod
    def setUpClass(cls):
        duplicate_fixtures.CommissionFollowupTests.setUpClass.__func__(cls)

    def test_duplicates_copy_positions_without_resolving_or_reusing_the_source_process(self):
        self.source.local_status = "done"
        self.source.crafts_process_erp_id = 5050
        self.source.review_resolution = "acknowledged"
        self.source.review_resolved_at = self.models.utc_now()
        self.db.session.commit()
        response, context = self.view(f"/admin/commissions/new?duplicate_id={self.source.id}")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(context["duplicate_commission"])
        self.assertEqual(context["form_values"]["title"], self.source.title)
        self.assertEqual(context["form_values"]["crafts_process_id"], "")
        for _ in range(2):
            values = duplicate_fixtures.CommissionFollowupTests.form(self, source_mode="duplicate", crafts_process_id="5050")
            result = self.client.post("/admin/commissions/new", data=values)
            self.assertEqual(result.status_code, 302)
        copies = self.models.Commission.query.filter(self.models.Commission.id != self.source.id).all()
        self.assertEqual(len(copies), 2)
        for copy in copies:
            self.assertIsNone(copy.erp_id)
            self.assertIsNone(copy.reissued_from_commission_id)
            self.assertIsNone(copy.crafts_process_erp_id)
            self.assertTrue(copy.positions)
        self.assertEqual(self.source.local_status, "done")
        self.assertEqual(self.source.review_resolution, "acknowledged")
        self.assertEqual(self.models.AuditLog.query.filter_by(action="commission.duplicate").count(), 2)

    def test_deleted_sources_and_users_without_creation_rights_cannot_duplicate(self):
        self.source.deleted_at = self.models.utc_now()
        self.db.session.commit()
        self.assertEqual(self.client.get(f"/admin/commissions/new?duplicate_id={self.source.id}").status_code, 404)
        self.login(self.craftsman)
        self.assertEqual(self.client.get(f"/admin/commissions/new?duplicate_id={self.source.id}").status_code, 403)


class BackendWorkflowMigrationTests(unittest.TestCase):
    def test_existing_users_and_companies_survive_upgrade_and_downgrade(self):
        path = Path(__file__).resolve().parents[1] / "migrations/versions/e06ab8c2d435_backend_preferences_protocol_logo.py"
        spec = importlib.util.spec_from_file_location("backend_workflow_migration", path)
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        engine = sa.create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        with engine.begin() as connection:
            connection.execute(sa.text("CREATE TABLE user_account (id INTEGER PRIMARY KEY, display_name VARCHAR(255) NOT NULL)"))
            connection.execute(sa.text("CREATE TABLE wowi_company_code (id INTEGER PRIMARY KEY, code VARCHAR(40) NOT NULL)"))
            connection.execute(sa.text("INSERT INTO user_account VALUES (1, 'Verwaltung')"))
            connection.execute(sa.text("INSERT INTO wowi_company_code VALUES (1, '50')"))
            migration.op = Operations(MigrationContext.configure(connection))
            migration.upgrade()
            connection.execute(sa.text("UPDATE user_account SET web_list_preferences = :value"), {"value": json.dumps({"tickets": {"filters": {"owner": ["all"]}}})})
            connection.execute(sa.text("UPDATE wowi_company_code SET inspection_logo_data = :value, inspection_logo_version = 'logo'"), {"value": b"logo-bytes"})
            saved = connection.execute(sa.text("SELECT web_list_preferences FROM user_account")).scalar_one()
            self.assertEqual(json.loads(saved)["tickets"]["filters"]["owner"], ["all"])
            self.assertEqual(connection.execute(sa.text("SELECT inspection_logo_data FROM wowi_company_code")).scalar_one(), b"logo-bytes")
            migration.downgrade()
            self.assertEqual(connection.execute(sa.text("SELECT display_name FROM user_account")).scalar_one(), "Verwaltung")
            self.assertEqual(connection.execute(sa.text("SELECT code FROM wowi_company_code")).scalar_one(), "50")
        self.assertIn("MEDIUMBLOB", str(sa.schema.CreateColumn(WowiCompanyCode.__table__.c.inspection_logo_data).compile(dialect=mysql.dialect())))
