from __future__ import annotations

import json
from datetime import date
from typing import Any
from uuid import uuid4
import json
import re

from flask import (
    Blueprint,
    abort,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    url_for,
    current_app,
)
from flask_login import current_user, login_required
from sqlalchemy.orm import selectinload
from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from .audit import audit
from .auth import (
    safety_inspection_manage_required,
    safety_inspection_review_required,
)
from .extensions import db
from .inspection_category_icons import category_icon_response, update_category_icon
from .models import (
    PlaygroundEquipmentProfile,
    PlaygroundInspectionBlock,
    CraftActivity,
    SafetyInspectionDefect,
    SafetyInspectionDefectStatus,
    SafetyInspectionGenerationMode,
    SafetyInspectionGroup,
    SafetyInspectionGroupTarget,
    SafetyInspectionJob,
    SafetyInspectionJobStatus,
    SafetyInspectionObjectLevel,
    SafetyInspectionSchedule,
    SafetyInspectionScheduleFrequency,
    SafetyInspectionTemplate,
    SafetyInspectionCategory,
    SafetyInspectionTemplateItem,
    SafetyInspectionTemplateVersion,
    SafetyInspectionTemplateVersionStatus,
    TimeTaskTemplate,
    User,
    WowiBuilding,
    WowiCommissionType,
    WowiDepartment,
    WowiEconomicUnit,
    WowiUseUnit,
    PushEventType,
    SafetyInspectionSelectionMode,
    SafetyInspectionRegexAction,
)
from .safety_inspection_import import (
    MAX_IMPORT_BYTES,
    resolve_safety_inspection_import,
)
from .safety_inspection_reporting import (
    build_safety_inspection_report,
    export_safety_inspection_groups_xlsx,
)
from .safety_inspection_progress import get_safety_inspection_group_progress
from .safety_inspection_surcharges import (
    save_surcharges,
    surcharge_rows,
    validate_allowance_changes,
    validate_total_minutes,
)
from .safety_inspection_template_deletion import (
    delete_safety_inspection_template,
    get_safety_inspection_template_delete_reasons,
)
from .safety_inspection_reset import (
    delete_safety_inspection_group,
    reset_unprocessed_safety_inspection_jobs,
)
from .safety_inspection_service import (
    create_safety_inspection_revision,
    create_safety_inspection_template,
    generate_safety_inspection_jobs,
    publish_safety_inspection_version,
    resolve_group_object_contexts,
    validate_safety_inspection_group,
    validate_safety_inspection_schedule,
)
from io import BytesIO
from flask import send_file

from .safety_inspection_template_transfer import (
    MAX_IMPORT_BYTES as MAX_TEMPLATE_IMPORT_BYTES,
    FLAG_FIELDS,
    MAX_ROWS,
    export_template_file,
    import_template_file,
    normalize_template_rows,
    template_item_rows,
)


safety_inspection_admin_bp = Blueprint(
    "safety_inspection_admin",
    __name__,
)


@safety_inspection_admin_bp.get("/admin/reports/safety-inspections")
@login_required
@safety_inspection_review_required
def report() -> Any:
    groups = (
        SafetyInspectionGroup.query
        .options(selectinload(SafetyInspectionGroup.schedule))
        .order_by(SafetyInspectionGroup.name, SafetyInspectionGroup.id)
        .all()
    )
    report_data = build_safety_inspection_report(groups, request.args)

    if request.args.get("export") == "xlsx" and not report_data["error"]:
        content = export_safety_inspection_groups_xlsx(report_data)
        response = send_file(
            BytesIO(content),
            mimetype=(
                "application/vnd.openxmlformats-officedocument."
                "spreadsheetml.sheet"
            ),
            as_attachment=True,
            download_name=(
                f"pruefgruppen-{report_data['current_date'].isoformat()}.xlsx"
            ),
        )
        response.headers["Cache-Control"] = "no-store"
        return response

    return render_template(
        "admin/report_safety_inspections.html",
        groups=groups,
        report=report_data,
    ), 400 if report_data["error"] else 200


@safety_inspection_admin_bp.get(
    "/admin/safety-inspections"
)
@login_required
@safety_inspection_review_required
def dashboard() -> Any:
    open_statuses = {
        SafetyInspectionJobStatus.PLANNED.value,
        SafetyInspectionJobStatus.IN_PROGRESS.value,
    }
    open_defect_statuses = {
        SafetyInspectionDefectStatus.OPEN.value,
        SafetyInspectionDefectStatus
        .COMMISSION_CREATED.value,
        SafetyInspectionDefectStatus
        .IN_PROGRESS.value,
        SafetyInspectionDefectStatus
        .REVIEW_REQUIRED.value,
    }

    return render_template(
        "admin/safety_inspection_dashboard.html",
        template_count=(
            SafetyInspectionTemplate.query.filter_by(
                active=True
            ).count()
        ),
        schedule_count=(
            SafetyInspectionSchedule.query.filter_by(
                active=True
            ).count()
        ),
        group_count=(
            SafetyInspectionGroup.query.filter_by(
                active=True
            ).count()
        ),
        open_job_count=(
            SafetyInspectionJob.query.filter(
                SafetyInspectionJob.status.in_(
                    open_statuses
                )
            ).count()
        ),
        overdue_job_count=(
            SafetyInspectionJob.query.filter(
                SafetyInspectionJob.status.in_(
                    open_statuses
                ),
                SafetyInspectionJob.due_to
                < date.today(),
            ).count()
        ),
        open_defect_count=(
            SafetyInspectionDefect.query.filter(
                SafetyInspectionDefect.status.in_(
                    open_defect_statuses
                )
            ).count()
        ),
    )


@safety_inspection_admin_bp.get(
    "/admin/safety-inspections/templates"
)
@login_required
@safety_inspection_manage_required
def templates() -> Any:
    items = (
        SafetyInspectionTemplate.query
        .options(
            selectinload(SafetyInspectionTemplate.versions),
            selectinload(SafetyInspectionTemplate.time_surcharges),
        )
        .order_by(
            SafetyInspectionTemplate.active.desc(),
            SafetyInspectionTemplate.name.asc(),
        )
        .all()
    )

    return render_template(
        "admin/safety_inspection_templates.html",
        not_present_options=NOT_PRESENT_OPTIONS,
        items=items,
        delete_reasons=get_safety_inspection_template_delete_reasons(items),
        version_status_labels={
            SafetyInspectionTemplateVersionStatus.DRAFT.value: "Entwurf",
            SafetyInspectionTemplateVersionStatus.PUBLISHED.value: "Veröffentlicht",
            SafetyInspectionTemplateVersionStatus.ARCHIVED.value: "Archiviert",
        },
    )


@safety_inspection_admin_bp.post(
    "/admin/safety-inspections/templates/<int:template_id>/delete"
)
@login_required
@safety_inspection_manage_required
def template_delete(template_id: int) -> Any:
    try:
        delete_safety_inspection_template(template_id, current_user)
        db.session.commit()
    except LookupError:
        db.session.rollback()
        abort(404)
    except ValueError as exc:
        db.session.rollback()
        flash(str(exc), "danger")
    except IntegrityError:
        db.session.rollback()
        flash(
            "Der Prüfdetailplan wird inzwischen verwendet und kann nicht gelöscht werden. "
            "Bitte die Seite neu laden.",
            "danger",
        )
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception(
            "safety_inspection_template_delete_failed template_id=%s",
            template_id,
        )
        flash(
            "Der Prüfdetailplan konnte nicht gelöscht werden. Bitte erneut versuchen.",
            "danger",
        )
    else:
        flash("Der Prüfdetailplan wurde gelöscht.", "success")

    return redirect(url_for("safety_inspection_admin.templates"))


