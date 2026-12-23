from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime
from hashlib import sha256
from typing import Any

from flask import (
    Blueprint,
    abort,
    current_app,
    flash,
    redirect,
    render_template,
    request,
    url_for,
)
from flask_login import current_user, login_required
from sqlalchemy import case, tuple_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import selectinload

from .audit import audit
from .auth import (
    can_review_safety_inspections,
    safety_inspection_manage_required,
    safety_inspection_review_required,
)
from .extensions import db
from .models import (
    AuditLog,
    CommissionLocalStatus,
    SafetyInspectionAssignmentSource,
    SafetyInspectionDefect,
    SafetyInspectionDefectStatus,
    SafetyInspectionJob,
    SafetyInspectionJobStatus,
    SafetyInspectionObjectLevel,
    SafetyInspectionResult,
    SafetyInspectionResultState,
    SafetyInspectionTemplate,
    SafetyInspectionTemplateVersion,
    User,
    WowiBuilding,
    utc_now,
)
from .safety_inspection_service import (
    available_safety_inspectors,
    create_commission_from_safety_defect,
    require_safety_inspector,
)
from .utils import format_local_datetime


safety_inspection_jobs_admin_bp = Blueprint(
    "safety_inspection_jobs_admin",
    __name__,
)


@safety_inspection_jobs_admin_bp.get(
    "/admin/safety-inspections/jobs"
)
@login_required
@safety_inspection_review_required
def jobs() -> Any:
    view_mode = request.args.get(
        "view",
        "active",
    ).strip()
    overdue_only = (
        request.args.get("overdue") == "1"
    )
    selected_template_id = None
    template_id = request.args.get("template_id", "").strip()
    if template_id:
        try:
            selected_template_id = int(template_id)
        except ValueError:
            abort(400, description="Der Prüfdetailplanfilter ist ungültig.")
        if not 0 < selected_template_id <= 2 ** 63 - 1:
            abort(400, description="Der Prüfdetailplanfilter ist ungültig.")

    templates = SafetyInspectionTemplate.query.order_by(
        SafetyInspectionTemplate.name.asc(),
        SafetyInspectionTemplate.id.asc(),
    ).all()

    if selected_template_id is not None and not any(
            template.id == selected_template_id for template in templates
    ):
        abort(400, description="Der ausgewählte Prüfdetailplan existiert nicht mehr.")

    query = SafetyInspectionJob.query.options(selectinload(SafetyInspectionJob.time_entry))
    if selected_template_id is not None:
        query = query.join(SafetyInspectionJob.template_version).filter(
            SafetyInspectionTemplateVersion.template_id == selected_template_id
        )

    if view_mode == "completed":
        query = query.filter(
            SafetyInspectionJob.status.in_(
                {
                    SafetyInspectionJobStatus.COMPLETED.value,
                    SafetyInspectionJobStatus
                    .COMPLETED_WITH_DEFECTS.value,
                }
            )
        )
    elif view_mode == "missed":
        query = query.filter(
            SafetyInspectionJob.status
            == SafetyInspectionJobStatus.MISSED.value
        )
    elif view_mode == "canceled":
        query = query.filter(
            SafetyInspectionJob.status
            == SafetyInspectionJobStatus.CANCELED.value
        )
    elif view_mode == "all":
        pass
    else:
        view_mode = "active"
        query = query.filter(
            SafetyInspectionJob.status.in_(
                {
                    SafetyInspectionJobStatus.PLANNED.value,
                    SafetyInspectionJobStatus.IN_PROGRESS.value,
                }
            )
        )

    if overdue_only:
        query = query.filter(
            SafetyInspectionJob.status.in_(
                {
                    SafetyInspectionJobStatus.PLANNED.value,
                    SafetyInspectionJobStatus.IN_PROGRESS.value,
                }
            ),
            SafetyInspectionJob.due_to < date.today(),
        )

    items = query.order_by(
        SafetyInspectionJob.due_to.asc(),
        SafetyInspectionJob.due_from.asc(),
        SafetyInspectionJob.id.asc(),
    ).all()

    return render_template(
        "admin/safety_inspection_jobs.html",
        format_local_datetime=format_local_datetime,
        items=items,
        view_mode=view_mode,
        overdue_only=overdue_only,
        status_labels=_job_status_labels(),
        object_level_labels=_object_level_labels(),
        templates=templates,
        selected_template_id=selected_template_id,
    )


