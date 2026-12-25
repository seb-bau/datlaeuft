from __future__ import annotations

from datetime import date, timedelta
from hashlib import sha256
import json
from uuid import NAMESPACE_URL, uuid4, uuid5

from sqlalchemy.orm import joinedload, selectinload

from .audit import audit
from .extensions import db
from .models import (
    Playground,
    PlaygroundEquipment,
    PlaygroundEquipmentProfile,
    PlaygroundEquipmentType,
    PlaygroundInspectionBlock,
    PlaygroundInspectionLabel,
    SafetyInspectionGroup,
    SafetyInspectionJob,
    SafetyInspectionResult,
    SafetyInspectionTemplate,
    WowiBuilding,
    WowiEconomicUnit,
    utc_now,
)
from .safety_inspection_service import (
    _resolve_safety_inspection_assignment,
    inspection_generation_date,
    latest_published_version,
    next_period_start,
    validate_safety_inspection_schedule,
)


INSPECTION_KINDS = {
    "visual": "Sichtprüfung",
    "operational": "Verschleißprüfung",
    "annual": "Jahresprüfung",
}
EQUIPMENT_STATES = {
    "planned": "Geplant",
    "installed": "Eingebaut, noch nicht freigegeben",
    "existing": "Bestandsgerät – Abnahmenachweis offen",
    "active": "In Betrieb",
    "blocked": "Gesperrt",
    "removed": "Abgebaut",
}
LEGACY_INVENTORY_EXCLUSION = "Gerätebestand vor Prüfungsbeginn geändert."


def inspection_labels():
    labels = INSPECTION_KINDS.copy()
    for entry in PlaygroundInspectionLabel.query.all():
        if entry.inspection_kind in labels and entry.label.strip():
            labels[entry.inspection_kind] = entry.label.strip()
    return labels


def published_component(template):
    if template is None or not template.active or template.usage != "component":
        raise ValueError("Bitte einen aktiven Prüfbaustein auswählen.")
    return latest_published_version(template)


def validate_playground(playground):
    unit = WowiEconomicUnit.query.filter_by(
        erp_id=playground.economic_unit_erp_id, active=True
    ).one_or_none()
    if unit is None:
        raise ValueError("Bitte eine aktive Wirtschaftseinheit auswählen.")
    if playground.building_erp_id is not None:
        building = WowiBuilding.query.filter_by(
            erp_id=playground.building_erp_id, active=True
        ).one_or_none()
        if building is None or building.economic_unit_erp_id != unit.erp_id:
            raise ValueError(
                "Das Gebäude gehört nicht zur ausgewählten Wirtschaftseinheit."
            )
    if (playground.latitude is None) != (playground.longitude is None):
        raise ValueError("Bitte beide Koordinaten angeben.")
    if playground.latitude is not None and not (
        -90 <= playground.latitude <= 90 and -180 <= playground.longitude <= 180
    ):
        raise ValueError("Die Koordinaten sind ungültig.")
    return unit


def validate_equipment(equipment):
    if equipment.status not in EQUIPMENT_STATES:
        raise ValueError("Der Gerätestatus ist ungültig.")
    if equipment.equipment_type is None or not equipment.equipment_type.active:
        raise ValueError("Bitte einen aktiven Gerätetyp auswählen.")
    if equipment.status == "existing" and equipment.inventory_recorded_on is None:
        raise ValueError("Bitte das Datum der Bestandserfassung angeben.")
    blocked_without_inventory = equipment.status == "blocked" and equipment.inventory_recorded_on is None
    if blocked_without_inventory and not (
        equipment.installed_on and equipment.active_from and equipment.commissioning_reference
    ):
        raise ValueError("Bitte die Bestandserfassung oder Einbau, Freigabe und Abnahmenachweis angeben.")
    if (
        (equipment.status == "active" or blocked_without_inventory)
        and equipment.installed_on
        and equipment.active_from
        and equipment.active_from < equipment.installed_on
    ):
        raise ValueError("Das Freigabedatum darf nicht vor dem Einbau liegen.")
    if equipment.status == "removed" and equipment.removed_on is None:
        raise ValueError("Bitte das Datum des Abbaus angeben.")
    if (
        equipment.removed_on
        and equipment.active_from
        and equipment.removed_on < equipment.active_from
    ):
        raise ValueError("Das Abbaudatum darf nicht vor der Freigabe liegen.")
    if (
        equipment.removed_on
        and equipment.inventory_recorded_on
        and equipment.removed_on < equipment.inventory_recorded_on
    ):
        raise ValueError("Das Abbaudatum darf nicht vor der Bestandserfassung liegen.")


