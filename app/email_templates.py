from __future__ import annotations

import json

from jinja2 import StrictUndefined, TemplateError, meta, nodes
from jinja2.sandbox import ImmutableSandboxedEnvironment

from .email_layout import DEFAULT_EMAIL_LAYOUT, render_email_html
from .models import AppSetting, SettingValueType
from .settings import SettingDefinition, SettingKeys, normalize_external_portal_name, settings


EMAIL_LAYOUT_TEMPLATE_KEY = "layout"


ORDER_FIELDS = "commission_number commission_title description damage_location address location tenant_name positions commission_url"

ORDER_DETAILS = """Auftrag: {{ commission_number }}
Titel: {{ commission_title }}
Beschreibung: {{ description }}
Schadensort: {{ damage_location }}
Adresse: {{ address or '-' }}
Lage: {{ location }}

Leistungspositionen:
{% for position in positions %}{{ loop.index }}. {{ position.text }} · Menge {{ position.units }}
{% else %}Keine Leistungspositionen vorhanden
{% endfor %}"""

GREETING = "Guten Tag{% if recipient_name %} {{ recipient_name }}{% endif %},\n\n"

APPOINTMENT_LINE = "{{ appointment.date }}, {% if appointment.custom %}Beginn {{ appointment.start }} Uhr{% else %}{{ appointment.start }} bis {{ appointment.end }} Uhr ({{ appointment.window_name }}){% endif %}"

APPOINTMENT_DETAILS = "Handwerker: {{ craftsman_name or 'Ihr Handwerker' }}{% if topic %}\nThema: {{ topic }}{% endif %}"

INVOICE_FIELDS = "invoice_number invoice_recipient_name contract_number recipient_name total_gross currency invoice_date due_date company_name sender_name sender_email sender_phone tenant_name tenant_address property_address tenant_company_name"

