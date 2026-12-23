from datetime import date
from uuid import uuid4

from flask import Blueprint, abort, current_app, flash, jsonify, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import selectinload

from .audit import audit
from .auth import admin_required, safety_inspection_manage_required, safety_inspection_review_required
from .dms_client import DmsError
from .extensions import db
from .models import (
    AuditLog,
    Commission,
    CraftActivity,
    TimeTaskTemplate,
    WowiCommissionType,
    Playground,
    PlaygroundEquipment,
    PlaygroundEquipmentProfile,
    PlaygroundEquipmentType,
    PlaygroundInspectionBlock,
    PlaygroundInspectionLabel,
    SafetyInspectionGroup,
    SafetyInspectionJob,
    SafetyInspectionSchedule,
    SafetyInspectionTemplate,
    WowiBuilding,
    WowiDepartment,
    WowiEconomicUnit,
)
from .playground_service import (
    EQUIPMENT_STATES,
    INSPECTION_KINDS,
    generate_playground_inspections,
    inspection_labels,
    inventory_equipment,
    published_component,
    record_playground_change,
    validate_equipment,
    validate_playground,
    validate_playground_plan,
)
from .playground_bulk import bulk_preview, bulk_signer, read_bulk_form, save_bulk_plans
from .playground_deletion import deletion_preview, delete_playground_inspections, remove_inspection_files
from .playground_rebuild import rebuild_open_playground_jobs, rebuild_preview
from .playground_requirements import refresh_requirements
from .playground_assignment import assign_playground_inspector
from .safety_inspection_document import SafetyInspectionDocumentError
from .utils import format_local_datetime
from .safety_inspection_service import available_safety_inspectors, require_safety_inspector
from .playground_geocoding import (
    GeocodingUnavailable, fill_playground_coordinates, geocoding_is_available, geocoding_interval_ms,
    update_open_playground_coordinates, playground_coordinate_token, check_playground_coordinate_token,
)


playgrounds_bp = Blueprint(
    "playgrounds", __name__, url_prefix="/admin/safety-inspections/playgrounds"
)


JOB_STATES = {
    "planned": "Geplant",
    "in_progress": "In Bearbeitung",
    "completed": "Abgeschlossen",
    "completed_with_defects": "Abgeschlossen mit Mängeln",
    "missed": "Abgelaufen",
    "canceled": "Abgebrochen",
}


def text_field(name, maximum=255, required=False):
    value = request.form.get(name, "").strip()
    if len(value) > maximum or (required and not value):
        raise ValueError(
            f"Bitte alle Pflichtfelder ausfüllen und die Textlänge von höchstens {maximum} Zeichen beachten."
        )
    return value or None


def read_inspection_settings(item):
    changed = set()
    for kind in INSPECTION_KINDS:
        field = f"requires_{kind}_inspection"
        if field not in request.form:
            continue
        value = request.form[field]
        if value not in {"yes", "no"}:
            raise ValueError("Bitte die erforderlichen Prüfarten auswählen.")
        required = value == "yes"
        if required != (getattr(item, field) is not False):
            changed.add(kind)
        setattr(item, field, required)
    return changed


def date_field(name, required=False):
    value = request.form.get(name, "").strip()
    if not value:
        if required:
            raise ValueError("Bitte das erforderliche Datum angeben.")
        return None
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError("Bitte ein gültiges Datum angeben.") from exc


def integer_field(name, required=False):
    value = request.form.get(name, "").strip()
    if not value and not required:
        return None
    if not value.isdecimal() or not 0 < int(value) <= 2**31 - 1:
        raise ValueError("Bitte eine gültige Zuordnung auswählen.")
    return int(value)


def locked_playground(playground_id):
    item = db.session.get(
        Playground,
        playground_id,
        with_for_update=request.method == "POST",
        populate_existing=True,
    )
    if item is None:
        abort(404)
    return item


def check_revision(item):
    if item.id is not None and integer_field("revision", True) != item.revision:
        raise ValueError(
            "Die Stammdaten wurden zwischenzeitlich geändert. Bitte die Seite neu laden."
        )


def save_error(error):
    db.session.rollback()
    flash(
        "Diese Bezeichnung oder Zuordnung wird bereits verwendet."
        if isinstance(error, IntegrityError)
        else str(error),
        "danger",
    )