def validate_playground_plan(group):
    if group.inspection_kind not in INSPECTION_KINDS:
        raise ValueError("Die Prüfart ist ungültig.")
    unit = validate_playground(group.playground)
    published_component(group.template)
    if group.schedule is None:
        raise ValueError("Bitte einen gültigen Zeitplan auswählen.")
    validate_safety_inspection_schedule(group.schedule)
    if not group.schedule.active:
        raise ValueError("Der Zeitplan ist deaktiviert.")
    if group.due_at_period_start and (
        group.schedule.due_end_offset_days < group.schedule.due_start_offset_days
    ):
        raise ValueError("Das Ende der Prüffrist darf nicht vor ihrem Beginn liegen.")
    if group.ends_on and group.ends_on < group.first_period_start:
        raise ValueError("Das Ende darf nicht vor dem Beginn liegen.")
    if group.department is not None and not group.department.active:
        raise ValueError("Die Abteilung ist deaktiviert.")
    if any(
        value is not None
        for value in (
            group.corrective_commission_type_erp_id,
            group.corrective_craft_activity_id,
            group.corrective_task_template_id,
        )
    ):
        if not group.corrective_orders_enabled:
            raise ValueError(
                "Bitte die Vorgaben für Mängelaufträge vollständig ausfüllen."
            )
        task, craft = group.corrective_task_template, group.corrective_craft_activity
        if (
            not task.active
            or not craft.active
            or task.craft_activity_id != craft.id
            or task.erp_service_catalogue_id is None
        ):
            raise ValueError(
                "Gewerk und Leistungsposition für Mängelaufträge passen nicht zusammen."
            )
    if group.fallback_user is not None and not group.fallback_user.is_active:
        raise ValueError("Der ausgewählte Prüfer ist nicht verfügbar.")
    return _resolve_safety_inspection_assignment(
        unit,
        group.department,
        group.fallback_user,
    )


def inventory_equipment(playground, on):
    today = date.today()

    def included(equipment):
        if equipment.removed_on and equipment.removed_on <= on:
            return False
        if equipment.status == "active":
            return (equipment.active_from or equipment.installed_on or today) <= on
        if equipment.status in {"existing", "blocked", "removed"}:
            return (equipment.active_from or equipment.inventory_recorded_on or date.max) <= on
        return False

    return sorted(
        (equipment for equipment in playground.equipment if included(equipment)),
        key=lambda value: value.identifier,
    )


def scope_equipment(playground, on, kind):
    return [item for item in inventory_equipment(playground, on) if item.requires_inspection(kind)]


def equipment_components(kind, equipment, *, report_type=False):
    type_ids = {item.equipment_type_id for item in equipment}
    if not type_ids:
        return {}
    profiles = (
        PlaygroundEquipmentProfile.query.filter(
            PlaygroundEquipmentProfile.inspection_kind == kind,
            PlaygroundEquipmentProfile.equipment_type_id.in_(type_ids),
        )
        .options(joinedload(PlaygroundEquipmentProfile.template).selectinload(SafetyInspectionTemplate.versions))
        .order_by(PlaygroundEquipmentProfile.id)
        .all()
    )
    blocks = (
        PlaygroundInspectionBlock.query.filter_by(inspection_kind=kind)
        .filter(db.or_(
            PlaygroundInspectionBlock.all_types.is_(True),
            PlaygroundInspectionBlock.equipment_types.any(PlaygroundEquipmentType.id.in_(type_ids)),
        ))
        .options(
            selectinload(PlaygroundInspectionBlock.equipment_types),
            joinedload(PlaygroundInspectionBlock.template).selectinload(SafetyInspectionTemplate.versions),
        )
        .order_by(PlaygroundInspectionBlock.position_index, PlaygroundInspectionBlock.id)
        .all()
    )
    core = {key: [] for key in type_ids}
    shared = {key: [] for key in type_ids}
    for profile in profiles:
        core[profile.equipment_type_id].append(profile.template)
    for block in blocks:
        targets = type_ids if block.all_types else type_ids.intersection(entry.id for entry in block.equipment_types)
        for key in targets:
            shared[key].append(block)
    by_type = {}
    for item in equipment:
        type_id = item.equipment_type_id
        if type_id in by_type:
            continue
        if not core[type_id]:
            name = item.equipment_type.name if report_type else item.name
            raise ValueError(f"Für „{name}“ fehlt ein Prüfbaustein für {inspection_labels()[kind]}.")
        selected = shared[type_id]
        shared_ids = {block.template_id for block in selected}
        by_type[type_id] = (
            [(published_component(block.template), "before") for block in selected if block.placement == "before"]
            + [(published_component(template), None) for template in core[type_id] if template.id not in shared_ids]
            + [(published_component(block.template), "after") for block in selected if block.placement == "after"]
        )
    return by_type