EMAIL_TEMPLATES = {
    "invoice_tenant_charge": {
        "label": "Rechnung: Versand per E-Mail",
        "fields": INVOICE_FIELDS,
        "subject": "Mieterbelastung - Rechnung {{ invoice_number }}",
        "body": GREETING + "anbei erhalten Sie die Rechnung {{ invoice_number }} zur Mieterbelastung.\n\nMieter: {{ tenant_name }}{% if contract_number %}\nVertrag: {{ contract_number }}{% endif %}\nRechnungsbetrag: {{ total_gross }} {{ currency }}\n\nBitte veranlassen Sie die weitere Bearbeitung.\n\nFreundliche Grüße\n{{ sender_name }}",
    },
    "invoice_automatic_copy": {
        "label": "Rechnung: Automatischer Versand an Buchwerk-Ansprechpartner",
        "fields": INVOICE_FIELDS,
        "subject": "Mieterbelastung {{ tenant_name }} – Rechnung {{ invoice_number }}",
        "body": "Guten Tag,\n\nanbei erhalten Sie die Rechnung {{ invoice_number }} zur weiteren Bearbeitung.\n\nZu belastender Mieter: {{ tenant_name }}\nMietvertrag: {{ contract_number }}\nAnschrift des Mieters: {{ tenant_address }}{% if property_address %}\nObjektanschrift: {{ property_address }}{% endif %}\nBuchwerk des Mieters: {{ tenant_company_name }}\nRechnungsaussteller: {{ company_name }}\nRechnungsempfänger: {{ invoice_recipient_name }}\nRechnungsbetrag: {{ total_gross }} {{ currency }}\n\nVersendet von: {{ sender_name }}\nE-Mail: {{ sender_email }}{% if sender_phone %}\nTelefon: {{ sender_phone }}{% endif %}\n\nFreundliche Grüße\n{{ sender_name }}",
    },
    "external_charge": {
        "label": "Weiterbelastung: Versand per E-Mail",
        "fields": INVOICE_FIELDS + " supplier_name",
        "subject": "Weiterbelastung – {{ supplier_name }}, Rechnung {{ invoice_number }}",
        "body": GREETING + "anbei erhalten Sie das Anschreiben zur Weiterbelastung mit einer Kopie der Rechnung der Firma {{ supplier_name }}, Rechnungsnummer {{ invoice_number }}.\n\nMietvertrag: {{ contract_number }}\nBelastungsbetrag: {{ total_gross }} {{ currency }}\n\nDie Zahlungsinformationen finden Sie im beigefügten Anschreiben.\n\nFreundliche Grüße\n{{ sender_name }}",
    },
    "external_charge_automatic_copy": {
        "label": "Weiterbelastung: Automatischer Versand an Buchwerk-Ansprechpartner",
        "fields": INVOICE_FIELDS + " supplier_name",
        "subject": "Weiterbelastung {{ tenant_name }} – {{ supplier_name }}, Rechnung {{ invoice_number }}",
        "body": "Guten Tag,\n\nanbei erhalten Sie das Mieteranschreiben mit der Fremdrechnung zur weiteren Bearbeitung.\n\nMieter: {{ tenant_name }}\nMietvertrag: {{ contract_number }}\nBuchwerk: {{ tenant_company_name }}\nRechnungssteller: {{ supplier_name }}\nFremdrechnungsnummer: {{ invoice_number }}\nBelastungsbetrag: {{ total_gross }} {{ currency }}\n\nFreundliche Grüße\n{{ sender_name }}",
    },
    "approval_request": {
        "label": "Sachbearbeitung: Auftragsfreigabe erforderlich",
        "fields": ORDER_FIELDS,
        "subject": "Freigabe erforderlich: Auftrag {{ commission_number }}",
        "body": "Guten Tag,\n\nein Auftrag wartet auf Ihre Freigabe. Bitte prüfen Sie die Angaben in der Auftragsprüfung. Bis zur Freigabe wird der Auftrag nicht an Wowiport übertragen; Handwerker und Mieter werden noch nicht informiert.\n\n" + ORDER_DETAILS + "\n{{ commission_url }}",
    },
    "overdue": {
        "label": "Auftrag: Durchführungszeitraum überschritten",
        "fields": ORDER_FIELDS + " execution_from execution_to craftsman_name",
        "subject": "Durchführungszeitraum überschritten: Auftrag {{ commission_number }}",
        "body": "Guten Tag,\n\nder Auftrag {{ commission_number }} ist nach Ablauf des Durchführungszeitraums noch offen.\n\n" + ORDER_DETAILS + "\nAusführung von: {{ execution_from }}\nAusführung bis: {{ execution_to }}\nHandwerker: {{ craftsman_name }}\n\nBitte prüfen Sie den Auftrag.\n{{ commission_url }}",
    },
    "priority": {
        "label": "Handwerker: Auftrag mit hoher Priorität",
        "fields": ORDER_FIELDS + " execution_from execution_to craftsman_name",
        "subject": "Hohe Priorität: Auftrag {{ commission_number }}",
        "body": "Guten Tag,\n\nIhnen wurde ein Auftrag mit hoher Priorität neu zugewiesen oder geändert. Bitte bearbeiten Sie diesen bevorzugt.\n\n" + ORDER_DETAILS + "\n{{ commission_url }}",
    },
    "ticket_declined": {
        "label": "Mieter: Kein Auftrag mit Antwort",
        "fields": "ticket_number ticket_subject response_text",
        "subject": "Antwort zu Ticket {{ ticket_number }}: {{ ticket_subject }}",
        "body": "Guten Tag,\n\n{{ response_text }}\n\nFreundliche Grüße\n",
    },
    "tenant_assignment": {
        "label": "Mieter: Beauftragung",
        "fields": ORDER_FIELDS + " craft_names craftsman_name",
        "subject": "Information zur Beauftragung",
        "body": "Guten Tag,\n\nfür Ihr Mietverhältnis wurde eine Beauftragung erteilt.\n\nGewerk: {{ craft_names|join('; ') }}\nBeauftragt: {{ craftsman_name }}\n\nFreundliche Grüße\n",
    },
    "completion": {
        "label": "Sachbearbeitung: Auftrag abgeschlossen",
        "fields": ORDER_FIELDS + " review_pending",
        "subject": "Auftrag {{ commission_number }} abgeschlossen",
        "body": "Guten Tag,\n\nder von Ihnen angelegte Auftrag {{ commission_number }} wurde als abgeschlossen gemeldet.\n\nAuftrag: {{ commission_title }}{% if address %}\nObjekt: {{ address }}{% endif %}{% if review_pending %}\n\nDie Mieterbelastung befindet sich noch in Prüfung.{% endif %}{% if commission_url %}\n\n{{ commission_url }}{% endif %}\n\nFreundliche Grüße\n",
    },
    "incomplete": {
        "label": "Sachbearbeitung: Auftrag nicht abgeschlossen",
        "fields": ORDER_FIELDS + " completion_reason reported_by",
        "subject": "Auftrag {{ commission_number }} nicht abgeschlossen",
        "body": "Guten Tag,\n\nder von Ihnen angelegte Auftrag {{ commission_number }} konnte nicht abgeschlossen werden und wartet auf Ihre Prüfung.\n\nAuftrag: {{ commission_title }}{% if address %}\nObjekt: {{ address }}{% endif %}\nBegründung: {{ completion_reason }}\nGemeldet von: {{ reported_by }}{% if commission_url %}\n\n{{ commission_url }}{% endif %}\n\nFreundliche Grüße\n",
    },
    "external_invitation": {
        "label": "Handwerkerportal: Einladung",
        "fields": "portal_name recipient_name username invitation_url valid_hours",
        "required": ("invitation_url",),
        "subject": "{{ portal_name }} – Einladung",
        "body": GREETING + "für Sie wurde ein Zugang zum {{ portal_name }}-Auftragnehmerportal eingerichtet.\n\nBenutzername: {{ username }}\n\nÜber den folgenden Link vergeben Sie Ihr persönliches Kennwort:\n{{ invitation_url }}\n\nDer Link ist {{ valid_hours }} Stunden gültig.",
    },
    "external_assignment": {
        "label": "Handwerkerportal: Neuer Auftrag",
        "fields": ORDER_FIELDS + " portal_name recipient_name",
        "subject": "{{ portal_name }} – Neuer Auftrag: {{ commission_number }}",
        "body": GREETING + "Ihnen wurde ein Auftrag zugewiesen.\n\n" + ORDER_DETAILS + "{% if commission_url %}\nAuftrag öffnen:\n{{ commission_url }}{% endif %}",
    },
    "external_reminder": {
        "label": "Externe Handwerker: Erinnerungsmail 1",
        "fields": ORDER_FIELDS + " portal_name recipient_name reminder_number days",
        "subject": "{{ portal_name }} – Erinnerung {{ reminder_number }}: Auftrag {{ commission_number }}",
        "body": GREETING + "zu diesem Auftrag liegt uns noch keine Annahme oder Ablehnung vor. Bitte teilen Sie uns Ihre Entscheidung mit.\n\n" + ORDER_DETAILS + "{% if commission_url %}\nAuftrag öffnen:\n{{ commission_url }}{% endif %}",
    },
    "external_reminder_second": {
        "label": "Externe Handwerker: Erinnerungsmail 2",
        "fallback": "external_reminder",
        "fields": ORDER_FIELDS + " portal_name recipient_name reminder_number days",
        "subject": "{{ portal_name }} – Erinnerung {{ reminder_number }}: Auftrag {{ commission_number }}",
        "body": GREETING + "zu diesem Auftrag liegt uns noch keine Annahme oder Ablehnung vor. Bitte teilen Sie uns Ihre Entscheidung mit.\n\n" + ORDER_DETAILS + "{% if commission_url %}\nAuftrag öffnen:\n{{ commission_url }}{% endif %}",
    },
    "external_cancellation": {
        "label": "Externe Handwerker: Stornierung ohne Rückmeldung",
        "fields": ORDER_FIELDS + " portal_name recipient_name days",
        "subject": "{{ portal_name }} – Auftrag {{ commission_number }} storniert",
        "body": GREETING + "wir haben den folgenden Auftrag storniert, da innerhalb von {{ days }} Tagen keine Annahme oder Ablehnung eingegangen ist. Bitte führen Sie diesen Auftrag nicht aus.\n\n" + ORDER_DETAILS,
    },
    "appointment_request": {
        "label": "Termin: Vorschläge an Bewohner",
        "fields": ORDER_FIELDS + " recipient_name craftsman_name topic message proposals public_url",
        "required": ("public_url",),
        "subject": "Terminvorschläge zu Auftrag {{ commission_number }}",
        "body": GREETING + "zu Ihrem Auftrag {{ commission_number }} stehen folgende Terminvorschläge zur Auswahl:\n\n" + APPOINTMENT_DETAILS + "\n\n{% for proposal in proposals %}- " + APPOINTMENT_LINE.replace("appointment.", "proposal.") + "\n{% endfor %}{% if message %}\nNachricht des Handwerkers:\n{{ message }}{% endif %}\n\nBitte öffnen Sie den folgenden Link, um einen Termin anzunehmen oder alle Vorschläge abzulehnen:\n\n{{ public_url }}\n\nFür die Terminbestätigung ist keine Anmeldung erforderlich.",
    },
    "appointment_confirmation": {
        "label": "Termin: Bestätigung an Bewohner",
        "fields": ORDER_FIELDS + " recipient_name craftsman_name topic appointment custom_appointment calendar_duration_minutes",
        "subject": "Terminbestätigung – Auftrag {{ commission_number }}",
        "body": GREETING + "Ihr Termin wurde bestätigt:\n\n" + APPOINTMENT_LINE + "\n\nAuftrag: {{ commission_number }}\n" + APPOINTMENT_DETAILS + "{% if address %}\nAdresse: {{ address }}{% endif %}\n\n{% if custom_appointment %}Die Kalenderdatei reserviert ab dem Terminbeginn {{ calendar_duration_minutes }} Minuten. Die tatsächliche Arbeitsdauer kann davon abweichen.{% else %}Öffnen Sie die Kalenderdatei im Anhang, um den Termin in Ihren Kalender zu übernehmen.{% endif %}\n",
    },
    "appointment_accepted": {
        "label": "Termin: Zusage an Handwerker",
        "fields": ORDER_FIELDS + " recipient_name appointment tenant_comment",
        "subject": "Termin bestätigt – Auftrag {{ commission_number }}",
        "body": GREETING + "der Bewohner hat folgenden Termin bestätigt:\n\n" + APPOINTMENT_LINE + "\n\nAuftrag: {{ commission_number }}{% if address %}\nAdresse: {{ address }}{% endif %}{% if tenant_comment %}\n\nKommentar des Bewohners:\n{{ tenant_comment }}{% endif %}",
    },
    "appointment_worker_calendar": {
        "label": "Termin: Kalendereinladung an Handwerker",
        "fields": ORDER_FIELDS + " recipient_name appointment_text appointment_comment",
        "subject": "Kalendereinladung – Auftrag {{ commission_number }}",
        "body": GREETING + "für Ihren Auftrag ist folgender Termin bestätigt:\n\n{{ appointment_text }}\n\n" + ORDER_DETAILS + "{% if appointment_comment %}\nNotiz: {{ appointment_comment }}\n{% endif %}\nDie Kalendereinladung finden Sie im Anhang.",
    },
    "appointment_rejected": {
        "label": "Termin: Absage an Handwerker",
        "fields": ORDER_FIELDS + " recipient_name tenant_comment",
        "subject": "Terminvorschläge abgelehnt – Auftrag {{ commission_number }}",
        "body": GREETING + "der Bewohner hat alle Terminvorschläge abgelehnt.\n\nAuftrag: {{ commission_number }}{% if address %}\nAdresse: {{ address }}{% endif %}{% if tenant_comment %}\n\nKommentar des Bewohners:\n{{ tenant_comment }}{% endif %}",
    },
    "commission_rejected": {
        "label": "Auftragsstatus: Auftrag abgelehnt",
        "fields": ORDER_FIELDS + " craftsman_name reason",
        "subject": "Auftrag abgelehnt: {{ commission_number }}",
        "body": "Auftrag abgelehnt\n\n" + ORDER_DETAILS + "Mieter: {{ tenant_name }}\nHandwerker: {{ craftsman_name }}\n\nBegründung / Kommentar:\n{{ reason }}",
    },
    "commission_unsuccessful": {
        "label": "Auftragsstatus: Nicht erfolgreich abgeschlossen",
        "fields": ORDER_FIELDS + " craftsman_name reason",
        "subject": "Auftrag nicht erfolgreich abgeschlossen: {{ commission_number }}",
        "body": "Auftrag nicht erfolgreich abgeschlossen\n\n" + ORDER_DETAILS + "Mieter: {{ tenant_name }}\nHandwerker: {{ craftsman_name }}\n\nBegründung / Kommentar:\n{{ reason }}",
    },
    "process_internal": {
        "label": "Vorgang: Neue Information an Sachbearbeitung",
        "fields": "process_id author_name commission_numbers message",
        "subject": "Neue Information zu Vorgang {{ process_id }}",
        "body": "Handwerker: {{ author_name or 'Unbekannt' }}\nVorgang: {{ process_id }}\nAufträge: {{ commission_numbers|join(', ') }}\n\n{{ message }}",
    },
    "process_external": {
        "label": "Handwerkerportal: Neue Zusatzinformation",
        "fields": ORDER_FIELDS + " portal_name recipient_name author_name message",
        "subject": "{{ portal_name }} – Neue Zusatzinformation zu Auftrag {{ commission_number }}",
        "body": GREETING + "zu Ihrem Auftrag wurde eine neue Zusatzinformation erfasst.\n\nAuftrag: {{ commission_number }}\nTitel: {{ commission_title }}\nAbsender: {{ author_name or 'Sachbearbeitung' }}\n\n{{ message }}\n\nDen vollständigen Verlauf finden Sie hier:\n{{ commission_url }}",
    },
    "appointment_calendar": {
        "label": "Termin: Kalendereintrag im Anhang",
        "fields": ORDER_FIELDS + " recipient_name craftsman_name topic appointment custom_appointment calendar_duration_minutes",
        "subject": "Handwerkertermin – Auftrag {{ commission_number }}",
        "body": "Auftrag: {{ commission_number }}\n" + APPOINTMENT_DETAILS + "{% if address %}\nAdresse: {{ address }}{% endif %}",
    },
}

