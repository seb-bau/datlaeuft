import hashlib
import json
import time
from dataclasses import dataclass

from flask import g

from app.auth import can_review_safety_inspections
from app.extensions import db
from app.models import AppSetting, User
from app.safety_inspection_service import available_object_contexts

from ..core.contract import Approval, Command, Page, Upload
from .actions import ACTIONS, GUIDE
from .forms import REQUIRED, check_fields, require_fields, target_changes
from .session import TTL, Session
from .state import Rejected, choices, digest, state
from .web import dispatch


@dataclass(frozen=True)
class Pending:
    command: Command
    upload: tuple | None
    stamp: str
    confirmation: str


def account(identity):
    expected = {"entra.tenant_id": identity.tenant_id, "entra.allowed_group_id": identity.group_id}
    settings = db.session.execute(
        db.select(AppSetting.key, AppSetting.value_text).where(AppSetting.key.in_(expected))
    )
    if (
        not identity.inspections
        or not identity.group_id
        or {key: (value or "").strip().lower() for key, value in settings} != expected
    ):
        raise Rejected("Die Anbindung stimmt nicht mit der MachMa!-Freigabe überein.")
    actor = User.query.filter_by(entra_oid=identity.user_id, is_active_flag=True).one_or_none()
    if actor is None or not actor.is_active or not can_review_safety_inspections(actor):
        raise Rejected("Kein aktives, berechtigtes MachMa!-Konto gefunden.")
    return actor


def authorize(actor, key):
    spec = ACTIONS.get(key)
    if not spec or not (actor.is_admin or actor.can_manage_safety_inspections or spec.review):
        raise Rejected("Aktion nicht verfügbar oder Berechtigung fehlt.")
    return spec


def group_delta(command, defaults):
    previous = set(defaults.get("target_ids", []))
    selected = set(target_changes(command.fields, defaults))
    level = command.fields.get("object_level", defaults.get("object_level"))
    switched = level != defaults.get("object_level")
    added = selected if switched else selected - previous
    removed = previous if switched else previous - selected
    contexts = available_object_contexts(level, added)
    if len(contexts) != len(added):
        raise Rejected("Mindestens ein neues Objekt ist für diese Prüfebene nicht verfügbar.")
    return {
        "Prüfebene": level,
        "Bisher": len(previous),
        "Danach": len(selected),
        "Entfernte ERP-IDs": sorted(removed),
        "Hinzufügen": [
            {"ERP-ID": row.object_erp_id, "Nummer": row.object_id_num, "Adresse": row.address}
            for row in sorted(contexts, key=lambda x: x.object_erp_id)
        ],
    }


def proposal(command, data, upload):
    info, defaults, stamp = data[:3]
    if "Beauftragung" in info:
        if not info["Beauftragung"]["Aufträge aktiviert"]:
            raise Rejected("Für diese Prüfgruppe sind Mängelaufträge deaktiviert.")
        if info["Beauftragung"]["Vorhandene Verknüpfungen"]:
            raise Rejected("Für diesen Mangel wurde bereits ein Auftrag angelegt.")
        job = data[3].job
        if not (
            job.playground_id
            or job.building_erp_id
            or job.use_unit_erp_id
            or command.fields.get("building_id")
        ):
            raise Rejected("Bitte ein Gebäude aus dem Bearbeitungsstand auswählen.")
    if "Sammelanlage" in info and not info["Sammelanlage"]["Neue Prüfpläne"]:
        raise Rejected("Keine neuen Prüfpläne anlegbar. Bitte die Hinweise mit inspection_view prüfen.")
    if "Neuerstellung" in info:
        if not info["Neuerstellung"]["job_count"]:
            raise Rejected("Es sind keine offenen Spielplatzprüfungen vorhanden.")
        if info["Neuerstellung"]["errors"]:
            raise Rejected("Vor der Neuerstellung bitte die Fehler in der Vorschau beheben.")
    preview = {
        "Aktion": ACTIONS[command.action].title,
        "Ziel": info,
        "Eingaben": command.fields,
        "Bisherige Werte": {k: defaults[k] for k in command.fields if k in defaults},
    }
    if command.action.endswith("_create"):
        preview["Vorgaben"] = {k: v for k, v in defaults.items() if k not in command.fields}
    if command.action in {"group_create", "group_edit", "group_reset"}:
        preview["Objekte"] = group_delta(command, defaults)
    if upload:
        preview["Datei"] = {
            "Name": upload[0],
            "Bytes": len(upload[1]),
            "SHA256": hashlib.sha256(upload[1]).hexdigest(),
        }
    return preview, digest([stamp, preview])


