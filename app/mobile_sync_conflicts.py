import json

from flask import current_app, request, url_for
from sqlalchemy import or_, tuple_
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import joinedload

from .extensions import db
from .models import MobileSyncConflict, MobileSyncOperation, utc_now
from .sync_window import SyncWindow
from .utils import ensure_utc, format_local_datetime


FIELD_LABELS = {
    "local_status": "Auftragsstatus", "assigned_user": "Zugeordneter Benutzer",
    "can_edit": "Bearbeitungsrecht", "is_actionable": "Bearbeitung möglich",
    "is_high_priority": "Hohe Priorität", "id": "ID", "email": "E-Mail",
    "display_name": "Name", "craftsman_erp_id": "Handwerker-ID in Wowiport",
    "is_admin": "Administrator", "is_foreman": "Vorarbeiter",
    "can_review_work": "Prüfberechtigung", "requires_commission_approval": "Freigabe erforderlich",
    "accepted_appointment_from": "Terminbeginn", "accepted_appointment_to": "Terminende",
    "accepted_appointment_comment": "Terminvermerk", "accepted_appointment_is_manual": "Manueller Termin",
    "accepted_appointment_has_time": "Termin mit Uhrzeit", "minutes": "Minuten",
    "service_date": "Leistungsdatum", "note": "Notiz", "caption": "Bildunterschrift",
    "quantity": "Menge", "review_status": "Prüfstatus", "updated_at": "Geändert am",
    "completed": "Erfolgreich abgeschlossen", "tenant_charge": "Mieterbelastung", "reason": "Begründung",
}
STATUS_LABELS = {
    "recorded": "Erfasst", "waiting_for_approval": "Wartet auf Freigabe",
    "waiting_for_acceptance": "Wartet auf Annahme", "open": "Offen", "in_progress": "In Bearbeitung",
    "completion_review": "Abschlussprüfung", "tenant_charge_review": "Mieterbelastung prüfen",
    "done": "Erledigt", "awaiting_invoice": "Wartet auf Rechnung", "canceled": "Storniert", "deleted": "Gelöscht",
}
LOCAL_FIELDS = {
    "completed", "tenant_charge", "reason", "minutes", "service_date", "note", "caption",
    "quantity", "usage_status", "task_template_id", "deviation_reason", "date", "time", "comment",
    "work_minutes", "waiting_minutes", "material_minutes", "travel_minutes", "documentation_minutes", "extra_minutes",
}


def bounded_value(value):
    budget = {"nodes": 512, "characters": 16000, "truncated": False}

    def limit(item, depth=0):
        budget["nodes"] -= 1
        if budget["nodes"] < 0 or budget["characters"] <= 0 or depth > 8:
            budget["truncated"] = True
            return "…"
        if isinstance(item, str):
            length = min(1000, budget["characters"])
            budget["characters"] -= min(len(item), length)
            if len(item) > length:
                budget["truncated"] = True
                return item[:length] + "…"
            return item
        if isinstance(item, dict):
            result = {}
            for index, (key, child) in enumerate(item.items()):
                if index >= 40 or budget["nodes"] <= 0 or budget["characters"] <= 0:
                    budget["truncated"] = True
                    break
                safe_key = str(key)[:80]
                budget["truncated"] |= len(str(key)) > 80
                budget["characters"] -= len(safe_key)
                result[safe_key] = limit(child, depth + 1)
            return result
        if isinstance(item, list):
            result = []
            for child in item:
                if len(result) >= 40 or budget["nodes"] <= 0 or budget["characters"] <= 0:
                    budget["truncated"] = True
                    break
                result.append(limit(child, depth + 1))
            return result
        return item

    result = limit(value)
    return result, budget["truncated"]


def store_mobile_sync_conflict(user_id, operation_id, commission_id, method, path, base_path, base, current, local, *, predecessor_id=None, submitted_base=None):
    details = {}
    truncated = False
    for key, value in (("base", base), ("current", current), ("local", {key: value for key, value in local.items() if key in LOCAL_FIELDS})):
        details[key], shortened = bounded_value(value)
        truncated |= shortened
    details["predecessor_id"] = predecessor_id
    if predecessor_id is not None:
        details["submitted_base"], shortened = bounded_value(submitted_base)
        truncated |= shortened
    details["truncated"] = truncated
    now = utc_now()
    for attempt in range(2):
        db.session.rollback()
        try:
            row = db.session.get(MobileSyncConflict, (user_id, operation_id), with_for_update=True, populate_existing=True)
            if row is None:
                row = MobileSyncConflict(user_id=user_id, operation_id=operation_id, first_seen_at=now, attempts=0)
                db.session.add(row)
            row.first_seen_at = min(ensure_utc(row.first_seen_at), now)
            if row.last_seen_at is None or ensure_utc(row.last_seen_at) <= now:
                row.commission_id = commission_id
                row.method = method
                row.path = path[:512]
                row.base_path = base_path[:512]
                row.details = details
                row.last_seen_at = now
            row.attempts += 1
            receipt = db.session.get(MobileSyncOperation, (user_id, operation_id), with_for_update=True, populate_existing=True)
            if receipt is not None:
                row.resolved_at = row.resolved_at or utc_now()
            db.session.commit()
            return
        except (IntegrityError, OperationalError):
            db.session.rollback()
            if attempt == 0:
                continue
            current_app.logger.exception("mobile_conflict_storage_failed user_id=%s operation_id=%s", user_id, operation_id)
        except Exception:
            db.session.rollback()
            current_app.logger.exception("mobile_conflict_storage_failed user_id=%s operation_id=%s", user_id, operation_id)
            return