FIELD_LABELS = {
    "supplier_name": "Rechnungssteller der Fremdrechnung",
    "reminder_number": "Nummer der Erinnerung",
    "days": "Frist in Tagen",
    "invoice_number": "Rechnungsnummer",
    "invoice_recipient_name": "Rechnungsempfänger / Mieter",
    "contract_number": "Vertragsnummer",
    "total_gross": "Rechnungsbetrag",
    "currency": "Währung",
    "invoice_date": "Rechnungsdatum",
    "due_date": "Fälligkeitsdatum",
    "company_name": "Buchwerk",
    "sender_name": "Name des versendenden Benutzers",
    "sender_email": "E-Mail des versendenden Sachbearbeiters",
    "sender_phone": "Telefon des versendenden Sachbearbeiters",
    "tenant_address": "Anschrift des belasteten Mieters",
    "property_address": "Objektanschrift des Mietvertrags",
    "tenant_company_name": "Buchwerk des belasteten Mieters",
    "appointment_text": "Bestätigter Termin",
    "appointment_comment": "Notiz zum Termin",
    "execution_from": "Beginn des Durchführungszeitraums",
    "execution_to": "Ende des Durchführungszeitraums",
    "ticket_number": "Ticketnummer",
    "ticket_subject": "Ticketbetreff",
    "response_text": "Antwort an den Mieter",
    "commission_number": "Auftragsnummer",
    "commission_title": "Kurztitel",
    "description": "Auftragstext",
    "damage_location": "Schadensort",
    "address": "Adresse",
    "location": "Lage",
    "tenant_name": "Mietername",
    "positions": "Leistungspositionen: Liste mit text und units",
    "commission_url": "Link zum Auftrag",
    "craft_names": "Gewerke: Liste von Namen",
    "craftsman_name": "Handwerkername",
    "review_pending": "Mieterbelastung noch in Prüfung: wahr oder falsch",
    "portal_name": "Name des Handwerkerportals",
    "recipient_name": "Empfängername, gegebenenfalls leer",
    "username": "Benutzername",
    "invitation_url": "Einladungslink, muss im Text erhalten bleiben",
    "valid_hours": "Gültigkeit der Einladung in Stunden",
    "topic": "Auftragsthema, sofern für Terminmails aktiviert",
    "message": "Nachricht des Absenders",
    "proposals": "Terminvorschläge: Liste mit date, start, end, window_name und custom",
    "public_url": "Antwortlink für Terminvorschläge, muss im Text erhalten bleiben",
    "appointment": "Bestätigter Termin mit date, start, end, window_name und custom",
    "custom_appointment": "Individueller Termin: wahr oder falsch",
    "calendar_duration_minutes": "Reservierte Kalenderdauer in Minuten",
    "tenant_comment": "Kommentar des Bewohners",
    "reason": "Begründung oder Kommentar zum Auftragsstatus",
    "process_id": "Vorgangsnummer",
    "author_name": "Name des Absenders",
    "commission_numbers": "Auftragsnummern: Liste",
}

