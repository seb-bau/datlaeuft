from datetime import date
from hashlib import sha256
import json

from flask import current_app
from itsdangerous import URLSafeTimedSerializer
from sqlalchemy.orm import selectinload
from sqlalchemy.orm.attributes import set_committed_value

from .audit import audit
from .extensions import db
from .models import (
    CraftActivity,
    Playground,
    PlaygroundEquipment,
    SafetyInspectionGroup,
    SafetyInspectionSchedule,
    SafetyInspectionTemplate,
    TimeTaskTemplate,
    User,
    WowiCommissionType,
    WowiDepartment,
)
from .playground_service import (
    INSPECTION_KINDS,
    due_playground_periods,
    equipment_components,
    generate_playground_inspections,
    inspection_labels,
    published_component,
    scope_equipment,
    validate_playground_plan,
)

REFERENCES = {
    "template_id": SafetyInspectionTemplate,
    "schedule_id": SafetyInspectionSchedule,
    "department_id": WowiDepartment,
    "fallback_user_id": User,
    "corrective_craft_activity_id": CraftActivity,
    "corrective_task_template_id": TimeTaskTemplate,
    "corrective_commission_type_erp_id": WowiCommissionType,
}
FLAGS = {"automatic_archive": True, "due_at_period_start": False}


def bulk_signer():
    return URLSafeTimedSerializer(current_app.secret_key, salt="playground-bulk-plans")


def bulk_form(values):
    result = {"scope": values["scope"], "playground_ids": values.get("playground_ids", [])}
    result["kinds"] = list(values["plans"])
    for kind, options in values["plans"].items():
        for key, value in {**FLAGS, **options}.items():
            result[f"{kind}_{key}"] = value
    return result


def read_bulk_form(form):
    def identifier(value):
        if not value.isdecimal() or len(value) > 10:
            raise ValueError("Bitte gültige Zuordnungen auswählen.")
        return int(value)

    plans = {}
    for kind in form.getlist("kinds"):
        if kind not in INSPECTION_KINDS or kind in plans:
            raise ValueError("Bitte jede Prüfart höchstens einmal auswählen.")
        prefix = kind + "_"
        options = {key: identifier(form[prefix + key]) for key in REFERENCES if form.get(prefix + key)}
        options.update({key: prefix + key in form for key in FLAGS})
        options["first_period_start"] = form.get(prefix + "first_period_start")
        plans[kind] = options
    return {
        "scope": form.get("scope"),
        "playground_ids": [identifier(value) for value in form.getlist("playground_ids")],
        "plans": plans,
    }


def plan_settings(options):
    allowed = REFERENCES.keys() | FLAGS.keys() | {"first_period_start"}
    if not isinstance(options, dict) or not options.keys() <= allowed:
        raise ValueError("Ungültige Felder für die Prüfart.")
    try:
        start = date.fromisoformat(options.get("first_period_start"))
    except (ValueError, TypeError):
        raise ValueError("Bitte den Beginn der ersten Prüfperiode angeben.") from None
    settings = {"first_period_start": start}
    for key, default in FLAGS.items():
        value = options.get(key, default)
        if type(value) is not bool:
            raise ValueError("Schalter müssen als true oder false angegeben werden.")
        settings[key] = value
    refs = {}
    for key, model in REFERENCES.items():
        if key not in options and key not in ("template_id", "schedule_id"):
            continue
        value = options.get(key)
        if type(value) is not int or not 0 < value < 2**31:
            raise ValueError("Bitte Platzbaustein, Zeitplan und gültige Zuordnungen auswählen.")
        if model is WowiCommissionType:
            ref = model.query.filter_by(erp_id=value).one_or_none()
        else:
            ref = db.session.get(model, value)
        if ref is None:
            raise ValueError("Eine ausgewählte Zuordnung existiert nicht mehr.")
        if model is WowiCommissionType:
            if not ref.active:
                raise ValueError("Die Auftragsart ist deaktiviert.")
        else:
            refs[key.removesuffix("_id")] = ref
        settings[key] = value
    return settings, refs


def check_components(kind, devices, cache):
    errors = []
    versions = {}
    for type_id, device in sorted({item.equipment_type_id: item for item in devices}.items()):
        key = (kind, type_id)
        if key not in cache:
            try:
                components = equipment_components(kind, [device], report_type=True)[type_id]
                cache[key] = ([(version.id, placement) for version, placement in components], None)
            except ValueError as exc:
                cache[key] = ([], str(exc))
        versions[type_id], error = cache[key]
        if error:
            errors.append(error)
    return versions, errors


def selected_sites(values, lock):
    scope = values.get("scope")
    ids = values.get("playground_ids", [])
    if (
        scope not in ("all", "selected")
        or not isinstance(ids, list)
        or any(type(i) is not int or not 0 < i < 2**31 for i in ids)
        or len(set(ids)) != len(ids)
        or (scope == "selected") != bool(ids)
    ):
        raise ValueError("Bitte alle aktiven Spielplätze oder eine eindeutige Auswahl angeben.")
    query = (
        Playground.query.filter_by(active=True)
        .options(selectinload(Playground.equipment).joinedload(PlaygroundEquipment.equipment_type))
        .order_by(Playground.id)
    )
    if ids:
        query = query.filter(Playground.id.in_(ids))
    if lock:
        query = query.populate_existing().with_for_update()
    sites = query.all()
    if not sites or (ids and len(sites) != len(ids)):
        raise ValueError("Die Auswahl enthält fehlende oder inaktive Spielplätze oder ist leer.")
    existing = SafetyInspectionGroup.query.filter(
        SafetyInspectionGroup.playground_id.in_([site.id for site in sites])
    ).order_by(SafetyInspectionGroup.id)
    if lock:
        existing = existing.populate_existing().with_for_update()
    return sites, {(group.playground_id, group.inspection_kind): group for group in existing}


