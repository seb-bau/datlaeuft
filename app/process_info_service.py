from __future__ import annotations

from .mobile_transaction import commit_mobile_changes

from datetime import date, timedelta
from email.headerregistry import Address
from email.message import EmailMessage
from typing import Any
from uuid import UUID

import requests
from flask import current_app
from sqlalchemy import and_, distinct, func, or_

from .extensions import db
from .mail_service import send_email
from .models import (
    Commission,
    CommissionLocalStatus,
    CommissionSource,
    ExternalCraftsman,
    ProcessInfo,
    ProcessInfoDelivery,
    ProcessInfoRead,
    ProcessInfoThread,
    User,
    utc_now,
)
from .settings import SettingKeys, email_configuration_error, settings
from .wowiport import WowiportService
from email.utils import parseaddr

from .external_branding import (
    get_external_portal_name,
    send_external_email,
)
from .email_templates import apply_email_template, commission_email_context


OFFICE_DIRECTION = "office"
CRAFTSMAN_DIRECTION = "craftsman"


def remove_process_info_origin(body: str, author_name: str | None) -> str:
    header, separator, content = body.partition("\n")
    if (
        separator
        and header.startswith(f"{author_name} (")
        and header.rstrip("\r").endswith("):")
    ):
        return content
    return body


def normalize_request_id(value: str) -> str:
    try:
        return str(UUID(str(value).strip()))
    except (
        TypeError,
        ValueError,
        AttributeError,
    ) as exc:
        raise ValueError(
            "Die Anfrage-ID ist ungültig."
        ) from exc


def normalize_info_body(value: Any) -> str:
    body = str(value or "").strip()

    if not body:
        raise ValueError(
            "Bitte eine Information eingeben."
        )

    if len(body) > 2000:
        raise ValueError(
            "Die Information darf höchstens "
            "2.000 Zeichen lang sein."
        )

    return body


def commissions_for_process(
    process_erp_id: int,
    user_id: int | None = None,
) -> list[Commission]:
    query = Commission.query.filter(
        Commission.crafts_process_erp_id
        == process_erp_id,
        Commission.deleted_at.is_(None),
        Commission.approval_state != "pending",
        Commission.local_status
        != CommissionLocalStatus.DELETED.value,
    )

    if user_id is not None:
        query = query.filter(
            Commission.user_id == user_id
        )

    return query.order_by(
        Commission.id.asc()
    ).all()


def process_users(
    process_erp_id: int,
) -> list[tuple[User, Commission]]:
    rows = (
        db.session.query(User, Commission)
        .join(
            Commission,
            Commission.user_id == User.id,
        )
        .filter(
            Commission.crafts_process_erp_id
            == process_erp_id,
            Commission.deleted_at.is_(None),
            Commission.local_status
            != CommissionLocalStatus.DELETED.value,
            User.is_active_flag.is_(True),
            Commission.approval_state != "pending",
        )
        .order_by(
            User.id.asc(),
            Commission.id.asc(),
        )
        .all()
    )

    result: list[tuple[User, Commission]] = []
    seen: set[int] = set()

    for user, commission in rows:
        if user.id not in seen:
            result.append((user, commission))
            seen.add(user.id)

    return result


def process_external_craftsmen(
    process_erp_id: int,
) -> list[
    tuple[ExternalCraftsman, Commission]
]:
    rows = (
        db.session.query(
            ExternalCraftsman,
            Commission,
        )
        .join(
            Commission,
            Commission.craftsman_erp_id
            == ExternalCraftsman.craftsman_erp_id,
        )
        .filter(
            Commission.crafts_process_erp_id
            == process_erp_id,
            Commission.deleted_at.is_(None),
            Commission.local_status
            != CommissionLocalStatus.DELETED.value,
            ExternalCraftsman.portal_enabled.is_(True),
            ExternalCraftsman.wowi_active.is_(True),
            ExternalCraftsman.email.is_not(None),
            Commission.approval_state != "pending",
        )
        .order_by(
            ExternalCraftsman.id.asc(),
            Commission.id.asc(),
        )
        .all()
    )

    result: list[
        tuple[ExternalCraftsman, Commission]
    ] = []
    seen: set[int] = set()

    for craftsman, commission in rows:
        email = str(
            craftsman.email or ""
        ).strip()

        if craftsman.id in seen or not email:
            continue

        result.append(
            (
                craftsman,
                commission,
            )
        )
        seen.add(craftsman.id)

    return result