@safety_inspection_jobs_admin_bp.get(
    "/admin/safety-inspections/jobs/<int:job_id>"
)
@login_required
def job_detail(job_id: int) -> Any:
    can_review_inspections = can_review_safety_inspections(current_user)
    if not can_review_inspections and not current_user.can_review_work:
        abort(403)

    item = db.session.get(
        SafetyInspectionJob,
        job_id,
    )

    if item is None:
        abort(404)

    if not can_review_inspections and item.time_entry is None:
        abort(403)

    inspectors = []
    if not item.is_terminal and (current_user.is_admin or current_user.can_manage_safety_inspections):
        inspectors = available_safety_inspectors()

    buildings = []

    if can_review_inspections and item.object_level == (
        SafetyInspectionObjectLevel
        .ECONOMIC_UNIT.value
    ):
        buildings = (
            WowiBuilding.query.filter(
                WowiBuilding.active.is_(True),
                WowiBuilding.economic_unit_erp_id
                == item.economic_unit_erp_id,
            )
            .order_by(
                WowiBuilding.address.asc(),
                WowiBuilding.id_num.asc(),
            )
            .all()
        )

    return render_template(
        "admin/safety_inspection_job_detail.html",
        format_local_datetime=format_local_datetime,
        item=item,
        job=item,
        can_review_inspections=can_review_inspections,
        protocols=item.protocols if can_review_inspections else [item.time_entry.safety_inspection_protocol],
        inspectors=inspectors,
        buildings=buildings,
        status_labels=_job_status_labels(),
        result_state_labels=_result_state_labels(),
        defect_status_labels=_defect_status_labels(),
        object_level_labels=_object_level_labels(),
        assignment_source_labels=(
            _assignment_source_labels()
        ),
        commission_status_labels=(
            _commission_status_labels()
        ),
    )


@safety_inspection_jobs_admin_bp.post(
    "/admin/safety-inspections/jobs/"
    "<int:job_id>/cancel"
)
@login_required
@safety_inspection_review_required
def job_cancel(job_id: int) -> Any:
    item = db.session.get(
        SafetyInspectionJob,
        job_id,
        with_for_update=True,
        populate_existing=True,
    )

    if item is None:
        abort(404)

    reason = request.form.get(
        "reason",
        "",
    ).strip()

    if not reason:
        flash(
            "Für den Abbruch ist eine "
            "Begründung erforderlich.",
            "danger",
        )
    elif item.is_terminal:
        flash(
            "Dieser Prüfauftrag kann nicht "
            "mehr abgebrochen werden.",
            "danger",
        )
    else:
        item.status = (
            SafetyInspectionJobStatus.CANCELED.value
        )
        item.cancellation_reason = reason
        item.canceled_at = utc_now()
        item.canceled_by = current_user

        audit(
            "safety_inspection.job_canceled",
            "safety_inspection_job",
            item.id,
            {"reason": reason},
        )

        db.session.commit()

        flash(
            "Der Prüfauftrag wurde abgebrochen.",
            "success",
        )

    return redirect(
        url_for(
            "safety_inspection_jobs_admin.job_detail",
            job_id=job_id,
        )
    )