@safety_inspection_admin_bp.route(
    "/admin/safety-inspections/templates/new",
    methods=["GET", "POST"],
)
@login_required
@safety_inspection_manage_required
def template_new() -> Any:
    if request.method == "POST":
        try:
            template, version = (
                create_safety_inspection_template(
                    name=request.form.get(
                        "name",
                        "",
                    ),
                    description=request.form.get(
                        "description"
                    ),
                    legal_reference=request.form.get(
                        "legal_reference"
                    ),
                    user=current_user,
                    time_allowance_minutes=_time_allowance_minutes(request.form.get("time_allowance_minutes", "")),
                )
            )
            template.usage = request.form.get("usage", "plan")
            template.category = _selected_category()
            template.requires_duration = "requires_duration" in request.form
            template.allow_not_present, template.require_not_present_note = _not_present_default(
                request.form.get("allow_not_present", "yes")
            )
            if template.usage not in {"plan", "component"}:
                raise ValueError("Die Verwendung des Detailplans ist ungültig.")
            db.session.commit()
        except (ValueError, IntegrityError) as exc:
            db.session.rollback()
            flash(_write_error(exc), "danger")
        else:
            audit(
                "safety_inspection.template_created",
                "safety_inspection_template",
                template.id,
                {
                    "time_allowance_minutes": template.time_allowance_minutes,
                    "allow_not_present": template.allow_not_present,
                    "require_not_present_note": template.require_not_present_note,
                },
            )
            db.session.commit()
            flash(
                "Der Prüfdetailplan wurde angelegt.",
                "success",
            )
            return redirect(
                url_for(
                    "safety_inspection_admin."
                    "template_edit",
                    template_id=template.id,
                    version_id=version.id,
                )
            )

    return render_template(
        "admin/safety_inspection_template_new.html",
        not_present_options=NOT_PRESENT_OPTIONS,
        categories=_category_choices(),
    )


def _category_choices():
    if not SafetyInspectionCategory.query.first():
        db.session.add_all([SafetyInspectionCategory(name="Allgemein"), SafetyInspectionCategory(name="Spielplatz")])
        db.session.commit()
    return SafetyInspectionCategory.query.order_by(SafetyInspectionCategory.name.asc()).all()


def _selected_category():
    category_id = request.form.get("category_id", type=int)
    category = db.session.get(SafetyInspectionCategory, category_id) if category_id else None
    if category is None:
        raise ValueError("Bitte eine gültige Kategorie für den Prüfdetailplan auswählen.")
    return category


@safety_inspection_admin_bp.route("/admin/safety-inspections/categories", methods=["GET", "POST"])
@login_required
@safety_inspection_manage_required
def categories() -> Any:
    if request.method == "POST":
        try:
            name = request.form.get("name", "").strip()
            if not name or len(name) > 120:
                raise ValueError("Bitte einen Kategorienamen mit höchstens 120 Zeichen eingeben.")
            category_id = request.form.get("category_id", type=int)
            category = db.get_or_404(SafetyInspectionCategory, category_id) if category_id else SafetyInspectionCategory()
            if SafetyInspectionCategory.query.filter(
                db.func.lower(SafetyInspectionCategory.name) == name.lower(),
                SafetyInspectionCategory.id != category_id if category_id else db.true(),
            ).first():
                raise ValueError("Eine Kategorie mit diesem Namen ist bereits vorhanden.")
            category.name = name
            update_category_icon(category, request.files.get("icon"), request.form.get("remove_icon") == "yes")
            db.session.add(category)
            db.session.flush()
            audit("safety_inspection.category_saved", "safety_inspection_category", category.id, {"name": name, "icon_version": category.icon_version})
            db.session.commit()
            flash("Die Kategorie wurde gespeichert.", "success")
            return redirect(url_for("safety_inspection_admin.categories"))
        except (ValueError, IntegrityError) as exc:
            db.session.rollback()
            flash(_write_error(exc), "danger")
    return render_template("admin/safety_inspection_categories.html", categories=_category_choices())


@safety_inspection_admin_bp.get("/admin/safety-inspections/categories/<int:category_id>/icon")
@login_required
@safety_inspection_manage_required
def category_icon(category_id):
    return category_icon_response(db.get_or_404(SafetyInspectionCategory, category_id))


NOT_PRESENT_OPTIONS = {
    "yes": "Zulassen mit Begründung",
    "without_note": "Zulassen ohne Begründung",
    "no": "Sperren",
}


def _not_present_default(value):
    if value not in NOT_PRESENT_OPTIONS:
        raise ValueError("Bitte für „Nicht vorhanden“ eine gültige Vorgabe auswählen.")
    return value != "no", value != "without_note"


def _template_bulk_fields(categories):
    return [
        {"name": "category_id", "label": "Kategorie", "convert": int,
         "choices": [(str(category.id), category.name) for category in categories]},
        {"name": "requires_duration", "label": "Zeitabfrage in älteren App-Versionen", "convert": lambda value: value == "yes",
         "choices": [("yes", "Aktivieren"), ("no", "Deaktivieren")]},
        {"name": "time_allowance_minutes", "label": "Zeitpauschale (Minuten)", "convert": _time_allowance_minutes},
        {"name": "allow_not_present", "label": "„Nicht vorhanden“", "convert": _not_present_default,
         "choices": list(NOT_PRESENT_OPTIONS.items())},
    ]


def _template_bulk_changes(fields, ids):
    shared = {}
    for field in fields:
        value = request.form.get(field["name"], "").strip()
        if not value:
            continue
        if "choices" in field and value not in {choice[0] for choice in field["choices"]}:
            raise ValueError(f"Die Auswahl für ‚{field['label']}‘ ist ungültig.")
        converted = field["convert"](value)
        if field["name"] == "allow_not_present":
            shared["allow_not_present"], shared["require_not_present_note"] = converted
        else:
            shared[field["name"]] = converted

    changes = {template_id: shared.copy() for template_id in ids}
    for template_id, values in changes.items():
        minutes = request.form.get(f"time_allowance_minutes_{template_id}", "").strip()
        if minutes:
            values["time_allowance_minutes"] = _time_allowance_minutes(minutes)
    if not any(changes.values()):
        raise ValueError("Bitte mindestens eine Änderung auswählen.")
    return changes