def ensure_process_thread(
    process_erp_id: int,
) -> ProcessInfoThread:
    thread = db.session.get(
        ProcessInfoThread,
        process_erp_id,
    )

    if thread is None:
        thread = ProcessInfoThread(
            process_erp_id=process_erp_id
        )
        db.session.add(thread)
        db.session.flush()

    return thread


def initial_process_note_id(process_erp_id, rows, existing_items):
    remote = {
        note_id: row for row in rows
        if (note_id := _integer_value(_row_value(row, "Id"))) is not None
    }
    note_ids = set(remote) | set(existing_items)
    if not note_ids:
        return None
    first_id = min(note_ids)
    existing = existing_items.get(first_id)
    if existing is not None and (
        existing.sender_user_id is not None
        or existing.sender_external_craftsman_id is not None
        or existing.direction != OFFICE_DIRECTION
    ):
        return None
    row = remote.get(first_id)
    body = str(_row_value(row, "Description") or "") if row is not None else existing.erp_body
    normalized = " ".join(body.split())
    if not normalized:
        return None
    descriptions = set()
    legacy_descriptions = set()
    for commission in Commission.query.filter(Commission.crafts_process_erp_id == process_erp_id).all():
        payload = commission.raw_payload if isinstance(commission.raw_payload, dict) else {}
        origin = payload.get("initial_process_description")
        if isinstance(origin, dict) and origin.get("process_erp_id") == process_erp_id:
            descriptions.add(" ".join(str(origin.get("body") or "").split()))
        else:
            legacy_descriptions.add(" ".join(str(commission.description or "").split()))
    return first_id if normalized in (descriptions or legacy_descriptions) else None


