import re
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from pathlib import Path
from urllib.parse import quote
from uuid import uuid4

from flask import (
    Blueprint,
    abort,
    current_app,
    flash,
    redirect,
    render_template,
    request,
    send_file,
    url_for,
)
from flask_login import current_user
from sqlalchemy import or_
from werkzeug.utils import secure_filename

from .audit import audit
from .auth import admin_required, invoice_required
from .dms_client import CloudDmsClient, DmsError, display_name
from .extensions import db
from .invoice_attachments import (
    MAX_INVOICE_ATTACHMENT_BYTES,
    remove_invoice_attachment_files,
    validate_invoice_attachment,
)
from .invoice_document import resolve_invoice_document_path
from .models import ExternalCharge, Invoice, InvoiceKind, InvoiceRecipientType, User, WowiCompanyCode, utc_now
from .settings import SettingKeys, settings
from .tenant_billing import (
    agreement_company_code,
    apply_contract_recipient,
    apply_tenant_billing,
    choose_contract_recipient,
    contract_recipients,
    tenant_billing_agreement,
)
from .wowiport import WowiportService

external_charges_bp = Blueprint("external_charges", __name__)
IMPORT_FIELDS = {
    "supplier_name": "Rechnungssteller", "invoice_number": "Fremdrechnungsnummer",
    "invoice_date": "Rechnungsdatum", "gross_amount": "Bruttobetrag der Fremdrechnung",
    "service_date": "Leistungsdatum",
}


@external_charges_bp.after_request
def prevent_caching(response):
    response.headers["Cache-Control"] = "private, no-store, max-age=0"
    return response


def parse_amount(value):
    value = str(value or "").strip().replace(" ", "").replace("\u00a0", "")
    if not value:
        return None
    if "," in value:
        value = value.replace(".", "").replace(",", ".")
    elif re.fullmatch(r"[0-9]{1,3}(?:\.[0-9]{3})+", value):
        value = value.replace(".", "")
    try:
        amount = Decimal(value)
        if not amount.is_finite() or amount <= 0 or amount >= Decimal(1000000000000) or amount != amount.quantize(Decimal("0.01")):
            raise ValueError
        return amount.quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError("Bitte einen positiven Betrag mit höchstens zwei Nachkommastellen angeben.") from exc


def parse_date(value):
    if not value:
        return None
    value = str(value).strip()
    if re.fullmatch(r"\d{2}\.\d{2}\.\d{4}", value):
        day, month, year = value.split(".")
        return date(int(year), int(month), int(day))
    return date.fromisoformat(value[:10])


def imported_values(properties):
    mapping = settings.get(SettingKeys.DMS_RECHARGE_IMPORT_FIELDS) or {}
    result = {}
    for field in IMPORT_FIELDS:
        value = properties.get(mapping.get(field))
        if value is None or value == "" or isinstance(value, (list, dict, bool)):
            continue
        try:
            if field in {"invoice_date", "service_date"}:
                value = parse_date(value)
            elif field == "gross_amount":
                value = parse_amount(value)
            else:
                value = str(value).strip()
                if len(value) > (160 if field == "invoice_number" else 255):
                    continue
        except (ValueError, TypeError, OverflowError):
            continue
        result[field] = value
    return result


def source_url(source):
    if not source.source_dms_id or not source.source_hostname or not source.source_repository:
        return None
    return f"https://{source.source_hostname}/dms/r/{quote(source.source_repository, safe='')}/o2m/{quote(source.source_dms_id, safe='')}"


def store_source(invoice, content, filename):
    validate_invoice_attachment(content)
    path = Path(current_app.instance_path) / "invoice_documents" / "external" / f"{uuid4().hex}.pdf"
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        path.write_bytes(content)
    except OSError:
        path.unlink(missing_ok=True)
        raise
    invoice.document_filename = str(path.relative_to(current_app.instance_path))
    invoice.document_sha256 = sha256(content).hexdigest()
    invoice.external_charge.original_filename = secure_filename(filename)[:255] or "Fremdrechnung.pdf"
    return path


def new_charge(agreement, recipient):
    company = agreement_company_code(agreement)
    invoice = Invoice(
        company_code=company, company_code_erp_id=company.erp_id, company_code_code=company.code,
        created_by=current_user, responsible_user=current_user, invoice_kind=InvoiceKind.EXTERNAL_CHARGE.value,
        document_type=InvoiceKind.EXTERNAL_CHARGE.value, external_charge=ExternalCharge(),
        seller_name=company.seller_name or company.name,
    )
    with db.session.no_autoflush:
        apply_tenant_billing(invoice, agreement, company, recipient)
        apply_contract_recipient(invoice, agreement, recipient)
    invoice.tenant_billing_reference = {**invoice.tenant_billing_reference, "self_billing": True}
    db.session.add(invoice)
    return invoice


