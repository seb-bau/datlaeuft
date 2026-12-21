import json
import math
from io import BytesIO
from uuid import uuid4

from flask import current_app
from itsdangerous import URLSafeTimedSerializer
from werkzeug.datastructures import MultiDict

from app.playground_bulk import bulk_form, bulk_signer
from app.playground_geocoding import playground_coordinate_token
from app.safety_inspection_template_transfer import normalize_template_rows

from .actions import ACTIONS
from .state import Rejected, ids

CHECKS = {
    "active",
    "automatic_archive",
    "archive_original_photos",
    "due_at_period_start",
    "corrective_orders_enabled",
    "include_open_jobs",
    "requires_visual_inspection",
    "requires_operational_inspection",
    "requires_annual_inspection",
    "remove_icon",
    "requires_duration",
}
LISTS = {
    "target_ids",
    "add_targets",
    "remove_targets",
    "equipment_types",
    "template_ids",
    "profiles_visual",
    "profiles_operational",
    "profiles_annual",
    "playground_ids",
}
REQUIRED = {
    "template_create": "name category_id",
    "category_create": "name",
    "template_bulk": "template_ids",
    "template_category": "category_id",
    "template_not_present": "allow_not_present",
    "surcharge_save": "target minutes",
    "surcharge_delete": "target",
    "group_create": "name object_level target_ids template_id schedule_id",
    "schedule_create": "name",
    "job_assign": "user_id",
    "job_cancel": "reason",
    "defect_dismiss": "reason",
    "playground_assign": "scope inspector_id",
    "playground_rebuild": "reason",
    "playgrounds_rebuild": "reason",
    "playground_create": "name economic_unit_erp_id",
    "type_create": "name",
    "equipment_create": "identifier name equipment_type_id change_reason",
    "equipment_edit": "change_reason",
    "play_plan_bulk": "scope plans",
    "play_plan_create": "name inspection_kind template_id schedule_id",
    "block_create": "placement position_index inspection_kind template_id target",
    "candidates": "object_level",
}


def check_fields(command, upload):
    key, values = command.action, command.fields
    spec = ACTIONS[key]
    if set(command.ids) != set(spec.ids.split()) or set(values) - set(spec.fields.split()):
        raise Rejected("Die IDs oder Feldnamen passen nicht zur Aktion. Bitte inspection_actions prüfen.")
    if upload and (not spec.file or values.get("remove_icon")):
        raise Rejected("Diese Aktion akzeptiert keine Datei oder das Symbol soll entfernt werden.")
    for field, value in values.items():
        if field in CHECKS:
            if type(value) is not bool:
                raise Rejected("Schalter müssen als true oder false angegeben werden.")
        elif field in LISTS or field == "group_id" and key == "report":
            ids(value)
        elif field in ("minutes", "target") and key.startswith("surcharge_"):
            if not isinstance(value, list) or not value or any(type(v) not in (str, int) for v in value):
                raise Rejected("Ziele und Minuten als Listen angeben.")
        elif field in {"minutes_by_template", "plan", "plans"}:
            if not isinstance(value, dict):
                raise Rejected("Bitte ein Objekt mit benannten Werten angeben.")
        elif field == "items":
            if not isinstance(value, list) or any(not isinstance(row, dict) for row in value):
                raise Rejected("Bitte die vollständige Liste der Prüfpunkte angeben.")
        elif field.endswith("_id") and value != "":
            ids([value])
        elif type(value) not in (str, int, float) or isinstance(value, float) and not math.isfinite(value):
            raise Rejected("Ungültiger Feldwert.")
        if field in {"latitude", "longitude"} and value != "":
            try:
                limit = 90 if field == "latitude" else 180
                if not -limit <= float(value) <= limit:
                    raise ValueError
            except ValueError:
                raise Rejected("Ungültige Koordinate.") from None


def require_fields(command, upload):
    key, fields = command.action, command.fields
    if any(fields.get(k) in (None, "", []) for k in REQUIRED.get(key, "").split()):
        raise Rejected("Pflichtangaben fehlen. Bitte die Aktion im Katalog prüfen.")
    if ACTIONS[key].file == "file" and not upload:
        raise Rejected("Bitte die Datei mit inspection_upload bereitstellen.")
    if key == "playground_assign" and (
        fields["scope"] not in ("selected", "all")
        or (fields["scope"] == "selected") != bool(fields.get("playground_ids"))
    ):
        raise Rejected("Bitte eine Auswahl oder ausdrücklich alle Spielplätze angeben.")
    if key == "template_bulk":
        if not set(fields.get("minutes_by_template", {})).issubset({str(x) for x in fields["template_ids"]}):
            raise Rejected("Individuelle Minuten müssen zur Auswahl gehören.")
        if any(type(n) not in (str, int) for n in fields.get("minutes_by_template", {}).values()):
            raise Rejected("Bitte Minuten als Zahl angeben.")
    if key == "template_edit" and "items" in fields:
        try:
            fields["items"] = normalize_template_rows(fields["items"])
        except ValueError as exc:
            raise Rejected(str(exc)) from None
    if key == "template_export" and fields.get("file_format", "xlsx") not in {"xlsx", "csv"}:
        raise Rejected("Als Dateiformat csv oder xlsx angeben.")