class Inspections:
    def __init__(self, app, identity, *, allow_apply=False):
        self.app = app
        self.identity = identity
        self.allow_apply = allow_apply
        self.session = Session()

    def run(self, method, payload):
        with self.app.app_context():
            g.isolated_inspection_storage = True
            actor = account(self.identity)
            manage = actor.is_admin or actor.can_manage_safety_inspections
            owner = (self.identity.tenant_id, self.identity.user_id, actor.id, manage)
            if method == "catalog" and not payload:
                return self.session.deliver(
                    owner,
                    {
                        "Verwendung": GUIDE,
                        "Aktionen": {
                            key: {**spec.describe(), "Pflichtfelder": REQUIRED.get(key, "").split()}
                            for key, spec in ACTIONS.items()
                            if manage or spec.review
                        },
                    },
                )
            if method == "page":
                page = Page.model_validate(payload)
                return self.session.page(owner, page.result_id, page.offset)
            if method == "upload" and manage:
                return self.session.upload(owner, Upload.model_validate(payload))
            if method == "decide":
                return self.decide(actor, owner, Approval.model_validate(payload))
            if method not in {"view", "card"}:
                raise Rejected("Unzulässige Aktion.")
            command = Command.model_validate(payload)
            spec = authorize(actor, command.action)
            if command.fields_upload:
                if command.fields:
                    raise Rejected("Bitte nur eine Quelle für die Felder verwenden.")
                _, raw = self.session.get(owner, "upload", command.fields_upload)
                command = Command.model_validate({**command.model_dump(), "fields": json.loads(raw)})
            upload = self.session.get(owner, "upload", command.file_upload) if command.file_upload else None
            check_fields(command, upload)
            if method == "view" and spec.mode == "lookup":
                return self.session.deliver(owner, choices())
            data = state(command)
            if method == "view":
                if spec.mode == "write":
                    result = {**spec.describe(), "Ziel": data[0], "Stand": data[1]}
                else:
                    require_fields(command, upload)
                    result = dispatch(command, actor, data, upload)
                return self.session.deliver(owner, result)
            if spec.mode != "write":
                raise Rejected("Bitte inspection_view für diese Abfrage verwenden.")
            require_fields(command, upload)
            preview, stamp = proposal(command, data, upload)
            label = ", ".join(f"{key}={value}" for key, value in command.ids.items())
            excerpt = json.dumps(command.fields, ensure_ascii=False, sort_keys=True)
            if len(excerpt) > 225:
                excerpt = excerpt[:222] + "…"
            confirmation = f"{spec.title} {label} {excerpt} [{stamp[:12]}]"
            pending = Pending(command, upload, stamp, confirmation)
            size = len(command.model_dump_json().encode()) + (len(upload[1]) if upload else 0)
            display = self.session.deliver(
                owner,
                {
                    "Vorschau": preview,
                    "Noch nicht ausgeführt": True,
                    "Gültig in Sekunden": TTL,
                    "Testlauf": not self.allow_apply,
                },
            )
            return {
                "display": display,
                "control": {
                    "preview_id": self.session.put(owner, "pending", pending, size),
                    "confirmation": confirmation,
                    "test_only": not self.allow_apply,
                    "expires_at": int(time.time()) + TTL,
                },
            }

    def decide(self, actor, owner, approval):
        pending = self.session.get(owner, "pending", approval.preview_id, take=True)
        if approval.confirmation != pending.confirmation or approval.test_only != (not self.allow_apply):
            raise Rejected("Die Bestätigung passt nicht zur Vorschau.")
        if approval.decision == "cancel":
            return {"Status": "Abgebrochen", "Speicherung": False}
        command = pending.command
        authorize(actor, command.action)
        data = state(command, lock=self.allow_apply)
        _, stamp = proposal(command, data, pending.upload)
        if stamp != pending.stamp:
            raise Rejected("Zwischenzeitliche Änderung erkannt. Bitte eine neue Vorschau erstellen.")
        if not self.allow_apply:
            return {"Status": "Test erfolgreich", "Speicherung": False, "Testlauf": True}
        return dispatch(command, actor, data, pending.upload, approval.preview_id)