EXAMPLE_CONTEXT = {
    "supplier_name": "Beispiel Schlüsseldienst",
    "reminder_number": "1", "days": "7",
    "invoice_number": "RE-2026-0042", "invoice_recipient_name": "Max Mustermann", "contract_number": "NV-12345",
    "total_gross": "119,00", "currency": "EUR", "invoice_date": "17.11.2026", "due_date": "01.12.2026",
    "company_name": "Beispielbetrieb", "sender_name": "Petra Beispiel",
    "sender_email": "petra@beispiel.invalid", "sender_phone": "02306 123456",
    "tenant_address": "Musterstraße 12, 12345 Musterstadt",
    "property_address": "Musterstraße 12, 12345 Musterstadt", "tenant_company_name": "Beispiel eG",
    "appointment_text": "15.01.2027 10:30 Uhr",
    "appointment_comment": "Bitte am Hauseingang klingeln.",
    "execution_from": "16.11.2026 08:00",
    "execution_to": "20.11.2026 16:00",
    "ticket_number": "12345",
    "ticket_subject": "Wasserhahn undicht",
    "response_text": "Vielen Dank für Ihre Meldung. Bitte beachten Sie unsere Hinweise.",
    "commission_number": "2026-0042",
    "commission_title": "Wasserhahn undicht",
    "description": "Bitte den Wasserhahn in der Küche prüfen.",
    "damage_location": "Küche",
    "address": "Musterstraße 12, 12345 Musterstadt",
    "location": "2. Obergeschoss links",
    "tenant_name": "Max Mustermann",
    "positions": [{"text": "Reparatur Wasserhahn", "units": "1"}],
    "commission_url": "https://beispiel.invalid/auftraege/42",
    "craft_names": ["Sanitär"],
    "craftsman_name": "Petra Beispiel",
    "review_pending": True,
    "completion_reason": "Ersatzteil fehlt.",
    "reported_by": "Petra Beispiel",
    "portal_name": "Handwerkerportal",
    "recipient_name": "Max Mustermann",
    "username": "max.mustermann",
    "invitation_url": "https://beispiel.invalid/einladung/beispiel",
    "valid_hours": 48,
    "topic": "Wasserhahn undicht",
    "message": "Bitte halten Sie den Zugang frei.",
    "proposals": [{
        "date": "Montag, 09.11.2026", "start": "08:00", "end": "10:00",
        "window_name": "Vormittag", "custom": False,
    }],
    "public_url": "https://beispiel.invalid/termine/beispiel",
    "appointment": {
        "date": "Montag, 09.11.2026", "start": "08:00", "end": "10:00",
        "window_name": "Vormittag", "custom": False,
    },
    "custom_appointment": False,
    "calendar_duration_minutes": 120,
    "tenant_comment": "Bitte am Hauseingang klingeln.",
    "reason": "Ersatzteil fehlt.",
    "process_id": 1234,
    "author_name": "Petra Beispiel",
    "commission_numbers": ["2026-0042"],
}

