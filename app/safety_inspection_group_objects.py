from __future__ import annotations

import hashlib
import json

from .extensions import db
from .models import (
    SafetyInspectionGroup,
    SafetyInspectionGroupTarget,
    WowiLicenseAgreement,
    WowiUseUnit,
)
from .safety_inspection_service import (
    SafetyInspectionObjectContext,
    available_object_contexts,
    resolve_group_object_contexts,
    validate_fixed_targets,
)


def target_version(group: SafetyInspectionGroup) -> str:
    ids = sorted(target.object_erp_id for target in group.targets)
    return hashlib.sha256(json.dumps([group.id, group.object_level, ids]).encode()).hexdigest()


def _object_row(context: SafetyInspectionObjectContext) -> dict:
    estate = context.economic_unit
    building = context.building
    return {
        "object_type": context.object_level,
        "object_erp_id": context.object_erp_id,
        "id_num": context.object_id_num or "",
        "economic_unit": " · ".join(value for value in (estate.id_num, estate.name) if value),
        "economic_unit_id": estate.erp_id,
        "building": building.id_num if building else "",
        "building_id": building.erp_id if building else None,
        "building_address": building.address if building else "",
        "address": context.address or "",
        "location": context.location or "",
    }


def group_rows(group: SafetyInspectionGroup) -> list[dict]:
    if not group.targets:
        return []
    rows = [_object_row(context) for context in resolve_group_object_contexts(group)]
    available = {row["object_erp_id"] for row in rows}
    rows.extend({
        "object_type": target.object_type,
        "object_erp_id": target.object_erp_id,
        "id_num": target.object_label or "",
        "unavailable": True,
    } for target in group.targets if target.object_erp_id not in available)
    return rows


def candidate_rows(level: str) -> list[dict]:
    contexts = available_object_contexts(level)
    if level != "use_unit":
        return [_object_row(context) for context in contexts]
    occupied = set(db.session.scalars(
        db.select(WowiUseUnit.erp_id).where(WowiUseUnit.license_agreements.any(
            WowiLicenseAgreement.active.is_(True) & WowiLicenseAgreement.is_vacancy.is_(False)
        ))
    ))
    return [
        dict(_object_row(context), occupied=context.object_erp_id in occupied,
             usage_type=context.use_unit.usage_type_name or "")
        for context in contexts
    ]


def import_rows(level: str, items: list[dict]) -> list[dict]:
    keys = {(item["object_type"], item["object_erp_id"]) for item in items}
    ids = {erp_id for kind, erp_id in keys} if all(kind == level for kind, _ in keys) else None
    matched = set()
    rows = []
    for context in available_object_contexts(level, ids):
        ancestors = {(level, context.object_erp_id), ("economic_unit", context.economic_unit.erp_id)}
        if context.building:
            ancestors.add(("building", context.building.erp_id))
        found = keys & ancestors
        if found:
            matched.update(found)
            rows.append(_object_row(context))
    if matched != keys:
        raise ValueError(
            "Mindestens ein Objekt passt nicht zur Prüfebene oder enthält keine verfügbaren Prüfobjekte. "
            "Es wurde nichts importiert."
        )
    return rows


def replace_group_targets(group: SafetyInspectionGroup, level: str, raw: str, version: str) -> None:
    if group.id is not None:
        validate_fixed_targets(group)
        if target_version(group) != version:
            raise ValueError("Die Objektliste wurde zwischenzeitlich geändert. Bitte die Seite neu laden.")
    try:
        payload = json.loads(raw)
    except (ValueError, RecursionError) as exc:
        raise ValueError("Die Objektliste fehlt oder ist unvollständig. Bitte die Seite neu laden.") from exc
    if not isinstance(payload, dict) or payload.get("level") != level:
        raise ValueError("Die Objektliste passt nicht zur Prüfebene.")
    ids = payload.get("ids")
    if not isinstance(ids, list) or any(type(value) is not int or not 0 < value <= 2**31 - 1 for value in ids):
        raise ValueError("Die Objektliste enthält ungültige ERP-IDs.")
    if group.targets and group.object_level != level and payload.get("cleared") is not True:
        raise ValueError("Bitte zuerst die Objektliste leeren, um die Prüfebene zu ändern.")

    requested = set(ids)
    retained = [
        target for target in group.targets
        if target.object_type == level and target.object_erp_id in requested
    ]
    additions = requested.difference(target.object_erp_id for target in retained)
    contexts = available_object_contexts(level, additions)
    if len(contexts) != len(additions):
        raise ValueError("Mindestens ein neues Objekt ist für diese Prüfebene nicht verfügbar.")
    group.object_level = level
    group.targets = retained + [
        SafetyInspectionGroupTarget(
            object_type=level,
            object_erp_id=context.object_erp_id,
            object_label=context.object_id_num,
        )
        for context in contexts
    ]