@playgrounds_bp.get("")
@login_required
@safety_inspection_review_required
def index():
    items = (
        Playground.query.outerjoin(
            WowiEconomicUnit,
            WowiEconomicUnit.erp_id == Playground.economic_unit_erp_id,
        )
        .add_columns(WowiEconomicUnit.id_num)
        .order_by(Playground.name)
        .all()
    )
    return render_template(
        "admin/playgrounds.html",
        items=items,
        has_missing_coordinates=any(
            item.latitude is None or item.longitude is None for item, _ in items
        ),
    )


@playgrounds_bp.get("/coordinates")
@login_required
@safety_inspection_manage_required
def coordinates():
    items = Playground.query.filter(
        db.or_(Playground.latitude.is_(None), Playground.longitude.is_(None))
    ).order_by(Playground.name, Playground.id).all()
    return render_template("admin/playground_coordinates.html", items=items, geocoding_available=geocoding_is_available(), request_interval=geocoding_interval_ms())


@playgrounds_bp.post("/<int:playground_id>/coordinates")
@login_required
@safety_inspection_manage_required
def fill_coordinates(playground_id):
    try:
        result = fill_playground_coordinates(playground_id, integer_field("revision", True), current_user.id)
        db.session.commit()
        return jsonify(result)
    except ValueError as exc:
        db.session.rollback()
        return jsonify(message=str(exc)), 400
    except GeocodingUnavailable as exc:
        db.session.rollback()
        return jsonify(message=str(exc)), 503
    except (IntegrityError, OperationalError):
        db.session.rollback()
        return jsonify(message="Die Daten wurden gleichzeitig bearbeitet. Bitte später fortsetzen."), 409


@playgrounds_bp.route("/assign", methods=["GET", "POST"])
@login_required
@safety_inspection_manage_required
def assign():
    error, status = None, 200
    if request.method == "POST":
        try:
            scope = request.form.get("scope", "selected")
            if scope not in {"selected", "all"}:
                raise ValueError("Bitte den Umfang der Zuweisung auswählen.")
            playground_ids = None
            if scope == "selected":
                values = request.form.getlist("playground_ids")
                if any(not value.isdecimal() or not 0 < int(value) <= 2**31 - 1 for value in values):
                    raise ValueError("Die Auswahl der Spielplätze ist ungültig.")
                playground_ids = {int(value) for value in values}
            result = assign_playground_inspector(
                integer_field("inspector_id", True), current_user,
                playground_ids=playground_ids,
                inspection_kind=request.form.get("inspection_kind", "all"),
                include_open_jobs=request.form.get("include_open_jobs") == "yes",
                reason=text_field("reason", 2000),
            )
            db.session.commit()
            flash(
                f"Prüfer für {result['plans']} Prüfpläne auf {result['playgrounds']} Spielplätzen festgelegt "
                f"({result['changed_plans']} Pläne geändert). "
                f"{result['transferred_jobs']} offene Prüfungen übertragen; "
                f"{result['protected_jobs']} begonnene oder vorbereitete Prüfungen beibehalten.",
                "success",
            )
            return redirect(url_for("playgrounds.index"))
        except ValueError as exc:
            db.session.rollback()
            error, status = str(exc), 400
        except IntegrityError:
            db.session.rollback()
            error, status = "Die Zuordnungen wurden zwischenzeitlich geändert. Bitte die Auswahl erneut prüfen.", 409
        except OperationalError as exc:
            db.session.rollback()
            if not exc.orig.args or exc.orig.args[0] not in {1020, 1205, 1213}:
                raise
            error, status = "Ein anderer Vorgang bearbeitet die Prüfungen. Bitte die Zuweisung erneut speichern.", 409
    playgrounds = Playground.query.options(
        selectinload(Playground.plans).selectinload(SafetyInspectionGroup.fallback_user),
        selectinload(Playground.plans).selectinload(SafetyInspectionGroup.department),
    ).order_by(Playground.name, Playground.id).all()
    return render_template(
        "admin/playground_assignment.html", playgrounds=playgrounds,
        users=available_safety_inspectors(), kinds=inspection_labels(),
        selected_ids=set(request.form.getlist("playground_ids")), error=error,
    ), status


