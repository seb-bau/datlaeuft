import hashlib
import json
import secrets
import time
from dataclasses import dataclass

from flask import g

from app.auth import can_review_safety_inspections
from app.extensions import db
from app.models import AppSetting, User
from app.safety_inspection_service import available_object_contexts

from ..core.contract import Approval, Batch, Command, Page, Upload
from .actions import ACTIONS, GUIDE
from .forms import REQUIRED, check_fields, require_fields, target_changes
from .session import CAPACITY, TTL, Session
from .state import InventoryUpdate, Rejected, choices, digest, state
from .web import batch_transaction, dispatch


@dataclass(frozen=True)
class Change:
    command: Command
    upload: tuple | None
    stamp: str

    @property
    def equipment_site_id(self):
        if self.command.action in {"equipment_create", "equipment_edit"}:
            return self.command.ids["playground_id"]
        return None


@dataclass(frozen=True)
class Pending:
    changes: tuple[Change, ...]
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
    if command.action in {"equipment_create", "equipment_edit"}:
        activating = command.fields.get("status") == "active" and defaults.get("status") != "active"
        if not activating and not str(command.fields.get("change_reason", "")).strip():
            raise Rejected("Bitte einen Grund für die Bestandsänderung angeben.")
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
    return preview, digest([command.action, command.ids, stamp, preview])


class Inspections:
    def __init__(self, app, identity, *, allow_apply=False):
        self.app = app
        self.identity = identity
        self.allow_apply = allow_apply
        self.session = Session()

    def owner(self, actor):
        manage = actor.is_admin or actor.can_manage_safety_inspections
        return self.identity.tenant_id, self.identity.user_id, actor.id, manage

    def run(self, method, payload):
        with self.app.app_context():
            g.isolated_inspection_storage = True
            actor = account(self.identity)
            owner = self.owner(actor)
            manage = owner[-1]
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
            if method == "card":
                commands = (
                    Batch.model_validate(payload).commands
                    if "commands" in payload
                    else [Command.model_validate(payload)]
                )
                return self.card(actor, owner, commands)
            if method != "view":
                raise Rejected("Unzulässige Aktion.")
            spec, command, upload = self.resolve(actor, owner, Command.model_validate(payload))
            if spec.mode == "lookup":
                return self.session.deliver(owner, choices())
            data = state(command)
            if spec.mode == "write":
                result = {**spec.describe(), "Ziel": data[0], "Stand": data[1]}
            else:
                require_fields(command, upload)
                result = dispatch(command, actor, data, upload)
            return self.session.deliver(owner, result)

    def resolve(self, actor, owner, command):
        spec = authorize(actor, command.action)
        if command.fields_upload:
            if command.fields:
                raise Rejected("Bitte nur eine Quelle für die Felder verwenden.")
            _, raw = self.session.get(owner, "upload", command.fields_upload)
            command = Command.model_validate({**command.model_dump(), "fields": json.loads(raw)})
        upload = self.session.get(owner, "upload", command.file_upload) if command.file_upload else None
        check_fields(command, upload)
        return spec, command, upload

    def card(self, actor, owner, commands):
        previews = []
        changes = []
        stamps = set()
        size = 0
        for command in commands:
            spec, command, upload = self.resolve(actor, owner, command)
            if spec.mode != "write":
                raise Rejected("Bitte inspection_view für diese Abfrage verwenden.")
            require_fields(command, upload)
            size += len(command.model_dump_json().encode()) + (len(upload[1]) if upload else 0)
            if size > CAPACITY:
                raise Rejected("Die Änderungen sind zu groß für den Zwischenspeicher.")
            preview, stamp = proposal(command, state(command), upload)
            if stamp in stamps:
                raise Rejected("Eine Änderung kommt in der Liste mehrfach vor.")
            stamps.add(stamp)
            previews.append(preview)
            changes.append(Change(command, upload, stamp))

        pending = Pending(tuple(changes), secrets.token_urlsafe(32))
        display = self.session.deliver(
            owner,
            {
                "Vorschau": previews[0] if len(previews) == 1 else previews,
                "Noch nicht ausgeführt": True,
                "Gültig in Sekunden": TTL,
                "Testlauf": not self.allow_apply,
            },
        )
        return {
            "display": display,
            "control": {
                "preview_id": self.session.put(owner, "pending", pending, size),
                "confirmation": pending.confirmation,
                "count": len(changes),
                "test_only": not self.allow_apply,
                "expires_at": int(time.time()) + TTL,
            },
        }

    def recheck(self, actor, change, *, inventory_update=None):
        authorize(actor, change.command.action)
        data = state(change.command, lock=self.allow_apply, inventory_update=inventory_update)
        _, stamp = proposal(change.command, data, change.upload)
        if stamp != change.stamp:
            raise Rejected("Zwischenzeitliche Änderung erkannt. Bitte eine neue Vorschau erstellen.")
        return data

    def decide(self, actor, owner, approval):
        pending = self.session.get(owner, "pending", approval.preview_id, take=True)
        if approval.confirmation != pending.confirmation or approval.test_only != (not self.allow_apply):
            raise Rejected("Die Bestätigung passt nicht zur Vorschau.")
        if approval.decision == "cancel":
            return {"Status": "Abgebrochen", "Speicherung": False}
        if not self.allow_apply:
            for change in pending.changes:
                self.recheck(actor, change)
            return {"Status": "Test erfolgreich", "Speicherung": False, "Testlauf": True}
        if len(pending.changes) == 1:
            change = pending.changes[0]
            data = self.recheck(actor, change)
            return dispatch(change.command, actor, data, change.upload, approval.preview_id)
        try:
            return self.apply_batch(owner, pending.changes, approval.preview_id)
        except Rejected as exc:
            return {
                "Status": "Sammeländerung abgebrochen. Keine Datenbankänderung gespeichert.",
                "Speicherung": False,
                "Meldungen": [str(exc)],
            }

    def apply_batch(self, owner, changes, operation):
        with batch_transaction():
            actor = account(self.identity)
            if self.owner(actor) != owner:
                raise Rejected("Die Berechtigung hat sich geändert.")
            last_equipment_change = {}
            for change in changes:
                self.recheck(actor, change)
                if change.equipment_site_id is not None:
                    last_equipment_change[change.equipment_site_id] = change
            inventory = {}
            for index, change in enumerate(changes, 1):
                db.session.expire_all()
                site_id = change.equipment_site_id
                previous = inventory.get(site_id)
                try:
                    data = self.recheck(actor, change, inventory_update=previous)
                    result = dispatch(change.command, actor, data, change.upload, operation)
                    if result["Status"] != "Bestätigt" or not result["Speicherung"]:
                        raise Rejected("Die Änderung wurde nicht bestätigt.")
                    if site_id is not None and last_equipment_change[site_id] is not change:
                        inventory[site_id] = InventoryUpdate.after_write(data[4]["playground_id"], previous)
                except Rejected as exc:
                    raise Rejected(f"Änderung {index} von {len(changes)}. {exc}") from exc
        return {"Status": "Bestätigt", "Speicherung": True, "Anzahl": len(changes), "Vorgang": operation}
