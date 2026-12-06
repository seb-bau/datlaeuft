from collections import defaultdict

from .audit import audit
from .extensions import db
from .models import (
    Playground,
    PushEventType,
    SafetyInspectionGroup,
    SafetyInspectionJob,
    SafetyInspectionPhoto,
    SafetyInspectionResult,
    User,
)
from .playground_service import INSPECTION_KINDS
from .push_service import enqueue_safety_inspection_push


def available_playground_inspectors():
    return User.query.filter(
        User.is_active_flag.is_(True),
        User.craftsman_erp_id.isnot(None),
    ).order_by(User.display_name, User.id).all()


def unstarted_playground_job(job, results, photographed_result_ids):
    return (
        job.status == "planned"
        and job.started_at is None
        and job.scope_locked_at is None
        and not job.visit_data
        and not job.overall_note
        and not any(
            result.checked_at is not None
            or result.checked_by_user_id is not None
            or result.id in photographed_result_ids
            or (
                not result.excluded_reason
                and (
                    result.state != "not_checked"
                    or result.note
                    or result.immediate_action
                )
            )
            for result in results
        )
    )


def assign_playground_inspector(
    inspector_id, actor, playground_ids=None, inspection_kind="all",
    include_open_jobs=True, reason=None,
):
    if inspection_kind != "all" and inspection_kind not in INSPECTION_KINDS:
        raise ValueError("Bitte eine gültige Prüfart auswählen.")
    inspector = db.session.get(User, inspector_id, populate_existing=True)
    if inspector is None or not inspector.is_active or inspector.craftsman_erp_id is None:
        raise ValueError("Bitte einen verfügbaren Handwerker als Prüfer auswählen.")
    query = Playground.query
    if playground_ids is not None:
        if not playground_ids:
            raise ValueError("Bitte mindestens einen Spielplatz auswählen.")
        query = query.filter(Playground.id.in_(playground_ids))
    playgrounds = query.order_by(Playground.id).populate_existing().with_for_update().all()
    selected_ids = {item.id for item in playgrounds}
    if playground_ids is not None and selected_ids != set(playground_ids):
        raise ValueError("Ein ausgewählter Spielplatz ist nicht mehr vorhanden. Bitte die Auswahl aktualisieren.")
    groups_query = SafetyInspectionGroup.query.filter(
        SafetyInspectionGroup.playground_id.in_(selected_ids),
    )
    if inspection_kind != "all":
        groups_query = groups_query.filter_by(inspection_kind=inspection_kind)
    groups = groups_query.order_by(SafetyInspectionGroup.id).populate_existing().with_for_update().all()
    if not groups:
        raise ValueError("Für die Auswahl sind keine Spielplatz-Prüfpläne vorhanden.")
    changes = defaultdict(lambda: {"plans": [], "job_ids": []})
    for group in groups:
        if group.fallback_user_id == inspector.id and group.department_id is None:
            continue
        changes[group.playground_id]["plans"].append({
            "plan_id": group.id,
            "previous_user_id": group.fallback_user_id,
            "previous_department_id": group.department_id,
        })
        group.fallback_user = inspector
        group.department = None
    result = {
        "playgrounds": len({group.playground_id for group in groups}),
        "plans": len(groups),
        "changed_plans": sum(len(change["plans"]) for change in changes.values()),
        "transferred_jobs": 0,
        "protected_jobs": 0,
    }
    if include_open_jobs:
        jobs = SafetyInspectionJob.query.filter(
            SafetyInspectionJob.playground_id.in_(selected_ids),
            SafetyInspectionJob.group_id.in_([group.id for group in groups]),
            SafetyInspectionJob.status.in_(("planned", "in_progress")),
            SafetyInspectionJob.replacement_job_id.is_(None),
        ).order_by(SafetyInspectionJob.id).populate_existing().with_for_update().all()
        job_ids = [job.id for job in jobs]
        results_by_job = defaultdict(list)
        for item in SafetyInspectionResult.query.filter(
            SafetyInspectionResult.job_id.in_(job_ids),
        ).order_by(SafetyInspectionResult.id).populate_existing().with_for_update().all():
            results_by_job[item.job_id].append(item)
        photographed_result_ids = {
            result_id for (result_id,) in db.session.query(SafetyInspectionPhoto.result_id).join(
                SafetyInspectionResult, SafetyInspectionPhoto.result_id == SafetyInspectionResult.id,
            ).filter(
                SafetyInspectionResult.job_id.in_(job_ids),
            ).order_by(SafetyInspectionPhoto.id).with_for_update().all()
        }
        for job in jobs:
            if not unstarted_playground_job(job, results_by_job[job.id], photographed_result_ids):
                result["protected_jobs"] += 1
                continue
            if (
                job.assigned_user_id == inspector.id
                and job.department_id is None
                and job.jurisdiction_id is None
                and job.responsible_official_erp_id is None
                and job.assignment_error is None
            ):
                continue
            previous = {
                "previous_user_id": job.assigned_user_id,
                "previous_department_id": job.department_id,
                "previous_jurisdiction_id": job.jurisdiction_id,
                "previous_responsible_official_erp_id": job.responsible_official_erp_id,
            }
            job.assigned_user = inspector
            job.department = None
            job.jurisdiction = None
            job.responsible_official_erp_id = None
            job.assignment_source = "manual"
            job.assignment_error = None
            audit("safety_inspection.job_assigned", "safety_inspection_job", job.id, {
                **previous, "user_id": inspector.id, "reason": reason, "bulk": True,
            }, actor_user_id=actor.id)
            if previous["previous_user_id"] != inspector.id:
                enqueue_safety_inspection_push(job, PushEventType.CHANGED_SAFETY_INSPECTION)
            changes[job.playground_id]["job_ids"].append(job.id)
            result["transferred_jobs"] += 1
    for playground_id, change in changes.items():
        audit("playground.inspector_assigned", "playground", playground_id, {
            **change,
            "user_id": inspector.id,
            "inspection_kind": inspection_kind,
            "reason": reason or "Prüfer gesammelt zugewiesen",
            "include_open_jobs": include_open_jobs,
        }, actor_user_id=actor.id)
    db.session.flush()
    return result