def compose_scope(group, on, base_version=None, equipment_ids=None):
    base_version = base_version or published_component(group.template)
    components = [(None, base_version, None)]
    equipment_data = []
    devices = [
        item for item in scope_equipment(group.playground, on, group.inspection_kind)
        if equipment_ids is None or item.id in equipment_ids
    ]
    by_type = equipment_components(group.inspection_kind, devices)
    for equipment in devices:
        versions = by_type[equipment.equipment_type_id]
        components.extend((equipment, version, placement) for version, placement in versions)
        equipment_data.append(
            {
                "id": equipment.id,
                "public_id": equipment.public_id,
                "identifier": equipment.identifier,
                "name": equipment.name,
                "revision": equipment.inventory_revision,
                "status": equipment.status,
                "location": equipment.location,
                "manufacturer": equipment.manufacturer,
                "model": equipment.model,
                "serial_number": equipment.serial_number,
                "documentation_reference": equipment.documentation_reference,
                "inventory_recorded_on": equipment.inventory_recorded_on.isoformat()
                if equipment.inventory_recorded_on else None,
                "commissioning_reference": equipment.commissioning_reference,
                "template_versions": [version.id for version, _ in versions],
            }
        )
    return base_version, components, equipment_data


def component_rows(job, equipment, version, placement, existing_keys, block_sections):
    equipment_label = f"{equipment.identifier} · {equipment.name}" if equipment else None
    title = equipment_label or version.template.name
    if placement:
        title = f"{title} – {version.template.name}"
    section = str(uuid5(
        NAMESPACE_URL,
        f"{job.public_id}:{equipment.public_id if equipment else 'site'}:{equipment.inventory_revision if equipment else 0}:{version.id}",
    ))
    block_key = section
    heading = None
    for item in sorted(version.items, key=lambda value: value.position_index):
        if item.row_type == "heading":
            section = str(uuid5(NAMESPACE_URL, f"{section}:{item.stable_key}"))
            heading = item.title
            continue
        key = str(
            uuid5(
                NAMESPACE_URL,
                f"{equipment.public_id if equipment else 'site'}:{equipment.inventory_revision if equipment else 0}:{version.id}:{item.stable_key}",
            )
        )
        if key in existing_keys:
            continue
        existing_keys.add(key)
        if placement:
            block_sections[section] = {
                "key": block_key, "title": version.template.name,
                "heading": heading, "placement": placement,
            }
        section_title = title
        if heading:
            section_title = f"{title} – {heading}" if equipment else heading
        yield dict(
            template_item=item,
            item_key=key,
            equipment=equipment,
            equipment_label=equipment_label[:255] if equipment_label else None,
            section_key=section,
            section_title=section_title[:255],
            item_title=item.title,
            item_description=item.description,
            item_help_text=item.help_text,
            item_catalog_position=item.catalog_position,
            required=item.required,
            allow_not_present=item.effective_allow_not_present,
            require_not_present_note=item.effective_require_not_present_note,
            photo_required_no_defect=item.photo_required_no_defect,
            photo_required_not_present=item.photo_required_not_present,
            photo_required_defect_info=item.photo_required_defect_info,
            photo_required_defect_urgent=item.photo_required_defect_urgent,
        )


def append_components(job, components):
    existing_keys = {result.item_key for result in job.results}
    block_sections = dict(job.scope_data.get("block_sections", {}))
    for equipment, version, placement in components:
        for row in component_rows(job, equipment, version, placement, existing_keys, block_sections):
            job.results.append(SafetyInspectionResult(position_index=len(job.results), **row))
        version.template.used_for_jobs = True
    if block_sections:
        job.scope_data = {**job.scope_data, "block_sections": block_sections}