@playgrounds_bp.route("/rebuild", methods=["GET", "POST"])
@playgrounds_bp.route("/<int:playground_id>/rebuild", methods=["GET", "POST"])
@login_required
@safety_inspection_manage_required
def rebuild(playground_id=None):
    playground = db.get_or_404(Playground, playground_id) if playground_id is not None else None
    signer = URLSafeTimedSerializer(current_app.secret_key, salt="playground-inspection-rebuild")
    error, status = None, 200
    if request.method == "POST":
        try:
            payload = signer.loads(request.form.get("preview_token", ""), max_age=1800)
            if payload.get("playground_id") != playground_id or payload.get("actor_id") != current_user.id:
                raise ValueError("Die Vorschau gehört nicht zu diesem Vorgang. Bitte erneut öffnen.")
            if request.form.get("confirmed") != "yes":
                raise ValueError("Bitte die Neuerstellung ausdrücklich bestätigen.")
            result = rebuild_open_playground_jobs(
                current_user, request.form.get("reason", ""), payload["fingerprint"],
                payload["operation_id"], playground_id,
            )
            db.session.commit()
            flash(
                "Dieser Vorgang wurde bereits ausgeführt." if result.get("repeated") else
                f"{result['created']} Prüfungen neu erstellt; {result['closed']} bisherige offene Aufträge nachvollziehbar abgebrochen.",
                "success",
            )
            return redirect(url_for("playgrounds.detail", playground_id=playground_id) if playground else url_for("playgrounds.index"))
        except (BadSignature, SignatureExpired):
            db.session.rollback()
            error, status = "Die Vorschau ist ungültig oder abgelaufen. Bitte erneut prüfen und bestätigen.", 409
        except OperationalError as exc:
            db.session.rollback()
            if not exc.orig.args or exc.orig.args[0] not in {1020, 1205, 1213}:
                raise
            error, status = "Ein anderer Vorgang hat die Prüfungen gleichzeitig bearbeitet. Bitte die Vorschau erneut prüfen und bestätigen.", 409
        except (ValueError, IntegrityError) as exc:
            db.session.rollback()
            error, status = (
                "Die Daten wurden zwischenzeitlich geändert. Bitte die Vorschau erneut prüfen."
                if isinstance(exc, IntegrityError) else str(exc)
            ), 409
    preview = rebuild_preview(playground_id)
    token = signer.dumps({
        "playground_id": playground_id, "actor_id": current_user.id,
        "fingerprint": preview["fingerprint"], "operation_id": uuid4().hex,
    })
    return render_template(
        "admin/playground_rebuild.html", playground=playground, preview=preview,
        preview_token=token, error=error,
    ), status


@playgrounds_bp.route("/<int:playground_id>/inspections/delete", methods=["GET", "POST"])
@playgrounds_bp.route("/<int:playground_id>/inspections/<int:job_id>/delete", methods=["GET", "POST"])
@login_required
@admin_required
def delete_inspections(playground_id, job_id=None):
    signer = URLSafeTimedSerializer(current_app.secret_key, salt="playground-inspection-deletion")
    scope = {"playground_id": playground_id, "job_id": job_id, "actor_id": current_user.id}
    error = None
    if request.method == "POST":
        try:
            payload = signer.loads(request.form.get("preview_token", ""), max_age=1800)
            if payload["scope"] != scope:
                raise ValueError("Die Löschvorschau gehört nicht zu diesem Vorgang.")
            if request.form.get("confirmed") != "yes":
                raise ValueError("Bitte die endgültige Löschung ausdrücklich bestätigen.")
            reason = text_field("reason", 2000, required=True)
            locked_playground(playground_id)
            count, paths = delete_playground_inspections(
                playground_id, job_id, current_user, reason, payload["fingerprint"],
            )
            db.session.commit()
        except LookupError:
            db.session.rollback()
            abort(404)
        except BadSignature:
            db.session.rollback()
            error = "Die Löschvorschau ist ungültig oder abgelaufen. Bitte erneut prüfen."
        except ValueError as exc:
            db.session.rollback()
            error = str(exc)
        except (IntegrityError, OperationalError, DmsError, SafetyInspectionDocumentError, OSError):
            db.session.rollback()
            current_app.logger.exception("playground_inspection_deletion_failed playground_id=%s", playground_id)
            error = "Die Prüfungen konnten nicht gelöscht werden. Es wurden keine Änderungen gespeichert."
        else:
            failed = remove_inspection_files(paths)
            flash("Ein Prüfauftrag wurde gelöscht." if count == 1 else f"{count} Prüfaufträge wurden gelöscht.", "success")
            if failed:
                flash(f"{failed} lokale Dateien konnten nicht entfernt werden. Bitte das Serverprotokoll prüfen.", "warning")
            return redirect(url_for("playgrounds.detail", playground_id=playground_id))

    playground = db.get_or_404(Playground, playground_id)
    try:
        preview = deletion_preview(playground_id, job_id)
    except LookupError:
        abort(404)
    return render_template(
        "admin/playground_delete_inspections.html", playground=playground, preview=preview,
        job_id=job_id, job_states=JOB_STATES, format_local_datetime=format_local_datetime,
        preview_token=signer.dumps({"scope": scope, "fingerprint": preview["fingerprint"]}),
        error=error,
    ), 409 if error else 200