TEMPLATE_ENV = ImmutableSandboxedEnvironment(undefined=StrictUndefined, autoescape=False)
TEMPLATE_ENV.globals.clear()
TEMPLATE_ENV.filters = {
    name: TEMPLATE_ENV.filters[name]
    for name in ("default", "join", "trim", "upper", "lower", "replace", "length")
}


def email_layout_definition():
    return SettingDefinition(
        "email.layout", SettingValueType.STRING, DEFAULT_EMAIL_LAYOUT,
        "Gemeinsames HTML-Layout", "E-Mail-Vorlagen",
    )


def get_email_layout():
    definition = email_layout_definition()
    row = AppSetting.query.filter_by(key=definition.key).one_or_none()
    return row.value_text if row is not None else definition.default


def email_template_definition(key):
    definition = EMAIL_TEMPLATES[key]
    return SettingDefinition(
        f"email.templates.{key}", SettingValueType.JSON,
        {"subject": definition["subject"], "body": definition["body"]},
        definition["label"], "E-Mail-Vorlagen",
    )


def get_email_template(key):
    definition = email_template_definition(key)
    row = AppSetting.query.filter_by(key=definition.key).one_or_none()
    if row is not None:
        return json.loads(row.value_text)
    fallback = EMAIL_TEMPLATES[key].get("fallback")
    return get_email_template(fallback) if fallback else dict(definition.default)