def target_changes(values, defaults):
    level = values.get("object_level", defaults.get("object_level"))
    if level not in {"building", "economic_unit", "use_unit"}:
        raise Rejected("Unbekannte Prüfebene.")
    if level != defaults.get("object_level") and "target_ids" not in values:
        raise Rejected("Ein Wechsel der Prüfebene erfordert eine vollständige neue Objektliste.")
    previous = set(defaults.get("target_ids", []))
    if "target_ids" in values:
        if {"add_targets", "remove_targets"} & values.keys():
            raise Rejected("Objektliste ersetzen oder gezielt ändern.")
        return sorted(values["target_ids"])
    add = set(values.get("add_targets", []))
    remove = set(values.get("remove_targets", []))
    if add & remove or add & previous or not remove <= previous:
        raise Rejected("Objekte sind bereits zugeordnet oder nicht in der Gruppe. Bitte Auswahl prüfen.")
    return sorted(previous - remove | add)


def form_data(command, data, actor_id, upload=None):
    _, defaults, _, item, snapshot = data
    key = command.action
    spec = ACTIONS[key]
    values = {**defaults, **command.fields}
    params = dict(command.ids)
    if key == "category_edit":
        values["category_id"] = params.pop("category_id")
    if key in {"group_create", "group_edit", "group_reset"}:
        selected = target_changes(command.fields, defaults)
        level = values["object_level"]
        for field in ("target_ids", "remove_targets", "add_targets"):
            values.pop(field, None)
        values.update(
            targets_json=json.dumps(
                {"level": level, "ids": selected, "cleared": level != defaults.get("object_level")}
            ),
            target_version=snapshot.get("target_version", ""),
            action="reset_unprocessed" if key == "group_reset" else "save",
        )
    if key == "template_edit":
        values["version_id"] = params.pop("version_id")
        values["items_json"] = json.dumps(values.pop("items"), ensure_ascii=False)
        values["initial_allow_not_present"] = defaults["allow_not_present"]
    if key == "template_bulk":
        for ident, minutes in values.pop("minutes_by_template", {}).items():
            values["time_allowance_minutes_" + ident] = minutes
    if key == "template_export":
        params["file_format"] = values.pop("file_format", "xlsx")
        template = item.template
        values.setdefault(
            "plan",
            {
                name: getattr(template, name)
                for name in (
                    "name",
                    "description",
                    "legal_reference",
                    "active",
                    "allow_not_present",
                    "require_not_present_note",
                )
            },
        )
        values.setdefault("items", snapshot["items"])
        return params, {"json": values}
    if key.startswith("surcharge_"):
        values["action"] = "preview" if key == "surcharge_import" else key.split("_")[1]
    if key in {"playground_edit", "playground_coordinates", "equipment_edit", "block_edit", "block_remove"}:
        values["revision"] = item.revision
    if key == "playground_edit":
        values["coordinate_token"] = playground_coordinate_token(item)
    if key == "block_remove":
        values["action"] = "remove"
    if key == "play_plan_bulk":
        values = bulk_form(values)
        values["action"] = "save"
        values["preview_token"] = bulk_signer().dumps(
            {"actor": actor_id, "fingerprint": snapshot["bulk"]}
        )
    if key in {"playground_rebuild", "playgrounds_rebuild"}:
        signer = URLSafeTimedSerializer(current_app.secret_key, salt="playground-inspection-rebuild")
        values["preview_token"] = signer.dumps(
            {
                "playground_id": params.get("playground_id"),
                "actor_id": actor_id,
                "fingerprint": snapshot["rebuild"],
                "operation_id": uuid4().hex,
            }
        )
        values["confirmed"] = "yes"
    if key == "report":
        values["export"] = "xlsx"
    form = MultiDict()
    for name, value in values.items():
        if type(value) is bool:
            if key in {"template_bulk", "equipment_create", "equipment_edit"}:
                form.add(name, "yes" if value else "no")
            elif value:
                form.add(name, "1" if name == "corrective_orders_enabled" else "yes")
        elif value is not None:
            for entry in value if isinstance(value, list) else [value]:
                form.add(name, str(entry))
    if upload:
        form.add(spec.file, (BytesIO(upload[1]), upload[0]))
    return params, {"query_string" if spec.mode == "get" else "data": form}