def resolve_mobile_sync_conflict(user_id, operation_id):
    db.session.rollback()
    try:
        row = db.session.get(MobileSyncConflict, (user_id, operation_id))
        if row is not None and row.resolved_at is None:
            row = db.session.get(MobileSyncConflict, (user_id, operation_id), with_for_update=True, populate_existing=True)
        if row is not None and row.resolved_at is None:
            row.resolved_at = utc_now()
            db.session.commit()
        else:
            db.session.rollback()
    except Exception:
        db.session.rollback()
        current_app.logger.exception("mobile_conflict_resolution_failed user_id=%s operation_id=%s", user_id, operation_id)


def comparison_rows(base, current):
    from .mobile_sync import same_value

    missing = object()
    rows = []

    def display(value, field):
        if value is missing:
            return "Nicht übermittelt"
        if value is None:
            return "–"
        if type(value) is bool:
            return "Ja" if value else "Nein"
        if field == "local_status" and isinstance(value, str):
            return STATUS_LABELS.get(value, value)
        return json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True)

    def compare(left, right, path=()):
        if isinstance(left, dict) and isinstance(right, dict):
            for key in sorted(left.keys() | right.keys()):
                compare(left.get(key, missing), right.get(key, missing), (*path, key))
            return
        field = path[-1] if path else ""
        rows.append({
            "field": " · ".join(FIELD_LABELS.get(key, key) for key in path) or "Vergleichswert",
            "base": display(left, field), "current": display(right, field),
            "changed": left is missing or right is missing or not same_value(left, right),
        })

    compare(base, current)
    return rows


def mobile_sync_conflict_context(window=None):
    window = window or SyncWindow(utc_now())
    state = request.args.get("conflict_state", "all")
    choices = {"all": "Alle Konflikte", "unconfirmed": "Erfolg nicht bestätigt", "resolved": "Erfolgreich bestätigt"}
    if state not in choices:
        state = "all"
    query = MobileSyncConflict.query.options(
        joinedload(MobileSyncConflict.user), joinedload(MobileSyncConflict.commission),
    ).filter(window.includes(MobileSyncConflict.last_seen_at))
    has_receipt = db.select(MobileSyncOperation.user_id).where(
        MobileSyncOperation.user_id == MobileSyncConflict.user_id,
        MobileSyncOperation.operation_id == MobileSyncConflict.operation_id,
    ).exists()
    confirmed = or_(MobileSyncConflict.resolved_at.isnot(None), has_receipt)
    if state != "all":
        query = query.filter(~confirmed if state == "unconfirmed" else confirmed)
    pagination = query.order_by(MobileSyncConflict.last_seen_at.desc(), MobileSyncConflict.user_id, MobileSyncConflict.operation_id).paginate(
        page=max(1, request.args.get("conflict_page", 1, type=int)), per_page=20, error_out=False,
    )
    keys = [(row.user_id, row.operation_id) for row in pagination.items]
    receipts = {
        (user_id, operation_id): created_at for user_id, operation_id, created_at in db.session.execute(
            db.select(MobileSyncOperation.user_id, MobileSyncOperation.operation_id, MobileSyncOperation.created_at).where(
                tuple_(MobileSyncOperation.user_id, MobileSyncOperation.operation_id).in_(keys),
            )
        )
    } if keys else {}

    def page_url(page, selected_state=state):
        values = request.args.to_dict()
        values.update(conflict_page=page, conflict_state=selected_state)
        return url_for("admin.sync_health", **values, _anchor="mobile-sync-conflicts")

    return {
        "items": [{
            "row": row, "user_name": row.user.display_name,
            "first_seen": format_local_datetime(row.first_seen_at), "last_seen": format_local_datetime(row.last_seen_at),
            "confirmed": row.resolved_at is not None or (row.user_id, row.operation_id) in receipts,
            "resolved_at": format_local_datetime(row.resolved_at or receipts.get((row.user_id, row.operation_id))),
            "comparison": comparison_rows(row.details.get("base"), row.details.get("current")),
        } for row in pagination.items],
        "pagination": pagination, "page_url": page_url, "choices": choices, "state": state,
    }
