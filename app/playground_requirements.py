from sqlalchemy.orm import selectinload

from .audit import audit
from .extensions import db
from .models import (
    PlaygroundEquipment,
    SafetyInspectionGroup,
    SafetyInspectionJob,
    SafetyInspectionResult,
    SafetyInspectionTemplate,
    SafetyInspectionTemplateItem,
    SafetyInspectionTemplateVersion,
    utc_now,
)
from .playground_assignment import unstarted_playground_job
from .playground_service import component_rows, equipment_components, published_component

PROTECTED_NOTICE = (
    "Die Prüfvorgaben haben sich geändert. Für diesen begonnenen oder mobil vorbereiteten "
    "Auftrag gilt weiterhin der bisherige Prüfumfang."
)


def set_notice(job, notice, actor):
    data = dict(job.scope_data or {})
    if data.get("requirements_notice") == notice:
        return
    if notice:
        data["requirements_notice"] = notice
    else:
        data.pop("requirements_notice", None)
    job.scope_data = data
    job.updated_at = utc_now()
    audit(
        "playground.requirements_notice",
        "safety_inspection_job",
        job.id,
        {"notice": notice, "scope_version": job.scope_version},
        actor_user_id=actor.id,
    )


def current_requirements(job, cache):
    base = published_component(job.group.template)
    components = [(None, base, None)]
    equipment = {result.equipment_id: result.equipment for result in job.results if result.equipment_id}
    entries = (job.scope_data or {}).get("equipment", [])
    if any(entry["id"] not in equipment for entry in entries):
        raise ValueError("Der gespeicherte Gerätebestand ist unvollständig.")
    entries = [
        entry for entry in entries
        if equipment[entry["id"]].requires_inspection(job.group.inspection_kind)
    ]
    devices = [equipment[entry["id"]] for entry in entries]
    key = job.group.inspection_kind, frozenset(device.equipment_type_id for device in devices)
    if key not in cache:
        cache[key] = equipment_components(job.group.inspection_kind, devices)
    by_type = cache[key]
    updated = []
    for entry, device in zip(entries, devices):
        versions = by_type[device.equipment_type_id]
        components.extend((device, version, placement) for version, placement in versions)
        updated.append({**entry, "template_versions": [version.id for version, _ in versions]})
    sections, keys = {}, set()
    rows = [
        row
        for device, version, placement in components
        for row in component_rows(job, device, version, placement, keys, sections)
    ]
    return base, updated, sections, rows


def matches(result, row):
    return all(getattr(result, name) == value for name, value in row.items())


def free_result_positions(job):
    for index, item in enumerate(job.results, 1):
        item.position_index = -index
    db.session.flush()


def replace_unchecked_rows(job, rows):
    existing = {item.item_key: item for item in job.results if not item.excluded_reason}
    excluded = [item for item in job.results if item.excluded_reason]
    free_result_positions(job)
    ordered = []
    for row in rows:
        result = existing.get(row["item_key"])
        if result is None:
            result = SafetyInspectionResult(**row)
        elif not matches(result, row):
            for name, value in row.items():
                setattr(result, name, value)
            result.version += 1
        ordered.append(result)
    ordered.extend(excluded)
    for position, result in enumerate(ordered):
        result.position_index = position
    job.results[:] = ordered


def can_update_scope(job):
    photographed = {result.id for result in job.results if result.photos}
    return (
        unstarted_playground_job(job, job.results, photographed)
        and not job.defects
        and job.duration_minutes is None
    )


def apply_optional_shared_notes(jobs, actor):
    candidates = []
    for job in jobs:
        if not job.playground_id or job.is_terminal:
            continue
        blocks = (job.scope_data or {}).get("block_sections", {})
        if not blocks:
            continue
        candidates.extend(
            result for result in job.results
            if result.equipment_id is not None and result.section_key in blocks
            and not result.excluded_reason and result.allow_not_present and result.require_not_present_note
        )
    if not candidates:
        return
    optional_items = set(db.session.scalars(
        db.select(SafetyInspectionTemplateItem.id)
        .join(SafetyInspectionTemplateItem.template_version)
        .join(SafetyInspectionTemplateVersion.template)
        .where(
            SafetyInspectionTemplateItem.id.in_({result.template_item_id for result in candidates}),
            SafetyInspectionTemplateItem.allow_not_present.is_(None),
            SafetyInspectionTemplate.usage == "component",
            SafetyInspectionTemplate.allow_not_present.is_(True),
            SafetyInspectionTemplate.require_not_present_note.is_(False),
        )
    ))
    changed = {}
    for result in candidates:
        if result.template_item_id in optional_items:
            result.require_not_present_note = False
            changed.setdefault(result.job, []).append(result.id)
    for job, result_ids in changed.items():
        job.updated_at = utc_now()
        audit(
            "playground.shared_notes_optional", "safety_inspection_job", job.id,
            {"result_ids": result_ids, "scope_version": job.scope_version}, actor_user_id=actor.id,
        )


def remove_equipment_rows(job, removed):
    if not removed:
        return
    free_result_positions(job)
    removed_ids = {row.id for row in removed}
    job.results[:] = [row for row in job.results if row.id not in removed_ids]
    for position, row in enumerate(job.results):
        row.position_index = position
    data = dict(job.scope_data)
    sections = dict(data.pop("block_sections", {}))
    for row in removed:
        sections.pop(row.section_key, None)
    if sections:
        data["block_sections"] = sections
    job.scope_data = data


