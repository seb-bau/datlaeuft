from dataclasses import dataclass

from flask import abort, g, request, url_for
from flask_login import current_user
from sqlalchemy import or_, select

from .extensions import db
from .models import (
    Commission, CommissionLocalStatus, utc_now,
    CommissionTenantNotification, ErpOutboxOperation, ErpOutboxState,
    InventoryItem, InventoryMovement, Invoice, InvoiceStatus, TicketMirror,
    TimeEntry, User, UserJurisdictionPersonMapping, WebhookEvent,
    WowiEconomicUnit, WowiEconomicUnitJurisdiction, WowiResponsibleOfficial,
)
from .sync_window import SyncWindow
from .ticket_filters import open_tickets_query
from .workflow_notifications import overdue_commission_filter


@dataclass(frozen=True)
class DashboardTile:
    key: str
    title: str
    counter: str
    endpoint: str
    permission: str = "review"
    scope: str | None = "official"
    default_scope: str = "all"
    status: str | None = None
    color: str = ""


TILES = (
    DashboardTile("invoices", "Rechnungen in Zuständigkeit", "my_invoice_count", "invoices", "invoice", "invoice", "mine"),
    DashboardTile("tickets", "Offene Tickets", "my_open_ticket_count", "tickets", "foreman", "ticket", "mine"),
    DashboardTile("rejected", "Abgelehnte Aufträge", "rejected_review_count", "commission_reviews", status="rejected", color="danger"),
    DashboardTile("completion_review", "Nicht abgeschlossene Aufträge", "completion_review_count", "commission_reviews", status="completion_review", color="danger"),
    DashboardTile("overdue", "Durchführungszeitraum überschritten", "overdue_review_count", "commission_reviews", status="overdue", color="warning"),
    DashboardTile("approval", "Freigabe ausstehend", "approval_review_count", "commission_reviews", scope="approver", status="waiting_for_approval", color="warning"),
    DashboardTile("sync", "Synchronisierungsprobleme", "sync_problem_count", "sync_health", "admin", None),
    DashboardTile("tenant_charge", "Mieterbelastungen", "tenant_charge_review_count", "commission_reviews", status="tenant_charge_review", color="warning"),
    DashboardTile("commissions", "Offene Aufträge", "open_count", "commissions", "all"),
    DashboardTile("time", "Zu prüfende Stundenzettel", "review_count", "performance_reviews", scope="booking"),
    DashboardTile("material", "Zu prüfende Materialbuchungen", "material_review_count", "performance_reviews", scope="booking"),
    DashboardTile("stock", "Artikel unter Mindestbestand", "low_stock_count", "inventory", "all", None),
)

SCOPE_LABELS = {
    "invoice": "Zuständig", "ticket": "Zugewiesene Sachbearbeiter",
    "official": "Zuständige Sachbearbeiter", "approver": "Vorgesehene Freigeber",
    "booking": "Buchende Mitarbeiter",
}


def available_tiles(user):
    permissions = {
        "all": True, "admin": user.is_admin,
        "foreman": user.is_admin or user.is_foreman,
        "invoice": user.is_admin or user.can_manage_invoices,
        "review": user.can_review_work,
    }
    return [tile for tile in TILES if permissions[tile.permission]]


def tile_preferences(tile, user):
    stored = user.dashboard_preferences
    tiles = stored.get("tiles", {}) if isinstance(stored, dict) else {}
    value = tiles.get(tile.key, {}) if isinstance(tiles, dict) else {}
    if not isinstance(value, dict):
        value = {}
    mode = value.get("scope", tile.default_scope)
    if not isinstance(mode, str) or mode not in {"mine", "selected", "all"}:
        mode = "selected"
    raw_ids = value.get("user_ids", [])
    user_ids = sorted({item for item in raw_ids if type(item) is int and item > 0}) if isinstance(raw_ids, list) else []
    return {"visible": value.get("visible", True) is not False, "scope": mode, "user_ids": user_ids}


def preference_selection(value):
    if value["scope"] == "selected":
        return [str(item) for item in value["user_ids"]]
    return [value["scope"]]


def parse_user_selection(values, default="all"):
    if values is None:
        return [default]
    if len(values) > 200:
        abort(400, description="Es wurden zu viele Benutzer ausgewählt.")
    result = []
    for value in values:
        value = str(value).strip()
        if value not in {"all", "mine"} and not (value.isascii() and value.isdecimal() and len(value) <= 19 and 0 < int(value) < 2 ** 63):
            abort(400, description="Die Benutzerauswahl ist ungültig.")
        if value not in {"all", "mine"}:
            value = str(int(value))
        result.append("mine" if value == str(current_user.id) else value)
    return ["all"] if "all" in result else list(dict.fromkeys(result))


