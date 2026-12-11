from __future__ import annotations

from copy import deepcopy
from email import policy
from email.headerregistry import Address
from email.message import EmailMessage
from email.utils import formatdate, getaddresses, make_msgid, parseaddr
import smtplib

import requests

from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError

from .extensions import db
from .models import AppSetting, ExternalCraftsman
from .settings import SettingKeys, _configuration_error, _transport_configuration, validate_debug_email_address


MAILGUN_ENDPOINTS = {
    "eu": "https://api.eu.mailgun.net",
    "us": "https://api.mailgun.net",
    "au": "https://api.au.mailgun.net",
}


def _send_mailgun(message: EmailMessage, configuration: dict[str, str], recipients: list[str] | None) -> None:
    if recipients is None:
        resent_count = len(message.get_all("Resent-Date", []))
        if resent_count > 1:
            raise ValueError("Die E-Mail enthält mehrere Resent-Blöcke.")
        prefix = "Resent-" if resent_count else ""
        recipients = [address for _, address in getaddresses([
            str(value) for name in ("To", "Cc", "Bcc") for value in message.get_all(prefix + name, [])
        ]) if address]
    if not recipients:
        raise ValueError("Die E-Mail enthält keine Empfängeradresse.")
    del message["Bcc"]
    del message["Resent-Bcc"]
    endpoint = MAILGUN_ENDPOINTS[configuration[SettingKeys.MAILGUN_REGION.key]]
    domain = configuration[SettingKeys.MAILGUN_DOMAIN.key]
    try:
        response = requests.post(
            f"{endpoint}/v3/{domain}/messages.mime",
            auth=("api", configuration[SettingKeys.MAILGUN_API_KEY.key]),
            data=[("to", recipient) for recipient in recipients],
            files={"message": ("message.eml", message.as_bytes(policy=policy.SMTP), "message/rfc822")},
            timeout=(10, 30), allow_redirects=False,
        )
    except requests.ConnectTimeout as exc:
        raise ValueError("Die Verbindung zu Mailgun konnte nicht hergestellt werden.") from exc
    except requests.RequestException:
        raise RuntimeError("Der Versandstatus bei Mailgun ist unklar. Bitte vor einem erneuten Versand in Mailgun prüfen.") from None
    if 400 <= response.status_code < 500 and response.status_code != 408:
        raise ValueError(f"Mailgun hat die E-Mail abgelehnt (HTTP {response.status_code}).")
    if response.status_code != 200:
        raise RuntimeError(f"Mailgun hat den Versand nicht bestätigt (HTTP {response.status_code}). Bitte den Versandstatus in Mailgun prüfen.")
    try:
        result = response.json()
    except ValueError:
        result = None
    if not isinstance(result, dict) or not isinstance(result.get("id"), str) or not result["id"].strip():
        raise RuntimeError("Mailgun hat keine Versandkennung bestätigt. Bitte den Versandstatus in Mailgun prüfen.")


def _valid_single_header(message: EmailMessage, name: str) -> bool:
    headers = message.get_all(name, [])
    if len(headers) != 1:
        return False
    header = headers[0]
    parsed = policy.default.header_factory(name, str(header))
    return bool(str(header).strip()) and not getattr(header, "defects", ()) and not parsed.defects


def send_email(
    message: EmailMessage,
    *,
    smtp_host: str,
    smtp_port: int,
    external_craftsman: bool = False,
) -> str | None:
    try:
        with db.engine.connect() as connection:
            row = connection.execute(
                select(AppSetting.value_text).where(
                    AppSetting.key
                    == SettingKeys.SMTP_DEBUG_RECIPIENT.key
                )
            ).one_or_none()

            debug_recipient = validate_debug_email_address(row[0] if row is not None else "")
            if not debug_recipient:
                external_value = connection.execute(select(AppSetting.value_text).where(
                    AppSetting.key == SettingKeys.SMTP_EXTERNAL_DEBUG_RECIPIENT.key,
                )).scalar_one_or_none()
                external_debug = validate_debug_email_address(external_value or "")
                if external_debug:
                    addresses = [address.strip().lower() for _, address in getaddresses([
                        str(value) for name in ("To", "Cc", "Bcc", "Resent-To", "Resent-Cc", "Resent-Bcc")
                        for value in message.get_all(name, [])
                    ]) if address]
                    is_external = external_craftsman or bool(addresses and connection.execute(
                        select(ExternalCraftsman.id).where(func.lower(func.trim(ExternalCraftsman.email)).in_(addresses)).limit(1)
                    ).first())
                    if is_external:
                        debug_recipient = external_debug
            configuration = _transport_configuration(connection)
    except (SQLAlchemyError, ValueError) as exc:
        raise RuntimeError(
            "E-Mail-Versand abgebrochen: Die Debug-E-Mail-Einstellung "
            "oder die Versandkonfiguration konnte nicht sicher gelesen werden oder ist ungültig."
        ) from exc

    if error := _configuration_error(configuration, smtp_host, str(message.get("From", ""))):
        raise RuntimeError(error) from ValueError(error)

    outgoing_message = deepcopy(message)
    if sender_name := configuration[SettingKeys.SMTP_SENDER_NAME.key]:
        sender = policy.default.header_factory("From", str(outgoing_message.get("From", "")))
        if len(outgoing_message.get_all("From", [])) != 1 or sender.defects or len(sender.addresses) != 1:
            error = "Die E-Mail enthält keine eindeutige gültige Absenderadresse."
            raise RuntimeError(error) from ValueError(error)
        del outgoing_message["From"]
        outgoing_message["From"] = Address(display_name=sender_name, addr_spec=sender.addresses[0].addr_spec)
    if not _valid_single_header(outgoing_message, "Message-ID"):
        del outgoing_message["Message-ID"]
        sender_domain = parseaddr(str(outgoing_message.get("From", "")))[1].rpartition("@")[2]
        try:
            sender_domain = sender_domain.encode("idna").decode("ascii")
        except UnicodeError:
            sender_domain = ""
        outgoing_message["Message-ID"] = make_msgid(domain=sender_domain or None)
    if not _valid_single_header(outgoing_message, "Date"):
        del outgoing_message["Date"]
        outgoing_message["Date"] = formatdate(usegmt=True)
    recipients = None

    if debug_recipient:
        for header in list(outgoing_message.keys()):
            if (
                header.lower() in {
                    "to",
                    "cc",
                    "bcc",
                    "disposition-notification-to",
                    "return-receipt-to",
                }
                or header.lower().startswith("resent-")
            ):
                del outgoing_message[header]

        outgoing_message["To"] = debug_recipient
        recipients = [debug_recipient]

        subject = str(outgoing_message.get("Subject", ""))
        del outgoing_message["Subject"]
        outgoing_message["Subject"] = f"[DEBUG] {subject}"

    try:
        if configuration[SettingKeys.MAIL_PROVIDER.key] == "mailgun":
            _send_mailgun(outgoing_message, configuration, recipients)
        else:
            with smtplib.SMTP(smtp_host, smtp_port, timeout=20) as smtp:
                smtp.send_message(
                    outgoing_message,
                    from_addr=configuration[SettingKeys.SMTP_ENVELOPE_SENDER.key] or None,
                    to_addrs=recipients,
                )
    except ValueError as exc:
        raise RuntimeError(f"Die E-Mail konnte nicht versendet werden: {exc}") from exc
    except (OSError, smtplib.SMTPException) as exc:
        raise RuntimeError(
            f"Die E-Mail konnte nicht versendet werden: {exc}"
        ) from exc

    return debug_recipient or None