@safety_inspection_admin_bp.route("/admin/safety-inspections/templates/bulk", methods=["GET", "POST"])
@login_required
@safety_inspection_manage_required
def template_bulk():
    fields = _template_bulk_fields(_category_choices())
    selected_ids = request.form.getlist("template_ids")
    status = 200
    if request.method == "POST":
        try:
            if not selected_ids or any(not value.isdecimal() or len(value) > 10 or not 0 < int(value) <= 2**31 - 1 for value in selected_ids):
                raise ValueError("Bitte mindestens einen gültigen Prüfdetailplan auswählen.")
            ids = {int(value) for value in selected_ids}
            changes_by_id = _template_bulk_changes(fields, ids)
            items = SafetyInspectionTemplate.query.filter(SafetyInspectionTemplate.id.in_(ids)).order_by(SafetyInspectionTemplate.id).with_for_update().all()
            if len(items) != len(ids):
                raise ValueError("Ein ausgewählter Prüfdetailplan existiert nicht mehr. Bitte die Auswahl neu laden.")
            validate_allowance_changes({
                key: changes["time_allowance_minutes"]
                for key, changes in changes_by_id.items() if "time_allowance_minutes" in changes
            })
            changed_count = 0
            for item in items:
                changes = changes_by_id[item.id]
                previous = {name: getattr(item, name) for name, value in changes.items() if getattr(item, name) != value}
                if not previous:
                    continue
                updated = {name: changes[name] for name in previous}
                for name, value in updated.items():
                    setattr(item, name, value)
                audit("safety_inspection.template_bulk_updated", "safety_inspection_template", item.id, {"previous": previous, "updated": updated})
                changed_count += 1
            db.session.commit()
            flash(f"{changed_count} von {len(items)} ausgewählten Prüfdetailplänen wurden geändert.", "success")
            return redirect(url_for("safety_inspection_admin.template_bulk"))
        except (ValueError, IntegrityError) as exc:
            db.session.rollback()
            flash(_write_error(exc), "danger")
            status = 400
        except SQLAlchemyError:
            db.session.rollback()
            current_app.logger.exception("safety_inspection_template_bulk_failed")
            flash("Die Massenänderung konnte nicht gespeichert werden. Bitte erneut versuchen.", "danger")
            status = 409
    items = SafetyInspectionTemplate.query.options(selectinload(SafetyInspectionTemplate.category)).order_by(SafetyInspectionTemplate.name, SafetyInspectionTemplate.id).all()
    return render_template(
        "admin/safety_inspection_template_bulk.html", items=items, fields=fields,
        selected_ids=selected_ids, not_present_options=NOT_PRESENT_OPTIONS,
    ), status


@safety_inspection_admin_bp.post("/admin/safety-inspections/templates/<int:template_id>/category")
@login_required
@safety_inspection_manage_required
def template_category(template_id: int) -> Any:
    template = db.get_or_404(SafetyInspectionTemplate, template_id)
    try:
        category = _selected_category()
        audit("safety_inspection.template_category_updated", "safety_inspection_template", template.id,
              {"previous_category_id": template.category_id, "category_id": category.id})
        template.category = category
        db.session.commit()
        flash("Die Kategorie wurde gespeichert.", "success")
    except ValueError as exc:
        db.session.rollback()
        flash(str(exc), "danger")
    return redirect(url_for("safety_inspection_admin.template_edit", template_id=template.id,
                            version_id=request.form.get("version_id", type=int)))


def _save_not_present_default(template):
    allowed, require_note = _not_present_default(request.form.get("allow_not_present"))
    if (template.allow_not_present, template.require_not_present_note) != (allowed, require_note):
        audit(
            "safety_inspection.template_not_present_updated", "safety_inspection_template", template.id,
            {
                "previous": template.allow_not_present, "allow_not_present": allowed,
                "previous_require_not_present_note": template.require_not_present_note,
                "require_not_present_note": require_note,
            },
        )
        template.allow_not_present = allowed
        template.require_not_present_note = require_note


@safety_inspection_admin_bp.post("/admin/safety-inspections/templates/<int:template_id>/not-present")
@login_required
@safety_inspection_manage_required
def template_not_present(template_id: int) -> Any:
    template = db.session.get(SafetyInspectionTemplate, template_id, with_for_update=True)
    if template is None:
        abort(404)
    try:
        _save_not_present_default(template)
        db.session.commit()
        flash("Die Vorgabe für „Nicht vorhanden“ wurde gespeichert.", "success")
    except ValueError as exc:
        db.session.rollback()
        flash(str(exc), "danger")
    return redirect(url_for(
        "safety_inspection_admin.template_edit", template_id=template.id,
        version_id=request.form.get("version_id", type=int),
    ))


def _time_allowance_minutes(value: str) -> int | None:
    value = value.strip()
    if not value:
        return None
    if not value.isdecimal() or len(value) > 10 or int(value) > 2**31 - 1:
        raise ValueError("Bitte eine gültige Zeitpauschale in ganzen Minuten ab 0 eingeben.")
    return int(value) or None


@safety_inspection_admin_bp.post("/admin/safety-inspections/templates/<int:template_id>/time-allowance")
@login_required
@safety_inspection_manage_required
def template_time_allowance(template_id: int) -> Any:
    template = db.session.get(SafetyInspectionTemplate, template_id, with_for_update=True)
    if template is None:
        abort(404)

    try:
        minutes = _time_allowance_minutes(request.form.get("time_allowance_minutes", ""))
        validate_allowance_changes({template.id: minutes})
        requires_duration = "requires_duration" in request.form
    except ValueError as exc:
        flash(str(exc), "danger")
    else:
        if minutes != template.time_allowance_minutes or requires_duration != template.requires_duration:
            audit(
                "safety_inspection.template_time_allowance_updated",
                "safety_inspection_template",
                template.id,
                {"previous_minutes": template.time_allowance_minutes, "time_allowance_minutes": minutes,
                 "requires_duration": requires_duration},
            )
            template.time_allowance_minutes = minutes
            template.requires_duration = requires_duration
            db.session.commit()
        flash("Die Zeiterfassung wurde gespeichert.", "success")

    return redirect(url_for(
        "safety_inspection_admin.template_edit",
        template_id=template.id,
        version_id=request.form.get("version_id", type=int),
    ))


@safety_inspection_admin_bp.route(
    "/admin/safety-inspections/templates/<int:template_id>/time-surcharges",
    methods=["GET", "POST"],
)
@login_required
@safety_inspection_manage_required
def template_time_surcharges(template_id: int) -> Any:
    action = request.form.get("action")
    template = db.session.get(SafetyInspectionTemplate, template_id, with_for_update=action in {"save", "delete"})
    if template is None or template.usage != "plan":
        abort(404)
    version_id = request.args.get("version_id", type=int)
    page_url = url_for("safety_inspection_admin.template_time_surcharges", template_id=template_id, version_id=version_id)
    preview = None
    status = 200
    if request.method == "POST":
        try:
            if action == "preview":
                upload = request.files.get("file")
                if not upload or not upload.filename:
                    raise ValueError("Bitte eine CSV- oder Excel-Datei auswählen.")
                payload = resolve_safety_inspection_import(
                    upload.filename, upload.stream.read(MAX_IMPORT_BYTES + 1),
                    default_surcharge=request.form.get("default_minutes", ""),
                )
                previous = {(rule.object_type, rule.object_erp_id): rule.minutes for rule in template.time_surcharges}
                for row in payload["items"]:
                    validate_total_minutes(template.time_allowance_minutes, row["minutes"])
                    row["previous"] = previous.get((row["object_type"], row["object_erp_id"]))
                preview = payload
            elif action in {"save", "delete"}:
                count = save_surcharges(
                    template, request.form.getlist("target"), request.form.getlist("minutes"), remove=action == "delete",
                )
                db.session.commit()
                if not count:
                    flash("Die Zeitzuschläge sind unverändert.", "info")
                elif action == "delete":
                    flash("Der Zeitzuschlag wurde entfernt.", "success")
                else:
                    flash("Der Zeitzuschlag wurde gespeichert." if count == 1 else f"{count} Zeitzuschläge wurden gespeichert.", "success")
                return redirect(page_url)
            else:
                raise ValueError("Die Aktion ist ungültig.")
        except ValueError as exc:
            db.session.rollback()
            flash(str(exc), "danger")
            status = 400
        except SQLAlchemyError:
            db.session.rollback()
            current_app.logger.exception("safety_inspection_time_surcharges_failed")
            flash("Die Zeitzuschläge konnten nicht gespeichert werden. Bitte erneut versuchen.", "danger")
            status = 409

    query = " ".join(request.args.get("q", "").split())
    return render_template(
        "admin/safety_inspection_time_surcharges.html",
        item=template, version_id=version_id, page_url=page_url,
        query=query, results=_search_inspection_objects(query), preview=preview,
        rows=[] if preview else surcharge_rows(template),
    ), status


