from __future__ import annotations

from copy import deepcopy
from datetime import timedelta
from email.message import EmailMessage
from email.utils import getaddresses
from typing import Any

from flask import current_app
from sqlalchemy import and_, or_
from sqlalchemy.exc import IntegrityError

from .extensions import db
from .mail_service import send_email
from .models import (
    Commission, CommissionCompletionNotification, CommissionLocalStatus, CommissionSource,
    CommissionSyncState, utc_now,
)
from .settings import SettingKeys, email_configuration_error, settings, validate_debug_email_address
from .email_templates import commission_email_context, render_email_template, set_email_content
from .utils import ensure_utc


def resolve_completion_notification_choice(source: CommissionSource, value: Any) -> bool:
    if source != CommissionSource.WEB or value is None:
        return False
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.strip().casefold() in {"true", "false"}:
        return value.strip().casefold() == "true"
    raise ValueError("Die Auswahl zur Abschlussbenachrichtigung ist ungültig.")


def completion_is_reported(commission: Commission) -> bool:
    return commission.rejected_at is None and commission.review_resolved_at is None and not commission.needs_completion_review and (
        commission.status_id == 9 or (
            commission.status_id == 11 and commission.completion_successful is True
        )
    )


def completion_report_notification(commission: Commission) -> CommissionCompletionNotification:
    if commission.completion_submitted_at is None:
        raise ValueError("Für die Statusbenachrichtigung fehlt die Rückmeldung zum Auftrag.")
    query = CommissionCompletionNotification.query.filter_by(
        commission_id=commission.id,
        notification_key="incomplete:" + ensure_utc(commission.completion_submitted_at).isoformat(),
    )
    item = query.one_or_none()
    if item is None:
        try:
            with db.session.begin_nested():
                item = CommissionCompletionNotification(
                    commission=commission,
                    notification_key="incomplete:" + ensure_utc(commission.completion_submitted_at).isoformat(),
                    report_submitted_at=commission.completion_submitted_at,
                )
                db.session.add(item)
                db.session.flush()
        except IntegrityError:
            db.session.commit()
            item = query.populate_existing().one()
    return item


def send_report_email(item: CommissionCompletionNotification, message: EmailMessage, *, smtp_host: str, smtp_port: int) -> None:
    item_id = item.id
    db.session.commit()
    item = CommissionCompletionNotification.query.filter_by(id=item_id).populate_existing().with_for_update().one()
    payload = dict(item.payload or {})
    sent_recipients = {address.casefold() for address in payload.get("sent_recipients", [])}
    if item.state == "sent" and payload.get("recipient"):
        sent_recipients.add(payload["recipient"].strip().casefold())
    recipients = []
    for _, address in getaddresses([str(value) for value in message.get_all("To", [])]):
        address = address.strip()
        if address and address.casefold() not in sent_recipients:
            recipients.append(address)
            sent_recipients.add(address.casefold())
    if recipients:
        outgoing = deepcopy(message)
        del outgoing["To"]
        outgoing["To"] = ", ".join(recipients)
        send_email(outgoing, smtp_host=smtp_host, smtp_port=smtp_port)
        item.payload = {**payload, "sent_recipients": sorted(sent_recipients)}
    db.session.commit()


def ensure_completion_notifications(limit: int = 200) -> int:
    commissions = (
        Commission.query.outerjoin(
            CommissionCompletionNotification,
            and_(
                CommissionCompletionNotification.commission_id == Commission.id,
                CommissionCompletionNotification.notification_key == "completion",
            ),
        )
        .filter(
            Commission.source == CommissionSource.WEB.value,
            Commission.is_retrospective.is_(False),
            Commission.approval_state != "pending",
            Commission.notify_on_completion.is_(True),
            Commission.erp_id.is_not(None),
            Commission.erp_sync_state == CommissionSyncState.SYNCED.value,
            Commission.deleted_at.is_(None),
            Commission.local_status != CommissionLocalStatus.COMPLETION_REVIEW.value,
            or_(Commission.status_id == 9, and_(
                Commission.status_id == 11,
                Commission.completion_successful.is_(True),
            )),
            CommissionCompletionNotification.id.is_(None),
        )
        .order_by(Commission.id.asc()).limit(limit).all()
    )
    for commission in commissions:
        db.session.add(CommissionCompletionNotification(commission=commission))

    incomplete_commissions = (
        Commission.query.outerjoin(
            CommissionCompletionNotification,
            and_(
                CommissionCompletionNotification.commission_id == Commission.id,
                CommissionCompletionNotification.notification_key.like("incomplete:%"),
                CommissionCompletionNotification.report_submitted_at == Commission.completion_submitted_at,
            ),
        ).filter(
            Commission.local_status == CommissionLocalStatus.COMPLETION_REVIEW.value,
            Commission.review_resolved_at.is_(None),
            Commission.completion_successful.is_(False),
            Commission.completion_submitted_at.is_not(None),
            Commission.deleted_at.is_(None),
            CommissionCompletionNotification.id.is_(None),
        ).order_by(Commission.completion_submitted_at.asc(), Commission.id.asc()).limit(limit).all()
    )
    for commission in incomplete_commissions:
        db.session.add(CommissionCompletionNotification(
            commission=commission,
            notification_key="incomplete:" + ensure_utc(commission.completion_submitted_at).isoformat(),
            report_submitted_at=commission.completion_submitted_at,
        ))
    return len(commissions) + len(incomplete_commissions)