def sync_process_infos(
    process_erp_id: int,
    *,
    notify: bool,
    service: WowiportService | None = None,
) -> int:
    client = service or WowiportService()
    rows = client.get_process_notes(
        process_erp_id
    )
    thread = ensure_process_thread(
        process_erp_id
    )
    initial_sync = (
            thread.last_synced_at is None
    )
    should_notify = (
            notify
            and not initial_sync
    )

    existing_items = {
        item.erp_note_id: item
        for item in ProcessInfo.query.filter(
            ProcessInfo.process_erp_id
            == process_erp_id,
            ProcessInfo.erp_note_id.is_not(None),
        ).all()
    }
    initial_note_id = initial_process_note_id(process_erp_id, rows, existing_items)

    remote_ids: set[int] = set()
    changed_items: list[ProcessInfo] = []

    for row in rows:
        note_id = _integer_value(
            _row_value(row, "Id")
        )
        body = str(
            _row_value(row, "Description")
            or ""
        ).strip()

        if note_id is None or not body:
            continue

        remote_ids.add(note_id)
        item = existing_items.get(note_id)
        new_item = item is None

        if item is None:
            outgoing_candidates = [
                candidate
                for candidate
                in ProcessInfo.query.filter(
                    ProcessInfo.process_erp_id
                    == process_erp_id,
                    ProcessInfo.erp_note_id.is_(None),
                    or_(
                        ProcessInfo.sender_user_id.is_not(None),
                        ProcessInfo.sender_external_craftsman_id.is_not(None),
                    ),
                    ProcessInfo.erp_body == body,
                    ProcessInfo.state.in_(
                        (
                            "pending",
                            "failed",
                            "uncertain",
                        )
                    ),
                ).all()
                if note_id not in set(
                    candidate.erp_note_ids_before
                    or []
                )
            ]

            if len(outgoing_candidates) == 1:
                item = outgoing_candidates[0]
                item.erp_note_id = note_id
                item.erp_date = _date_value(
                    _row_value(row, "Date")
                )
                item.state = "synced"
                item.mail_state = "pending"
                item.mail_available_at = utc_now()
                item.last_error = None
                existing_items[note_id] = item
                if item.direction == OFFICE_DIRECTION:
                    from .process_info_notifications import notify_craftsmen
                    notify_craftsmen(item)
                continue

            item = ProcessInfo(
                process_erp_id=process_erp_id,
                erp_note_id=note_id,
                direction=OFFICE_DIRECTION,
                body=body,
                erp_body=body,
                author_name=_note_author(row),
                erp_date=_date_value(
                    _row_value(row, "Date")
                ),
                state="synced",
            )
            db.session.add(item)

        if (
            item.state == "initial_description"
            or (
                note_id == initial_note_id
                and item.sender_user_id is None
                and item.sender_external_craftsman_id is None
                and item.direction == OFFICE_DIRECTION
            )
        ):
            item.body = body
            item.erp_body = body
            item.author_name = item.author_name or _note_author(row)
            item.erp_date = _date_value(_row_value(row, "Date"))
            item.state = "initial_description"
            item.mail_state = "not_required"
            item.mail_available_at = None
            item.mail_recipients = []
            item.last_error = None
            if not new_item:
                ProcessInfoDelivery.query.filter(
                    ProcessInfoDelivery.process_info_id == item.id,
                    ProcessInfoDelivery.state.in_(("pending", "failed")),
                ).update({ProcessInfoDelivery.state: "cancelled"}, synchronize_session=False)
            existing_items[note_id] = item
            continue

        if new_item:
            changed_items.append(item)
            existing_items[note_id] = item
            continue

        if item.erp_body != body:
            item.erp_body = body

            if (
                    item.sender_user_id is None
                    and item.sender_external_craftsman_id is None
            ):
                item.body = body
            else:
                item.body = remove_process_info_origin(
                    body,
                    item.author_name,
                )

            item.version += 1

            if (
                    should_notify
                    and item.direction == CRAFTSMAN_DIRECTION
            ):
                item.mail_state = "pending"
                item.mail_attempt_count = 0
                item.mail_available_at = utc_now()

            changed_items.append(item)

        item.author_name = (
            item.author_name
            or _note_author(row)
        )
        item.erp_date = _date_value(
            _row_value(row, "Date")
        )
        item.state = "synced"
        item.last_error = None

    for item in existing_items.values():
        if (
            item.erp_note_id not in remote_ids
            and item.state == "synced"
        ):
            item.state = "deleted"

    now = utc_now()

    ProcessInfo.query.filter(
        ProcessInfo.process_erp_id
        == process_erp_id,
        ProcessInfo.state == "uncertain",
        ProcessInfo.updated_at
        < now - timedelta(minutes=10),
    ).update(
        {
            ProcessInfo.state: "failed",
            ProcessInfo.last_error: (
                "Die Übertragung wurde in "
                "Wowiport nicht gefunden."
            ),
        },
        synchronize_session=False,
    )

    thread.last_synced_at = now
    thread.next_sync_at = now + timedelta(
        minutes=max(
            settings.get(
                SettingKeys
                .PROCESS_INFO_SYNC_INTERVAL_MINUTES
            ),
            1,
        )
    )
    thread.last_error = None
    thread.updated_at = now

    db.session.flush()

    recipients = process_users(
        process_erp_id
    )
    external_recipients = (
        process_external_craftsmen(
            process_erp_id
        )
        if should_notify
        else []
    )

    if should_notify:
        from .push_service import (
            enqueue_process_info_push,
        )

        for item in changed_items:
            if (
                    item.direction
                    != OFFICE_DIRECTION
            ):
                continue

            if external_recipients:
                item.mail_state = "pending"
                item.mail_attempt_count = 0
                item.mail_available_at = utc_now()
                item.mail_recipients = None
                item.last_error = None

            for user, commission in recipients:
                enqueue_process_info_push(
                    user=user,
                    commission=commission,
                    info=item,
                    badge=unread_count_for_user(
                        user.id
                    ),
                )
    else:
        for item in changed_items:
            if (
                    item.direction
                    != OFFICE_DIRECTION
            ):
                continue

            for user, _ in recipients:
                mark_info_read(
                    item,
                    user.id,
                )

    return len(changed_items)


def create_office_info(
    commission: Commission,
    user: User,
    request_id: str,
    body: str,
) -> ProcessInfo:
    return _create_outgoing_info(
        commission=commission,
        request_id=request_id,
        body=body,
        sender_user_id=user.id,
        sender_external_craftsman_id=None,
        author_name=user.display_name,
        origin_name="MachMa!-Web",
        direction=OFFICE_DIRECTION,
    )


def create_outgoing_info(
    commission: Commission,
    user: User,
    request_id: str,
    body: str,
) -> ProcessInfo:
    return _create_outgoing_info(
        commission=commission,
        request_id=request_id,
        body=body,
        sender_user_id=user.id,
        sender_external_craftsman_id=None,
        author_name=user.display_name,
        origin_name="MachMa!",
    )


