from __future__ import annotations

from datetime import date, timedelta
from hashlib import sha256
import json
from uuid import NAMESPACE_URL, uuid4, uuid5


from .audit import audit
from .extensions import db
from .models import (
    Playground,
    PlaygroundEquipmentProfile,
    SafetyInspectionGroup,
    SafetyInspectionJob,
    SafetyInspectionResult,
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
    "visual": "Sichtkontrolle",
    "operational": "Operative Inspektion",
    "annual": "Jährliche Hauptinspektion",
}
EQUIPMENT_STATES = {
    "planned": "Geplant",
    "installed": "Eingebaut, noch nicht freigegeben",
    "existing": "Bestandsgerät – Abnahmenachweis offen",
    "active": "In Betrieb",
    "blocked": "Gesperrt",
    "removed": "Abgebaut",
}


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
    if equipment.status == "active" or (
        equipment.status == "blocked" and equipment.inventory_recorded_on is None
    ):
        if equipment.active_from is None or not equipment.commissioning_reference:
            raise ValueError(
                "Für die Inbetriebnahme sind Freigabedatum und Abnahmenachweis erforderlich."
            )
        if (
            equipment.installed_on is None
            or equipment.active_from < equipment.installed_on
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
    validate_playground(group.playground)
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
    if group.fallback_user is not None and (
        not group.fallback_user.is_active
        or group.fallback_user.craftsman_erp_id is None
    ):
        raise ValueError("Der ausgewählte Prüfer ist nicht verfügbar.")
    _resolve_safety_inspection_assignment(
        validate_playground(group.playground),
        group.department,
        group.fallback_user,
    )


def scope_equipment(playground, on):
    return sorted(
        (
            equipment
            for equipment in playground.equipment
            if (
                equipment.active_from
                or (
                    equipment.inventory_recorded_on
                    if equipment.status in {"existing", "blocked", "removed"}
                    else None
                )
                or date.max
            ) <= on
            and (equipment.removed_on is None or equipment.removed_on > on)
            and equipment.status in {"existing", "active", "blocked", "removed"}
        ),
        key=lambda value: value.identifier,
    )


def compose_scope(group, on, base_version=None, equipment_ids=None):
    base_version = base_version or published_component(group.template)
    components = [(None, base_version)]
    equipment_data = []
    for equipment in scope_equipment(group.playground, on):
        if equipment_ids is not None and equipment.id not in equipment_ids:
            continue
        profiles = (
            PlaygroundEquipmentProfile.query.filter_by(
                equipment_type_id=equipment.equipment_type_id,
                inspection_kind=group.inspection_kind,
            )
            .order_by(PlaygroundEquipmentProfile.id)
            .all()
        )
        if not profiles:
            raise ValueError(
                f"Für „{equipment.name}“ fehlt ein Prüfbaustein für {INSPECTION_KINDS[group.inspection_kind]}."
            )
        versions = [published_component(profile.template) for profile in profiles]
        components.extend((equipment, version) for version in versions)
        equipment_data.append(
            {
                "id": equipment.id,
                "public_id": equipment.public_id,
                "identifier": equipment.identifier,
                "name": equipment.name,
                "revision": equipment.revision,
                "status": equipment.status,
                "location": equipment.location,
                "manufacturer": equipment.manufacturer,
                "model": equipment.model,
                "serial_number": equipment.serial_number,
                "documentation_reference": equipment.documentation_reference,
                "inventory_recorded_on": equipment.inventory_recorded_on.isoformat()
                if equipment.inventory_recorded_on else None,
                "commissioning_reference": equipment.commissioning_reference,
                "template_versions": [version.id for version in versions],
            }
        )
    return base_version, components, equipment_data


def append_component(job, equipment, version):
    title = (
        f"{equipment.identifier} · {equipment.name}"
        if equipment
        else "Spielplatz allgemein"
    )
    section = str(
        uuid5(
            NAMESPACE_URL,
            f"{job.public_id}:{equipment.public_id if equipment else 'site'}:{version.id}",
        )
    )
    for item in sorted(version.items, key=lambda value: value.position_index):
        if item.row_type == "heading":
            section = str(uuid5(NAMESPACE_URL, f"{section}:{item.stable_key}"))
            title = (
                f"{equipment.identifier} · {equipment.name} – {item.title}"
                if equipment
                else item.title
            )
            continue
        key = str(
            uuid5(
                NAMESPACE_URL,
                f"{equipment.public_id if equipment else 'site'}:{equipment.revision if equipment else 0}:{version.id}:{item.stable_key}",
            )
        )
        if any(result.item_key == key for result in job.results):
            continue
        job.results.append(
            SafetyInspectionResult(
                template_item=item,
                item_key=key,
                position_index=len(job.results),
                equipment=equipment,
                equipment_label=f"{equipment.identifier} · {equipment.name}"
                if equipment
                else None,
                section_key=section,
                section_title=title,
                item_title=item.title,
                item_description=item.description,
                item_help_text=item.help_text,
                item_catalog_position=item.catalog_position,
                required=item.required,
                allow_not_present=item.effective_allow_not_present,
                photo_required_no_defect=item.photo_required_no_defect,
                photo_required_not_present=item.photo_required_not_present,
                photo_required_defect_info=item.photo_required_defect_info,
                photo_required_defect_urgent=item.photo_required_defect_urgent,
            )
        )
    version.template.used_for_jobs = True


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
            "equipment": equipment_data,
            "location": playground.location,
            "site_revision": playground.site_revision,
            "base_version_id": base_version.id,
        },
    )
    db.session.add(job)
    for equipment, version in components:
        append_component(job, equipment, version)
    db.session.flush()
    audit(
        "playground.inspection_created",
        "safety_inspection_job",
        job.id,
        {"parent_job_id": parent.id if parent else None, "scope": job.scope_data},
    )
    return job