@playgrounds_bp.route("/new", methods=["GET", "POST"])
@playgrounds_bp.route("/<int:playground_id>/edit", methods=["GET", "POST"])
@login_required
@safety_inspection_manage_required
def edit(playground_id=None):
    item = (
        locked_playground(playground_id)
        if playground_id
        else Playground(created_by_user_id=current_user.id)
    )
    if request.method == "POST":
        try:
            if playground_id:
                check_revision(item)
                check_playground_coordinate_token(item, request.form.get("coordinate_token"))
            previous = (
                item.economic_unit_erp_id,
                item.building_erp_id,
                item.address,
                item.location,
                item.active,
            )
            previous_coordinates = item.latitude, item.longitude
            item.name = text_field("name", required=True)
            item.economic_unit_erp_id = integer_field("economic_unit_erp_id", True)
            item.building_erp_id = integer_field("building_erp_id")
            item.address = text_field("address", 500)
            item.location = text_field("location", 10000)
            item.latitude = (
                float(request.form["latitude"])
                if request.form.get("latitude", "").strip()
                else None
            )
            item.longitude = (
                float(request.form["longitude"])
                if request.form.get("longitude", "").strip()
                else None
            )
            item.active = "active" in request.form
            validate_playground(item)
            db.session.add(item)
            db.session.flush()
            reason = text_field("change_reason", 2000)
            if playground_id and previous != (
                item.economic_unit_erp_id,
                item.building_erp_id,
                item.address,
                item.location,
                item.active,
            ):
                if not reason:
                    raise ValueError("Bitte einen Grund für die Änderung angeben.")
                record_playground_change(item, current_user, reason)
            else:
                audit("playground.saved", "playground", item.id, {"name": item.name})
                if playground_id and previous_coordinates != (item.latitude, item.longitude):
                    updated_jobs = update_open_playground_coordinates(item, previous_coordinates)
                    audit("playground.coordinates_updated", "playground", item.id, {
                        "reason": "GPS-Koordinaten manuell geändert", "previous": list(previous_coordinates),
                        "latitude": item.latitude, "longitude": item.longitude, "updated_job_ids": updated_jobs,
                    })
            db.session.commit()
            return redirect(url_for("playgrounds.detail", playground_id=item.id))
        except (ValueError, IntegrityError) as exc:
            save_error(exc)
    return render_template(
        "admin/playground_form.html",
        item=item,
        coordinate_token=request.form.get("coordinate_token") or playground_coordinate_token(item),
        units=WowiEconomicUnit.query.filter_by(active=True)
        .order_by(WowiEconomicUnit.id_num)
        .all(),
        buildings=WowiBuilding.query.filter_by(active=True)
        .order_by(WowiBuilding.id_num)
        .all(),
    )


@playgrounds_bp.get("/<int:playground_id>")
@login_required
@safety_inspection_review_required
def detail(playground_id):
    item = locked_playground(playground_id)
    jobs = (
        SafetyInspectionJob.query.filter_by(playground_id=item.id)
        .order_by(SafetyInspectionJob.created_at.desc())
        .limit(100)
        .all()
    )
    history = (
        AuditLog.query.filter_by(entity_type="playground", entity_id=str(item.id))
        .order_by(AuditLog.id.desc())
        .limit(50)
        .all()
    )
    orders = (
        Commission.query.filter_by(playground_id=item.id)
        .order_by(Commission.id.desc())
        .limit(100)
        .all()
    )
    return render_template(
        "admin/playground_detail.html",
        item=item,
        jobs=jobs,
        history=history,
        orders=orders,
        kinds=inspection_labels(),
        states=EQUIPMENT_STATES,
        job_states=JOB_STATES,
        format_local_datetime=format_local_datetime,
    )


def equipment_inventory_details(item):
    return (
        item.equipment_type_id,
        item.installed_on,
        item.active_from,
        item.inventory_recorded_on,
        item.removed_on,
        item.location,
        item.model,
    )