def save_free_recipient(invoice, values):
    from .invoice_delivery import invoice_recipient_email

    for field, maximum in (("name", 255), ("name_addition", 255), ("street", 255), ("postal_code", 20), ("town", 120)):
        text = values.get("recipient_" + field, "").strip()
        if len(text) > maximum or any(ord(character) < 32 for character in text):
            raise ValueError("Die Empfängeranschrift ist zu lang oder enthält ungültige Zeichen.")
        if field in {"name", "street", "postal_code", "town"} and not text:
            raise ValueError("Bitte Firma beziehungsweise Empfänger, Straße, Postleitzahl und Ort vollständig angeben.")
        setattr(invoice, "recipient_" + field, text or None)
    country = values.get("recipient_country_code", "DE").strip().upper()
    if not re.fullmatch(r"[A-Z]{2}", country):
        raise ValueError("Bitte einen zweistelligen Ländercode angeben.")
    invoice.recipient_country_code = country
    email = values.get("recipient_email", "").strip()
    invoice.recipient_email = invoice_recipient_email(email) if email else None
    invoice.recipient_type = InvoiceRecipientType.BUSINESS.value


def new_company_charge(company, values):
    invoice = Invoice(
        company_code=company, company_code_erp_id=company.erp_id, company_code_code=company.code,
        created_by=current_user, responsible_user=current_user, invoice_kind=InvoiceKind.EXTERNAL_CHARGE.value,
        document_type=InvoiceKind.EXTERNAL_CHARGE.value, external_charge=ExternalCharge(),
    )
    for field in ("seller_name", "seller_street", "seller_postal_code", "seller_town", "seller_country_code", "seller_email", "seller_phone", "seller_vat_id", "seller_iban", "seller_bic"):
        setattr(invoice, field, getattr(company, field))
    invoice.seller_name = company.seller_name or company.name
    save_free_recipient(invoice, values)
    db.session.add(invoice)
    return invoice


def charge_item(invoice_id, *, lock=False):
    invoice = db.get_or_404(Invoice, invoice_id, populate_existing=lock, with_for_update=lock)
    if not invoice.is_external_charge or invoice.external_charge is None:
        abort(404)
    return invoice


def validate_charge(invoice):
    source = invoice.external_charge
    if not all((source.supplier_name, source.invoice_number, invoice.invoice_date, source.gross_amount, source.purpose, invoice.total_gross)):
        raise ValueError("Bitte Rechnungssteller, Rechnungsnummer, Rechnungsdatum, Originalbetrag, Belastungsbetrag und Anlass ergänzen.")
    if invoice.total_gross > source.gross_amount:
        raise ValueError("Der Belastungsbetrag darf den Gesamtbetrag der Fremdrechnung nicht überschreiten.")
    if not invoice.document_filename:
        raise ValueError("Bitte die Fremdrechnung als PDF hochladen oder aus dem DMS übernehmen.")
    from .invoice_delivery import final_invoice_pdf

    final_invoice_pdf(invoice)


@external_charges_bp.route("/admin/invoices/recharges/new", methods=["GET", "POST"])
@invoice_required
def create():
    from .object_directory import search_invoice_contracts

    recipient_mode = request.values.get("recipient_mode", "tenant")
    if recipient_mode not in {"tenant", "company"}:
        abort(400)
    company_choices = WowiCompanyCode.query.filter_by(active=True).order_by(WowiCompanyCode.code).all()
    search = request.args.get("q", "").strip()[:160]
    former = request.values.get("former_tenants") == "1"
    agreement_id = request.values.get("agreement_id", type=int)
    agreement = None
    company = None
    recipients = []
    results = []
    try:
        if agreement_id and recipient_mode == "tenant":
            agreement = tenant_billing_agreement(agreement_id, allow_former=former)
            company = agreement_company_code(agreement)
            recipients = contract_recipients(WowiportService(), agreement_id)
        if request.method == "POST":
            if recipient_mode == "company":
                company = next((choice for choice in company_choices if choice.id == request.form.get("company_code_id", type=int)), None)
                if company is None:
                    raise ValueError("Bitte ein verfügbares ausstellendes Buchwerk auswählen.")
                item = new_company_charge(company, request.form)
            else:
                if agreement is None:
                    raise ValueError("Bitte einen Mietvertrag auswählen.")
                recipient = choose_contract_recipient(recipients, request.form.get("person_id", type=int))
                item = new_charge(agreement, recipient)
            db.session.flush()
            audit("external_charge.create", "invoice", item.id)
            db.session.commit()
            return redirect(url_for("external_charges.edit", invoice_id=item.id))
        if len(search) >= 2:
            companies = [company.erp_id for company in WowiCompanyCode.query.filter_by(active=True).all()]
            results = search_invoice_contracts(search, companies, former_tenants=former)
    except (ValueError, DmsError) as exc:
        db.session.rollback()
        flash(str(exc), "danger")
    return render_template("admin/external_charge_create.html", search=search, former=former, results=results,
                           agreement=agreement, recipients=recipients,
                           company=company, recipient_mode=recipient_mode, company_choices=company_choices, values=request.form.to_dict())