def remove_exempt_equipment(job, equipment_ids, actor):
    if not can_update_scope(job):
        set_notice(job, PROTECTED_NOTICE, actor)
        return
    removed = [row for row in job.results if row.equipment_id in equipment_ids and not row.excluded_reason]
    remove_equipment_rows(job, removed)
    job.scope_data = {
        **job.scope_data,
        "equipment": [entry for entry in job.scope_data["equipment"] if entry["id"] not in equipment_ids],
    }
    job.scope_version += 1
    job.updated_at = utc_now()
    audit(
        "playground.equipment_exempted",
        "safety_inspection_job",
        job.id,
        {"equipment_ids": sorted(equipment_ids), "scope_version": job.scope_version,
         "removed_items": [row.item_key for row in removed]},
        actor_user_id=actor.id,
    )
    if job.playground_requirements_notice:
        refresh_job(job, actor, {})


def refresh_job(job, actor, cache):
    try:
        base, entries, sections, rows = current_requirements(job, cache)
    except ValueError as exc:
        set_notice(job, f"Prüfumfang unverändert. Bitte die Prüfvorgaben prüfen. {exc}", actor)
        return
    data = dict(job.scope_data or {})
    current = [result for result in job.results if not result.excluded_reason]
    if (
        job.template_version_id == base.id
        and data.get("block_sections", {}) == sections
        and data.get("equipment", []) == entries
        and len(current) == len(rows)
        and all(matches(result, row) for result, row in zip(current, rows))
    ):
        set_notice(job, None, actor)
        return
    if not can_update_scope(job):
        set_notice(job, PROTECTED_NOTICE, actor)
        return
    previous = {
        "base_version_id": job.template_version_id,
        "scope_version": job.scope_version,
        "items": [result.item_key for result in current],
    }
    replace_unchecked_rows(job, rows)
    for template in {row["template_item"].template_version.template for row in rows}:
        template.used_for_jobs = True
    data.pop("requirements_notice", None)
    data.pop("block_sections", None)
    if sections:
        data["block_sections"] = sections
    job.scope_data = {**data, "base_version_id": base.id, "equipment": entries}
    job.template_version = base
    job.scope_version += 1
    job.updated_at = utc_now()
    audit(
        "playground.requirements_updated",
        "safety_inspection_job",
        job.id,
        {
            "previous": previous,
            "base_version_id": base.id,
            "scope_version": job.scope_version,
            "items": [row["item_key"] for row in rows],
        },
        actor_user_id=actor.id,
    )


def refresh_requirements(
    actor, *, template_ids=None, group_id=None, kinds=None, type_ids=None, equipment=None
):
    db.session.flush()
    query = SafetyInspectionJob.query.filter(
        SafetyInspectionJob.playground_id.is_not(None),
        SafetyInspectionJob.status.in_(("planned", "in_progress")),
        SafetyInspectionJob.replacement_job_id.is_(None),
    )
    if group_id is not None:
        query = query.filter_by(group_id=group_id)
    if template_ids is not None:
        versions = db.select(SafetyInspectionTemplateVersion.id).where(
            SafetyInspectionTemplateVersion.template_id.in_(template_ids)
        )
        query = query.filter(
            db.or_(
                SafetyInspectionJob.group.has(SafetyInspectionGroup.template_id.in_(template_ids)),
                SafetyInspectionJob.results.any(
                    db.and_(
                        SafetyInspectionResult.excluded_reason.is_(None),
                        SafetyInspectionResult.template_item.has(
                            SafetyInspectionTemplateItem.template_version_id.in_(versions)
                        ),
                    )
                ),
            )
        )
    if kinds is not None:
        query = query.filter(SafetyInspectionJob.group.has(SafetyInspectionGroup.inspection_kind.in_(kinds)))
        relevant = SafetyInspectionResult.equipment_id.is_not(None)
        if equipment is not None:
            relevant = SafetyInspectionResult.equipment_id == equipment.id
        elif type_ids is not None:
            relevant = SafetyInspectionResult.equipment.has(
                PlaygroundEquipment.equipment_type_id.in_(type_ids)
            )
        query = query.filter(
            SafetyInspectionJob.results.any(
                db.and_(
                    SafetyInspectionResult.excluded_reason.is_(None),
                    relevant,
                )
            )
        )
    jobs = (
        query.order_by(SafetyInspectionJob.id)
        .options(
            selectinload(SafetyInspectionJob.group).selectinload(SafetyInspectionGroup.template),
            selectinload(SafetyInspectionJob.defects),
            selectinload(SafetyInspectionJob.results).selectinload(SafetyInspectionResult.photos),
            selectinload(SafetyInspectionJob.results)
            .selectinload(SafetyInspectionResult.equipment)
            .joinedload(PlaygroundEquipment.equipment_type),
            selectinload(SafetyInspectionJob.results).selectinload(SafetyInspectionResult.template_item),
        )
        .populate_existing()
        .with_for_update()
        .all()
    )
    apply_optional_shared_notes((job for job in jobs if not can_update_scope(job)), actor)
    cache = {}
    for job in jobs:
        exempt_ids = {
            row.equipment_id for row in job.results
            if row.equipment_id is not None and not row.excluded_reason
            and not row.equipment.requires_inspection(job.group.inspection_kind)
        }
        if exempt_ids:
            remove_exempt_equipment(job, exempt_ids, actor)
        else:
            refresh_job(job, actor, cache)
    db.session.flush()