def create_playground_job(
    group, start, end, on, parent=None, equipment_ids=None, scope_key=None
):
    playground = group.playground
    unit = validate_playground(playground)
    base_version, components, equipment_data = compose_scope(
        group, on, equipment_ids=equipment_ids
    )
    assigned, jurisdiction, official, source = _resolve_safety_inspection_assignment(
        unit, group.department, group.fallback_user
    )
    due_to = (start if group.due_at_period_start else end) + timedelta(
        days=group.schedule.due_end_offset_days
    )
    if parent:
        due_to = max(due_to, on)
    job = SafetyInspectionJob(
        public_id=str(uuid4()),
        group=group,
        playground=playground,
        parent_job=parent,
        scope_key=scope_key or "regular",
        scope_version=1,
        template_version=base_version,
        status="planned",
        period_key=start.isoformat(),
        period_start=start,
        period_end=end,
        due_from=max(start + timedelta(days=group.schedule.due_start_offset_days), on)
        if parent
        else start + timedelta(days=group.schedule.due_start_offset_days),
        due_to=due_to,
        warning_on=due_to - timedelta(days=group.schedule.warning_days),
        missed_on=due_to + timedelta(days=group.schedule.grace_days + 1),
        object_level="playground",
        object_erp_id=None,
        economic_unit_erp_id=unit.erp_id,
        economic_unit_idnum=unit.id_num,
        economic_unit_name=unit.name,
        company_code_erp_id=unit.company_code_erp_id,
        company_code_code=unit.company_code_code,
        building_erp_id=playground.building_erp_id,
        object_address=playground.address,
        object_location=playground.name,
        latitude=playground.latitude,
        longitude=playground.longitude,
        assigned_user=assigned,
        department=group.department,
        jurisdiction=jurisdiction,
        responsible_official_erp_id=official,
        assignment_source=source,
        scope_data={
            "playground_name": playground.name,
            "revision": playground.revision,
            "inspection_kind": group.inspection_kind,
            "inspection_kind_label": inspection_labels()[group.inspection_kind],
            "equipment": equipment_data,
            "location": playground.location,
            "site_revision": playground.site_revision,
            "base_version_id": base_version.id,
        },
    )
    db.session.add(job)
    append_components(job, components)
    db.session.flush()
    audit(
        "playground.inspection_created",
        "safety_inspection_job",
        job.id,
        {"parent_job_id": parent.id if parent else None, "scope": job.scope_data},
    )
    return job


def canceled_activation_ids(job, previous, current):
    canceled = set()
    for supplement in job.supplements:
        if (
            supplement.status != "canceled"
            or supplement.replacement_job_id is not None
            or not supplement.scope_key.startswith("change:")
        ):
            continue
        for entry in (supplement.scope_data or {}).get("equipment", []):
            original = previous.get(entry["id"])
            device = current.get(entry["id"])
            if not original or original.get("status") != "existing":
                continue
            if device is None or device.status != "active":
                continue
            if entry == {**original, "status": "active", "revision": device.inventory_revision}:
                canceled.add(device.id)
    return canceled


def record_inventory_update(job, removed):
    job.scope_version += 1
    job.updated_at = utc_now()
    audit(
        "playground.inspection_scope_updated",
        "safety_inspection_job",
        job.id,
        {
            "scope_version": job.scope_version,
            "scope": job.scope_data,
            "removed_items": [row.item_key for row in removed],
        },
    )


def remove_previous_exclusions(job):
    from .playground_requirements import can_update_scope, remove_equipment_rows

    if job.status != "planned" or job.scope_locked_at is not None:
        return
    removed = [
        row for row in job.results
        if row.equipment_id is not None and row.excluded_reason == LEGACY_INVENTORY_EXCLUSION
    ]
    if removed and can_update_scope(job):
        remove_equipment_rows(job, removed)
        record_inventory_update(job, removed)