def create_external_outgoing_info(
    commission: Commission,
    external_craftsman: ExternalCraftsman,
    request_id: str,
    body: str,
    *,
    commit: bool = True,
) -> ProcessInfo:
    if (
        commission.craftsman_erp_id
        != external_craftsman.craftsman_erp_id
    ):
        raise ValueError(
            "Der Auftrag ist diesem "
            "Handwerker nicht zugeordnet."
        )

    return _create_outgoing_info(
        commission=commission,
        request_id=request_id,
        body=body,
        sender_user_id=None,
        sender_external_craftsman_id=(
            external_craftsman.id
        ),
        author_name=(
            external_craftsman.display_name
        ),
        origin_name=get_external_portal_name(),
        commit=commit,
    )


def _create_outgoing_info(
    commission: Commission,
    request_id: str,
    body: str,
    *,
    sender_user_id: int | None,
    sender_external_craftsman_id: int | None,
    author_name: str,
    origin_name: str,
    direction: str = CRAFTSMAN_DIRECTION,
    commit: bool = True,
) -> ProcessInfo:
    if commission.approval_state == "pending":
        raise ValueError("Vorgangsinformationen können erst nach der Auftragsfreigabe versendet werden.")
    process_erp_id = commission.crafts_process_erp_id

    if process_erp_id is None:
        raise ValueError(
            "Der Auftrag ist keinem Wowiport-Vorgang zugeordnet."
        )

    if (
        sender_user_id is None
    ) == (
        sender_external_craftsman_id is None
    ):
        raise ValueError("Der Absender ist nicht eindeutig.")

    normalized_id = normalize_request_id(request_id)
    normalized_body = normalize_info_body(body)
    existing = db.session.get(ProcessInfo, normalized_id)

    if existing is not None:
        if (
            existing.process_erp_id != process_erp_id
            or existing.sender_user_id != sender_user_id
            or existing.sender_external_craftsman_id
            != sender_external_craftsman_id
            or existing.direction != direction
            or existing.body != normalized_body
        ):
            raise ValueError(
                "Die Anfrage-ID wurde bereits verwendet."
            )
        return existing

    erp_body = (
        f"{author_name} ({origin_name}):\n"
        f"{normalized_body}"
    )

    item = ProcessInfo(
        id=normalized_id,
        process_erp_id=process_erp_id,
        sender_user_id=sender_user_id,
        sender_external_craftsman_id=sender_external_craftsman_id,
        direction=direction,
        body=normalized_body,
        erp_body=erp_body,
        author_name=author_name,
        state="pending",
        mail_state="not_required",
    )

    db.session.add(item)
    ensure_process_thread(process_erp_id)
    if commit:
        commit_mobile_changes()
    else:
        db.session.flush()
    return item


def write_outgoing_info(
    info_id: str,
    service: WowiportService | None = None,
) -> ProcessInfo:
    item = db.session.get(
        ProcessInfo,
        info_id,
    )

    if item is None:
        raise ValueError(
            "Die Information wurde "
            "nicht gefunden."
        )

    if item.state == "synced":
        return item

    client = service or WowiportService()

    try:
        rows = client.get_process_notes(
            item.process_erp_id
        )

        if item.erp_note_ids_before is None:
            item.erp_note_ids_before = [
                note_id
                for note_id in (
                    _integer_value(
                        _row_value(row, "Id")
                    )
                    for row in rows
                )
                if note_id is not None
            ]
            db.session.commit()

        candidates = [
            row
            for row in rows
            if (
                str(
                    _row_value(
                        row,
                        "Description",
                    )
                    or ""
                ).strip()
                == item.erp_body
                and _integer_value(
                    _row_value(row, "Id")
                )
                not in set(
                    item.erp_note_ids_before
                    or []
                )
            )
        ]

        if len(candidates) == 1:
            note_id = _integer_value(
                _row_value(
                    candidates[0],
                    "Id",
                )
            )

            if note_id is None:
                raise RuntimeError(
                    "Wowiport hat keine "
                    "Notiz-ID zurückgegeben."
                )

        elif item.state == "uncertain":
            raise RuntimeError(
                "Der Übertragungsstatus ist "
                "noch unklar. Die Information "
                "wird beim nächsten Abgleich "
                "geprüft."
            )

        else:
            result = (
                client.create_process_note(
                    item.process_erp_id,
                    item.erp_body,
                )
            )
            note_id = _integer_value(
                _row_value(result, "Id")
            )

            if note_id is None:
                raise RuntimeError(
                    "Wowiport hat keine "
                    "Notiz-ID zurückgegeben."
                )

    except Exception as exc:
        db.session.rollback()

        item = db.session.get(
            ProcessInfo,
            info_id,
        )

        if item is not None:
            item.state = (
                "uncertain"
                if (
                    item.state == "uncertain"
                    or isinstance(
                        exc,
                        requests.RequestException,
                    )
                )
                else "failed"
            )
            item.last_error = str(exc)[:4000]
            item.updated_at = utc_now()
            db.session.commit()

        raise

    item.erp_note_id = note_id
    item.state = "synced"
    item.erp_date = date.today()
    item.mail_state = "pending"
    item.mail_available_at = utc_now()
    item.last_error = None
    item.updated_at = utc_now()

    if item.direction == OFFICE_DIRECTION:
        from .process_info_notifications import notify_craftsmen
        notify_craftsmen(item)

    db.session.commit()
    return item