@safety_inspection_admin_bp.route(
    "/admin/safety-inspections/templates/"
    "<int:template_id>",
    methods=["GET", "POST"],
)
@login_required
@safety_inspection_manage_required
def template_edit(template_id: int) -> Any:
    template = db.session.get(
        SafetyInspectionTemplate,
        template_id,
    )

    if template is None:
        abort(404)

    version = _selected_template_version(template)

    if version is None:
        abort(404)

    if request.method == "POST":
        if version.status != (
            SafetyInspectionTemplateVersionStatus
            .DRAFT.value
        ):
            flash(
                "Nur ein Entwurf kann bearbeitet "
                "werden.",
                "danger",
            )
            return redirect(
                url_for(
                    "safety_inspection_admin."
                    "template_edit",
                    template_id=template.id,
                    version_id=version.id,
                )
            )

        try:
            name = request.form.get(
                "name",
                "",
            ).strip()

            if not name:
                raise ValueError(
                    "Der Prüfdetailplan benötigt "
                    "einen Namen."
                )

            template.name = name
            template.description = _clean_text(
                request.form.get("description")
            )
            template.legal_reference = _clean_text(
                request.form.get(
                    "legal_reference"
                )
            )
            requested_usage = request.form.get("usage", template.usage)
            if requested_usage not in {"plan", "component"}:
                raise ValueError("Die Verwendung ist ungültig.")
            if requested_usage != template.usage and (
                template.used_for_jobs or template.groups
                or PlaygroundEquipmentProfile.query.filter_by(template_id=template.id).first()
                or PlaygroundInspectionBlock.query.filter_by(template_id=template.id).first()
            ):
                raise ValueError("Die Verwendung eines zugeordneten Detailplans kann nicht geändert werden.")
            template.usage = requested_usage
            template.active = (
                "active" in request.form
            )
            version.change_note = _clean_text(
                request.form.get("change_note")
            )
            if request.form.get("allow_not_present") != request.form.get("initial_allow_not_present"):
                _save_not_present_default(template)
            _replace_template_items(version)
            db.session.commit()
        except (ValueError, IntegrityError) as exc:
            db.session.rollback()
            flash(_write_error(exc), "danger")
        else:
            audit(
                "safety_inspection.template_updated",
                "safety_inspection_template",
                template.id,
                {"version_id": version.id},
            )
            db.session.commit()
            flash(
                "Der Prüfdetailplan wurde "
                "gespeichert.",
                "success",
            )
            return redirect(
                url_for(
                    "safety_inspection_admin."
                    "template_edit",
                    template_id=template.id,
                    version_id=version.id,
                )
            )

    item_rows = template_item_rows(version)

    return render_template(
        "admin/safety_inspection_template_form.html",
        not_present_options=NOT_PRESENT_OPTIONS,
        item=template,
        delete_reason=get_safety_inspection_template_delete_reasons([template])[template.id],
        version=version,
        versions=sorted(
            template.versions,
            key=lambda value: (
                value.version_number
            ),
            reverse=True,
        ),
        item_rows=item_rows,
        template_flag_fields=FLAG_FIELDS,
        template_max_rows=MAX_ROWS,
        categories=_category_choices(),
        draft_status=(
            SafetyInspectionTemplateVersionStatus
            .DRAFT.value
        ),
        published_status=(
            SafetyInspectionTemplateVersionStatus
            .PUBLISHED.value
        ),
    )


@safety_inspection_admin_bp.post(
    "/admin/safety-inspections/templates/"
    "<int:template_id>/revision"
)
@login_required
@safety_inspection_manage_required
def template_revision(
    template_id: int,
) -> Any:
    template = db.session.get(
        SafetyInspectionTemplate,
        template_id,
    )

    if template is None:
        abort(404)

    try:
        version = create_safety_inspection_revision(
            template,
            current_user,
        )
        db.session.commit()
    except (ValueError, IntegrityError) as exc:
        db.session.rollback()
        flash(_write_error(exc), "danger")
        return redirect(
            url_for(
                "safety_inspection_admin.templates"
            )
        )

    audit(
        "safety_inspection.revision_created",
        "safety_inspection_template",
        template.id,
        {"version_id": version.id},
    )
    db.session.commit()
    flash(
        "Die neue Entwurfsversion wurde "
        "angelegt.",
        "success",
    )

    return redirect(
        url_for(
            "safety_inspection_admin."
            "template_edit",
            template_id=template.id,
            version_id=version.id,
        )
    )


@safety_inspection_admin_bp.post(
    "/admin/safety-inspections/templates/"
    "<int:template_id>/versions/"
    "<int:version_id>/publish"
)
@login_required
@safety_inspection_manage_required
def template_publish(
    template_id: int,
    version_id: int,
) -> Any:
    version = db.session.get(
        SafetyInspectionTemplateVersion,
        version_id,
    )

    if (
        version is None
        or version.template_id != template_id
    ):
        abort(404)

    try:
        publish_safety_inspection_version(
            version,
            current_user,
            request.form.get("change_note"),
        )
        db.session.commit()
    except (ValueError, IntegrityError) as exc:
        db.session.rollback()
        flash(_write_error(exc), "danger")
    else:
        audit(
            "safety_inspection."
            "version_published",
            "safety_inspection_template_version",
            version.id,
        )
        db.session.commit()
        flash(
            "Die Version wurde veröffentlicht.",
            "success",
        )

    return redirect(
        url_for(
            "safety_inspection_admin."
            "template_edit",
            template_id=template_id,
            version_id=version_id,
        )
    )


@safety_inspection_admin_bp.route(
    "/admin/safety-inspections/schedules",
    methods=["GET", "POST"],
)
@login_required
@safety_inspection_manage_required
def schedules() -> Any:
    if request.method == "POST":
        item = SafetyInspectionSchedule(
            created_by=current_user
        )

        try:
            _save_schedule(item)
            db.session.add(item)
            db.session.commit()
        except (ValueError, IntegrityError) as exc:
            db.session.rollback()
            flash(_write_error(exc), "danger")
        else:
            audit(
                "safety_inspection."
                "schedule_created",
                "safety_inspection_schedule",
                item.id,
            )
            db.session.commit()
            flash(
                "Der Prüfzeitplan wurde "
                "angelegt.",
                "success",
            )
            return redirect(
                url_for(
                    "safety_inspection_admin."
                    "schedules"
                )
            )

    return render_template(
        "admin/safety_inspection_schedules.html",
        items=(
            SafetyInspectionSchedule.query
            .order_by(
                SafetyInspectionSchedule
                .active.desc(),
                SafetyInspectionSchedule
                .name.asc(),
            )
            .all()
        ),
        frequency_labels=(
            _frequency_labels()
        ),
        generation_mode_labels=(
            _generation_mode_labels()
        ),
    )


@safety_inspection_admin_bp.post(
    "/admin/safety-inspections/schedules/"
    "<int:schedule_id>"
)
@login_required
@safety_inspection_manage_required
def schedule_update(
    schedule_id: int,
) -> Any:
    item = db.session.get(
        SafetyInspectionSchedule,
        schedule_id,
    )

    if item is None:
        abort(404)

    try:
        _save_schedule(item)
        db.session.commit()
    except (ValueError, IntegrityError) as exc:
        db.session.rollback()
        flash(_write_error(exc), "danger")
    else:
        audit(
            "safety_inspection."
            "schedule_updated",
            "safety_inspection_schedule",
            item.id,
        )
        db.session.commit()
        flash(
            "Der Prüfzeitplan wurde "
            "gespeichert.",
            "success",
        )

    return redirect(
        url_for(
            "safety_inspection_admin."
            "schedules"
        )
    )


