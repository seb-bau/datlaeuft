from __future__ import annotations

import json
from datetime import datetime
from zoneinfo import ZoneInfo

from flask import Blueprint, abort, current_app, jsonify, request
from flask_login import current_user

from .audit import audit
from .auth import commission_planning_required
from .extensions import db
from .models import Commission, WowiLicenseAgreement
from .tenant_contacts import TenantContactConflict, TenantContactService, positive_id


tenant_contacts_bp = Blueprint("tenant_contacts", __name__)


def contact_context() -> tuple[int, int | None]:
    object_id = request.args.get("object_id")
    commission_id = request.args.get("commission_id")
    if bool(object_id) == bool(commission_id):
        raise ValueError("Bitte genau einen Mietvertrag oder Auftrag auswählen.")
    if commission_id:
        if not (current_user.is_admin or current_user.is_foreman):
            abort(403)
        identity = positive_id(commission_id)
        if identity is None:
            raise ValueError("Die Auftragsauswahl ist ungültig.")
        commission = db.get_or_404(Commission, identity)
        if commission.object_type != "license_agreement" or not commission.license_agreement_id:
            raise ValueError("Diesem Auftrag ist kein eindeutiger Mietvertrag zugeordnet.")
        return commission.license_agreement_id, commission.id
    identity = positive_id(object_id)
    if identity is None:
        raise ValueError("Die Vertragsauswahl ist ungültig.")
    agreement = db.get_or_404(WowiLicenseAgreement, identity)
    return agreement.erp_id, None


@tenant_contacts_bp.route("/admin/tenant-contacts", methods=["GET", "POST", "PUT", "DELETE"])
@commission_planning_required
def tenant_contacts():
    try:
        agreement_id, commission_id = contact_context()
    except ValueError as exc:
        return jsonify(message=str(exc)), 400
    data = request.get_json(silent=True) if request.method != "GET" else None
    if request.method != "GET" and not isinstance(data, dict):
        return jsonify(message="Die Rufnummerndaten sind ungültig."), 400
    try:
        service = TenantContactService()
        if request.method == "GET":
            response = jsonify(service.contacts(agreement_id))
            response.headers["Cache-Control"] = "no-store, private"
            return response
        metadata = service.change(agreement_id, request.method, data, current_user.display_name)
    except TenantContactConflict as exc:
        return jsonify(message=str(exc), refresh_required=True), 409
    except ValueError as exc:
        return jsonify(message=str(exc)), 400
    except Exception:
        current_app.logger.exception("tenant_contacts_failed agreement_id=%s method=%s", agreement_id, request.method)
        message = ("Die Mieterkontakte konnten nicht aus Wowiport geladen werden. Bitte erneut laden."
                   if request.method == "GET" else
                   "Die Änderung konnte nicht bestätigt werden. Bitte die Kontakte neu laden und den Stand vor einem weiteren Speichern prüfen.")
        return jsonify(message=message, refresh_required=True), 502

    action = {"POST": "tenant_contact.create", "PUT": "tenant_contact.update", "DELETE": "tenant_contact.delete"}[request.method]
    metadata.update({"actor_user_id": current_user.id, "actor_name": current_user.display_name,
                     "changed_at": datetime.now(ZoneInfo("Europe/Berlin")).isoformat(), "commission_id": commission_id})
    current_app.logger.info("%s %s", action, json.dumps(metadata, ensure_ascii=False))
    try:
        audit(action, "commission" if commission_id else "tenant_contact",
              commission_id if commission_id else f"{metadata['person_id']}:{metadata['phone_id']}", metadata)
        db.session.commit()
    except Exception:
        db.session.rollback()
        current_app.logger.exception("tenant_contact_audit_failed action=%s agreement_id=%s", action, agreement_id)
        return jsonify(saved=True, message="Die Rufnummer wurde in Wowiport gespeichert. Das zusätzliche Datenbankprotokoll konnte nicht gespeichert werden.")
    return jsonify(saved=True), 201 if request.method == "POST" else 200
