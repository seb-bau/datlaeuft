import json
from hashlib import sha256

from flask import current_app
from sqlalchemy import delete, select, update
from sqlalchemy.orm import load_only

from .audit import audit
from .dms_service import document_storage_path
from .extensions import db
from .mobile_sync_reports import INSPECTION_DETAILS_PREFIX
from .models import (
    DmsDocument, MobileSyncReport, PushDelivery, SafetyInspectionDefect,
    SafetyInspectionDefectCommission, SafetyInspectionJob, SafetyInspectionMobileOperation,
    SafetyInspectionPhoto, SafetyInspectionProtocol, SafetyInspectionResult, TimeEntry,
)
from .photo_service import commission_photo_path
from .playground_rebuild import signature_value
from .safety_inspection_document import resolve_safety_inspection_protocol_path


def deletion_preview(playground_id, job_id=None, *, locking=False):
    def rows(model, *conditions, columns=()):
        query = model.query.filter(*conditions).order_by(model.id)
        if columns:
            query = query.with_entities(model.id, *columns)
        elif model is SafetyInspectionJob:
            query = query.options(load_only(
                model.id, model.public_id, model.group_id, model.period_start, model.period_end,
                model.parent_job_id, model.replacement_job_id, model.created_at, model.updated_at,
                model.status, model.scope_version,
            ))
        if locking:
            query = query.populate_existing().with_for_update()
        return query.all()

    if playground_id is None:
        raise LookupError(playground_id)
    conditions = [SafetyInspectionJob.playground_id == playground_id]
    if job_id is not None:
        anchor = SafetyInspectionJob.query.filter_by(playground_id=playground_id, id=job_id).one_or_none()
        if anchor is None:
            raise LookupError(job_id)
        conditions.extend([
            SafetyInspectionJob.group_id == anchor.group_id,
            SafetyInspectionJob.period_start == anchor.period_start,
        ])
    jobs = rows(SafetyInspectionJob, *conditions)
    job_ids = [job.id for job in jobs]
    results = rows(
        SafetyInspectionResult, SafetyInspectionResult.job_id.in_(job_ids),
        columns=(SafetyInspectionResult.version, SafetyInspectionResult.updated_at, SafetyInspectionResult.state,
                 SafetyInspectionResult.not_present_acknowledged_version),
    )
    photos = rows(
        SafetyInspectionPhoto,
        SafetyInspectionPhoto.result_id.in_(
            select(SafetyInspectionResult.id).where(SafetyInspectionResult.job_id.in_(job_ids))
        ),
        columns=(SafetyInspectionPhoto.storage_name, SafetyInspectionPhoto.thumbnail_storage_name,
                 SafetyInspectionPhoto.updated_at, SafetyInspectionPhoto.dms_document_id),
    )
    defects = rows(
        SafetyInspectionDefect, SafetyInspectionDefect.job_id.in_(job_ids),
        columns=(SafetyInspectionDefect.status, SafetyInspectionDefect.review_note),
    )
    links = rows(
        SafetyInspectionDefectCommission,
        SafetyInspectionDefectCommission.defect_id.in_([item.id for item in defects]),
        columns=(SafetyInspectionDefectCommission.commission_id,),
    )
    protocols = rows(
        SafetyInspectionProtocol, SafetyInspectionProtocol.job_id.in_(job_ids),
        columns=(SafetyInspectionProtocol.document_filename, SafetyInspectionProtocol.document_sha256,
                 SafetyInspectionProtocol.dms_document_id),
    )
    documents = rows(
        DmsDocument, DmsDocument.entity_type == "safety_protocol",
        DmsDocument.entity_id.in_([item.id for item in protocols]),
        columns=(DmsDocument.storage_name, DmsDocument.status, DmsDocument.lock_token, DmsDocument.dms_document_id),
    )
    entries = rows(
        TimeEntry, TimeEntry.safety_inspection_job_id.in_(job_ids),
        columns=(TimeEntry.minutes, TimeEntry.review_status, TimeEntry.reviewed_at),
    )
    signature = [[
        (job.id, job.public_id, job.status, job.scope_version, job.updated_at) for job in jobs
    ]]
    for records in (results, photos, defects, links, protocols, documents, entries):
        signature.append([tuple(row) for row in records])
    return {
        "jobs": jobs, "photos": photos, "defects": defects, "protocols": protocols,
        "documents": documents, "entries": entries,
        "commission_ids": sorted({link.commission_id for link in links}),
        "archiving": any(item.status == "processing" or item.lock_token for item in documents),
        "fingerprint": sha256(json.dumps(signature, default=signature_value).encode()).hexdigest(),
    }