@safety_inspection_admin_bp.get(
    "/admin/safety-inspections/groups"
)
@login_required
@safety_inspection_manage_required
def groups() -> Any:
    items = (
        SafetyInspectionGroup.query.filter(SafetyInspectionGroup.playground_id.is_(None))
        .options(selectinload(SafetyInspectionGroup.schedule))
        .order_by(
            SafetyInspectionGroup.active.desc(),
            SafetyInspectionGroup.name.asc(),
        )
        .all()
    )

    return render_template(
        "admin/safety_inspection_groups.html",
        items=items,
        group_progress=get_safety_inspection_group_progress(items),
        object_level_labels=_object_level_labels(),
        selection_mode_labels=_selection_mode_labels(),
    )


@safety_inspection_admin_bp.route(
    "/admin/safety-inspections/groups/new",
    methods=["GET", "POST"],
)
@login_required
@safety_inspection_manage_required
def group_new() -> Any:
    item = SafetyInspectionGroup(
        created_by=current_user,
        first_period_start=date.today(),
        selection_mode=(
            SafetyInspectionSelectionMode
            .WHITELIST.value
        ),
        include_vacancies=True,
        automatic_archive=True,
        archive_original_photos=False,
        active=True,
    )

    if request.method == "POST":
        try:
            _save_group(item)
            db.session.add(item)
            db.session.flush()
            validate_safety_inspection_group(
                item
            )
            db.session.commit()
        except (ValueError, IntegrityError) as exc:
            db.session.rollback()
            flash(_write_error(exc), "danger")
        else:
            audit(
                "safety_inspection.group_created",
                "safety_inspection_group",
                item.id,
            )
            db.session.commit()
            flash(
                "Die Prüfgruppe wurde angelegt.",
                "success",
            )
            return redirect(
                url_for(
                    "safety_inspection_admin."
                    "group_edit",
                    group_id=item.id,
                )
            )

    return _render_group_form(item)


@safety_inspection_admin_bp.route(
    "/admin/safety-inspections/groups/"
    "<int:group_id>",
    methods=["GET", "POST"],
)
@login_required
@safety_inspection_manage_required
def group_edit(group_id: int) -> Any:
    existing = db.session.get(SafetyInspectionGroup, group_id)
    if existing is not None and existing.playground_id is not None:
        return redirect(url_for("playgrounds.detail", playground_id=existing.playground_id))
    is_post = request.method == "POST"
    item = db.session.get(
        SafetyInspectionGroup,
        group_id,
        with_for_update=is_post,
        populate_existing=is_post,
    )

    if item is None:
        abort(404)

    if is_post:
        action = request.form.get("action", "save")
        removed_count = 0

        try:
            if action not in {"save", "reset_unprocessed"}:
                raise ValueError("Die Gruppenaktion ist ungültig.")

            _save_group(item)
            db.session.flush()
            validate_safety_inspection_group(item)

            if action == "reset_unprocessed":
                removed_count = reset_unprocessed_safety_inspection_jobs(
                    item,
                    current_user,
                )
                audit(
                    "safety_inspection.group_jobs_reset",
                    "safety_inspection_group",
                    item.id,
                    {"removed_count": removed_count},
                )

            audit(
                "safety_inspection.group_updated",
                "safety_inspection_group",
                item.id,
            )
            db.session.commit()

        except (ValueError, IntegrityError) as exc:
            db.session.rollback()
            flash(_write_error(exc), "danger")

        except SQLAlchemyError:
            db.session.rollback()
            current_app.logger.exception(
                "safety_inspection_group_save_failed group_id=%s",
                group_id,
            )
            flash(
                "Die Aktion konnte nicht gespeichert werden. "
                "Bitte erneut versuchen.",
                "danger",
            )

        else:
            message = "Die Prüfgruppe wurde gespeichert."
            if action == "reset_unprocessed":
                message += (
                    f" {removed_count} unbearbeitete Prüfaufträge "
                    "wurden zurückgesetzt."
                )

            flash(message, "success")
            return redirect(url_for(
                "safety_inspection_admin.group_edit",
                group_id=item.id,
            ))

    return _render_group_form(item)


@safety_inspection_admin_bp.post("/admin/safety-inspections/groups/<int:group_id>/delete")
@login_required
@safety_inspection_manage_required
def group_delete(group_id: int) -> Any:
    try:
        removed_count = delete_safety_inspection_group(group_id, current_user)
        db.session.commit()
    except LookupError:
        db.session.rollback()
        abort(404)
    except ValueError as exc:
        db.session.rollback()
        flash(str(exc), "danger")
    except IntegrityError:
        db.session.rollback()
        flash(
            "Die Prüfgruppe wird inzwischen verwendet und kann nicht gelöscht werden. Bitte die Seite neu laden.",
            "danger",
        )
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception("safety_inspection_group_delete_failed group_id=%s", group_id)
        flash("Die Prüfgruppe konnte nicht gelöscht werden. Bitte erneut versuchen.", "danger")
    else:
        message = "Die Prüfgruppe wurde gelöscht."
        if removed_count == 1:
            message += " Ein unbearbeiteter Prüfauftrag wurde entfernt."
        elif removed_count:
            message += f" {removed_count} unbearbeitete Prüfaufträge wurden entfernt."
        flash(message, "success")
    return redirect(url_for("safety_inspection_admin.groups"))


@safety_inspection_admin_bp.post(
    "/admin/safety-inspections/groups/import-objects"
)
@login_required
@safety_inspection_manage_required
def group_import_objects() -> Any:
    upload = request.files.get("file")
    if upload is None or not upload.filename:
        return jsonify({"error": "Bitte eine Datei auswählen."}), 400
    try:
        payload = resolve_safety_inspection_import(
            upload.filename,
            upload.stream.read(MAX_IMPORT_BYTES + 1),
        )
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify(payload)


@safety_inspection_admin_bp.post(
    "/admin/safety-inspections/groups/preview"
)
@login_required
@safety_inspection_manage_required
def group_preview() -> Any:
    try:
        preview_group = (
            _group_preview_from_request()
        )
        contexts = (
            resolve_group_object_contexts(
                preview_group
            )
        )
    except ValueError as exc:
        return jsonify(
            {"error": str(exc)}
        ), 400

    object_level_labels = (
        _object_level_labels()
    )
    items = []

    for context in contexts:
        economic_unit_label = " · ".join(
            value
            for value in (
                context.economic_unit.id_num,
                context.economic_unit.name,
            )
            if value
        )
        building_label = (
            context.building.id_num
            if context.building is not None
            else ""
        )

        items.append(
            {
                "object_type": (
                    object_level_labels.get(
                        context.object_level,
                        context.object_level,
                    )
                ),
                "object_erp_id": (
                    context.object_erp_id
                ),
                "id_num": (
                    context.object_id_num or ""
                ),
                "economic_unit": (
                    economic_unit_label
                ),
                "building": building_label,
                "address": (
                    context.address or ""
                ),
                "location": (
                    context.location or ""
                ),
            }
        )

    return jsonify(
        {
            "count": len(items),
            "items": items,
        }
    )