@safety_inspection_jobs_admin_bp.post(
    "/admin/safety-inspections/jobs/"
    "<int:job_id>/assign"
)
@login_required
@safety_inspection_manage_required
def job_assign(job_id: int) -> Any:
    item = db.session.get(
        SafetyInspectionJob,
        job_id,
        with_for_update=True,
        populate_existing=True,
    )

    if item is None:
        abort(404)

    raw_user_id = request.form.get(
        "user_id",
        "",
    ).strip()

    if item.is_terminal:
        flash(
            "Die Zuständigkeit eines abgeschlossenen "
            "Prüfauftrags kann nicht geändert werden.",
            "danger",
        )
    elif not raw_user_id.isdigit():
        flash(
            "Bitte einen Prüfer auswählen.",
            "danger",
        )
    else:
        try:
            user = require_safety_inspector(int(raw_user_id))
        except ValueError as exc:
            flash(str(exc), "danger")
        else:
            previous_user_id = (
                item.assigned_user_id
            )

            item.assigned_user = user
            item.assignment_source = (
                SafetyInspectionAssignmentSource
                .MANUAL.value
            )
            item.assignment_error = None

            audit(
                "safety_inspection.job_assigned",
                "safety_inspection_job",
                item.id,
                {
                    "user_id": user.id,
                    "previous_user_id": (
                        previous_user_id
                    ),
                },
            )

            db.session.commit()

            flash(
                "Der Prüfauftrag wurde "
                f"{user.display_name} zugewiesen.",
                "success",
            )

    return redirect(
        url_for(
            "safety_inspection_jobs_admin.job_detail",
            job_id=job_id,
        )
    )


_ACKNOWLEDGEMENT_ACTION = "safety_inspection.not_present_acknowledged"


def _not_present_results(view_mode: str = "open"):
    query = SafetyInspectionResult.query.filter(
        SafetyInspectionResult.state == SafetyInspectionResultState.NOT_PRESENT.value,
        SafetyInspectionResult.checked_by_user_id.is_not(None),
        SafetyInspectionResult.excluded_reason.is_(None),
    )
    if view_mode == "all":
        return query
    pending = SafetyInspectionResult.not_present_acknowledged_version.is_distinct_from(SafetyInspectionResult.version)
    return query.filter(~pending if view_mode == "acknowledged" else pending)


@dataclass
class _NotPresentRow:
    points: list[SafetyInspectionResult]
    equipment_total: int = 0
    acknowledgements: dict[int, tuple[str, str]] = field(default_factory=dict)
    last_acknowledged_at: datetime | None = None

    @property
    def pending(self) -> list[SafetyInspectionResult]:
        return [point for point in self.points if point.not_present_acknowledged_version != point.version]

    @property
    def version(self) -> str:
        if not self.equipment_total:
            return str(self.points[0].version)
        versions = ",".join(f"{point.public_id}:{point.version}" for point in self.pending)
        return sha256(f"{self.equipment_total}:{versions}".encode()).hexdigest()


def _not_present_rows(query, view_mode: str = "open") -> list[_NotPresentRow]:
    results = query.order_by(SafetyInspectionResult.checked_at.desc(), SafetyInspectionResult.id.desc()).all()
    by_target = defaultdict(list)
    for point in results:
        shared_sections = (point.job.scope_data or {}).get("block_sections", {})
        if point.excluded_reason is not None or point.section_key in shared_sections:
            continue
        equipment_id = point.equipment_id if point.job.playground_id else None
        by_target[point.job_id, equipment_id].append(point)

    rows = {}
    for (_, equipment_id), points in by_target.items():
        missing = [
            point for point in points
            if point.state == SafetyInspectionResultState.NOT_PRESENT.value and point.checked_by_user_id is not None
        ]
        if view_mode == "acknowledged":
            visible = [point for point in missing if point.not_present_acknowledged_version == point.version]
        elif view_mode == "all":
            visible = missing
        else:
            visible = [point for point in missing if point.not_present_acknowledged_version != point.version]
        if not visible:
            continue
        if equipment_id is not None and len(points) > 1 and len(missing) == len(points):
            rows[visible[0].id] = _NotPresentRow(visible, len(points))
        else:
            for point in visible:
                rows[point.id] = _NotPresentRow([point])

    return [rows[point.id] for point in results if point.id in rows]