def reconcile_playground_job(job, on):
    playground = job.group.playground
    current = {equipment.id: equipment for equipment in scope_equipment(playground, on)}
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
        if key not in coverage or equipment.revision != coverage[key]["revision"]
    }
    removed = set(coverage) - set(current)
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
    untouched = (
        job.status == "planned"
        and job.scope_locked_at is None
        and not any(result.checked_at or result.photos for result in job.results)
    )
    if untouched:
        base_version, components, equipment_data = compose_scope(
            group=job.group, on=on, base_version=job.template_version
        )
        for result in job.results:
            if result.equipment_id is not None and (
                result.equipment_id not in current
                or current[result.equipment_id].revision
                != previous.get(result.equipment_id, {}).get("revision")
            ):
                result.excluded_reason = "Gerätebestand vor Prüfungsbeginn geändert."
                result.state = "not_present"
                result.note = result.excluded_reason
                result.required = False
        for equipment, version in components:
            if equipment and equipment.id in changed:
                append_component(job, equipment, version)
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
        job.scope_version += 1
        job.scope_data = {
            **job.scope_data,
            "revision": playground.revision,
            "equipment": equipment_data,
            "site_revision": playground.site_revision,
            "location": playground.location,
        }
        job.updated_at = utc_now()
        audit(
            "playground.inspection_scope_updated",
            "safety_inspection_job",
            job.id,
            {"scope_version": job.scope_version, "scope": job.scope_data},
        )
        return 0
    signature = json.dumps(
        {
            "changed": sorted((key, current[key].revision) for key in changed),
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


def generate_playground_inspections(on=None, group_id=None):
    on = on or date.today()
    stats = {"groups": 0, "created": 0, "existing": 0, "unassigned": 0, "errors": 0}
    query = SafetyInspectionGroup.query.filter(
        SafetyInspectionGroup.playground_id.is_not(None),
        SafetyInspectionGroup.active.is_(True),
    )
    if group_id is not None:
        query = query.filter_by(id=group_id)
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
                start = group.first_period_start
                for iteration in range(10000):
                    if group.ends_on and start > group.ends_on:
                        break
                    if inspection_generation_date(start, group.schedule) > on:
                        break
                    end = next_period_start(start, group.schedule) - timedelta(days=1)
                    job = (
                        SafetyInspectionJob.query.filter_by(
                            group_id=group.id,
                            playground_id=group.playground_id,
                            period_start=start,
                            scope_key="regular",
                        )
                        .with_for_update()
                        .one_or_none()
                    )
                    if job is None:
                        create_playground_job(
                            group, start, end, min(max(start, on), end)
                        )
                        stats["created"] += 1
                    else:
                        job = current_playground_job(job, locking=True)
                        stats["existing"] += 1
                        if end >= on and job.status not in {"missed", "canceled"}:
                            stats["created"] += reconcile_playground_job(
                                job, min(max(start, on), end)
                            )
                    start = end + timedelta(days=1)
                else:
                    raise ValueError("Der Prüfplan erzeugt zu viele Prüfperioden.")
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


def record_playground_change(playground, user, reason, equipment=None):
    playground.revision += 1
    if equipment is not None:
        equipment.revision += 1
    else:
        playground.site_revision += 1
    db.session.flush()
    audit(
        "playground.inventory_changed",
        "playground",
        playground.id,
        {
            "revision": playground.revision,
            "reason": reason,
            "equipment_id": equipment.id if equipment else None,
            "equipment_status": equipment.status if equipment else None,
        },
        actor_user_id=user.id,
    )
    for group in playground.plans:
        stats = generate_playground_inspections(group_id=group.id)
        if stats["errors"]:
            raise ValueError(group.last_generation_error)