def request_user_selection():
    present = "scope_user" in request.args or "scope_present" in request.args
    return parse_user_selection(request.args.getlist("scope_user") if present else None)


def selected_user_ids(selection):
    if "all" in selection:
        return None
    return sorted({current_user.id if value == "mine" else int(value) for value in selection})


def scope_context(kind, selection):
    options = {"all": "Alle sichtbaren Vorgänge", "mine": "Ich"}
    for user in User.query.order_by(User.display_name, User.id).all():
        if user.id != current_user.id and user.is_active:
            options[str(user.id)] = user.display_name
    for value in selection:
        options.setdefault(value, f"Nicht verfügbar (Benutzer {value})")
    names = [options[value] for value in selection]
    return {
        "scope_options": options, "selected_scope_users": selection,
        "scope_label": SCOPE_LABELS[kind],
        "scope_summary": names[0] if len(names) == 1 else f"{len(names)} Benutzer ausgewählt",
    }


def selected_person_ids(user_ids):
    mappings = dict(db.session.query(
        UserJurisdictionPersonMapping.jurisdiction_person_erp_id,
        UserJurisdictionPersonMapping.user_id,
    ).filter(UserJurisdictionPersonMapping.active.is_(True)).all())
    result = {person_id for person_id, user_id in mappings.items() if user_id in user_ids}
    for user in User.query.filter(User.id.in_(user_ids)).all():
        if user.person_erp_id is not None and mappings.get(user.person_erp_id, user.id) == user.id:
            result.add(user.person_erp_id)
    return result


def ticket_owner_erp_ids(user):
    person_ids = selected_person_ids([user.id])
    if not person_ids:
        return set()
    result = set(db.session.scalars(select(WowiResponsibleOfficial.user_erp_id).where(
        WowiResponsibleOfficial.active.is_(True), WowiResponsibleOfficial.person_erp_id.in_(person_ids),
    )).all())
    result.update(db.session.scalars(select(WowiEconomicUnitJurisdiction.responsible_user_erp_id).join(
        WowiEconomicUnit, WowiEconomicUnit.id == WowiEconomicUnitJurisdiction.economic_unit_id,
    ).where(
        WowiEconomicUnit.active.is_(True), WowiEconomicUnit.universal_responsibility.is_(False),
        WowiEconomicUnitJurisdiction.active.is_(True), WowiEconomicUnitJurisdiction.responsible_person_erp_id.in_(person_ids),
    )).all())
    result.update(db.session.scalars(select(WowiEconomicUnit.universal_responsible_user_erp_id).where(
        WowiEconomicUnit.active.is_(True), WowiEconomicUnit.universal_responsibility.is_(True),
        WowiEconomicUnit.universal_responsible_person_erp_id.in_(person_ids),
    )).all())
    return result - {None}


def apply_user_scope(query, kind, selection):
    user_ids = selected_user_ids(selection)
    if user_ids is None:
        return query
    if kind == "invoice":
        return query.filter(Invoice.responsible_user_id.in_(user_ids))
    if kind == "approver":
        return query.filter(Commission.approval_approver_user_id.in_(user_ids))
    if kind == "ticket":
        erp_ids = set()
        for user in User.query.filter(User.id.in_(user_ids)).all():
            erp_ids.update(ticket_owner_erp_ids(user))
        return query.filter(TicketMirror.assigned_user_erp_id.in_(erp_ids))
    if kind in {"time", "material"}:
        model = TimeEntry if kind == "time" else InventoryMovement
        return query.filter(model.user_id.in_(user_ids))
    person_ids = selected_person_ids(user_ids)
    official_ids = set(db.session.scalars(select(WowiResponsibleOfficial.erp_id).where(
        WowiResponsibleOfficial.active.is_(True), WowiResponsibleOfficial.person_erp_id.in_(person_ids),
    )).all())
    official_ids.update(db.session.scalars(select(WowiEconomicUnitJurisdiction.responsible_official_erp_id).where(
        WowiEconomicUnitJurisdiction.active.is_(True), WowiEconomicUnitJurisdiction.responsible_person_erp_id.in_(person_ids),
    )).all())
    official_ids.update(db.session.scalars(select(WowiEconomicUnit.universal_responsible_official_erp_id).where(
        WowiEconomicUnit.active.is_(True), WowiEconomicUnit.universal_responsibility.is_(True),
        WowiEconomicUnit.universal_responsible_person_erp_id.in_(person_ids),
    )).all())
    return query.filter(or_(
        Commission.local_official_user_id.in_(user_ids),
        db.and_(Commission.local_official_user_id.is_(None), Commission.responsible_official_repair_erp_id.in_(official_ids - {None})),
    ))