@safety_inspection_admin_bp.post(
    "/admin/safety-inspections/groups/"
    "<int:group_id>/generate"
)
@login_required
@safety_inspection_manage_required
def group_generate(
    group_id: int,
) -> Any:
    item = db.session.get(
        SafetyInspectionGroup,
        group_id,
    )

    if item is None:
        abort(404)

    try:
        result = (
            generate_safety_inspection_jobs(
                group_id=item.id
            )
        )
        db.session.commit()
    except Exception as exc:
        db.session.rollback()
        flash(str(exc), "danger")
    else:
        audit(
            "safety_inspection."
            "group_generated",
            "safety_inspection_group",
            item.id,
            result,
        )
        db.session.commit()
        flash(
            "Prüfungen erstellt: "
            f"{result['created']}; "
            "bereits vorhanden: "
            f"{result['existing']}; "
            "ohne Zuordnung: "
            f"{result['unassigned']}; "
            f"Fehler: {result['errors']}.",
            (
                "success"
                if not result["errors"]
                else "warning"
            ),
        )

    return redirect(
        url_for(
            "safety_inspection_admin."
            "group_edit",
            group_id=group_id,
        )
    )


@safety_inspection_admin_bp.get(
    "/admin/safety-inspections/"
    "objects/search"
)
@login_required
@safety_inspection_manage_required
def object_search() -> Any:
    search_text = " ".join(
        request.args.get("q", "").split()
    )
    return jsonify({"items": _search_inspection_objects(search_text)})


def _search_inspection_objects(search_text):
    if len(search_text) < 2:
        return []

    pattern = f"%{search_text}%"
    results = []

    economic_units = (
        WowiEconomicUnit.query.filter(
            WowiEconomicUnit.active.is_(True),
            or_(
                WowiEconomicUnit.id_num.ilike(
                    pattern
                ),
                WowiEconomicUnit.name.ilike(
                    pattern
                ),
                WowiEconomicUnit.location.ilike(
                    pattern
                ),
            ),
        )
        .order_by(
            WowiEconomicUnit.id_num.asc()
        )
        .limit(20)
        .all()
    )

    for item in economic_units:
        results.append(
            _object_result(
                SafetyInspectionObjectLevel
                .ECONOMIC_UNIT.value,
                item.erp_id,
                "Wirtschaftseinheit",
                " · ".join(
                    value
                    for value in (
                        item.id_num,
                        item.name,
                        item.location,
                    )
                    if value
                ),
            )
        )

    buildings = (
        WowiBuilding.query.filter(
            WowiBuilding.active.is_(True),
            or_(
                WowiBuilding.id_num.ilike(
                    pattern
                ),
                WowiBuilding.address.ilike(
                    pattern
                ),
            ),
            WowiBuilding.use_units.any(
                WowiUseUnit.active.is_(True)
            ),
        )
        .order_by(
            WowiBuilding.id_num.asc()
        )
        .limit(20)
        .all()
    )

    for item in buildings:
        results.append(
            _object_result(
                SafetyInspectionObjectLevel
                .BUILDING.value,
                item.erp_id,
                "Gebäude",
                " · ".join(
                    value
                    for value in (
                        item.id_num,
                        item.address,
                    )
                    if value
                ),
            )
        )

    use_units = (
        WowiUseUnit.query.filter(
            WowiUseUnit.active.is_(True),
            or_(
                WowiUseUnit.id_num.ilike(
                    pattern
                ),
                WowiUseUnit.address.ilike(
                    pattern
                ),
                WowiUseUnit
                .description_of_position
                .ilike(pattern),
            ),
            WowiUseUnit.building.has(
                WowiBuilding.active.is_(True)
            ),
        )
        .order_by(
            WowiUseUnit.id_num.asc()
        )
        .limit(20)
        .all()
    )

    for item in use_units:
        results.append(
            _object_result(
                SafetyInspectionObjectLevel
                .USE_UNIT.value,
                item.erp_id,
                "Nutzungseinheit",
                " · ".join(
                    value
                    for value in (
                        item.id_num,
                        item.address,
                        item.description_of_position,
                    )
                    if value
                ),
            )
        )

    return results[:50]


def _selected_template_version(
    template: SafetyInspectionTemplate,
) -> SafetyInspectionTemplateVersion | None:
    raw_version_id = request.values.get(
        "version_id",
        "",
    ).strip()

    if raw_version_id.isdigit():
        version = db.session.get(
            SafetyInspectionTemplateVersion,
            int(raw_version_id),
        )

        if (
            version is not None
            and version.template_id
            == template.id
        ):
            return version

    return max(
        template.versions,
        key=lambda value: (
            value.status
            == (
                SafetyInspectionTemplateVersionStatus
                .DRAFT.value
            ),
            value.version_number,
        ),
        default=None,
    )


def _plan_transfer_version(template_id, version_id):
    version = db.session.get(SafetyInspectionTemplateVersion, version_id)
    if version is None or version.template_id != template_id:
        abort(404)
    return version


@safety_inspection_admin_bp.post(
    "/admin/safety-inspections/templates/<int:template_id>/versions/<int:version_id>/import"
)
@login_required
@safety_inspection_manage_required
def template_import(template_id: int, version_id: int) -> Any:
    version = _plan_transfer_version(template_id, version_id)
    if version.status != SafetyInspectionTemplateVersionStatus.DRAFT.value:
        return jsonify({"error": "Ein Import ist nur in einen Entwurf möglich."}), 409
    upload = request.files.get("file")
    if upload is None or not upload.filename:
        return jsonify({"error": "Bitte eine Datei auswählen."}), 400
    try:
        result = import_template_file(
            upload.filename,
            upload.stream.read(MAX_TEMPLATE_IMPORT_BYTES + 1),
        )
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify(result)


@safety_inspection_admin_bp.post(
    "/admin/safety-inspections/templates/<int:template_id>/versions/<int:version_id>/export/<file_format>"
)
@login_required
@safety_inspection_manage_required
def template_export(template_id: int, version_id: int, file_format: str) -> Any:
    version = _plan_transfer_version(template_id, version_id)
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"error": "Der Planinhalt ist ungültig."}), 400
    try:
        content, mimetype = export_template_file(
            file_format, payload.get("plan"), payload.get("items"),
        )
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return send_file(
        BytesIO(content),
        mimetype=mimetype,
        as_attachment=True,
        download_name=f"pruefdetailplan-v{version.version_number}.{file_format}",
    )


def _replace_template_items(
    version: SafetyInspectionTemplateVersion,
) -> None:
    try:
        payload = json.loads(request.form.get("items_json", "[]"))
    except json.JSONDecodeError as exc:
        raise ValueError("Die Planzeilen konnten nicht gelesen werden.") from exc
    rows = normalize_template_rows(payload)
    version.items.clear()
    db.session.flush()
    for position_index, row in enumerate(rows):
        version.items.append(SafetyInspectionTemplateItem(
            position_index=position_index,
            **row,
        ))


def _save_schedule(
    item: SafetyInspectionSchedule,
) -> None:
    item.name = request.form.get(
        "name",
        "",
    ).strip()

    if not item.name:
        raise ValueError(
            "Der Prüfzeitplan benötigt "
            "einen Namen."
        )

    item.frequency = request.form.get(
        "frequency",
        SafetyInspectionScheduleFrequency
        .MONTHLY.value,
    )
    item.interval_value = _form_int(
        "interval_value",
        1,
    )
    item.generation_mode = request.form.get(
        "generation_mode",
        SafetyInspectionGenerationMode
        .PREVIOUS_MONTH_DAY.value,
    )
    item.generation_lead_days = _form_int(
        "generation_lead_days",
        7,
    )
    item.generation_day_of_month = (
        _form_optional_int(
            "generation_day_of_month"
        )
    )
    item.due_start_offset_days = _form_int(
        "due_start_offset_days",
        0,
    )
    item.due_end_offset_days = _form_int(
        "due_end_offset_days",
        0,
    )
    item.warning_days = _form_int(
        "warning_days",
        7,
    )
    item.grace_days = _form_int(
        "grace_days",
        0,
    )
    item.active = (
        "active" in request.form
    )

    validate_safety_inspection_schedule(
        item
    )