def mark_info_read(item: ProcessInfo, user_id: int) -> None:
    receipt = db.session.get(
        ProcessInfoRead, (item.id, user_id),
    )

    if receipt is None:
        db.session.add(ProcessInfoRead(
            process_info_id=item.id,
            user_id=user_id,
            read_version=item.version,
            read_verified=False,
        ))
    elif receipt.read_version < item.version:
        receipt.read_version = item.version
        receipt.read_verified = False


def mark_process_infos_read(
    process_erp_id: int,
    user_id: int,
    info_ids: list[str],
) -> None:
    if not commissions_for_process(
        process_erp_id,
        user_id,
    ):
        raise ValueError(
            "Der Vorgang ist diesem "
            "Benutzer nicht zugeordnet."
        )

    items = ProcessInfo.query.filter(
        ProcessInfo.id.in_(info_ids),
        ProcessInfo.process_erp_id
        == process_erp_id,
        ProcessInfo.direction
        == OFFICE_DIRECTION,
        ProcessInfo.state == "synced",
    ).order_by(ProcessInfo.id).with_for_update().all()

    for item in items:
        mark_info_read(
            item,
            user_id,
        )


def mark_all_process_infos_read(user_id: int) -> list[dict[str, Any]]:
    process_ids = db.select(Commission.crafts_process_erp_id).where(
        Commission.user_id == user_id,
        Commission.crafts_process_erp_id.is_not(None),
        Commission.deleted_at.is_(None),
        Commission.local_status != CommissionLocalStatus.DELETED.value,
        Commission.approval_state != "pending",
    ).distinct()
    messages = ProcessInfo.query.filter(
        ProcessInfo.process_erp_id.in_(process_ids),
        ProcessInfo.direction == OFFICE_DIRECTION,
        ProcessInfo.state == "synced",
    ).order_by(ProcessInfo.id).with_for_update().all()
    read_items = []
    for message in messages:
        read_items.append({"id": message.id, "version": message.version})
        receipt = db.session.get(ProcessInfoRead, (message.id, user_id))
        if receipt is not None and receipt.read_verified and receipt.read_version >= message.version:
            continue
        if receipt is None:
            receipt = ProcessInfoRead(process_info_id=message.id, user_id=user_id)
            db.session.add(receipt)
        receipt.read_version = max(receipt.read_version or 0, message.version)
        receipt.read_verified = True
        receipt.read_at = utc_now()
    return read_items


def is_info_unread(
    info: ProcessInfo,
    user_id: int,
) -> bool:
    if (
        info.direction != OFFICE_DIRECTION
        or info.state != "synced"
    ):
        return False

    receipt = db.session.get(
        ProcessInfoRead,
        (info.id, user_id),
    )

    return (
        receipt is None
        or receipt.read_version
        < info.version
    )


def unread_count_for_user(
    user_id: int,
) -> int:
    process_ids = (
        db.session.query(
            Commission.crafts_process_erp_id
        )
        .filter(
            Commission.user_id == user_id,
            Commission
            .crafts_process_erp_id
            .is_not(None),
            Commission.deleted_at.is_(None),
            Commission.approval_state != "pending",
            Commission.local_status
            != CommissionLocalStatus
            .DELETED.value,
        )
        .distinct()
        .subquery()
    )

    count = (
        db.session.query(
            func.count(
                distinct(ProcessInfo.id)
            )
        )
        .outerjoin(
            ProcessInfoRead,
            and_(
                ProcessInfoRead.process_info_id
                == ProcessInfo.id,
                ProcessInfoRead.user_id
                == user_id,
            ),
        )
        .filter(
            ProcessInfo.process_erp_id.in_(
                db.session.query(
                    process_ids.c
                    .crafts_process_erp_id
                )
            ),
            ProcessInfo.direction
            == OFFICE_DIRECTION,
            ProcessInfo.state == "synced",
            or_(
                ProcessInfoRead
                .process_info_id
                .is_(None),
                ProcessInfoRead.read_version
                < ProcessInfo.version,
            ),
        )
        .scalar()
    )

    return int(count or 0)