@playgrounds_bp.route("/<int:playground_id>/equipment/new", methods=["GET", "POST"])
@playgrounds_bp.route(
    "/<int:playground_id>/equipment/<int:equipment_id>", methods=["GET", "POST"]
)
@login_required
@safety_inspection_manage_required
def equipment_edit(playground_id, equipment_id=None):
    playground = locked_playground(playground_id)
    item = (
        db.session.get(
            PlaygroundEquipment,
            equipment_id,
            with_for_update=request.method == "POST",
            populate_existing=True,
        )
        if equipment_id
        else PlaygroundEquipment(playground_id=playground.id)
    )
    if item is None or (
        item.playground_id is not None and item.playground_id != playground.id
    ):
        abort(404)
    original_status = item.status
    if request.method == "POST":
        try:
            if equipment_id:
                check_revision(item)
            previous = equipment_inventory_details(item)
            status = request.form.get("status", "planned")
            activating = status == "active" and original_status != "active"

            def should_update(field):
                return not activating or equipment_id is None or field in request.form

            if should_update("identifier"):
                item.identifier = text_field("identifier", 100, True)
            if should_update("name"):
                item.name = text_field("name", required=True)
            if should_update("equipment_type_id"):
                item.equipment_type = db.session.get(
                    PlaygroundEquipmentType, integer_field("equipment_type_id", True)
                )
            for name in ("manufacturer", "model", "serial_number"):
                if should_update(name):
                    setattr(item, name, text_field(name))
            for name in (
                "location",
                "documentation_reference",
                "commissioning_reference",
            ):
                if should_update(name):
                    setattr(item, name, text_field(name, 10000))
            item.status = status
            changed_kinds = read_inspection_settings(item)
            for name in ("installed_on", "active_from", "inventory_recorded_on", "removed_on"):
                if should_update(name):
                    setattr(item, name, date_field(name))
            validate_equipment(item)
            reason = (
                text_field("change_reason", 2000, required=not activating)
                or "Status auf „In Betrieb“ gesetzt."
            )
            db.session.add(item)
            db.session.flush()
            details_changed = previous != equipment_inventory_details(item)
            if not equipment_id or original_status != item.status or details_changed:
                record_playground_change(
                    playground, current_user, reason, item,
                    preserve_inventory_revision=(
                        original_status == "existing" and activating and not details_changed
                    ),
                )
            elif changed_kinds:
                record_playground_change(playground, current_user, reason, item, changed_kinds=changed_kinds)
            else:
                audit(
                    "playground.equipment_saved",
                    "playground",
                    playground.id,
                    {"equipment_id": item.id, "reason": reason},
                )
            db.session.commit()
            return redirect(url_for("playgrounds.detail", playground_id=playground.id))
        except (ValueError, IntegrityError) as exc:
            save_error(exc)
    return render_template(
        "admin/playground_equipment_form.html",
        kinds=inspection_labels(),
        item=item,
        original_status=original_status,
        playground=playground,
        types=PlaygroundEquipmentType.query.order_by(
            PlaygroundEquipmentType.name
        ).all(),
        states=EQUIPMENT_STATES,
    )


@playgrounds_bp.post("/blocks/labels")
@login_required
@safety_inspection_manage_required
def save_inspection_labels():
    try:
        labels = {key: text_field(key, 100, required=True) for key in INSPECTION_KINDS}
        if len({value.casefold() for value in labels.values()}) != len(labels):
            raise ValueError("Bitte jede Prüfart eindeutig benennen.")
        for key, label in labels.items():
            db.session.merge(PlaygroundInspectionLabel(inspection_kind=key, label=label))
        audit("playground.inspection_labels_saved", "playground_inspection_label", metadata=labels)
        db.session.commit()
        flash("Bezeichnungen der Prüfarten gespeichert.", "success")
    except (ValueError, IntegrityError) as exc:
        save_error(exc)
    return redirect(url_for("playgrounds.blocks"))


def save_block(item):
    kind = request.form.get("inspection_kind")
    placement = request.form.get("placement")
    target = request.form.get("target")
    if kind not in INSPECTION_KINDS or placement not in {"before", "after"}:
        raise ValueError("Bitte eine gültige Prüfart und Position auswählen.")
    if target not in {"all", "selected"}:
        raise ValueError("Bitte den Geltungsbereich der Vorlage auswählen.")
    position = integer_field("position_index", True)
    template = db.session.get(SafetyInspectionTemplate, integer_field("template_id", True), with_for_update=True)
    published_component(template)
    types = []
    if target == "selected":
        values = request.form.getlist("equipment_types")
        if not values or any(not value.isdecimal() or len(value) > 10 or int(value) > 2**31 - 1 for value in values):
            raise ValueError("Bitte mindestens einen gültigen Gerätetyp auswählen.")
        type_ids = {int(value) for value in values}
        types = PlaygroundEquipmentType.query.filter(PlaygroundEquipmentType.id.in_(type_ids)).all()
        if len(types) != len(type_ids):
            raise ValueError("Ein Gerätetyp ist nicht mehr verfügbar.")
    if item.id is not None:
        item.revision += 1
    item.inspection_kind = kind
    item.template = template
    item.position_index = position
    item.placement = placement
    item.all_types = target == "all"
    item.equipment_types = types
    db.session.add(item)
    db.session.flush()
    audit("playground.block_saved", "playground_inspection_block", item.id, {
        "inspection_kind": kind, "template_id": template.id, "position_index": position,
        "placement": placement, "all_types": item.all_types, "type_ids": sorted(entry.id for entry in types),
    })