def _load_not_present_acknowledgements(rows: list[_NotPresentRow]) -> None:
    targets = {}
    for row in rows:
        for point in row.points:
            if point.not_present_acknowledged_version == point.version:
                targets[str(point.id)] = row, point
                row.acknowledgements[point.id] = ("Bestätigt", "Angaben fehlen")

    ids = list(targets)
    for start in range(0, len(ids), 500):
        entries = (
            db.session.query(AuditLog.entity_id, AuditLog.metadata_json, AuditLog.created_at, User.display_name)
            .outerjoin(User, User.id == AuditLog.actor_user_id)
            .filter(
                AuditLog.action == _ACKNOWLEDGEMENT_ACTION,
                AuditLog.entity_type == "safety_inspection_result",
                AuditLog.entity_id.in_(ids[start:start + 500]),
            )
            .order_by(AuditLog.id)
        )
        for entry in entries:
            row, point = targets[entry.entity_id]
            metadata = entry.metadata_json or {}
            if (
                metadata.get("public_id") != point.public_id
                or metadata.get("job_id") != point.job_id
                or metadata.get("version") != point.version
            ):
                continue
            row.acknowledgements[point.id] = (entry.display_name or "Unbekannt", format_local_datetime(entry.created_at))
            if row.last_acknowledged_at is None or entry.created_at > row.last_acknowledged_at:
                row.last_acknowledged_at = entry.created_at


@safety_inspection_jobs_admin_bp.get("/admin/safety-inspections/not-present")
@login_required
@safety_inspection_review_required
def not_present() -> Any:
    view_mode = request.args.get("view", "open")
    if view_mode not in {"acknowledged", "all"}:
        view_mode = "open"
    selected = _not_present_results(view_mode)
    equipment = tuple_(SafetyInspectionResult.job_id, SafetyInspectionResult.equipment_id)
    devices = selected.filter(SafetyInspectionResult.equipment_id.is_not(None)).with_entities(
        SafetyInspectionResult.job_id, SafetyInspectionResult.equipment_id,
    )
    query = (
        selected.filter_by(equipment_id=None)
        .union_all(SafetyInspectionResult.query.filter(equipment.in_(devices)))
        .options(
            selectinload(SafetyInspectionResult.job).joinedload(SafetyInspectionJob.group),
            selectinload(SafetyInspectionResult.checked_by).load_only(User.display_name),
        )
    )
    rows = _not_present_rows(query, view_mode)
    if view_mode != "open":
        _load_not_present_acknowledgements(rows)
    if view_mode == "acknowledged":
        rows.sort(key=lambda row: (row.last_acknowledged_at is not None, row.last_acknowledged_at), reverse=True)
    return render_template(
        "admin/safety_inspection_not_present.html",
        rows=rows,
        view_mode=view_mode,
        format_local_datetime=format_local_datetime,
        status_labels=_job_status_labels(),
    )


@safety_inspection_jobs_admin_bp.post("/admin/safety-inspections/not-present/<public_id>/acknowledge")
@login_required
@safety_inspection_review_required
def acknowledge_not_present(public_id: str) -> Any:
    target = url_for(
        "safety_inspection_jobs_admin.not_present",
        view="all" if request.form.get("view") == "all" else None,
    )
    points = _acknowledgement_points(public_id, request.form.get("version"))
    changed = 0
    if points:
        versions = [(point.id, point.version) for point in points]
        changed = _not_present_results().filter(
            tuple_(SafetyInspectionResult.id, SafetyInspectionResult.version).in_(versions)
        ).update({
            SafetyInspectionResult.not_present_acknowledged_version: SafetyInspectionResult.version,
            SafetyInspectionResult.updated_at: SafetyInspectionResult.updated_at,
        }, synchronize_session=False)
    if not points or changed != len(points):
        db.session.rollback()
        flash("Der Eintrag ist nicht mehr offen oder wurde inzwischen geändert.", "warning")
        return redirect(target)

    for result in points:
        audit(_ACKNOWLEDGEMENT_ACTION, "safety_inspection_result", result.id, {
            "job_id": result.job_id, "public_id": result.public_id, "version": result.version,
        }, actor_user_id=current_user.id)
    db.session.commit()
    if len(points) == 1:
        flash("Der Eintrag wurde zur Kenntnis genommen.", "success")
    else:
        flash(f"Alle {len(points)} offenen Prüfpunkte des Geräts wurden zur Kenntnis genommen.", "success")
    return redirect(target)


