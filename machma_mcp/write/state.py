import hashlib
import json
from dataclasses import dataclass
from datetime import date

from app import models
from app.extensions import db
from app.playground_bulk import bulk_preview
from app.playground_rebuild import rebuild_preview
from app.playground_service import INSPECTION_KINDS, inspection_labels
from app.safety_inspection_group_objects import target_version
from app.safety_inspection_service import available_safety_inspectors, require_safety_inspector
from app.safety_inspection_template_transfer import template_item_rows

from .actions import ACTIONS


class Rejected(ValueError):
    pass


@dataclass(frozen=True)
class InventoryUpdate:
    original: dict
    expected: dict

    @classmethod
    def after_write(cls, before, previous):
        site = models.Playground
        revision, updated_at = db.session.execute(
            db.select(site.revision, site.updated_at).where(site.id == before["id"]).with_for_update()
        ).one()
        if revision == before["revision"] and updated_at == before["updated_at"]:
            return previous
        if revision != before["revision"] + 1:
            raise Rejected("Unerwartete Änderung am Spielplatz. Bitte eine neue Vorschau erstellen.")
        expected = {**before, "revision": revision, "updated_at": updated_at}
        return cls(previous.original if previous else before, expected)


MODELS = {
    "template_id": models.SafetyInspectionTemplate,
    "version_id": models.SafetyInspectionTemplateVersion,
    "category_id": models.SafetyInspectionCategory,
    "schedule_id": models.SafetyInspectionSchedule,
    "group_id": models.SafetyInspectionGroup,
    "job_id": models.SafetyInspectionJob,
    "protocol_id": models.SafetyInspectionProtocol,
    "defect_id": models.SafetyInspectionDefect,
    "playground_id": models.Playground,
    "equipment_id": models.PlaygroundEquipment,
    "block_id": models.PlaygroundInspectionBlock,
    "type_id": models.PlaygroundEquipmentType,
    "plan_id": models.SafetyInspectionGroup,
}


def digest(value):
    encoded = json.dumps(value, sort_keys=True, default=str, allow_nan=False).encode()
    return hashlib.sha256(encoded).hexdigest()


def record(item):
    return {col.key: getattr(item, col.key) for col in db.inspect(item).mapper.column_attrs}


def plain(value):
    return value.isoformat() if isinstance(value, date) else value


def ids(values):
    if not isinstance(values, list) or any(type(i) is not int or not 1 <= i < 2**31 for i in values):
        raise Rejected("Bitte eine Liste gültiger numerischer IDs angeben.")
    if len(set(values)) != len(values):
        raise Rejected("Eine ID kommt mehrfach vor.")
    return values


def data_set(query, lock):
    return (query.with_for_update() if lock else query).all()


def commission_context(defect, values, lock):
    job = defect.job
    group = job.group
    result = {
        "Prüfgruppe": group.name,
        "Aufträge aktiviert": group.corrective_orders_enabled,
        "Auftragsart (ERP-ID)": group.corrective_commission_type_erp_id,
        "Gewerk-ID": group.corrective_craft_activity_id,
        "Leistungsposition-ID": group.corrective_task_template_id,
        "Vorhandene Verknüpfungen": len(defect.commission_links),
    }
    if job.building_erp_id is not None or job.use_unit_erp_id is not None:
        if values.get("building_id"):
            raise Rejected("Für diesen Prüfauftrag ist das Objekt fest vorgegeben.")
        result["Gebäude (ERP-ID)"] = job.building_erp_id
        result["Nutzungseinheit (ERP-ID)"] = job.use_unit_erp_id
    elif job.economic_unit_erp_id is not None:
        model = models.WowiBuilding
        query = model.query.filter_by(economic_unit_erp_id=job.economic_unit_erp_id, active=True)
        if values.get("building_id"):
            query = query.filter_by(id=values["building_id"])
        buildings = data_set(query.order_by(model.id), lock)
        if values.get("building_id") and not buildings:
            raise Rejected("Das gewählte Gebäude gehört nicht zur Wirtschaftseinheit der Prüfung.")
        result["Gebäude"] = [
            {"building_id": row.id, "Nummer": row.id_num, "Adresse": row.address} for row in buildings
        ]
    return result