def inspect_candidate(config, refs, site, today, cache, row):
    group = SafetyInspectionGroup(**config)
    for attribute, value in {"playground": site, **refs}.items():
        set_committed_value(group, attribute, value)
    inspector, _, _, _ = validate_playground_plan(group)
    row["inspector"] = inspector.display_name
    dates = [day for _, _, day in due_playground_periods(group, today)]
    devices = {
        item.id: item
        for day in dates or [group.first_period_start]
        for item in scope_equipment(site, day, group.inspection_kind)
    }
    versions, errors = check_components(group.inspection_kind, devices.values(), cache)
    row["errors"].extend(errors)
    if not errors:
        row.update(status="Anlegen", jobs=len(dates))
    return (
        inspector.id,
        group.schedule.updated_at,
        published_component(group.template).id,
        sorted((item.id, item.revision, item.equipment_type_id) for item in devices.values()),
        versions,
    )


def bulk_preview(values, *, lock=False):
    plans = values.get("plans")
    labels = inspection_labels()
    if not isinstance(plans, dict) or not plans or not plans.keys() <= labels.keys():
        raise ValueError("Bitte mindestens eine gültige Prüfart auswählen.")
    settings = {}
    for kind in labels:
        if kind in plans:
            try:
                settings[kind] = plan_settings(plans[kind])
            except ValueError as exc:
                raise ValueError(f"{labels[kind]} – {exc}") from exc

    sites, previous = selected_sites(values, lock)
    today = date.today()
    rows, candidates = [], []
    snapshot = [today, values["scope"], {kind: item[0] for kind, item in settings.items()}]
    cache = {}
    summaries = [
        dict(
            kind=labels[kind],
            template=refs["template"].name,
            schedule=refs["schedule"].name,
            start=fields["first_period_start"].isoformat(),
            archive=fields["automatic_archive"],
            due_start=fields["due_at_period_start"],
        )
        for kind, (fields, refs) in settings.items()
    ]
    snapshot.append(summaries)
    for site in sites:
        snapshot.append(
            (
                site.id,
                site.revision,
                site.site_revision,
                site.name,
                site.economic_unit_erp_id,
                site.building_erp_id,
            )
        )
        for kind, (fields, refs) in settings.items():
            label = labels[kind]
            row = dict(site=site.name, site_id=site.id, kind=label, errors=[], jobs=0)
            rows.append(row)
            found = previous.get((site.id, kind))
            if found:
                row.update(status="Vorhanden" if found.active else "Deaktiviert", name=found.name)
                continue
            suffix = f" · {label} [{site.id}-{list(labels).index(kind) + 1}]"
            name = site.name[: 255 - len(suffix)] + suffix
            row.update(name=name, status="Blockiert")
            config = dict(
                fields,
                name=name,
                inspection_kind=kind,
                playground_id=site.id,
                object_level="playground",
                active=True,
            )
            try:
                snapshot.append(inspect_candidate(config, refs, site, today, cache, row))
                if not row["errors"]:
                    candidates.append(config)
            except ValueError as exc:
                row["errors"].append(str(exc))
            except OverflowError:
                row["errors"].append("Die Zeitplanberechnung liegt außerhalb des gültigen Datumsbereichs.")
    if candidates:
        occupied = {
            name
            for name, in db.session.query(SafetyInspectionGroup.name).filter(
                SafetyInspectionGroup.name.in_([item["name"] for item in candidates])
            )
        }
        if occupied:
            for row in rows:
                if row["name"] in occupied and row["status"] == "Anlegen":
                    row.update(status="Blockiert", jobs=0)
                    row["errors"].append("Die Bezeichnung ist bereits vergeben.")
            candidates = [item for item in candidates if item["name"] not in occupied]
    fingerprint = sha256(json.dumps([snapshot, rows], sort_keys=True, default=str).encode()).hexdigest()
    blocked = sum(bool(row["errors"]) for row in rows)
    jobs = sum(row["jobs"] for row in rows)
    return dict(
        rows=rows,
        summaries=summaries,
        candidates=candidates,
        fingerprint=fingerprint,
        ready=len(candidates),
        blocked=blocked,
        skipped=len(rows) - blocked - len(candidates),
        jobs=jobs,
    )


def save_bulk_plans(preview, actor):
    if not preview["ready"]:
        raise ValueError("Es gibt keine neuen anlegbaren Prüfpläne.")
    jobs = 0
    for fields in preview["candidates"]:
        group = SafetyInspectionGroup(**fields, created_by_user_id=actor.id)
        db.session.add(group)
        db.session.flush()
        audit(
            "playground.plan_saved",
            "playground",
            group.playground_id,
            {"plan_id": group.id, "inspection_kind": group.inspection_kind, "bulk": True},
        )
        result = generate_playground_inspections(group_id=group.id)
        if result["errors"]:
            raise ValueError(group.last_generation_error or "Auftragserzeugung fehlgeschlagen.")
        jobs += result["created"]
    if jobs != preview["jobs"]:
        raise ValueError("Die Anzahl der fälligen Aufträge hat sich geändert. Bitte erneut prüfen.")