def update_unstarted_inventory(job, on, current):
    from .playground_requirements import can_update_scope, remove_equipment_rows

    if job.status != "planned" or job.scope_locked_at is not None:
        return False
    playground = job.group.playground
    scope = job.scope_data or {}
    previous = {entry["id"]: entry for entry in scope.get("equipment", [])}
    selected = set(current)
    if job.parent_job_id is not None:
        selected.intersection_update(previous)
    changed = {
        key for key in selected
        if key not in previous or current[key].inventory_revision != previous[key]["revision"]
    }
    location_changed = job.parent_job_id is None and scope.get("site_revision", 1) != playground.site_revision
    if not changed and not location_changed and selected == previous.keys():
        if job.scope_version > 1:
            remove_previous_exclusions(job)
        return True
    if not can_update_scope(job):
        return False
    _, components, equipment_data = compose_scope(
        group=job.group, on=on, base_version=job.template_version, equipment_ids=selected
    )
    removed = [
        row for row in job.results
        if row.equipment_id is not None and (
            row.equipment_id not in selected
            or row.equipment_id in changed
            or row.excluded_reason == LEGACY_INVENTORY_EXCLUSION
        )
    ]
    remove_equipment_rows(job, removed)
    append_components(job, (
        entry for entry in components if entry[0] and entry[0].id in changed
    ))
    equipment_data = [
        entry if entry["id"] in changed else previous[entry["id"]]
        for entry in equipment_data
    ]
    unit = validate_playground(playground)
    job.economic_unit_erp_id = unit.erp_id
    job.economic_unit_idnum = unit.id_num
    job.economic_unit_name = unit.name
    job.company_code_erp_id = unit.company_code_erp_id
    job.company_code_code = unit.company_code_code
    job.building_erp_id = playground.building_erp_id
    job.object_address = playground.address
    job.object_location = playground.name
    job.latitude, job.longitude = playground.latitude, playground.longitude
    job.scope_data = {
        **(job.scope_data or {}),
        "revision": playground.revision,
        "equipment": equipment_data,
        "site_revision": playground.site_revision,
        "location": playground.location,
    }
    record_inventory_update(job, removed)
    return True


def reconcile_playground_job(job, on):
    playground = job.group.playground
    kind = job.group.inspection_kind
    current = {equipment.id: equipment for equipment in scope_equipment(playground, on, kind)}
    if update_unstarted_inventory(job, on, current):
        return 0
    for supplement in job.supplements:
        if supplement.status == "planned" and supplement.scope_locked_at is None:
            locked = db.session.get(
                SafetyInspectionJob, supplement.id, with_for_update=True, populate_existing=True
            )
            update_unstarted_inventory(locked, on, current)
    known_site_revision = max(
        [(job.scope_data or {}).get("site_revision", 1)]
        + [
            (value.scope_data or {}).get("site_revision", 1)
            for value in job.supplements
            if value.status != "canceled"
        ]
    )
    location_changed = known_site_revision != playground.site_revision
    previous = {
        entry["id"]: entry for entry in (job.scope_data or {}).get("equipment", [])
    }
    coverage = dict(previous)
    for supplement in job.supplements:
        if supplement.status != "canceled":
            coverage.update(
                {
                    entry["id"]: entry
                    for entry in (supplement.scope_data or {}).get("equipment", [])
                }
            )
    changed = {
        key
        for key, equipment in current.items()
        if key not in coverage or equipment.inventory_revision != coverage[key]["revision"]
    }
    if changed and job.status in {"completed", "completed_with_defects"}:
        changed -= canceled_activation_ids(job, previous, current)
    exempt = {item.id for item in playground.equipment if not item.requires_inspection(kind)}
    removed = set(coverage) - set(current) - exempt
    processed = max(
        [(job.scope_data or {}).get("revision", 0)]
        + [(value.scope_data or {}).get("revision", 0) for value in job.supplements]
    )
    if (
        not changed
        and not location_changed
        and (not removed or processed >= playground.revision)
    ):
        return 0
    signature = json.dumps(
        {
            "changed": sorted((key, current[key].inventory_revision) for key in changed),
            "removed": sorted(removed),
            "revision": playground.revision,
        },
        sort_keys=True,
    )
    key = "change:" + sha256(signature.encode()).hexdigest()[:32]
    if not any(value.scope_key == key for value in job.supplements):
        create_playground_job(
            job.group,
            job.period_start,
            job.period_end,
            on,
            parent=job,
            equipment_ids=changed,
            scope_key=key,
        )
        return 1
    return 0


def due_playground_periods(group, on):
    start = group.first_period_start
    for _ in range(10000):
        if group.ends_on and start > group.ends_on:
            return
        if inspection_generation_date(start, group.schedule) > on:
            return
        end = next_period_start(start, group.schedule) - timedelta(days=1)
        yield start, end, min(max(start, on), end)
        start = end + timedelta(days=1)
    raise ValueError("Der Prüfplan erzeugt zu viele Prüfperioden.")