def _acknowledgement_points(public_id: str, version: str | None) -> list[SafetyInspectionResult]:
    result = _not_present_results().filter_by(public_id=public_id).one_or_none()
    if result is None:
        return []
    job = db.session.get(SafetyInspectionJob, result.job_id, with_for_update=True, populate_existing=True)
    if job is None:
        return []
    if job.playground_id and result.equipment_id:
        query = SafetyInspectionResult.query.filter_by(job_id=job.id, equipment_id=result.equipment_id)
    else:
        query = _not_present_results().filter_by(public_id=public_id)
    for row in _not_present_rows(query.populate_existing().with_for_update()):
        if row.points[0].public_id == public_id and row.version == version:
            return row.points
    return []


@safety_inspection_jobs_admin_bp.get(
    "/admin/safety-inspections/defects"
)
@login_required
@safety_inspection_review_required
def defects() -> Any:
    view_mode = request.args.get(
        "view",
        "active",
    ).strip()
    query = SafetyInspectionDefect.query

    if view_mode == "resolved":
        query = query.filter(
            SafetyInspectionDefect.status
            == SafetyInspectionDefectStatus.RESOLVED.value
        )
    elif view_mode == "dismissed":
        query = query.filter(
            SafetyInspectionDefect.status
            == SafetyInspectionDefectStatus.DISMISSED.value
        )
    elif view_mode == "all":
        pass
    else:
        view_mode = "active"
        query = query.filter(
            SafetyInspectionDefect.status.in_(
                {
                    SafetyInspectionDefectStatus.OPEN.value,
                    SafetyInspectionDefectStatus
                    .COMMISSION_CREATED.value,
                    SafetyInspectionDefectStatus.IN_PROGRESS.value,
                    SafetyInspectionDefectStatus
                    .REVIEW_REQUIRED.value,
                }
            )
        )

    items = query.order_by(
        case(
            (
                SafetyInspectionDefect.severity
                == SafetyInspectionResultState
                .DEFECT_URGENT.value,
                0,
            ),
            else_=1,
        ).asc(),
        SafetyInspectionDefect.created_at.desc(),
        SafetyInspectionDefect.id.desc(),
    ).all()

    return render_template(
        "admin/safety_inspection_defects.html",
        items=items,
        view_mode=view_mode,
        status_labels=_defect_status_labels(),
        severity_labels=_result_state_labels(),
        commission_status_labels=(
            _commission_status_labels()
        ),
    )