def compile_email_template(key, text):
    tree = TEMPLATE_ENV.parse(text)
    allowed = (
        nodes.Template, nodes.Output, nodes.TemplateData, nodes.Name, nodes.Const,
        nodes.Getattr, nodes.If, nodes.For, nodes.And, nodes.Or, nodes.Not,
        nodes.Compare, nodes.Operand, nodes.Filter,
    )
    for node in (tree, *tree.find_all(nodes.Node)):
        if not isinstance(node, allowed):
            raise ValueError("Bitte nur Platzhalter, Bedingungen und einfache Schleifen verwenden.")
        if isinstance(node, nodes.Getattr) and node.attr.startswith("_"):
            raise ValueError("Dieser Platzhalterzugriff ist nicht erlaubt.")
        if isinstance(node, nodes.For) and any(node.find_all(nodes.For)):
            raise ValueError("Verschachtelte Schleifen sind nicht erlaubt.")
    unknown = meta.find_undeclared_variables(tree) - set(EMAIL_TEMPLATES[key]["fields"].split())
    if unknown:
        raise ValueError("Unbekannte Platzhalter: " + ", ".join(sorted(unknown)))
    return TEMPLATE_ENV.from_string(text), meta.find_undeclared_variables(tree)


def render_email_value(key, template, context):
    try:
        subject_template, subject_fields = compile_email_template(key, template["subject"])
        body_template, body_fields = compile_email_template(key, template["body"])
        clean_context = json.loads(json.dumps(context))
        subject_context = json.loads(json.dumps(clean_context))

        def clean_header(value):
            if isinstance(value, str):
                return " ".join(value.split())
            if isinstance(value, list):
                return [clean_header(entry) for entry in value]
            if isinstance(value, dict):
                return {name: clean_header(entry) for name, entry in value.items()}
            return value

        subject = subject_template.render(clean_header(subject_context)).strip()
        body = body_template.render(clean_context).replace("\r\n", "\n").replace("\r", "\n").strip()
        if not subject or len(subject) > 998 or any(ord(character) < 32 or ord(character) == 127 for character in subject):
            raise ValueError("Der erzeugte Betreff ist leer, zu lang oder enthält Steuerzeichen.")
        if not body or len(body) > 250000 or "\x00" in body:
            raise ValueError("Der erzeugte Mailtext ist leer, zu lang oder enthält ungültige Zeichen.")
        for field in EMAIL_TEMPLATES[key].get("required", ()):
            if field not in body_fields or not context.get(field) or str(context[field]) not in body:
                raise ValueError(f"Der Platzhalter {field} muss als vollständiger Link im Mailtext erhalten bleiben.")
        return {"subject": subject, "body": body + "\n"}
    except TemplateError as exc:
        raise ValueError(f"Die E-Mail-Vorlage ist ungültig: {exc}") from exc