def state(command, lock=False, *, inventory_update=None):
    key = command.action
    spec = ACTIONS[key]
    values = command.fields
    objects = {}
    for arg in spec.ids.split():
        obj = db.session.get(MODELS[arg], command.ids[arg], with_for_update=lock, populate_existing=True)
        if obj is None:
            raise Rejected("Das gewählte Objekt ist nicht mehr verfügbar.")
        objects[arg] = obj
    for child, parent in (
        ("version_id", "template_id"),
        ("protocol_id", "job_id"),
        ("equipment_id", "playground_id"),
        ("plan_id", "playground_id"),
    ):
        if child in objects and getattr(objects[child], parent) != command.ids[parent]:
            raise Rejected("Die angegebenen Objekte gehören nicht zusammen.")
    item = list(objects.values())[-1] if objects else None
    if key in {"template_edit", "template_publish", "template_import"} and item.status != "draft":
        raise Rejected("Für diese Aktion ist eine Entwurfsfassung erforderlich.")
    if "group_id" in objects and item.playground_id is not None:
        raise Rejected("Für einen Spielplatz bitte die Spielplatzaktionen verwenden.")
    if key in {"group_edit", "group_reset"} and item.selection_mode != "fixed":
        raise Rejected("Diese Gruppe muss zuerst auf feste Objekte umgestellt werden.")

    snapshot = {name: record(obj) for name, obj in objects.items()}
    info = {}
    defaults = {}
    for name, obj in objects.items():
        info[name] = {
            field: plain(getattr(obj, field))
            for field in ("id", "name", "version_number", "status", "object_address", "item_title", "address")
            if hasattr(obj, field)
        }
    if key in {
        "template_edit",
        "template_time",
        "template_not_present",
        "template_category",
        "group_edit",
        "group_reset",
        "schedule_edit",
        "category_edit",
        "equipment_edit",
        "playground_edit",
        "play_plan_edit",
        "type_edit",
        "block_edit",
    }:
        source = objects.get("template_id", item)
        for field in spec.fields.split():
            if field in db.inspect(source).mapper.column_attrs:
                defaults[field] = plain(getattr(source, field))
    if key in {"template_edit", "template_not_present"}:
        defaults["allow_not_present"] = objects["template_id"].not_present_mode
    if "version_id" in objects:
        snapshot["items"] = template_item_rows(item)
        if key == "template_edit":
            defaults.update(items=snapshot["items"], change_note=item.change_note)
    if key in {"template_delete", "template_revision"}:
        info["Versionen"] = sorted((v.id, v.version_number, v.status) for v in item.versions)
    if key.startswith("surcharge_"):
        info["Zuschläge"] = sorted(
            (f"{row.object_type}:{row.object_erp_id}", row.minutes) for row in item.time_surcharges
        )
    if key in {"group_edit", "group_reset"}:
        defaults["corrective_orders_enabled"] = item.corrective_orders_enabled
        defaults["target_ids"] = sorted(t.object_erp_id for t in item.targets)
    if key in {"group_edit", "group_reset", "group_delete", "group_generate"}:
        snapshot["target_version"] = target_version(item)
        info["Anzahl Prüfobjekte"] = len(item.targets)
    if key in {"group_reset", "group_delete", "group_generate"}:
        jobs = models.SafetyInspectionJob
        rows = data_set(
            db.session.query(jobs.id, jobs.status, jobs.updated_at)
            .filter(jobs.group_id == item.id)
            .order_by(jobs.id),
            lock,
        )
        snapshot["jobs"] = [tuple(row) for row in rows]
        info["Prüfaufträge der Gruppe"] = len(rows)
        if key in {"group_reset", "group_delete"}:
            statuses = {"planned", "missed"} if key == "group_delete" else {"planned"}
            info["Zu prüfen auf Löschbarkeit (Auftrags-IDs)"] = [
                row.id for row in rows if row.status in statuses
            ]
    if "defect_id" in objects:
        info["Mangel"] = {
            "Prüfauftrag": item.job_id,
            "Ort": item.job.object_address,
            "Prüfpunkt": item.result.display_title,
            "Feststellung": item.description,
            "Dringlichkeit": item.severity,
        }
        if key == "defect_commission":
            info["Beauftragung"] = commission_context(item, values, lock)
    if key in {"group_create", "play_plan_create"}:
        defaults.update(first_period_start=date.today().isoformat(), active=True, automatic_archive=True)
    if key in {"schedule_create", "playground_create", "type_create"}:
        defaults["active"] = True
    if key == "schedule_create":
        defaults.update(
            frequency="monthly",
            interval_value=1,
            generation_mode="previous_month_day",
            generation_day_of_month=1,
            generation_lead_days=7,
            warning_days=7,
            grace_days=0,
            due_start_offset_days=0,
            due_end_offset_days=0,
        )
    if key == "type_edit":
        for kind in INSPECTION_KINDS:
            defaults["profiles_" + kind] = sorted(
                p.template_id for p in item.profiles if p.inspection_kind == kind
            )
    if (
        key in {"block_create", "block_edit", "block_remove"}
        or key == "type_edit" and any(name.startswith(("profiles_", "requires_")) for name in values)
        or key == "play_plan_edit" and "template_id" in values
        or key == "template_publish" and objects["template_id"].usage == "component"
        or key in {"template_not_present", "template_edit", "template_bulk"} and "allow_not_present" in values
    ):
        info["Spielplatzprüfungen"] = (
            "Geänderte Prüfvorgaben werden in unbearbeitete Aufträge übernommen. "
            "Begonnene und mobil vorbereitete Aufträge behalten ihren Umfang und erhalten einen Hinweis."
        )
    if key == "inspection_labels":
        defaults.update(inspection_labels())
    if key in {"block_edit", "block_remove"}:
        info["Gerätetypen"] = sorted(t.id for t in item.equipment_types)
        if key == "block_edit":
            defaults.update(
                target="all" if item.all_types else "selected", equipment_types=info["Gerätetypen"]
            )
    if key == "template_bulk" and "template_ids" in values:
        selected = ids(values["template_ids"])
        cls = models.SafetyInspectionTemplate
        templates = data_set(cls.query.filter(cls.id.in_(selected)).order_by(cls.id), lock)
        if not selected or len(templates) != len(selected):
            raise Rejected("Bitte gültige Prüfdetailpläne auswählen.")
        snapshot["plans"] = [record(row) for row in templates]
        info["Auswahl"] = {str(row.id): row.name for row in templates}
    if key == "play_plan_bulk" and values:
        try:
            preview = bulk_preview(values, lock=lock)
        except ValueError as exc:
            raise Rejected(str(exc)) from exc
        snapshot["bulk"] = preview["fingerprint"]
        info["Sammelanlage"] = {
            "Neue Prüfpläne": preview["ready"],
            "Sofort erzeugte Aufträge": preview["jobs"],
            "Vorhanden oder deaktiviert": preview["skipped"],
            "Blockiert": preview["blocked"],
            "Vorgaben": [
                {
                    "Prüfart": item["kind"],
                    "Platzbaustein": item["template"],
                    "Zeitplan": item["schedule"],
                    "Erste Prüfperiode ab": item["start"],
                    "Automatisch archivieren": item["archive"],
                    "Prüffrist am Periodenbeginn": item["due_start"],
                }
                for item in preview["summaries"]
            ],
            "Je Spielplatz und Prüfart": [
                {
                    "Spielplatz": f"{row['site']} (Nr. {row['site_id']})",
                    "Prüfart": row["kind"],
                    "Prüfplan": row["name"],
                    "Ergebnis": row["status"],
                    "Prüfer": row.get("inspector"),
                    "Aufträge": row["jobs"],
                    "Hinweise": row["errors"],
                }
                for row in preview["rows"]
            ],
        }
    if key in {"playgrounds_rebuild", "playground_rebuild"}:
        preview = rebuild_preview(command.ids.get("playground_id"), locking=lock)
        info["Neuerstellung"] = {k: v for k, v in preview.items() if k not in {"batches", "fingerprint"}}
        snapshot["rebuild"] = preview["fingerprint"]
    if key in {"playground_generate", "playground_assign"}:
        cls = models.SafetyInspectionGroup
        plans = cls.query.filter(cls.playground_id.isnot(None))
        if key == "playground_generate":
            plans = plans.filter_by(playground_id=item.id)
        elif values.get("scope") != "all":
            plans = plans.filter(cls.playground_id.in_(ids(values.get("playground_ids", []))))
        if values.get("inspection_kind", "all") != "all":
            plans = plans.filter_by(inspection_kind=values["inspection_kind"])
        selected = data_set(plans.order_by(cls.id), lock)
        snapshot["plans"] = [record(row) for row in selected]
        info["Betroffene Pläne"] = len(selected)
        if key == "playground_assign":
            info["Pläne je Spielplatz"] = [
                {"Spielplatz-ID": row.playground_id, "Plan-ID": row.id, "Name": row.name} for row in selected
            ]
            if values.get("include_open_jobs"):
                jobs = models.SafetyInspectionJob
                query = db.session.query(jobs.id, jobs.status, jobs.assigned_user_id, jobs.updated_at).filter(
                    jobs.group_id.in_([plan.id for plan in selected]),
                    jobs.status.in_(("planned", "in_progress")),
                    jobs.replacement_job_id.is_(None),
                )
                rows = data_set(query.order_by(jobs.id), lock)
                snapshot["jobs"] = [tuple(row) for row in rows]
                info["Offene Aufträge (begonnene bleiben erhalten)"] = [row.id for row in rows]
    if key == "protocol_create":
        info["Vorhandene Protokolle"] = sorted(p.id for p in item.protocols)
    if key in {
        "job_assign",
        "playground_assign",
        "group_create",
        "group_edit",
        "group_reset",
        "play_plan_create",
        "play_plan_edit",
    }:
        for field in ("inspector_id", "user_id", "fallback_user_id"):
            if values.get(field) not in (None, ""):
                try:
                    user = require_safety_inspector(values[field])
                except ValueError as exc:
                    raise Rejected(str(exc)) from exc
                info["Prüfer"] = user.display_name
    compared = snapshot
    if inventory_update is not None:
        if snapshot["playground_id"] != inventory_update.expected:
            raise Rejected("Zwischenzeitliche Änderung erkannt. Bitte eine neue Vorschau erstellen.")
        compared = {**snapshot, "playground_id": inventory_update.original}
    stamp = digest([compared, defaults, info])
    return info, defaults, stamp, item, snapshot