@playgrounds_bp.route("/blocks", methods=["GET", "POST"])
@playgrounds_bp.route("/blocks/<int:block_id>", methods=["GET", "POST"])
@login_required
@safety_inspection_manage_required
def blocks(block_id=None):
    item = PlaygroundInspectionBlock(placement="before", position_index=1)
    if block_id is not None:
        item = db.session.get(PlaygroundInspectionBlock, block_id, with_for_update=request.method == "POST")
        if item is None:
            abort(404)
    if request.method == "POST":
        try:
            check_revision(item)
            kinds = {item.inspection_kind} if item.id else set()
            all_types = item.all_types
            type_ids = {entry.id for entry in item.equipment_types}
            if request.form.get("action") == "remove" and item.id is not None:
                audit("playground.block_removed", "playground_inspection_block", item.id, {
                    "inspection_kind": item.inspection_kind, "template_id": item.template_id,
                })
                db.session.delete(item)
            else:
                save_block(item)
                kinds.add(item.inspection_kind)
                all_types = all_types or item.all_types
                type_ids.update(entry.id for entry in item.equipment_types)
            refresh_requirements(current_user, kinds=kinds, type_ids=None if all_types else type_ids)
            db.session.commit()
            flash("Zuordnung der Vorlage aktualisiert.", "success")
            return redirect(url_for("playgrounds.blocks"))
        except (ValueError, IntegrityError) as exc:
            save_error(exc)
    selected = (
        request.form.getlist("equipment_types") if request.method == "POST"
        else [str(entry.id) for entry in item.equipment_types]
    )
    return render_template(
        "admin/playground_blocks.html", item=item, kinds=inspection_labels(), selected=selected,
        default_labels=INSPECTION_KINDS,
        items=PlaygroundInspectionBlock.query.options(
            selectinload(PlaygroundInspectionBlock.equipment_types),
            selectinload(PlaygroundInspectionBlock.template),
        ).order_by(
            PlaygroundInspectionBlock.inspection_kind,
            PlaygroundInspectionBlock.placement.desc(),
            PlaygroundInspectionBlock.position_index, PlaygroundInspectionBlock.id,
        ).all(),
        components=SafetyInspectionTemplate.query.filter_by(usage="component", active=True)
        .filter(SafetyInspectionTemplate.versions.any(status="published"))
        .order_by(SafetyInspectionTemplate.name).all(),
        types=PlaygroundEquipmentType.query.order_by(PlaygroundEquipmentType.name).all(),
    )


