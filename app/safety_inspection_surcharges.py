from __future__ import annotations

from sqlalchemy import tuple_

from .audit import audit
from .extensions import db
from .models import SafetyInspectionJob, SafetyInspectionTimeSurcharge
from .safety_inspection_import import (
    MAX_IMPORT_ROWS,
    OBJECT_MODELS,
    inspection_object_label,
    parse_surcharge_minutes,
)


def validate_total_minutes(allowance: int | None, surcharge: int) -> None:
    if (allowance or 0) + surcharge > 2**31 - 1:
        raise ValueError("Die Zeitpauschale einschließlich Zuschlag ist zu hoch.")


def inspection_time_allowances(jobs: list[SafetyInspectionJob]) -> dict[int, tuple[int, int | None]]:
    eligible = [
        job for job in jobs
        if not job.is_terminal and job.parent_job_id is None and job.template_version.template.time_allowance_minutes
    ]
    keys = list({
        (job.template_version.template_id, job.object_level, job.object_erp_id)
        for job in eligible if job.object_erp_id is not None
    })
    model = SafetyInspectionTimeSurcharge
    surcharges = {}
    for offset in range(0, len(keys), 300):
        rows = model.query.filter(
            tuple_(model.template_id, model.object_type, model.object_erp_id).in_(keys[offset:offset + 300])
        )
        for row in rows:
            surcharges[row.template_id, row.object_type, row.object_erp_id] = row.minutes

    allowances = {}
    for job in eligible:
        template = job.template_version.template
        surcharge = surcharges.get((template.id, job.object_level, job.object_erp_id))
        minutes = template.time_allowance_minutes
        if surcharge is not None:
            validate_total_minutes(minutes, surcharge)
            minutes += surcharge
        allowances[job.id] = (minutes, surcharge)
    return allowances


def validate_allowance_changes(allowances):
    ids = [template_id for template_id, minutes in allowances.items() if minutes]
    if not ids:
        return
    model = SafetyInspectionTimeSurcharge
    rows = db.session.query(model.template_id, model.minutes).filter(model.template_id.in_(ids)).with_for_update()
    for template_id, minutes in rows:
        validate_total_minutes(allowances[template_id], minutes)


def _objects(keys):
    objects = {}
    for object_type, model in OBJECT_MODELS.items():
        ids = [erp_id for kind, erp_id in keys if kind == object_type]
        for offset in range(0, len(ids), 500):
            for item in model.query.filter(model.erp_id.in_(ids[offset:offset + 500])):
                objects[object_type, item.erp_id] = item
    return objects


def surcharge_rows(template):
    rules = {(rule.object_type, rule.object_erp_id): rule for rule in template.time_surcharges}
    objects = _objects(rules)
    rows = []
    for key, rule in rules.items():
        item = objects.get(key)
        rows.append({
            "rule": rule,
            "label": inspection_object_label(rule.object_type, item) if item else "Objekt nicht mehr verfügbar",
            "active": item is not None and item.active,
        })
    return sorted(rows, key=lambda row: row["label"].casefold())


def _target_key(value):
    object_type, _, raw_id = value.partition(":")
    if object_type not in OBJECT_MODELS or not raw_id.isdecimal() or len(raw_id) > 10 or not 1 <= int(raw_id) <= 2**31 - 1:
        raise ValueError("Bitte ein gültiges Objekt auswählen.")
    return object_type, int(raw_id)


def save_surcharges(template, targets, minutes, *, remove=False):
    if not 1 <= len(targets) <= MAX_IMPORT_ROWS or (remove and len(targets) != 1):
        raise ValueError("Bitte eine gültige Objektauswahl angeben.")
    keys = [_target_key(target) for target in targets]
    if len(set(keys)) != len(keys):
        raise ValueError("Jedes Objekt darf nur einmal ausgewählt werden.")
    if remove:
        changes = {keys[0]: None}
    else:
        if len(minutes) != len(keys):
            raise ValueError("Bitte für jedes Objekt einen Zuschlag eingeben.")
        objects = _objects(keys)
        changes = {}
        for key, value in zip(keys, minutes):
            if key not in objects or not objects[key].active:
                raise ValueError("Ein ausgewähltes Objekt ist nicht mehr verfügbar. Bitte die Auswahl prüfen.")
            changes[key] = parse_surcharge_minutes(value)
            validate_total_minutes(template.time_allowance_minutes, changes[key])

    existing = {
        (rule.object_type, rule.object_erp_id): rule
        for rule in SafetyInspectionTimeSurcharge.query.filter_by(template_id=template.id).with_for_update()
    }
    count = 0
    for (object_type, erp_id), value in changes.items():
        rule = existing.get((object_type, erp_id))
        previous = rule.minutes if rule else None
        if previous == value:
            continue
        if value is None:
            db.session.delete(rule)
        elif rule is None:
            db.session.add(SafetyInspectionTimeSurcharge(
                template_id=template.id, object_type=object_type, object_erp_id=erp_id, minutes=value,
            ))
        else:
            rule.minutes = value
        audit("safety_inspection.time_surcharge_updated", "safety_inspection_template", template.id, {
            "object_type": object_type, "object_erp_id": erp_id, "previous_minutes": previous, "minutes": value,
        })
        count += 1
    return count