def _save_group(
    item: SafetyInspectionGroup,
) -> None:
    item.name = request.form.get(
        "name",
        "",
    ).strip()

    if not item.name:
        raise ValueError(
            "Die Prüfgruppe benötigt "
            "einen Namen."
        )

    item.description = _clean_text(
        request.form.get("description")
    )
    item.template = _required_model(
        SafetyInspectionTemplate,
        "template_id",
        "Prüfdetailplan",
    )
    item.schedule = _required_model(
        SafetyInspectionSchedule,
        "schedule_id",
        "Prüfzeitplan",
    )
    department_id = _form_optional_int("department_id")
    item.department = (
        _required_model(WowiDepartment, "department_id", "Abteilung")
        if department_id is not None
        else None
    )

    if request.form.get("corrective_orders_enabled") == "1":
        item.corrective_craft_activity = _required_model(
            CraftActivity,
            "corrective_craft_activity_id",
            "Gewerk",
        )
        item.corrective_task_template = _required_model(
            TimeTaskTemplate,
            "corrective_task_template_id",
            "Standard-Leistungsposition",
        )
        commission_type_erp_id = _required_form_int(
            "corrective_commission_type_erp_id",
            "Auftragsart",
        )
        commission_type = WowiCommissionType.query.filter_by(
            erp_id=commission_type_erp_id,
            active=True,
        ).one_or_none()
        if commission_type is None:
            raise ValueError("Die Auftragsart ist nicht mehr verfügbar.")
        item.corrective_commission_type_erp_id = commission_type.erp_id
    else:
        item.corrective_commission_type_erp_id = None
        item.corrective_craft_activity = None
        item.corrective_task_template = None
    item.object_level = request.form.get(
        "object_level",
        "",
    )
    selection_mode = request.form.get(
        "selection_mode",
        "",
    ).strip()

    valid_selection_modes = {
        mode.value
        for mode in (
            SafetyInspectionSelectionMode
        )
    }

    if (
        selection_mode
        not in valid_selection_modes
    ):
        raise ValueError(
            "Der Auswahlmodus ist ungültig."
        )

    item.selection_mode = selection_mode

    item.id_num_regex = _clean_text(
        request.form.get(
            "id_num_regex"
        )
    )

    if item.id_num_regex is None:
        item.id_num_regex_action = None
    else:
        item.id_num_regex_action = (
            request.form.get(
                "id_num_regex_action",
                "",
            ).strip()
        )

    fallback_user_id = _form_optional_int(
        "fallback_user_id"
    )

    if fallback_user_id is None:
        item.fallback_user = None
    else:
        fallback_user = db.session.get(
            User,
            fallback_user_id,
        )

        if (
            fallback_user is None
            or not fallback_user.is_active
            or fallback_user
            .craftsman_erp_id is None
        ):
            raise ValueError("Der ausgewählte Handwerker ist nicht verfügbar.")

        item.fallback_user = fallback_user

    item.first_period_start = _form_date(
        "first_period_start",
        "Beginn",
    )
    item.ends_on = _form_optional_date(
        "ends_on"
    )
    item.include_vacancies = (
        "include_vacancies"
        in request.form
    )
    item.automatic_archive = (
        "automatic_archive"
        in request.form
    )
    item.archive_original_photos = (
        "archive_original_photos"
        in request.form
    )
    item.active = (
        "active" in request.form
    )

    _replace_group_targets(item)


def _group_preview_from_request(
) -> SafetyInspectionGroup:
    object_level = request.form.get(
        "object_level",
        "",
    ).strip()
    valid_object_levels = {
        level.value
        for level in SafetyInspectionObjectLevel
    }

    if object_level not in valid_object_levels:
        raise ValueError(
            "Die Prüfebene ist ungültig."
        )

    selection_mode = request.form.get(
        "selection_mode",
        "",
    ).strip()
    valid_selection_modes = {
        mode.value
        for mode in (
            SafetyInspectionSelectionMode
        )
    }

    if (
        selection_mode
        not in valid_selection_modes
    ):
        raise ValueError(
            "Der Auswahlmodus ist ungültig."
        )

    regex_pattern = _clean_text(
        request.form.get("id_num_regex")
    )
    regex_action = request.form.get(
        "id_num_regex_action",
        "",
    ).strip()

    if regex_pattern is None:
        regex_action = None
    else:
        valid_regex_actions = {
            action.value
            for action in (
                SafetyInspectionRegexAction
            )
        }

        if (
            regex_action
            not in valid_regex_actions
        ):
            raise ValueError(
                "Die RegEx-Aktion ist ungültig."
            )

        if len(regex_pattern) > 500:
            raise ValueError(
                "Der reguläre Ausdruck darf "
                "höchstens 500 Zeichen lang sein."
            )

        try:
            re.compile(
                regex_pattern,
                re.IGNORECASE,
            )
        except re.error as exc:
            raise ValueError(
                "Der reguläre Ausdruck ist "
                f"ungültig: {exc}."
            ) from exc

    preview_group = SafetyInspectionGroup(
        object_level=object_level,
        selection_mode=selection_mode,
        id_num_regex=regex_pattern,
        id_num_regex_action=regex_action,
        include_vacancies=(
            "include_vacancies"
            in request.form
        ),
    )
    preview_group.targets.extend(
        _parse_group_targets()
    )

    return preview_group


def _replace_group_targets(
    group: SafetyInspectionGroup,
) -> None:
    targets = _parse_group_targets()

    group.targets.clear()

    if group.id is not None:
        db.session.flush()

    group.targets.extend(targets)


def _parse_group_targets(
) -> list[SafetyInspectionGroupTarget]:
    try:
        payload = json.loads(
            request.form.get(
                "targets_json",
                "[]",
            )
        )
    except json.JSONDecodeError as exc:
        raise ValueError(
            "Die Objektauswahl konnte nicht "
            "gelesen werden."
        ) from exc

    if not isinstance(payload, list):
        raise ValueError(
            "Die Objektauswahl ist ungültig."
        )

    targets = []
    seen = set()

    for row in payload:
        if not isinstance(row, dict):
            raise ValueError(
                "Ein ausgewähltes Objekt ist "
                "ungültig."
            )

        object_type = str(
            row.get("object_type") or ""
        ).strip()
        object_erp_id = _as_positive_int(
            row.get("object_erp_id"),
            "Objekt-ID",
        )
        key = (
            object_type,
            object_erp_id,
        )

        if key in seen:
            continue

        label = _validate_target_object(
            object_type,
            object_erp_id,
        )
        seen.add(key)

        targets.append(
            SafetyInspectionGroupTarget(
                object_type=object_type,
                object_erp_id=object_erp_id,
                object_label=label,
                included=bool(
                    row.get("included", True)
                ),
            )
        )

    return targets


def _validate_target_object(
    object_type: str,
    object_erp_id: int,
) -> str:
    if object_type == (
        SafetyInspectionObjectLevel
        .ECONOMIC_UNIT.value
    ):
        item = (
            WowiEconomicUnit.query
            .filter_by(
                erp_id=object_erp_id,
                active=True,
            )
            .one_or_none()
        )
        type_label = "Wirtschaftseinheit"
        values = (
            item.id_num if item else None,
            item.name if item else None,
            item.location if item else None,
        )
    elif object_type == (
        SafetyInspectionObjectLevel
        .BUILDING.value
    ):
        item = (
            WowiBuilding.query.filter_by(
                erp_id=object_erp_id,
                active=True,
            ).one_or_none()
        )
        type_label = "Gebäude"
        values = (
            item.id_num if item else None,
            item.address if item else None,
        )
    elif object_type == (
        SafetyInspectionObjectLevel
        .USE_UNIT.value
    ):
        item = (
            WowiUseUnit.query.filter_by(
                erp_id=object_erp_id,
                active=True,
            ).one_or_none()
        )
        type_label = "Nutzungseinheit"
        values = (
            item.id_num if item else None,
            item.address if item else None,
            (
                item.description_of_position
                if item
                else None
            ),
        )
    else:
        raise ValueError(
            "Die ausgewählte Objektart ist "
            "ungültig."
        )

    if item is None:
        raise ValueError(
            "Ein ausgewähltes Objekt ist "
            "nicht mehr verfügbar."
        )

    return (
        f"{type_label}: "
        + " · ".join(
            value
            for value in values
            if value
        )
    )