@safety_inspection_jobs_admin_bp.post(
    "/admin/safety-inspections/defects/"
    "<int:defect_id>/commission"
)
@login_required
@safety_inspection_review_required
def defect_commission(defect_id: int) -> Any:
    defect = db.session.get(
        SafetyInspectionDefect,
        defect_id,
    )

    if defect is None:
        abort(404)

    if defect.commission_links:
        flash(
            "Für diesen Mangel wurde bereits ein "
            "Instandhaltungsauftrag erstellt.",
            "warning",
        )

        return redirect(
            url_for(
                "safety_inspection_jobs_admin.job_detail",
                job_id=defect.job_id,
            )
        )

    try:
        raw_building_id = request.form.get(
            "building_id",
            "",
        ).strip()
        building_id = None

        if raw_building_id:
            if not raw_building_id.isdigit():
                raise ValueError(
                    "Bitte ein gültiges Gebäude "
                    "auswählen."
                )

            building_id = int(raw_building_id)

        commission = create_commission_from_safety_defect(
            defect,
            current_user,
            building_id=building_id,
        )

        audit(
            "safety_inspection.defect_commission_created",
            "safety_inspection_defect",
            defect.id,
            {
                "commission_id": commission.id,
                "building_id": building_id,
            },
        )

        db.session.commit()
    except (ValueError, IntegrityError) as exc:
        db.session.rollback()
        flash(str(exc), "danger")
    except Exception:
        db.session.rollback()

        current_app.logger.exception(
            "safety_inspection_defect_commission_failed "
            "defect_id=%s",
            defect.id,
        )

        flash(
            "Der Instandhaltungsauftrag konnte "
            "nicht erstellt werden.",
            "danger",
        )
    else:
        flash(
            "Der Instandhaltungsauftrag wurde erstellt "
            "und zur Übertragung nach Wowiport vorgemerkt.",
            "success",
        )

    return redirect(
        url_for(
            "safety_inspection_jobs_admin.job_detail",
            job_id=defect.job_id,
        )
    )


@safety_inspection_jobs_admin_bp.post(
    "/admin/safety-inspections/defects/"
    "<int:defect_id>/dismiss"
)
@login_required
@safety_inspection_review_required
def defect_dismiss(defect_id: int) -> Any:
    defect = db.session.get(
        SafetyInspectionDefect,
        defect_id,
    )

    if defect is None:
        abort(404)

    reason = request.form.get(
        "reason",
        "",
    ).strip()

    if not reason:
        flash(
            "Für das Verwerfen ist eine "
            "Begründung erforderlich.",
            "danger",
        )
    elif (
        defect.status
        == SafetyInspectionDefectStatus.RESOLVED.value
    ):
        flash(
            "Ein bereits behobener Mangel kann "
            "nicht verworfen werden.",
            "danger",
        )
    else:
        defect.status = (
            SafetyInspectionDefectStatus.DISMISSED.value
        )
        defect.review_note = reason
        defect.reviewer = current_user
        defect.dismissed_by = current_user
        defect.dismissed_at = utc_now()

        audit(
            "safety_inspection.defect_dismissed",
            "safety_inspection_defect",
            defect.id,
            {"reason": reason},
        )

        db.session.commit()

        flash(
            "Der Mangel wurde verworfen.",
            "success",
        )

    return redirect(
        url_for(
            "safety_inspection_jobs_admin.job_detail",
            job_id=defect.job_id,
        )
    )


@safety_inspection_jobs_admin_bp.post(
    "/admin/safety-inspections/defects/"
    "<int:defect_id>/reopen"
)
@login_required
@safety_inspection_review_required
def defect_reopen(defect_id: int) -> Any:
    defect = db.session.get(
        SafetyInspectionDefect,
        defect_id,
    )

    if defect is None:
        abort(404)

    if (
        defect.status
        != SafetyInspectionDefectStatus.DISMISSED.value
    ):
        flash(
            "Nur ein verworfener Mangel kann "
            "wieder geöffnet werden.",
            "danger",
        )
    else:
        defect.status = (
            SafetyInspectionDefectStatus.OPEN.value
        )
        defect.review_note = None
        defect.reviewer = current_user
        defect.dismissed_by = None
        defect.dismissed_at = None

        audit(
            "safety_inspection.defect_reopened",
            "safety_inspection_defect",
            defect.id,
        )

        db.session.commit()

        flash(
            "Der Mangel wurde wieder geöffnet.",
            "success",
        )

    return redirect(
        url_for(
            "safety_inspection_jobs_admin.job_detail",
            job_id=defect.job_id,
        )
    )