def open_commissions_query():
    return Commission.query.filter(
        Commission.deleted_at.is_(None), Commission.review_resolved_at.is_(None),
        Commission.local_status.notin_(("done", "canceled", "deleted")),
    )


def commission_review_query():
    query = Commission.query.filter(
        Commission.deleted_at.is_(None), Commission.local_status != CommissionLocalStatus.CANCELED.value,
        Commission.review_resolved_at.is_(None),
        or_(Commission.local_status.in_(("completion_review", "tenant_charge_review")),
            overdue_commission_filter(), Commission.approval_state == "pending"),
    )
    return query if current_user.can_review_work else query.filter(Commission.id.is_(None))


def filter_review_status(query, status):
    if status == "rejected":
        return query.filter(Commission.rejected_at.is_not(None))
    if status == "overdue":
        return query.filter(overdue_commission_filter())
    if status == "waiting_for_approval":
        return query.filter(Commission.approval_state == "pending")
    if status in {"completion_review", "tenant_charge_review"}:
        query = query.filter(Commission.local_status == status)
        if status == "completion_review":
            query = query.filter(Commission.rejected_at.is_(None))
    return query


def active_invoices_query(query=None):
    return (query if query is not None else Invoice.query).filter(
        Invoice.status.in_((InvoiceStatus.DRAFT.value, InvoiceStatus.FINALIZED.value)),
        Invoice.completed_at.is_(None),
    )


def pending_bookings_query(kind, selection):
    model = TimeEntry if kind == "time" else InventoryMovement
    query = model.query.filter(model.review_status == "needs_review")
    if kind == "time":
        query = query.filter(or_(TimeEntry.commission.has(Commission.deleted_at.is_(None)), TimeEntry.safety_inspection_job_id.is_not(None)))
    else:
        query = query.filter(InventoryMovement.commission.has(Commission.deleted_at.is_(None)), InventoryMovement.movement_type == "withdrawal")
    return apply_user_scope(query, kind, selection)


def performance_rows(commission_ids):
    from .performance_review_service import performance_review_rows
    if not hasattr(g, "dashboard_performance_rows"):
        g.dashboard_performance_rows = {}
    key = frozenset(commission_ids)
    if key not in g.dashboard_performance_rows:
        g.dashboard_performance_rows[key] = performance_review_rows(commission_ids)
    return g.dashboard_performance_rows[key]


def pending_booking_ids(kind, selection, rows=None):
    pending = pending_bookings_query(kind, selection).all()
    pending_ids = {item.id for item in pending}
    if rows is None:
        rows = performance_rows({item.commission_id for item in pending if item.commission_id is not None})
    collection = "entries" if kind == "time" else "movements"
    result = {
        item.id for row in rows
        if row["status"] == "needs_review"
        for item in row[collection]
        if item.id in pending_ids
    }
    if kind == "time":
        result.update(item.id for item in pending if item.safety_inspection_job_id is not None)
    return result


def sync_problem_count():
    window = SyncWindow(utc_now())
    return (
        ErpOutboxOperation.query.filter(
            ErpOutboxOperation.state == ErpOutboxState.FAILED.value,
            window.includes(ErpOutboxOperation.created_at),
        ).count()
        + WebhookEvent.query.filter(
            WebhookEvent.processed.is_(False), WebhookEvent.attempt_count > 0,
            window.includes(WebhookEvent.received_at),
        ).count()
        + Commission.query.filter(
            Commission.deleted_at.is_(None), or_(*window.commission_errors()),
        ).count()
        + CommissionTenantNotification.query.filter(
            CommissionTenantNotification.state == "failed", window.tenant_notifications(),
        ).count()
    )


def tile_count(tile, selection):
    if tile.key == "invoices":
        return apply_user_scope(active_invoices_query(), "invoice", selection).count()
    if tile.key == "tickets":
        return apply_user_scope(open_tickets_query(TicketMirror.query), "ticket", selection).count()
    if tile.key == "commissions":
        return apply_user_scope(open_commissions_query(), "official", selection).count()
    if tile.key in {"time", "material"}:
        return len(pending_booking_ids(tile.key, selection))
    if tile.key == "stock":
        return InventoryItem.query.filter(InventoryItem.reorder_level > 0, InventoryItem.stock_quantity < InventoryItem.reorder_level).count()
    if tile.key == "sync":
        return sync_problem_count()
    return apply_user_scope(filter_review_status(commission_review_query(), tile.status), tile.scope, selection).count()