def _render_group_form(
    item: SafetyInspectionGroup,
) -> Any:
    target_rows = [
        {
            "object_type": (
                target.object_type
            ),
            "object_erp_id": (
                target.object_erp_id
            ),
            "object_label": (
                target.object_label or ""
            ),
            "included": target.included,
        }
        for target in item.targets
    ]

    templates = (
        SafetyInspectionTemplate.query.filter(
            SafetyInspectionTemplate
            .active.is_(True),
            SafetyInspectionTemplate
            .versions.any(
                SafetyInspectionTemplateVersion
                .status
                == (
                    SafetyInspectionTemplateVersionStatus
                    .PUBLISHED.value
                )
            ),
        )
        .order_by(
            SafetyInspectionTemplate.name.asc()
        )
        .all()
    )
    schedules = (
        SafetyInspectionSchedule.query
        .filter_by(active=True)
        .order_by(
            SafetyInspectionSchedule.name.asc()
        )
        .all()
    )
    departments = (
        WowiDepartment.query
        .filter_by(active=True)
        .order_by(
            WowiDepartment.name.asc()
        )
        .all()
    )
    fallback_users = (
        User.query.filter(
            User.is_active_flag.is_(True),
            User.craftsman_erp_id.isnot(None),
        )
        .order_by(User.display_name.asc())
        .all()
    )
    commission_types = (
        WowiCommissionType.query
        .filter_by(active=True)
        .order_by(
            WowiCommissionType.code.asc()
        )
        .all()
    )
    craft_activities = (
        CraftActivity.query
        .filter_by(
            active=True,
            app_enabled=True,
        )
        .order_by(CraftActivity.name.asc())
        .all()
    )
    task_templates = (
        TimeTaskTemplate.query.filter(
            TimeTaskTemplate.active.is_(True),
            TimeTaskTemplate
            .erp_service_catalogue_id
            .isnot(None),
        )
        .order_by(
            TimeTaskTemplate.title.asc()
        )
        .all()
    )

    return render_template(
        "admin/safety_inspection_group_form.html",
        item=item,
        target_rows=target_rows,
        templates=templates,
        schedules=schedules,
        departments=departments,
        fallback_users=fallback_users,
        commission_types=commission_types,
        craft_activities=craft_activities,
        task_templates=task_templates,
        object_level_labels=(
            _object_level_labels()
        ),
        selection_mode_labels=(
            _selection_mode_labels()
        ),
        regex_action_labels=(
            _regex_action_labels()
        ),
    )


def _required_model(
    model: Any,
    field_name: str,
    label: str,
) -> Any:
    model_id = _required_form_int(
        field_name,
        label,
    )
    item = db.session.get(
        model,
        model_id,
    )

    if item is None:
        raise ValueError(
            f"{label} ist nicht mehr "
            "verfügbar."
        )

    return item


def _required_form_int(
    field_name: str,
    label: str,
) -> int:
    value = request.form.get(
        field_name,
        "",
    ).strip()

    if (
        not value.isdigit()
        or int(value) < 1
    ):
        raise ValueError(
            f"{label} muss ausgewählt werden."
        )

    return int(value)


def _form_int(
    field_name: str,
    default: int,
) -> int:
    value = request.form.get(
        field_name,
        "",
    ).strip()

    if not value:
        return default

    try:
        return int(value)
    except ValueError as exc:
        raise ValueError(
            "Ein Zahlenfeld enthält einen "
            "ungültigen Wert."
        ) from exc


def _form_optional_int(
    field_name: str,
) -> int | None:
    value = request.form.get(
        field_name,
        "",
    ).strip()

    if not value:
        return None

    try:
        return int(value)
    except ValueError as exc:
        raise ValueError(
            "Ein Zahlenfeld enthält einen "
            "ungültigen Wert."
        ) from exc


def _form_date(
    field_name: str,
    label: str,
) -> date:
    value = request.form.get(
        field_name,
        "",
    ).strip()

    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(
            f"{label} enthält kein "
            "gültiges Datum."
        ) from exc


def _form_optional_date(
    field_name: str,
) -> date | None:
    value = request.form.get(
        field_name,
        "",
    ).strip()

    if not value:
        return None

    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(
            "Das Enddatum ist ungültig."
        ) from exc


def _as_positive_int(
    value: Any,
    label: str,
) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            f"{label} ist ungültig."
        ) from exc

    if parsed < 1:
        raise ValueError(
            f"{label} ist ungültig."
        )

    return parsed


def _object_result(
    object_type: str,
    object_erp_id: int,
    type_label: str,
    label: str,
) -> dict[str, Any]:
    return {
        "object_type": object_type,
        "object_erp_id": object_erp_id,
        "type_label": type_label,
        "label": label,
        "display_label": (
            f"{type_label}: {label}"
        ),
    }


def _clean_text(
    value: Any,
) -> str | None:
    normalized = str(
        value or ""
    ).strip()
    return normalized or None


def _write_error(
    exc: Exception,
) -> str:
    if isinstance(exc, IntegrityError):
        return (
            "Der Name oder eine Zuordnung "
            "wird bereits verwendet."
        )

    return str(exc)


def _frequency_labels() -> dict[str, str]:
    return {
        SafetyInspectionScheduleFrequency
        .DAILY.value: "Täglich",
        SafetyInspectionScheduleFrequency
        .WEEKLY.value: "Wöchentlich",
        SafetyInspectionScheduleFrequency
        .MONTHLY.value: "Monatlich",
        SafetyInspectionScheduleFrequency
        .YEARLY.value: "Jährlich",
    }


def _generation_mode_labels() -> dict[str, str]:
    return {
        SafetyInspectionGenerationMode
        .LEAD_DAYS.value: (
            "Vorlauf in Tagen"
        ),
        SafetyInspectionGenerationMode
        .PREVIOUS_MONTH_DAY.value: (
            "Fester Tag des Vormonats"
        ),
    }


def _object_level_labels() -> dict[str, str]:
    return {
        SafetyInspectionObjectLevel
        .ECONOMIC_UNIT.value: (
            "Wirtschaftseinheit"
        ),
        SafetyInspectionObjectLevel
        .BUILDING.value: "Gebäude",
        SafetyInspectionObjectLevel
        .USE_UNIT.value: (
            "Nutzungseinheit"
        ),
    }


def _selection_mode_labels() -> dict[str, str]:
    return {
        SafetyInspectionSelectionMode
        .WHITELIST.value: "Whitelist",
        SafetyInspectionSelectionMode
        .BLACKLIST.value: "Blacklist",
    }


def _regex_action_labels() -> dict[str, str]:
    return {
        SafetyInspectionRegexAction
        .INCLUDE.value: (
            "Passende IdNums einschließen"
        ),
        SafetyInspectionRegexAction
        .EXCLUDE.value: (
            "Passende IdNums ausschließen"
        ),
    }