def unread_summary_for_user(
    user_id: int,
) -> dict[str, Any]:
    commissions = Commission.query.filter(
        Commission.user_id == user_id,
        Commission
        .crafts_process_erp_id
        .is_not(None),
        Commission.deleted_at.is_(None),
        Commission.approval_state != "pending",
        Commission.local_status
        != CommissionLocalStatus.DELETED.value,
    ).all()

    process_counts: dict[int, int] = {}
    commission_counts: dict[str, int] = {}

    for commission in commissions:
        process_id = (
            commission.crafts_process_erp_id
        )

        if process_id is None:
            continue

        if process_id not in process_counts:
            process_counts[process_id] = (
                _unread_count_for_process(
                    process_id,
                    user_id,
                )
            )

        commission_counts[
            str(commission.id)
        ] = process_counts[process_id]

    return {
        "total": sum(
            process_counts.values()
        ),
        "by_commission": commission_counts,
    }


def _unread_count_for_process(
    process_erp_id: int,
    user_id: int,
) -> int:
    count = (
        db.session.query(
            func.count(ProcessInfo.id)
        )
        .outerjoin(
            ProcessInfoRead,
            and_(
                ProcessInfoRead.process_info_id
                == ProcessInfo.id,
                ProcessInfoRead.user_id
                == user_id,
            ),
        )
        .filter(
            ProcessInfo.process_erp_id
            == process_erp_id,
            ProcessInfo.direction
            == OFFICE_DIRECTION,
            ProcessInfo.state == "synced",
            or_(
                ProcessInfoRead
                .process_info_id
                .is_(None),
                ProcessInfoRead.read_version
                < ProcessInfo.version,
            ),
        )
        .scalar()
    )

    return int(count or 0)


def sync_next_due_process() -> int:
    now = utc_now()

    thread = (
        ProcessInfoThread.query
        .filter(
            ProcessInfoThread.next_sync_at
            <= now
        )
        .order_by(
            ProcessInfoThread
            .next_sync_at
            .asc()
        )
        .first()
    )

    notify = True

    if thread is None:
        process_ids = [
            row[0]
            for row in db.session.query(
                Commission
                .crafts_process_erp_id
            )
            .filter(
                Commission
                .crafts_process_erp_id
                .is_not(None),
                Commission.deleted_at.is_(None),
                Commission.local_status
                != CommissionLocalStatus
                .DELETED.value,
            )
            .distinct()
            .all()
        ]

        existing_ids = {
            row[0]
            for row in db.session.query(
                ProcessInfoThread
                .process_erp_id
            ).all()
        }

        missing_id = next(
            (
                process_id
                for process_id in process_ids
                if process_id
                not in existing_ids
            ),
            None,
        )

        if missing_id is None:
            return 0

        thread = ProcessInfoThread(
            process_erp_id=missing_id
        )
        db.session.add(thread)
        db.session.commit()
        notify = False

    process_id = thread.process_erp_id

    try:
        sync_process_infos(
            process_id,
            notify=notify,
        )
        db.session.commit()

    except Exception as exc:
        db.session.rollback()

        thread = db.session.get(
            ProcessInfoThread,
            process_id,
        )

        if thread is None:
            thread = ProcessInfoThread(
                process_erp_id=process_id
            )
            db.session.add(thread)

        thread.next_sync_at = (
            utc_now()
            + timedelta(minutes=5)
        )
        thread.last_error = str(exc)[:4000]
        thread.updated_at = utc_now()

        db.session.commit()

        current_app.logger.exception(
            "process_info_sync_failed "
            "process_erp_id=%s",
            process_id,
        )

    return 1