def tile_url(tile, selection):
    args = {"dashboard": tile.key}
    if tile.key == "invoices":
        args.update(responsible=selection, responsible_present=1, creator="all", status="active")
    elif tile.key == "tickets":
        args.update(owner="all", state="open", scope_user=selection, scope_present=1)
    elif tile.key == "commissions":
        args.update(view="active", scope_user=selection, scope_present=1)
    elif tile.key in {"time", "material"}:
        args.update(status="needs_review", booking_kind=tile.key, scope_user=selection, scope_present=1)
    elif tile.status:
        args.update(status=tile.status, scope_user=selection, scope_present=1)
    elif tile.key == "stock":
        args["stock"] = "low"
    return url_for("admin." + tile.endpoint, **args)


def dashboard_context():
    users = [user for user in User.query.order_by(User.display_name, User.id).all() if user.is_active]
    choices = {user.id: user.display_name + (" (ich)" if user.id == current_user.id else "") for user in users}
    tiles = []
    counters = {tile.counter: 0 for tile in TILES}
    for tile in available_tiles(current_user):
        value = tile_preferences(tile, current_user)
        can_link = tile.permission != "all" or current_user.is_admin or current_user.is_foreman
        selection = parse_user_selection(preference_selection(value)) if can_link else [tile.default_scope]
        count = tile_count(tile, selection) if value["visible"] else None
        if count is not None:
            counters[tile.counter] = count
        selected_choices = dict(choices)
        for user_id in value["user_ids"]:
            selected_choices.setdefault(user_id, f"Nicht verfügbar (Benutzer {user_id})")
        labels = {"all": "Alle sichtbaren Vorgänge", "mine": "Ich", **{str(key): name for key, name in selected_choices.items()}}
        tiles.append({
            "definition": tile, **value, "count": count,
            "url": tile_url(tile, selection) if can_link else None,
            "scope_text": ", ".join(labels[item] for item in selection) if tile.scope else "Gesamtbestand",
            "scope_label": SCOPE_LABELS.get(tile.scope, ""), "user_choices": selected_choices,
            "configurable_scope": bool(tile.scope) and can_link,
        })
    return {"dashboard_tiles": tiles, **counters}


def save_dashboard_preferences(form):
    user = User.query.filter_by(id=current_user.id).populate_existing().with_for_update().one()
    if form.get("action") == "reset":
        user.dashboard_preferences = None
        db.session.commit()
        return
    allowed = {tile.key: tile for tile in available_tiles(user)}
    if set(form.getlist("visible")) - allowed.keys():
        raise ValueError("Die ausgewählten Kacheln sind nicht verfügbar.")
    for name in form:
        if name.startswith(("scope_", "users_")) and name.split("_", 1)[1] not in allowed:
            raise ValueError("Die ausgewählte Kachel ist nicht verfügbar.")
    stored = user.dashboard_preferences
    previous = stored.get("tiles", {}) if isinstance(stored, dict) else {}
    tiles = dict(previous) if isinstance(previous, dict) else {}
    for key, tile in allowed.items():
        previous_value = tile_preferences(tile, user)
        mode = form.get("scope_" + key, previous_value["scope"])
        if mode not in {"mine", "selected", "all"}:
            raise ValueError("Der Benutzerumfang ist ungültig.")
        values = form.getlist("users_" + key)
        if len(values) > 200 or any(not value.isascii() or not value.isdecimal() or len(value) > 19 or not 0 < int(value) < 2 ** 63 for value in values):
            raise ValueError("Die Benutzerauswahl ist ungültig.")
        user_ids = sorted({int(value) for value in values})
        can_scope = bool(tile.scope) and (tile.permission != "all" or user.is_admin or user.is_foreman)
        if can_scope and mode == "selected":
            selected = User.query.filter(User.id.in_(user_ids)).all()
            if not user_ids or len(selected) != len(user_ids) or any(not item.is_active for item in selected):
                raise ValueError(f"Bitte für „{tile.title}“ mindestens einen verfügbaren Benutzer auswählen.")
        tiles[key] = {
            "visible": key in form.getlist("visible"),
            "scope": mode if can_scope else tile.default_scope,
            "user_ids": user_ids if can_scope else [],
        }
    user.dashboard_preferences = {"version": 1, "tiles": tiles}
    db.session.commit()