def generate_playground_inspections(on=None, group_id=None, *, equipment_type_id=None, kinds=None):
    on = on or date.today()
    stats = {"groups": 0, "created": 0, "existing": 0, "unassigned": 0, "errors": 0}
    query = SafetyInspectionGroup.query.filter(
        SafetyInspectionGroup.playground_id.is_not(None),
        SafetyInspectionGroup.active.is_(True),
    )
    if group_id is not None:
        query = query.filter_by(id=group_id)
    if kinds is not None:
        query = query.filter(SafetyInspectionGroup.inspection_kind.in_(kinds))
    if equipment_type_id is not None:
        query = query.filter(SafetyInspectionGroup.playground_id.in_(
            db.select(PlaygroundEquipment.playground_id).where(
                PlaygroundEquipment.equipment_type_id == equipment_type_id
            )
        ))
    for group in query.order_by(SafetyInspectionGroup.id).all():
        stats["groups"] += 1
        try:
            with db.session.begin_nested():
                db.session.get(
                    Playground,
                    group.playground_id,
                    with_for_update=True,
                    populate_existing=True,
                )
                if not group.playground.active:
                    continue
                validate_playground_plan(group)
                for start, end, scope_date in due_playground_periods(group, on):
                    job = (
                        SafetyInspectionJob.query.filter_by(
                            group_id=group.id,
                            playground_id=group.playground_id,
                            period_start=start,
                            scope_key="regular",
                        )
                        .populate_existing()
                        .with_for_update()
                        .one_or_none()
                    )
                    if job is None:
                        create_playground_job(group, start, end, scope_date)
                        stats["created"] += 1
                    else:
                        job = current_playground_job(job, locking=True)
                        stats["existing"] += 1
                        if end >= on and job.status not in {"missed", "canceled"}:
                            stats["created"] += reconcile_playground_job(
                                job, scope_date
                            )
                group.last_generation_at = utc_now()
                group.last_generation_error = None
        except ValueError as exc:
            group.last_generation_error = str(exc)
            group.last_generation_at = utc_now()
            stats["errors"] += 1
    return stats


def current_playground_job(job, locking=False):
    visited = set()
    while job.replacement_job_id is not None:
        if job.id in visited:
            raise ValueError("Die Verknüpfung der erneuerten Prüfungen ist widersprüchlich.")
        visited.add(job.id)
        job = db.session.get(
            SafetyInspectionJob, job.replacement_job_id,
            with_for_update=locking, populate_existing=locking,
        )
        if job is None:
            raise ValueError("Die erneuerte Prüfung wurde nicht gefunden.")
    return job


def lock_playground_scope(job):
    if (
        job.playground_id is not None
        and not job.is_terminal
        and job.scope_locked_at is None
    ):
        remove_previous_exclusions(job)
        job.scope_locked_at = utc_now()
        audit(
            "playground.inspection_scope_prepared",
            "safety_inspection_job",
            job.id,
            {"scope_version": job.scope_version},
        )


def verify_playground_scope(job, expected_version):
    if job.playground_id is not None and (
        type(expected_version) is not int or expected_version != job.scope_version
    ):
        raise ValueError(
            "Der Prüfumfang wurde geändert. Bitte den Auftrag aktualisieren; gespeicherte Ergebnisse bleiben erhalten."
        )


def record_playground_change(
    playground,
    user,
    reason,
    equipment=None,
    *,
    changed_kinds=None,
    preserve_inventory_revision=False,
):
    playground.revision += 1
    if equipment is not None:
        equipment.revision += 1
        if changed_kinds is None and not preserve_inventory_revision:
            equipment.inventory_revision = equipment.revision
    else:
        playground.site_revision += 1
    db.session.flush()
    required = {
        kind: equipment.requires_inspection(kind) for kind in INSPECTION_KINDS
    } if equipment is not None else {}
    audit(
        "playground.inventory_changed",
        "playground",
        playground.id,
        {
            "revision": playground.revision,
            "reason": reason,
            "equipment_id": equipment.id if equipment else None,
            "equipment_status": equipment.status if equipment else None,
            "required_inspections": required,
        },
        actor_user_id=user.id,
    )
    affected = changed_kinds if changed_kinds is not None else {
        kind for kind, enabled in required.items() if not enabled
    }
    if affected:
        from .playground_requirements import refresh_requirements

        refresh_requirements(user, equipment=equipment, kinds=affected)
    for group in playground.plans:
        if changed_kinds is not None and group.inspection_kind not in changed_kinds:
            continue
        stats = generate_playground_inspections(group_id=group.id)
        if stats["errors"] and required.get(group.inspection_kind, True):
            raise ValueError(group.last_generation_error)