@playgrounds_bp.route("/types", methods=["GET", "POST"])
@playgrounds_bp.route("/types/<int:type_id>", methods=["GET", "POST"])
@login_required
@safety_inspection_manage_required
def types(type_id=None):
    item = (
        db.get_or_404(PlaygroundEquipmentType, type_id)
        if type_id
        else PlaygroundEquipmentType(active=True)
    )
    if request.method == "POST":
        try:
            item.name = text_field("name", required=True)
            item.description = text_field("description", 10000)
            item.active = "active" in request.form
            changed_settings = read_inspection_settings(item)
            selected = {}
            for kind in INSPECTION_KINDS:
                values = request.form.getlist(f"profiles_{kind}")
                if any(not value.isdecimal() for value in values):
                    raise ValueError("Die Auswahl der Prüfbausteine ist ungültig.")
                selected[kind] = sorted({int(value) for value in values})
                for template_id in selected[kind]:
                    published_component(
                        db.session.get(SafetyInspectionTemplate, template_id)
                    )
            db.session.add(item)
            db.session.flush()
            changed_kinds = {
                kind for kind, ids in selected.items()
                if set(ids) != {profile.template_id for profile in item.profiles if profile.inspection_kind == kind}
            }
            for profile in list(item.profiles):
                if profile.template_id not in selected[profile.inspection_kind]:
                    db.session.delete(profile)
            for kind, ids in selected.items():
                for template_id in ids:
                    if not any(
                        profile.inspection_kind == kind
                        and profile.template_id == template_id
                        for profile in item.profiles
                    ):
                        db.session.add(
                            PlaygroundEquipmentProfile(
                                equipment_type=item,
                                inspection_kind=kind,
                                template_id=template_id,
                            )
                        )
            if changed_kinds or changed_settings:
                refresh_requirements(current_user, kinds=changed_kinds | changed_settings, type_ids={item.id})
            if changed_settings and type_id:
                result = generate_playground_inspections(equipment_type_id=item.id, kinds=changed_settings)
                if result["errors"]:
                    flash(
                        f"Bei {result['errors']} Prüfplänen konnten nicht alle Aufträge erzeugt werden. "
                        "Die betroffenen Spielplätze zeigen den Grund im Prüfplan.",
                        "warning",
                    )
            audit(
                "playground.equipment_type_saved",
                "playground_equipment_type",
                item.id,
                {
                    "profiles": selected,
                    "required_inspections": {kind: item.requires_inspection(kind) for kind in INSPECTION_KINDS},
                },
            )
            db.session.commit()
            return redirect(url_for("playgrounds.types", type_id=item.id))
        except (ValueError, IntegrityError) as exc:
            save_error(exc)
    playground_usage = None
    if type_id:
        playground_usage = []
        on = date.today()
        playgrounds = (
            Playground.query.filter(
                Playground.equipment.any(
                    PlaygroundEquipment.equipment_type_id == type_id
                )
            )
            .options(selectinload(Playground.equipment))
            .order_by(Playground.name, Playground.id)
            .all()
        )
        for playground in playgrounds:
            equipment_count = sum(
                equipment.equipment_type_id == type_id
                for equipment in inventory_equipment(playground, on)
            )
            if equipment_count:
                playground_usage.append(
                    {"playground": playground, "equipment_count": equipment_count}
                )
    return render_template(
        "admin/playground_types.html",
        item=item,
        playground_usage=playground_usage,
        items=PlaygroundEquipmentType.query.options(
            selectinload(PlaygroundEquipmentType.profiles)
        )
        .order_by(PlaygroundEquipmentType.name)
        .all(),
        kinds=inspection_labels(),
        components=SafetyInspectionTemplate.query.filter_by(
            usage="component", active=True
        )
        .order_by(SafetyInspectionTemplate.name)
        .all(),
    )


def plan_choices(*, bulk=False):
    components = SafetyInspectionTemplate.query.filter_by(usage="component", active=True)
    commissions = WowiCommissionType.query
    if bulk:
        components = components.filter(SafetyInspectionTemplate.versions.any(status="published"))
        commissions = commissions.filter_by(active=True)
    return dict(
        components=components.order_by(SafetyInspectionTemplate.name).all(),
        schedules=SafetyInspectionSchedule.query.filter_by(active=True)
        .order_by(SafetyInspectionSchedule.name)
        .all(),
        departments=WowiDepartment.query.filter_by(active=True)
        .order_by(WowiDepartment.name)
        .all(),
        users=available_safety_inspectors(),
        commission_types=commissions.order_by(WowiCommissionType.id).all(),
        crafts=CraftActivity.query.filter_by(active=True)
        .order_by(CraftActivity.name)
        .all(),
        tasks=TimeTaskTemplate.query.filter_by(active=True)
        .order_by(TimeTaskTemplate.title)
        .all(),
    )


@playgrounds_bp.route("/plans/bulk", methods=["GET", "POST"])
@login_required
@safety_inspection_manage_required
def bulk_plans():
    preview = token = error = None
    status = 200
    if request.method == "POST":
        try:
            save = request.form.get("action") == "save"
            signer = bulk_signer()
            if save:
                payload = signer.loads(request.form.get("preview_token", ""), max_age=1800)
                if payload["actor"] != current_user.id:
                    raise ValueError("Bitte eine eigene Vorschau erstellen.")
            preview = bulk_preview(read_bulk_form(request.form), lock=save)
            if save:
                if payload["fingerprint"] != preview["fingerprint"]:
                    raise ValueError("Eingaben oder Daten haben sich geändert. Bitte die Vorschau erneuern.")
                save_bulk_plans(preview, current_user)
                db.session.commit()
                flash(
                    f"{preview['ready']} Prüfpläne und {preview['jobs']} Prüfaufträge angelegt. "
                    f"{preview['skipped']} vorhandene Pläne übersprungen, {preview['blocked']} blockiert.",
                    "success",
                )
                return redirect(url_for("playgrounds.index"))
            token = signer.dumps({"actor": current_user.id, "fingerprint": preview["fingerprint"]})
        except (BadSignature, ValueError, IntegrityError, OperationalError) as exc:
            db.session.rollback()
            preview = None
            if isinstance(exc, BadSignature):
                error = "Die Vorschau ist ungültig oder abgelaufen. Bitte erneut prüfen."
            elif isinstance(exc, ValueError):
                error = str(exc)
            elif isinstance(exc, IntegrityError):
                error = "Ein Plan oder eine Bezeichnung ist bereits vergeben. Bitte die Vorschau erneuern."
            else:
                if not exc.orig.args or exc.orig.args[0] not in {1020, 1205, 1213}:
                    raise
                error = "Ein anderer Vorgang bearbeitet die Prüfungen. Bitte erneut prüfen."
            status = 409 if save else 400
    return render_template(
        "admin/playground_bulk.html",
        playgrounds=Playground.query.filter_by(active=True).order_by(Playground.name, Playground.id).all(),
        kinds=inspection_labels(), preview=preview, token=token, error=error,
        **plan_choices(bulk=True),
    ), status


