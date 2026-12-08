from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from uuid import uuid4
from zoneinfo import ZoneInfo

from flask import current_app
from markupsafe import Markup, escape
from pypdf import PdfReader, PdfWriter
from weasyprint import HTML, default_url_fetcher

from .document_previews import address_lines, invoice_preview_context, render_document_preview
from .invoice_document import InvoiceDocumentError, _format_date, _format_money, _apply_stationery, _stationery_path, resolve_invoice_document_path
from .models import utc_now
from .pdf_sections import add_duplex_separator
from .invoice_cover_letter_layout import render_cover_letter_html
from .settings import SettingKeys, settings, validate_cover_letter_text
from .stationery_layout import company_page_layout, page_stylesheets


SIGNATURE_ANCHOR = Markup('<span style="color: #fff !important; white-space: nowrap">{sig}</span>')


def letter_date():
    return utc_now().astimezone(ZoneInfo("Europe/Berlin")).date()


def cover_letter_values(invoice):
    if invoice.is_external_charge and not invoice.tenant_billing_reference:
        purpose = str(invoice.external_charge.purpose or "").replace("{", "{{").replace("}", "}}")
        return {
            "title": invoice.cover_letter_title if invoice.cover_letter_title is not None else "Weiterbelastung zur Rechnung {invoice_number}",
            "text": invoice.cover_letter_text if invoice.cover_letter_text is not None else (
                "Guten Tag {recipient_name},\n\n" + purpose + "\n\n"
                "Die Kosten der beigefügten Fremdrechnung {invoice_number} belasten wir Ihnen mit {amount} {currency} weiter.\n\n"
                "{payment_terms}\n\nMit freundlichen Grüßen\n{sig}"
            ),
            "saved": invoice.cover_letter_title is not None,
        }
    return {
        "title": invoice.cover_letter_title if invoice.cover_letter_title is not None else settings.get(SettingKeys.INVOICE_COVER_LETTER_TITLE),
        "text": invoice.cover_letter_text if invoice.cover_letter_text is not None else settings.get(SettingKeys.INVOICE_COVER_LETTER_TEXT),
        "saved": invoice.cover_letter_title is not None,
    }


def cover_letter_context(invoice, title, text, *, preview=None):
    title = validate_cover_letter_text(title, title=True)
    text = validate_cover_letter_text(text)
    if invoice.is_external_charge:
        from .invoice_payments import invoice_payment_context

        values = {"invoice_date_formatted": _format_date(invoice.invoice_date),
                  "due_date_formatted": _format_date(invoice.due_date),
                  "total_gross_formatted": _format_money(invoice.total_gross),
                  **invoice_payment_context(invoice)}
    else:
        values = invoice_preview_context(invoice)
    creator = invoice.responsible_user or invoice.created_by
    contact = {
        "name": creator.display_name if creator else "",
        "email": creator.email if creator else invoice.seller_email or invoice.company_code.seller_email or "",
        "phone": (creator.phone if creator else None) or invoice.seller_phone or invoice.company_code.seller_phone or "",
    }
    fields = {
        "invoice_number": invoice.reference_number or f"Entwurf {invoice.id}",
        "invoice_date": values["invoice_date_formatted"],
        "contract_number": invoice.billing_contract_number or "",
        "recipient_name": invoice.recipient_name or "",
        "amount": _format_money(invoice.total_gross) if invoice.is_external_charge else values["total_gross_formatted"], "currency": invoice.currency_code or "EUR",
        "due_date": values["due_date_formatted"], "payment_terms": values["payment_terms_text"],
        "seller_name": invoice.seller_name or invoice.company_code.seller_name or invoice.company_code.name or "",
        "caseworker_name": contact["name"], "caseworker_email": contact["email"], "caseworker_phone": contact["phone"],
    }
    return {
        **fields,
        "title": title.format_map(fields),
        "text": escape(str(text)).format_map({**fields, "sig": SIGNATURE_ANCHOR}),
        "recipient_address": "\n".join(address_lines(invoice)),
        **{field: getattr(invoice, field, None) or "" for field in (
            "recipient_name_addition", "recipient_street", "recipient_postal_code", "recipient_town", "recipient_country_code",
        )},
        "sender_line": " · ".join(address_lines(invoice, "seller") or address_lines(invoice.company_code, "seller")),
        "letter_date": (invoice.cover_letter_date or letter_date()).strftime("%d.%m.%Y"),
        "preview": invoice.status == "draft" if preview is None else preview,
    }