def process_one_info_email() -> int:
    now = utc_now()

    ProcessInfo.query.filter(
        ProcessInfo.mail_state == "sending",
        ProcessInfo.updated_at
        < now - timedelta(minutes=15),
    ).update(
        {
            ProcessInfo.mail_state: "failed",
            ProcessInfo.mail_available_at: now,
        },
        synchronize_session=False,
    )
    db.session.commit()

    item = (
        ProcessInfo.query.filter(
            ProcessInfo.direction == OFFICE_DIRECTION,
            ProcessInfo.state == "synced",
            ProcessInfo.mail_state.in_(
                ("pending", "failed")
            ),
            ProcessInfo.mail_attempt_count < 5,
            ProcessInfo.mail_available_at
            <= now,
        )
        .order_by(
            ProcessInfo
            .mail_available_at
            .asc(),
            ProcessInfo.created_at.asc(),
        )
        .with_for_update(
            skip_locked=True
        )
        .first()
    )

    if item is None:
        db.session.rollback()
        return 0

    item.mail_state = "sending"
    item.mail_attempt_count += 1
    info_id = item.id

    db.session.commit()

    recipients: list[str] = []

    try:
        if (
            item.direction
            == CRAFTSMAN_DIRECTION
        ):
            recipients = (
                _responsible_official_emails(
                    item.process_erp_id
                )
            )

            if not recipients:
                raise RuntimeError(
                    "Für den Vorgang wurde "
                    "keine E-Mail-Adresse gefunden."
                )

            _send_process_info_email(
                item,
                recipients,
            )
        else:
            external_recipients = (
                process_external_craftsmen(
                    item.process_erp_id
                )
            )

            if not external_recipients:
                item.mail_state = "not_required"
                item.mail_recipients = []
                item.mail_available_at = None
                item.last_error = None
                item.updated_at = utc_now()
                db.session.commit()
                return 1

            for craftsman, commission in (
                external_recipients
            ):
                _send_external_process_info_email(
                    info=item,
                    craftsman=craftsman,
                    commission=commission,
                )
                recipients.append(
                    str(craftsman.email).strip()
                )

    except Exception as exc:
        db.session.rollback()

        item = db.session.get(
            ProcessInfo,
            info_id,
        )

        if item is not None:
            delay = min(
                60 * (
                    2 ** max(
                        item.mail_attempt_count - 1,
                        0,
                    )
                ),
                3600,
            )
            item.mail_state = "failed"
            item.mail_available_at = (
                utc_now()
                + timedelta(seconds=delay)
            )
            item.last_error = str(exc)[:4000]
            item.updated_at = utc_now()

            db.session.commit()

        current_app.logger.exception(
            "process_info_email_failed "
            "info_id=%s",
            info_id,
        )

        return 1

    item.mail_state = "sent"
    item.mail_recipients = sorted(
        set(recipients)
    )
    item.mail_available_at = None
    item.last_error = None
    item.updated_at = utc_now()

    db.session.commit()
    return 1


def process_process_info_work(*, pause=None) -> int:
    from .process_info_notifications import process_office_info_work

    processed = process_one_info_email()
    if pause and pause.active():
        return processed
    processed += sync_next_due_process()
    return processed + process_office_info_work(pause=pause)


def bootstrap_process_infos() -> tuple[int, int]:
    process_ids = [
        row[0]
        for row in db.session.query(
            Commission.crafts_process_erp_id
        )
        .filter(
            Commission
            .crafts_process_erp_id
            .is_not(None),
            Commission.deleted_at.is_(None),
            Commission.local_status
            != CommissionLocalStatus
            .DELETED.value,
        )
        .distinct()
        .all()
    ]

    changed = 0

    for process_id in process_ids:
        changed += sync_process_infos(
            process_id,
            notify=False,
        )
        db.session.commit()

    return len(process_ids), changed


def commission_notification_emails(
    commissions: list[Commission],
) -> list[str]:
    from .process_info_notifications import office_recipients

    return sorted({
        recipient.email
        for recipient in office_recipients(commissions)
    })


def _responsible_official_emails(
    process_erp_id: int,
) -> list[str]:
    return commission_notification_emails(
        commissions_for_process(
            process_erp_id
        )
    )


def send_commission_status_email(
    commission: Commission,
    *,
    event_name: str,
    reason: str,
    submitted_by_name: str,
    report_submitted_at: str | None = None,
) -> None:
    from .completion_notifications import completion_report_notification, send_report_email
    from .utils import ensure_utc

    if report_submitted_at is not None and (
        commission.completion_submitted_at is None
        or ensure_utc(commission.completion_submitted_at).isoformat() != report_submitted_at
    ):
        return
    recipients = commission_notification_emails(
        [commission]
    )

    if not recipients:
        raise RuntimeError(
            "Für den Auftrag wurde keine "
            "E-Mail-Adresse gefunden."
        )

    smtp_host = settings.get(
        SettingKeys.SMTP_HOST
    ).strip()
    smtp_port = settings.get(
        SettingKeys.SMTP_PORT
    )
    smtp_sender = settings.get(
        SettingKeys.SMTP_SENDER
    ).strip()

    if error := email_configuration_error(smtp_host, smtp_sender):
        raise RuntimeError(error)

    template_key = {
        "Auftrag abgelehnt": "commission_rejected",
        "Auftrag nicht erfolgreich abgeschlossen": "commission_unsuccessful",
    }.get(event_name)
    if template_key is None:
        raise ValueError("Für diesen Auftragsstatus ist keine E-Mail-Vorlage vorgesehen.")
    context = commission_email_context(commission)
    context.update({"craftsman_name": submitted_by_name or "", "reason": reason})
    message = EmailMessage()
    message["From"] = smtp_sender
    message["To"] = ", ".join(recipients)
    apply_email_template(message, template_key, context)

    send_report_email(
        completion_report_notification(commission),
        message,
        smtp_host=smtp_host,
        smtp_port=smtp_port,
    )


