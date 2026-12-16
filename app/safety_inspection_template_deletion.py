from __future__ import annotations

from sqlalchemy import case
from sqlalchemy.orm.attributes import set_committed_value

from .audit import audit
from .extensions import db
from .models import (
    PlaygroundEquipmentProfile,
    PlaygroundInspectionBlock,
    SafetyInspectionGroup,
    SafetyInspectionJob,
    SafetyInspectionResult,
    SafetyInspectionTemplate,
    SafetyInspectionTemplateItem,
    SafetyInspectionTemplateVersion,
)


JOB_DELETE_REASON = "Wird noch in mindestens einem Prüfauftrag verwendet."
RESULT_DELETE_REASON = "Ein Prüfauftrag enthält noch Prüfpunkte aus dieser Vorlage."
GROUP_DELETE_REASON = "Bitte zuerst der Prüfgruppe einen anderen Prüfdetailplan zuordnen."
PLAYGROUND_DELETE_REASON = "Bitte zuerst im Spielplatz-Prüfplan einen anderen Prüfbaustein auswählen."
PROFILE_DELETE_REASON = "Bitte zuerst die Zuordnung zum Gerätetyp entfernen."
BLOCK_DELETE_REASON = "Bitte zuerst die Zuordnung unter „Spielplätze → Gemeinsame Vorlagen“ entfernen."


def _delete_checks(template_id):
    jobs = (
        SafetyInspectionJob.query.with_entities(SafetyInspectionJob.id)
        .join(SafetyInspectionJob.template_version)
        .filter(SafetyInspectionTemplateVersion.template_id == template_id)
    )
    results = (
        SafetyInspectionResult.query.with_entities(SafetyInspectionResult.id)
        .join(SafetyInspectionResult.template_item)
        .join(SafetyInspectionTemplateItem.template_version)
        .filter(SafetyInspectionTemplateVersion.template_id == template_id)
    )
    groups = (
        SafetyInspectionGroup.query.with_entities(SafetyInspectionGroup.id)
        .filter_by(template_id=template_id)
    )
    profiles = (
        PlaygroundEquipmentProfile.query.with_entities(PlaygroundEquipmentProfile.id)
        .filter_by(template_id=template_id)
    )
    blocks = (
        PlaygroundInspectionBlock.query.with_entities(PlaygroundInspectionBlock.id)
        .filter_by(template_id=template_id)
    )
    return (
        (jobs, JOB_DELETE_REASON),
        (results, RESULT_DELETE_REASON),
        (groups.filter(SafetyInspectionGroup.playground_id.is_(None)), GROUP_DELETE_REASON),
        (groups.filter(SafetyInspectionGroup.playground_id.is_not(None)), PLAYGROUND_DELETE_REASON),
        (profiles, PROFILE_DELETE_REASON),
        (blocks, BLOCK_DELETE_REASON),
    )


def get_safety_inspection_template_delete_reasons(templates):
    template_ids = [template.id for template in templates]
    reason = case(*[
        (query.exists(), message)
        for query, message in _delete_checks(SafetyInspectionTemplate.id)
    ])
    reasons = dict.fromkeys(template_ids, "Der Prüfdetailplan ist nicht mehr verfügbar. Bitte die Seite neu laden.")
    for offset in range(0, len(template_ids), 500):
        rows = (
            SafetyInspectionTemplate.query
            .with_entities(SafetyInspectionTemplate.id, reason)
            .filter(SafetyInspectionTemplate.id.in_(template_ids[offset:offset + 500]))
            .all()
        )
        reasons.update(rows)
    return reasons


def delete_safety_inspection_template(template_id, user):
    template = db.session.get(
        SafetyInspectionTemplate,
        template_id,
        with_for_update=True,
        populate_existing=True,
    )
    if template is None:
        raise LookupError(template_id)

    versions = (
        SafetyInspectionTemplateVersion.query
        .filter_by(template_id=template.id)
        .order_by(SafetyInspectionTemplateVersion.id)
        .with_for_update()
        .populate_existing()
        .all()
    )
    items = (
        SafetyInspectionTemplateItem.query
        .join(
            SafetyInspectionTemplateVersion,
            SafetyInspectionTemplateItem.template_version_id
            == SafetyInspectionTemplateVersion.id,
        )
        .filter(SafetyInspectionTemplateVersion.template_id == template.id)
        .order_by(SafetyInspectionTemplateItem.id)
        .with_for_update(of=SafetyInspectionTemplateItem)
        .populate_existing()
        .all()
    )
    for query, reason in _delete_checks(template.id):
        if query.with_for_update().first() is not None:
            raise ValueError(reason)

    items_by_version = {version.id: [] for version in versions}

    for item in items:
        items_by_version[item.template_version_id].append(item)

    for version in versions:
        set_committed_value(version, "items", items_by_version[version.id])
        set_committed_value(version, "jobs", [])

    set_committed_value(template, "versions", versions)
    set_committed_value(template, "groups", [])

    audit(
        "safety_inspection.template_deleted",
        "safety_inspection_template",
        template.id,
        {
            "name": template.name,
            "version_ids": [version.id for version in versions],
        },
        actor_user_id=user.id,
    )
    db.session.delete(template)
    db.session.flush()
