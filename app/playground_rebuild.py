import json
from collections import defaultdict
from datetime import UTC, date, datetime
from hashlib import sha256

from sqlalchemy.exc import OperationalError

from .audit import audit
from .extensions import db
from .models import AuditLog, Playground, SafetyInspectionJob, utc_now
from .playground_service import (
    compose_scope,
    create_playground_job,
    inspection_labels,
    validate_playground_plan,
)

OPEN_STATUSES = ("planned", "in_progress")


def signature_value(value):
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            value = value.astimezone(UTC).replace(tzinfo=None)
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    raise TypeError("Der Vorschauwert kann nicht verarbeitet werden.")


def open_playground_jobs(playground_id=None, locking=False):
    query = SafetyInspectionJob.query.filter(
        SafetyInspectionJob.playground_id.is_not(None),
        SafetyInspectionJob.status.in_(OPEN_STATUSES),
        SafetyInspectionJob.replacement_job_id.is_(None),
    )
    if playground_id is not None:
        query = query.filter_by(playground_id=playground_id)
    query = query.order_by(SafetyInspectionJob.id)
    if locking:
        query = query.populate_existing().with_for_update()
    return query.all()


def rebuild_preview(playground_id=None, on=None, locking=False):
    on = on or date.today()
    jobs = open_playground_jobs(playground_id, locking)
    labels = inspection_labels() if jobs else {}
    families = defaultdict(list)
    for job in jobs:
        root = job
        while root.parent_job is not None:
            root = root.parent_job
        families[root.id].append(job)
    batches, errors, signature = [], [], []
    for root_id, family in sorted(families.items()):
        representative = family[0]
        group = representative.group
        active = bool(group.active and group.playground.active)
        batch = {
            "jobs": family, "group": group,
            "root_id": root_id, "active": active,
            "on": max(on, representative.period_start),
            "point_count": 0,
        }
        configuration = {
            "group": [group.id, group.active, group.template_id, group.schedule_id,
                      group.inspection_kind, group.department_id, group.fallback_user_id,
                      group.due_at_period_start],
            "playground": [group.playground_id, group.playground.active, group.playground.revision],
        }
        if active:
            try:
                validate_playground_plan(group)
                base, components, equipment = compose_scope(group, batch["on"])
                batch["point_count"] = sum(
                    item.row_type != "heading"
                    for _, version, _ in components for item in version.items
                )
                configuration.update({
                    "base": base.id, "equipment": equipment, "inspection_kind_label": labels[group.inspection_kind],
                    "versions": [
                        (item.id if item else None, version.id, placement, version.template.name)
                        for item, version, placement in components
                    ],
                })
            except ValueError as exc:
                errors.append(f"{group.playground.name} · {group.name}: {exc}")
        signature.append({
            **configuration,
            "jobs": [{
                "id": job.id, "status": job.status, "scope": job.scope_version,
                "locked": job.scope_locked_at, "updated": job.updated_at,
                "dates": [job.period_start, job.period_end, job.due_from, job.due_to, job.warning_on, job.missed_on],
                "results": [(result.id, result.version, result.state, result.note,
                             result.checked_at, sorted(photo.id for photo in result.photos))
                            for result in sorted(job.results, key=lambda value: value.id)],
            } for job in family],
        })
        batches.append(batch)
    fingerprint = sha256(json.dumps(
        {"on": on, "scope": playground_id, "batches": signature},
        sort_keys=True, default=signature_value,
    ).encode()).hexdigest()
    return {
        "batches": batches, "errors": errors, "fingerprint": fingerprint,
        "job_count": len(jobs), "replacement_count": sum(batch["active"] for batch in batches),
        "cancel_only_count": sum(len(batch["jobs"]) for batch in batches if not batch["active"]),
        "started_count": sum(job.status == "in_progress" for job in jobs),
        "prepared_count": sum(job.scope_locked_at is not None for job in jobs),
    }


def rebuild_open_playground_jobs(user, reason, expected_fingerprint, operation_id, playground_id=None, on=None):
    for attempt in range(3):
        try:
            return perform_rebuild(user, reason, expected_fingerprint, operation_id, playground_id, on)
        except OperationalError as exc:
            db.session.rollback()
            error_code = exc.orig.args[0] if exc.orig.args else None
            if error_code not in {1020, 1205, 1213} or attempt == 2:
                raise


def perform_rebuild(user, reason, expected_fingerprint, operation_id, playground_id=None, on=None):
    on = on or date.today()
    if not reason or not reason.strip():
        raise ValueError("Bitte einen Grund für die Neuerstellung angeben.")
    if len(reason) > 2000:
        raise ValueError("Die Begründung darf höchstens 2000 Zeichen enthalten.")
    ids = {job.playground_id for job in open_playground_jobs(playground_id)}
    if playground_id is not None:
        ids.add(playground_id)
    if ids:
        Playground.query.filter(Playground.id.in_(ids)).order_by(Playground.id).populate_existing().with_for_update().all()
    previous = AuditLog.query.filter_by(
        action="playground.inspections_rebuilt", entity_type="playground_rebuild",
        entity_id=operation_id,
    ).populate_existing().with_for_update().one_or_none()
    if previous is not None:
        return {**previous.metadata_json, "repeated": True}
    preview = rebuild_preview(playground_id, on, locking=True)
    if preview["fingerprint"] != expected_fingerprint:
        raise ValueError("Prüfungen oder Prüfvorgaben wurden zwischenzeitlich geändert. Bitte die Vorschau erneut prüfen.")
    if preview["errors"]:
        raise ValueError("Die Neuerstellung ist noch nicht möglich: " + "; ".join(preview["errors"]))
    if not preview["job_count"]:
        raise ValueError("Es sind keine offenen Spielplatzprüfungen vorhanden.")
    replacements = []
    now = utc_now()
    for batch in preview["batches"]:
        jobs = batch["jobs"]
        representative = jobs[0]
        replacement = None
        if batch["active"]:
            root = db.session.get(SafetyInspectionJob, batch["root_id"])
            parent = root if root.is_terminal else None
            replacement = create_playground_job(
                batch["group"], representative.period_start, representative.period_end,
                batch["on"], parent=parent, scope_key=f"rebuild:{operation_id}",
            )
            for name in ("due_from", "due_to", "warning_on", "missed_on"):
                setattr(replacement, name, min(getattr(job, name) for job in jobs))
            replacements.append(replacement.id)
        for job in jobs:
            job.status = "canceled"
            job.canceled_at = now
            job.canceled_by_user_id = user.id
            job.cancellation_reason = "Neu erstellt: " + reason.strip() if replacement else "Prüfplan oder Spielplatz deaktiviert: " + reason.strip()
            job.replacement_job = replacement
            job.scope_version += 1
            audit("playground.inspection_replaced", "safety_inspection_job", job.id, {
                "reason": reason.strip(), "replacement_job_id": replacement.id if replacement else None,
                "operation_id": operation_id,
            }, actor_user_id=user.id)
        audit("playground.inspections_rebuilt", "playground", batch["group"].playground_id, {
            "reason": reason.strip(), "old_job_ids": [job.id for job in jobs],
            "replacement_job_id": replacement.id if replacement else None,
        }, actor_user_id=user.id)
    result = {
        "reason": reason.strip(), "closed": preview["job_count"],
        "created": len(replacements), "replacement_job_ids": replacements,
        "cancel_only": preview["cancel_only_count"],
    }
    audit("playground.inspections_rebuilt", "playground_rebuild", operation_id, result, actor_user_id=user.id)
    db.session.flush()
    return result