def delete_playground_inspections(playground_id, job_id, user, reason, expected_fingerprint):
    if not user.is_admin:
        raise PermissionError("Nur Administratoren dürfen Spielplatzprüfungen löschen.")
    preview = deletion_preview(playground_id, job_id, locking=True)
    if not preview["jobs"] or preview["fingerprint"] != expected_fingerprint:
        raise ValueError("Die Prüfungen wurden zwischenzeitlich geändert. Bitte die Vorschau erneut prüfen.")
    if preview["archiving"]:
        raise ValueError("Eine Archivierung läuft noch. Bitte die Vorschau später erneut öffnen.")

    paths = {resolve_safety_inspection_protocol_path(item.document_filename) for item in preview["protocols"]}
    paths.update(document_storage_path(item) for item in preview["documents"])
    for photo in preview["photos"]:
        paths.update((commission_photo_path(photo.storage_name), commission_photo_path(photo.thumbnail_storage_name)))

    job_ids = [job.id for job in preview["jobs"]]
    defect_ids = [defect.id for defect in preview["defects"]]
    db.session.execute(delete(SafetyInspectionMobileOperation).where(
        SafetyInspectionMobileOperation.job_id.in_(job_ids)
    ))
    db.session.execute(delete(MobileSyncReport).where(
        MobileSyncReport.device_id.in_([f"{INSPECTION_DETAILS_PREFIX}{value}" for value in job_ids])
    ))
    db.session.execute(delete(PushDelivery).where(PushDelivery.safety_inspection_job_id.in_(job_ids)))
    db.session.execute(delete(TimeEntry).where(TimeEntry.safety_inspection_job_id.in_(job_ids)))
    db.session.execute(delete(DmsDocument).where(DmsDocument.id.in_([item.id for item in preview["documents"]])))
    db.session.execute(delete(SafetyInspectionProtocol).where(SafetyInspectionProtocol.job_id.in_(job_ids)))
    db.session.execute(delete(SafetyInspectionDefectCommission).where(
        SafetyInspectionDefectCommission.defect_id.in_(defect_ids)
    ))
    db.session.execute(delete(SafetyInspectionDefect).where(SafetyInspectionDefect.job_id.in_(job_ids)))
    db.session.execute(delete(SafetyInspectionPhoto).where(
        SafetyInspectionPhoto.id.in_([item.id for item in preview["photos"]])
    ))
    db.session.execute(delete(SafetyInspectionResult).where(SafetyInspectionResult.job_id.in_(job_ids)))
    db.session.execute(update(SafetyInspectionJob).where(SafetyInspectionJob.id.in_(job_ids)).values(
        replacement_job_id=None, parent_job_id=None,
    ))
    db.session.execute(delete(SafetyInspectionJob).where(SafetyInspectionJob.id.in_(job_ids)))
    audit("playground.inspections_deleted", "playground", playground_id, {
        "reason": reason, "job_ids": job_ids, "commission_ids": preview["commission_ids"],
        "dms_document_ids": sorted({
            item.dms_document_id for key in ("photos", "protocols", "documents")
            for item in preview[key] if item.dms_document_id
        }),
    }, actor_user_id=user.id)
    return len(job_ids), paths


def remove_inspection_files(paths):
    failed = 0
    for path in paths:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            failed += 1
            current_app.logger.exception("playground_inspection_file_cleanup_failed path=%s", path)
    return failed