@external_charges_bp.route("/admin/invoices/recharges/<int:invoice_id>", methods=["GET", "POST"])
@invoice_required
def edit(invoice_id):
    item = charge_item(invoice_id, lock=request.method == "POST")
    source = item.external_charge
    new_path = None
    previous_path = None
    values = {}
    if request.method == "POST":
        try:
            if item.status != "draft":
                raise ValueError("Eine freigegebene Weiterbelastung kann nicht mehr geändert werden.")
            if request.form.get("revision", type=int) != source.revision:
                raise ValueError("Die Weiterbelastung wurde inzwischen geändert. Bitte die Seite neu laden.")
            action = request.form.get("action", "save")
            if action == "import":
                if item.document_filename:
                    raise ValueError("Die Rechnungsquelle ist bereits gespeichert. Legen Sie für einen anderen Beleg einen neuen Entwurf an.")
                document_id = request.form.get("source_dms_id", "").strip()
                if not document_id or len(document_id) > 255 or any(ord(char) < 32 for char in document_id):
                    raise ValueError("Bitte eine gültige DMS-Dokumentennummer angeben.")
                from .dms_service import connection

                hostname, api_key, repository = connection()
                client = CloudDmsClient(hostname, api_key, repository)
                try:
                    content, properties = client.import_invoice_source(document_id)
                finally:
                    client.close()
                new_path = store_source(item, content, f"{document_id}.pdf")
                source.source_dms_id, source.source_hostname, source.source_repository = document_id, hostname, repository
                source.source_properties = {key: properties[key] for key in (settings.get(SettingKeys.DMS_RECHARGE_IMPORT_FIELDS) or {}).values() if key in properties}
                for field, value in imported_values(properties).items():
                    target = item if field == "invoice_date" else source
                    if getattr(target, field) in (None, ""):
                        setattr(target, field, value)
                if not item.total_gross and source.gross_amount:
                    item.total_gross = source.gross_amount
            else:
                if not item.tenant_billing_reference:
                    save_free_recipient(item, request.form)
                for field, maximum in (("supplier_name", 255), ("invoice_number", 160), ("purpose", 4000)):
                    value = request.form.get(field, "").strip()
                    if len(value) > maximum:
                        raise ValueError("Eine Rechnungsangabe ist zu lang.")
                    setattr(source, field, value or None)
                source.gross_amount = parse_amount(request.form.get("gross_amount"))
                item.total_gross = parse_amount(request.form.get("charge_amount")) or Decimal(0)
                try:
                    item.invoice_date = parse_date(request.form.get("invoice_date"))
                    source.service_date = parse_date(request.form.get("service_date"))
                except ValueError as exc:
                    raise ValueError("Bitte ein gültiges Rechnungs- beziehungsweise Leistungsdatum angeben.") from exc
                upload = request.files.get("pdf")
                if upload and upload.filename:
                    if source.source_dms_id:
                        raise ValueError("Die aus dem DMS übernommene PDF kann nicht durch einen Upload ersetzt werden.")
                    if not upload.filename.lower().endswith(".pdf"):
                        raise ValueError("Bitte eine PDF-Datei auswählen.")
                    previous_path = resolve_invoice_document_path(item.document_filename) if item.document_filename else None
                    new_path = store_source(item, upload.stream.read(MAX_INVOICE_ATTACHMENT_BYTES + 1), upload.filename)
                if action == "ready":
                    if not item.tenant_billing_reference:
                        from .invoice_correspondence import letter_date
                        from .invoice_payments import freeze_invoice_payment_information

                        days = item.company_code.invoice_payment_terms_days
                        item.due_date = letter_date() + timedelta(days=14 if days is None else days)
                        freeze_invoice_payment_information(item)
                    validate_charge(item)
                    item.status = "finalized"
                    item.finalized_at = utc_now()
                    item.finalized_by_user_id = current_user.id
                item.tenant_charge_letter = None
            source.revision += 1
            audit("external_charge." + ("ready" if action == "ready" else "import" if action == "import" else "update"), "invoice", item.id)
            db.session.commit()
            if previous_path and new_path:
                remove_invoice_attachment_files([previous_path])
            new_path = None
            flash("Weiterbelastung für das Anschreiben freigegeben." if action == "ready" else "Rechnungsquelle übernommen. Bitte die Angaben prüfen und ergänzen." if action == "import" else "Entwurf gespeichert.", "success")
            return redirect(url_for("external_charges.edit", invoice_id=item.id))
        except (ValueError, DmsError) as exc:
            db.session.rollback()
            if new_path:
                new_path.unlink(missing_ok=True)
            values = request.form.to_dict()
            flash(str(exc), "danger")
        except Exception:
            db.session.rollback()
            if new_path:
                new_path.unlink(missing_ok=True)
            current_app.logger.exception("external_charge_save_failed invoice_id=%s", invoice_id)
            values = request.form.to_dict()
            flash("Die Weiterbelastung konnte nicht gespeichert werden. Bitte erneut versuchen.", "danger")
    from .dms_service import invoice_dms_url
    from .invoice_dms_dispatch import existing_dispatch

    related = []
    if source.source_dms_id or item.document_sha256:
        match = ExternalCharge.source_dms_id == source.source_dms_id if source.source_dms_id else Invoice.document_sha256 == item.document_sha256
        related = Invoice.query.join(ExternalCharge).filter(Invoice.id != item.id, Invoice.status != "canceled", match)
        if source.source_dms_id:
            related = related.filter(ExternalCharge.source_hostname == source.source_hostname, ExternalCharge.source_repository == source.source_repository)
        related = related.all()
    return render_template("admin/external_charge.html", item=item, source=source, values=values,
                           source_url=source_url(source), related=related, dms_dispatch=existing_dispatch(item.id),
                           invoice_dms_url=invoice_dms_url(item), responsibility_users=User.query.filter(
                               User.is_active_flag.is_(True), or_(User.is_admin.is_(True), User.can_manage_invoices.is_(True)),
                           ).order_by(User.display_name).all())