def choices():
    def options(model, field, *where, identifier="id"):
        statement = db.select(getattr(model, identifier), getattr(model, field)).where(*where)
        return [{"id": key, "Name": label} for key, label in db.session.execute(statement.order_by(field))]

    block = models.PlaygroundInspectionBlock
    return {
        "Handwerker": [
            {"id": user.id, "Name": user.display_name} for user in available_safety_inspectors()
        ],
        "Abteilungen": options(models.WowiDepartment, "name", models.WowiDepartment.active.is_(True)),
        "Gewerke": options(
            models.CraftActivity,
            "name",
            models.CraftActivity.active.is_(True),
            models.CraftActivity.app_enabled.is_(True),
        ),
        "Leistungspositionen": options(
            models.TimeTaskTemplate,
            "title",
            models.TimeTaskTemplate.active.is_(True),
            models.TimeTaskTemplate.erp_service_catalogue_id.isnot(None),
        ),
        "Auftragsarten": options(
            models.WowiCommissionType, "code", models.WowiCommissionType.active.is_(True), identifier="erp_id"
        ),
        "Prüfarten": inspection_labels(),
        "Zuordnungen": [
            {
                "id": b.id,
                "inspection_kind": b.inspection_kind,
                "template_id": b.template_id,
                "placement": b.placement,
                "position_index": b.position_index,
            }
            for b in block.query.all()
        ],
    }