@playgrounds_bp.route("/<int:playground_id>/plans/new", methods=["GET", "POST"])
@playgrounds_bp.route(
    "/<int:playground_id>/plans/<int:plan_id>", methods=["GET", "POST"]
)
@login_required
@safety_inspection_manage_required
def plan_edit(playground_id, plan_id=None):
    playground = locked_playground(playground_id)
    item = (
        db.get_or_404(SafetyInspectionGroup, plan_id)
        if plan_id
        else SafetyInspectionGroup(
            playground_id=playground.id,
            created_by_user_id=current_user.id,
            first_period_start=date.today(),
            active=True,
        )
    )
    if plan_id is not None and item.playground_id != playground.id:
        abort(404)
    if request.method == "POST":
        try:
            with db.session.no_autoflush:
                previous_template_id = item.template_id
                item.playground = playground
                item.inspection_kind = request.form.get("inspection_kind")
                item.name = text_field("name", required=True)
                item.description = text_field("description", 10000)
                item.object_level = "playground"
                item.template = db.session.get(
                    SafetyInspectionTemplate, integer_field("template_id", True)
                )
                item.schedule = db.session.get(
                    SafetyInspectionSchedule, integer_field("schedule_id", True)
                )
                item.department = (
                    db.session.get(WowiDepartment, integer_field("department_id"))
                    if integer_field("department_id")
                    else None
                )
                fallback_user_id = integer_field("fallback_user_id")
                item.fallback_user = (
                    require_safety_inspector(fallback_user_id) if fallback_user_id is not None else None
                )
                item.first_period_start = date_field("first_period_start", True)
                item.ends_on = date_field("ends_on")
                item.active = "active" in request.form
                item.due_at_period_start = "due_at_period_start" in request.form
                item.automatic_archive = "automatic_archive" in request.form
                for name in (
                    "corrective_commission_type_erp_id",
                    "corrective_craft_activity_id",
                    "corrective_task_template_id",
                ):
                    setattr(item, name, integer_field(name))
                if (
                    plan_id
                    and SafetyInspectionJob.query.filter_by(group_id=item.id).first()
                    and db.inspect(item).attrs.inspection_kind.history.has_changes()
                ):
                    raise ValueError(
                        "Die Prüfart eines verwendeten Plans kann nicht geändert werden."
                    )
                validate_playground_plan(item)
            db.session.add(item)
            db.session.flush()
            audit(
                "playground.plan_saved",
                "playground",
                playground.id,
                {"plan_id": item.id, "inspection_kind": item.inspection_kind},
            )
            if plan_id and previous_template_id != item.template_id:
                refresh_requirements(current_user, group_id=item.id)
            result = generate_playground_inspections(group_id=item.id)
            if result["errors"]:
                raise ValueError(
                    item.last_generation_error
                    or "Der Prüfplan konnte nicht erzeugt werden."
                )
            db.session.commit()
            return redirect(url_for("playgrounds.detail", playground_id=playground.id))
        except (ValueError, IntegrityError) as exc:
            save_error(exc)
    return render_template(
        "admin/playground_plan_form.html",
        item=item,
        playground=playground,
        kinds=inspection_labels(),
        **plan_choices(),
    )


@playgrounds_bp.post("/<int:playground_id>/generate")
@login_required
@safety_inspection_manage_required
def generate(playground_id):
    playground = locked_playground(playground_id)
    for group in playground.plans:
        result = generate_playground_inspections(group_id=group.id)
        if result["errors"]:
            flash(group.last_generation_error, "danger")
    db.session.commit()
    return redirect(url_for("playgrounds.detail", playground_id=playground.id))