def _job_status_labels() -> dict[str, str]:
    return {
        SafetyInspectionJobStatus.PLANNED.value: "Geplant",
        SafetyInspectionJobStatus.IN_PROGRESS.value: (
            "In Bearbeitung"
        ),
        SafetyInspectionJobStatus.COMPLETED.value: (
            "Abgeschlossen"
        ),
        SafetyInspectionJobStatus
        .COMPLETED_WITH_DEFECTS.value: (
            "Abgeschlossen mit Mängeln"
        ),
        SafetyInspectionJobStatus.MISSED.value: "Abgelaufen",
        SafetyInspectionJobStatus.CANCELED.value: (
            "Abgebrochen"
        ),
    }


def _result_state_labels() -> dict[str, str]:
    return {
        SafetyInspectionResultState.NOT_CHECKED.value: (
            "Nicht geprüft"
        ),
        SafetyInspectionResultState.NO_DEFECT.value: (
            "Ohne Mangel"
        ),
        SafetyInspectionResultState.NOT_PRESENT.value: (
            "Nicht vorhanden"
        ),
        SafetyInspectionResultState.DEFECT_INFO.value: (
            "Mangel"
        ),
        SafetyInspectionResultState.DEFECT_URGENT.value: (
            "Mangel"
        ),
    }


def _defect_status_labels() -> dict[str, str]:
    return {
        SafetyInspectionDefectStatus.OPEN.value: "Offen",
        SafetyInspectionDefectStatus
        .COMMISSION_CREATED.value: "Auftrag erstellt",
        SafetyInspectionDefectStatus.IN_PROGRESS.value: (
            "In Bearbeitung"
        ),
        SafetyInspectionDefectStatus.RESOLVED.value: (
            "Behoben"
        ),
        SafetyInspectionDefectStatus
        .REVIEW_REQUIRED.value: "Prüfung erforderlich",
        SafetyInspectionDefectStatus.DISMISSED.value: (
            "Verworfen"
        ),
    }


def _object_level_labels() -> dict[str, str]:
    return {
        "playground": "Spielplatz",
        SafetyInspectionObjectLevel
        .ECONOMIC_UNIT.value: "Wirtschaftseinheit",
        SafetyInspectionObjectLevel.BUILDING.value: (
            "Gebäude"
        ),
        SafetyInspectionObjectLevel.USE_UNIT.value: (
            "Nutzungseinheit"
        ),
    }


def _assignment_source_labels() -> dict[str, str]:
    return {
        SafetyInspectionAssignmentSource.DIRECT.value: "Fest zugeordnet",
        SafetyInspectionAssignmentSource
        .JURISDICTION.value: "Wowiport-Zuständigkeit",
        SafetyInspectionAssignmentSource.FALLBACK.value: (
            "Ersatzzuständigkeit"
        ),
        SafetyInspectionAssignmentSource
        .UNASSIGNED.value: "Nicht zugeordnet",
        SafetyInspectionAssignmentSource.MANUAL.value: (
            "Manuell zugeordnet"
        ),
    }


def _commission_status_labels() -> dict[str, str]:
    return {
        CommissionLocalStatus.RECORDED.value: "Erfasst",
        CommissionLocalStatus
        .WAITING_FOR_ACCEPTANCE.value: (
            "Warte auf Annahme"
        ),
        CommissionLocalStatus.OPEN.value: "Beauftragt",
        CommissionLocalStatus.IN_PROGRESS.value: (
            "In Bearbeitung"
        ),
        CommissionLocalStatus
        .COMPLETION_REVIEW.value: "Abschlussprüfung",
        CommissionLocalStatus
        .TENANT_CHARGE_REVIEW.value: "Mieterbelastung",
        CommissionLocalStatus.DONE.value: "Erledigt",
        CommissionLocalStatus.DELETED.value: "Gelöscht",
    }