def cover_letter_stationery(company):
    filename = company.cover_letter_stationery_filename
    if not filename:
        if company.stationery_filename:
            return _stationery_path(SimpleNamespace(company_code=company))
        return None
    root = (Path(current_app.instance_path) / "invoice_stationery").resolve()
    path = (root / filename).resolve()
    if path.parent != root or not path.is_file():
        raise ValueError("Der hinterlegte Briefbogen für das Anschreiben ist nicht verfügbar.")
    return path


def cover_letter_url_fetcher(url):
    if not url.casefold().startswith("data:"):
        raise ValueError("Grafiken und Schriften im Anschreiben-Layout müssen als Daten-URL eingebunden sein.")
    return default_url_fetcher(url)


def render_cover_letter_content_pdf(context, *, layout=None, page_layout=None):
    layout = settings.get(SettingKeys.INVOICE_COVER_LETTER_LAYOUT) if layout is None else layout
    return HTML(
        string=render_cover_letter_html(context, layout),
        url_fetcher=cover_letter_url_fetcher,
    ).write_pdf(stylesheets=page_stylesheets(page_layout))


def render_letter_pdf(context, company, *, layout=None):
    content = render_cover_letter_content_pdf(context, layout=layout, page_layout=company_page_layout(company, "cover_letter_stationery"))
    background = cover_letter_stationery(company)
    if background is not None:
        with TemporaryDirectory() as directory:
            source, target = Path(directory) / "letter.pdf", Path(directory) / "result.pdf"
            source.write_bytes(content)
            _apply_stationery(source, target, background)
            content = target.read_bytes()
    return content


def render_cover_letter(invoice, title, text, *, layout=None, preview=None):
    return render_letter_pdf(cover_letter_context(invoice, title, text, preview=preview), invoice.company_code, layout=layout)


def prepend_cover_letter(invoice, data, *, title=None, text=None, preview=None):
    if invoice.tenant_billing_reference or (title is None and invoice.cover_letter_title is None):
        return data
    values = cover_letter_values(invoice)
    letter = render_cover_letter(
        invoice, values["title"] if title is None else title,
        values["text"] if text is None else text, preview=preview,
    )
    return prepend_letter_pdf(data, letter)


def prepend_letter_pdf(data, letter):
    writer = PdfWriter(clone_from=PdfReader(BytesIO(data)))
    letter_reader = PdfReader(BytesIO(letter))
    for index, page in enumerate(letter_reader.pages):
        writer.insert_page(page, index)
    add_duplex_separator(writer, len(letter_reader.pages))
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


def invoice_correspondence_pdf(invoice, *, title=None, text=None):
    if invoice.status == "draft":
        data = render_document_preview("invoice", invoice)
    else:
        from .invoice_delivery import final_invoice_pdf
        data = final_invoice_pdf(invoice)
    return prepend_cover_letter(invoice, data, title=title, text=text)


def store_delivery_correspondence(invoice, *, content=None):
    if content is None:
        if invoice.tenant_billing_reference or invoice.cover_letter_title is None:
            return {}
        content = invoice_correspondence_pdf(invoice)
    path = Path(current_app.instance_path) / "invoice_documents" / "correspondence" / f"{invoice.id}-{uuid4().hex}.pdf"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return {"correspondence_filename": str(path.relative_to(current_app.instance_path)), "correspondence_sha256": sha256(content).hexdigest()}


def delivery_correspondence_pdf(invoice, payload):
    from .invoice_delivery import final_invoice_pdf
    original = final_invoice_pdf(invoice)
    filename = payload.get("correspondence_filename")
    if not filename or (invoice.tenant_billing_reference and not (payload.get("complete_invoice") or payload.get("automatic_copy"))):
        return original
    try:
        content = resolve_invoice_document_path(filename).read_bytes()
    except (InvoiceDocumentError, OSError) as exc:
        raise ValueError("Die zum Versand vorgemerkte PDF mit Anschreiben ist nicht verfügbar.") from exc
    if sha256(content).hexdigest() != payload.get("correspondence_sha256"):
        raise ValueError("Die zum Versand vorgemerkte PDF mit Anschreiben wurde verändert.")
    return content