def claim_completion_notification() -> int | None:
    item = (
        CommissionCompletionNotification.query.filter(
            CommissionCompletionNotification.state.in_(("pending", "failed")),
            CommissionCompletionNotification.available_at <= utc_now(),
        )
        .order_by(CommissionCompletionNotification.available_at.asc(), CommissionCompletionNotification.id.asc())
        .with_for_update(skip_locked=True).first()
    )
    if item is None:
        db.session.rollback()
        return None
    item_id = item.id
    updated = CommissionCompletionNotification.query.filter(
        CommissionCompletionNotification.id == item_id,
        CommissionCompletionNotification.state.in_(("pending", "failed")),
    ).update({
        CommissionCompletionNotification.state: "sending",
        CommissionCompletionNotification.locked_at: utc_now(),
        CommissionCompletionNotification.attempt_count: CommissionCompletionNotification.attempt_count + 1,
    }, synchronize_session=False)
    if updated != 1:
        db.session.rollback()
        return None
    db.session.commit()
    return item_id


def completion_notification_payload(commission: Commission, *, incomplete: bool = False) -> dict[str, str]:
    creator = commission.created_by
    try:
        recipient = validate_debug_email_address(creator.email if creator is not None else "")
    except ValueError as exc:
        raise RuntimeError("Für den anlegenden Sachbearbeiter ist keine gültige E-Mail-Adresse hinterlegt.") from exc
    if not recipient:
        raise RuntimeError("Für den anlegenden Sachbearbeiter ist keine E-Mail-Adresse hinterlegt.")
    context = commission_email_context(commission)
    context.update({
        "commission_number": " ".join(
            str(commission.erp_idnum or commission.erp_id or commission.id).split()
        ),
        "review_pending": commission.status_id == 11,
        "completion_reason": commission.completion_reason or "–",
        "reported_by": commission.completion_submitted_by_name or "–",
    })
    content = render_email_template("incomplete" if incomplete else "completion", context)
    return {"recipient": recipient, **content}


def execute_completion_notification(item_id: int) -> None:
    item = db.session.get(CommissionCompletionNotification, item_id)
    if item is None or item.state != "sending":
        return
    commission = item.commission
    incomplete = item.notification_key.startswith("incomplete:")
    if incomplete:
        should_send = bool(
            commission.needs_completion_review
            and item.report_submitted_at is not None
            and ensure_utc(item.report_submitted_at) == ensure_utc(commission.completion_submitted_at)
        )
    else:
        should_send = (
            commission.source == CommissionSource.WEB.value
            and commission.notify_on_completion
            and completion_is_reported(commission)
        )
    if commission.approval_state == "pending" or commission.is_retrospective or commission.deleted_at is not None or not should_send:
        item.state = "discarded"
        item.locked_at = None
        db.session.commit()
        return
    if not incomplete and commission.erp_sync_state != CommissionSyncState.SYNCED.value:
        raise RuntimeError("Der Abschluss wurde noch nicht vollständig an Wowiport übertragen.")
    if item.payload is None or (incomplete and not item.payload.get("recipient")):
        item.payload = {**(item.payload or {}), **completion_notification_payload(commission, incomplete=incomplete)}
        db.session.commit()
    smtp_host = settings.get(SettingKeys.SMTP_HOST).strip()
    smtp_sender = settings.get(SettingKeys.SMTP_SENDER).strip()
    if error := email_configuration_error(smtp_host, smtp_sender):
        raise RuntimeError(error)
    message = EmailMessage()
    message["From"] = smtp_sender
    message["To"] = item.payload["recipient"]
    set_email_content(message, item.payload["subject"], item.payload["body"])
    if incomplete:
        send_report_email(item, message, smtp_host=smtp_host, smtp_port=settings.get(SettingKeys.SMTP_PORT))
    else:
        send_email(message, smtp_host=smtp_host, smtp_port=settings.get(SettingKeys.SMTP_PORT))
    item.state = "sent"
    item.sent_at = utc_now()
    item.locked_at = None
    item.last_error = None
    db.session.commit()


def fail_completion_notification(item_id: int, error: Exception) -> None:
    db.session.rollback()
    item = db.session.get(CommissionCompletionNotification, item_id)
    if item is None:
        return
    item.state = "failed"
    item.available_at = utc_now() + timedelta(
        seconds=min(60 * (2 ** min(max(item.attempt_count - 1, 0), 6)), 3600)
    )
    item.locked_at = None
    item.last_error = str(error)[:4000]
    db.session.commit()
    current_app.logger.exception("completion_notification_failed commission_id=%s", item.commission_id)


def process_completion_notification_batch(limit: int = 20) -> int:
    now = utc_now()
    CommissionCompletionNotification.query.filter(
        CommissionCompletionNotification.state == "sending",
        CommissionCompletionNotification.locked_at < now - timedelta(minutes=15),
    ).update({
        CommissionCompletionNotification.state: "failed",
        CommissionCompletionNotification.available_at: now,
        CommissionCompletionNotification.locked_at: None,
    }, synchronize_session=False)
    try:
        ensure_completion_notifications()
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
    processed = 0
    while processed < limit:
        item_id = claim_completion_notification()
        if item_id is None:
            break
        try:
            execute_completion_notification(item_id)
        except Exception as exc:
            fail_completion_notification(item_id, exc)
        processed += 1
    return processed