def validate_email_template(key, value):
    if not isinstance(value, dict) or set(value) != {"subject", "body"}:
        raise ValueError("Bitte Betreff und Mailtext angeben.")
    if any(not isinstance(value[name], str) for name in ("subject", "body")):
        raise ValueError("Betreff und Mailtext müssen Texte sein.")
    if len(value["subject"]) > 500 or len(value["body"]) > 50000:
        raise ValueError("Die E-Mail-Vorlage ist zu lang.")
    if any(ord(character) < 32 or ord(character) == 127 for character in value["subject"]):
        raise ValueError("Der Betreff darf keine Zeilenumbrüche oder Steuerzeichen enthalten.")
    render_email_value(key, value, EXAMPLE_CONTEXT)
    return dict(value)


def render_email_template(key, context):
    template = validate_email_template(key, get_email_template(key))
    return render_email_value(key, template, context)


def email_body_html(body, subject="", *, layout=None):
    return render_email_html(
        body, subject, get_email_layout() if layout is None else layout,
    )


def set_email_content(message, subject, body, *, layout=None):
    if "Subject" in message:
        message.replace_header("Subject", subject)
    else:
        message["Subject"] = subject
    message.set_content(body)
    message.add_alternative(email_body_html(body, subject, layout=layout), subtype="html")


def apply_email_template(message, key, context):
    content = render_email_template(key, context)
    set_email_content(message, content["subject"], content["body"])
    return content


def commission_email_context(commission):
    base_url = settings.get(SettingKeys.PUBLIC_BASE_URL).strip().rstrip("/")
    return {
        "commission_number": str(commission.erp_idnum or commission.code or commission.id),
        "commission_title": str(commission.display_title or ""),
        "description": str(commission.description or "-"),
        "damage_location": str(commission.damage_location or "-"),
        "address": str(commission.apartment_address or ""),
        "location": str(commission.apartment_location or "-"),
        "tenant_name": str(commission.tenant_name or "-"),
        "positions": [
            {"text": str(position.display_text), "units": f"{position.units:g}"}
            for position in commission.positions
        ],
        "commission_url": f"{base_url}/admin/commissions/{commission.id}" if base_url else "",
        "portal_name": normalize_external_portal_name(settings.get(SettingKeys.EXTERNAL_PORTAL_NAME)),
    }