@external_charges_bp.get("/admin/invoices/recharges/<int:invoice_id>/source")
@invoice_required
def document(invoice_id):
    item = charge_item(invoice_id)
    if not item.document_filename:
        abort(404)
    path = resolve_invoice_document_path(item.document_filename)
    if not path.is_file() or sha256(path.read_bytes()).hexdigest() != item.document_sha256:
        abort(409, description="Die gespeicherte Fremdrechnung wurde verändert oder ist nicht verfügbar.")
    response = send_file(path, mimetype="application/pdf", download_name=item.external_charge.original_filename, conditional=False)
    response.headers["Cache-Control"] = "private, no-store"
    return response


@external_charges_bp.post("/admin/invoices/recharges/<int:invoice_id>/withdraw")
@invoice_required
def withdraw(invoice_id):
    from .invoice_delivery import pending_invoice_completion
    from .invoice_dms_dispatch import existing_dispatch

    item = charge_item(invoice_id, lock=True)
    if item.status != "finalized" or item.completed_at or pending_invoice_completion(item) or existing_dispatch(item.id, lock=True):
        abort(409)
    reason = request.form.get("reason", "").strip()
    if not reason or len(reason) > 4000:
        abort(400)
    from .dms_service import invoice_archive_documents

    jobs = invoice_archive_documents(item.id).with_for_update().all()
    if any(job.status in {"processing", "uncertain"} or job.upload_started and job.status != "archived" for job in jobs):
        abort(409)
    for job in jobs:
        if job.status != "archived":
            job.status = "cancelled"
    item.status, item.cancellation_reason = "canceled", reason
    item.canceled_at, item.canceled_by_user_id = utc_now(), current_user.id
    audit("external_charge.withdraw", "invoice", item.id, {"reason": reason})
    db.session.commit()
    return redirect(url_for("external_charges.edit", invoice_id=item.id))


@external_charges_bp.route("/admin/dms/recharge-import", methods=["GET", "POST"])
@admin_required
def import_settings():
    from .dms_service import repository_metadata

    metadata = repository_metadata()
    choices = {}
    for category in metadata.get("categories", {}).values():
        for field in category.get("fields", []):
            choices[field["id"]] = display_name(field.get("name", field["id"]))
    mapping = settings.get(SettingKeys.DMS_RECHARGE_IMPORT_FIELDS) or {}
    if request.method == "POST":
        mapping = {field: request.form.get(field, "").strip() for field in IMPORT_FIELDS}
        if any(value and value not in choices for value in mapping.values()):
            flash("Bitte verfügbare DMS-Eigenschaften auswählen und bei Bedarf die Metadaten aktualisieren.", "danger")
        else:
            settings.set(SettingKeys.DMS_RECHARGE_IMPORT_FIELDS, {key: value for key, value in mapping.items() if value})
            audit("external_charge.import_settings", "setting", None)
            db.session.commit()
            flash("DMS-Zuordnung für Weiterbelastungen gespeichert.", "success")
            return redirect(url_for("external_charges.import_settings"))
    return render_template("admin/external_charge_import_settings.html", mapping=mapping, fields=IMPORT_FIELDS, choices=choices)