def _send_process_info_email(
    info: ProcessInfo,
    recipients: list[str],
) -> None:
    smtp_host = settings.get(
        SettingKeys.SMTP_HOST
    ).strip()
    smtp_port = settings.get(
        SettingKeys.SMTP_PORT
    )
    smtp_sender = settings.get(
        SettingKeys.SMTP_SENDER
    ).strip()

    if error := email_configuration_error(smtp_host, smtp_sender):
        raise RuntimeError(error)

    references = [
        (
            commission.erp_idnum
            or commission.code
            or str(commission.id)
        )
        for commission
        in commissions_for_process(
            info.process_erp_id
        )
    ]

    message = EmailMessage()
    message["From"] = smtp_sender
    message["To"] = ", ".join(recipients)

    sender_domain = (
        smtp_sender.rsplit("@", 1)[1]
        if "@" in smtp_sender
        else "datlaeuft.local"
    )
    message["Message-ID"] = (
        f"<process-info-{info.id}-v{info.version}"
        f"@{sender_domain}>"
    )

    apply_email_template(message, "process_internal", {
        "process_id": info.process_erp_id,
        "author_name": info.author_name or "",
        "commission_numbers": [str(reference) for reference in references],
        "message": info.body,
    })

    send_email(
        message,
        smtp_host=smtp_host,
        smtp_port=smtp_port,
    )


def _send_external_process_info_email(
    info: ProcessInfo,
    craftsman: ExternalCraftsman,
    commission: Commission,
) -> None:
    from .external_craftsman_service import (
        external_mail_configuration,
    )

    email = str(
        craftsman.email or ""
    ).strip()

    if not email:
        raise RuntimeError(
            "Für den externen Handwerker ist "
            "keine E-Mail-Adresse hinterlegt."
        )

    Address(addr_spec=email)

    (
        public_base_url,
        smtp_host,
        smtp_port,
        smtp_sender,
    ) = external_mail_configuration()

    commission_url = (
        f"{public_base_url}/auftragnehmer/"
        f"auftraege/{commission.public_id}"
    )
    message = EmailMessage()
    message["From"] = smtp_sender
    message["To"] = email

    sender_domain = (
        parseaddr(smtp_sender)[1].rpartition("@")[2]
        or "portal.invalid"
    )
    message["Message-ID"] = (
        f"<external-process-info-{info.id}-v{info.version}-"
        f"{craftsman.id}@{sender_domain}>"
    )

    context = commission_email_context(commission)
    context.update({
        "recipient_name": craftsman.display_name or "",
        "author_name": info.author_name or "",
        "message": info.body,
        "commission_url": commission_url,
    })
    apply_email_template(message, "process_external", context)

    send_external_email(
        message,
        smtp_host=smtp_host,
        smtp_port=smtp_port,
    )


def _row_value(
    row: Any,
    name: str,
) -> Any:
    if not isinstance(row, dict):
        return None

    target = (
        name.replace("_", "").casefold()
    )

    for key, value in row.items():
        normalized_key = (
            str(key)
            .replace("_", "")
            .casefold()
        )

        if normalized_key == target:
            return value

    return None


def _integer_value(
    value: Any,
) -> int | None:
    try:
        result = int(value)
    except (TypeError, ValueError):
        return None

    return result if result > 0 else None


def _date_value(
    value: Any,
) -> date | None:
    if isinstance(value, date):
        return value

    try:
        return date.fromisoformat(
            str(value)[:10]
        )
    except (TypeError, ValueError):
        return None


def _note_author(
    row: dict[str, Any],
) -> str:
    user = _row_value(row, "User")

    if isinstance(user, dict):
        value = _row_value(
            user,
            "UserName",
        )

        if value:
            return str(value)

    return "Sachbearbeitung"
