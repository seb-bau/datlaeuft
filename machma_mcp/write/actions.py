from dataclasses import dataclass

PLAN = "safety_inspection_admin."
JOB = "safety_inspection_jobs_admin."
PDF = "safety_inspection_protocol_admin."
SITE = "playgrounds."
VERSION = "template_id version_id"
PROTOCOL = "job_id protocol_id"
SCHEDULE = (
    "name frequency interval_value generation_mode generation_lead_days generation_day_of_month "
    "due_start_offset_days due_end_offset_days warning_days grace_days active"
)
BASE = (
    "name description template_id schedule_id department_id fallback_user_id first_period_start "
    "ends_on active automatic_archive corrective_commission_type_erp_id corrective_craft_activity_id "
    "corrective_task_template_id"
)
GROUP = BASE + " corrective_orders_enabled archive_original_photos object_level target_ids"
PATCH = GROUP + " add_targets remove_targets"
PLAY_PLAN = BASE + " due_at_period_start inspection_kind"
PLAYGROUND = (
    "name address location latitude longitude economic_unit_erp_id building_erp_id active change_reason"
)
INSPECTION_SETTINGS = "requires_visual_inspection requires_operational_inspection requires_annual_inspection"
EQUIPMENT = (
    "identifier name equipment_type_id manufacturer model serial_number location documentation_reference "
    "commissioning_reference status installed_on active_from inventory_recorded_on removed_on "
    f"{INSPECTION_SETTINGS} change_reason"
)
BLOCK = "inspection_kind placement target position_index template_id equipment_types"
KIND = f"name description active profiles_visual profiles_operational profiles_annual {INSPECTION_SETTINGS}"
BULK = (
    "template_ids category_id requires_duration time_allowance_minutes allow_not_present minutes_by_template"
)
TEMPLATE = "name description legal_reference usage allow_not_present"
TIME = "time_allowance_minutes requires_duration"


@dataclass(frozen=True)
class Action:
    title: str
    endpoint: str
    ids: str = ""
    fields: str = ""
    review: bool = False
    mode: str = "write"
    file: str = ""

    def describe(self):
        return {
            "Aktion": self.title,
            "ids": self.ids.split(),
            "fields": self.fields.split(),
            "Aufruf": "inspection_preview" if self.mode == "write" else "inspection_view",
            "Datei": self.file or None,
        }


ACTIONS = {
    "choices": Action("Auswahllisten und Bausteinzuordnungen", "", mode="lookup"),
    "category_create": Action("Kategorie anlegen", PLAN + "categories", fields="name", file="icon"),
    "category_edit": Action(
        "Kategorie bearbeiten", PLAN + "categories", "category_id", "name remove_icon", file="icon"
    ),
    "template_create": Action(
        "Prüfdetailplan oder Baustein anlegen",
        PLAN + "template_new",
        fields=TEMPLATE + " category_id " + TIME,
    ),
    "template_edit": Action(
        "Entwurf und Prüfpunkte bearbeiten",
        PLAN + "template_edit",
        VERSION,
        TEMPLATE + " active change_note items",
    ),
    "template_delete": Action(
        "Prüfdetailplan mit Versionen löschen", PLAN + "template_delete", "template_id"
    ),
    "template_revision": Action("Neue Entwurfsfassung erstellen", PLAN + "template_revision", "template_id"),
    "template_publish": Action("Entwurf veröffentlichen", PLAN + "template_publish", VERSION, "change_note"),
    "template_bulk": Action("Prüfdetailpläne gemeinsam ändern", PLAN + "template_bulk", fields=BULK),
    "template_category": Action(
        "Kategorie wechseln", PLAN + "template_category", "template_id", "category_id"
    ),
    "template_not_present": Action(
        "Vorgabe für Nicht vorhanden ändern",
        PLAN + "template_not_present",
        "template_id",
        "allow_not_present",
    ),
    "template_time": Action("Zeiterfassung ändern", PLAN + "template_time_allowance", "template_id", TIME),
    "surcharge_save": Action(
        "Zeitzuschläge speichern", PLAN + "template_time_surcharges", "template_id", "target minutes"
    ),
    "surcharge_delete": Action(
        "Zeitzuschläge entfernen", PLAN + "template_time_surcharges", "template_id", "target"
    ),
    "schedule_create": Action("Prüfzeitplan anlegen", PLAN + "schedules", fields=SCHEDULE),
    "schedule_edit": Action("Prüfzeitplan ändern", PLAN + "schedule_update", "schedule_id", SCHEDULE),
    "group_create": Action("Prüfgruppe anlegen", PLAN + "group_new", fields=GROUP),
    "group_edit": Action("Prüfgruppe oder feste Objekte ändern", PLAN + "group_edit", "group_id", PATCH),
    "group_reset": Action(
        "Gruppe speichern und unbearbeitete Prüfaufträge zurücksetzen", PLAN + "group_edit", "group_id", PATCH
    ),
    "group_delete": Action(
        "Prüfgruppe mit unbearbeiteten Prüfaufträgen löschen", PLAN + "group_delete", "group_id"
    ),
    "group_generate": Action("Fällige Prüfaufträge erzeugen", PLAN + "group_generate", "group_id"),
    "job_cancel": Action("Prüfauftrag abbrechen", JOB + "job_cancel", "job_id", "reason", review=True),
    "job_assign": Action("Prüfauftrag einem Prüfer zuweisen", JOB + "job_assign", "job_id", "user_id"),
    "defect_commission": Action(
        "Mangel beauftragen und Wowiport-Übertragung vormerken",
        JOB + "defect_commission",
        "defect_id",
        "building_id",
        review=True,
    ),
    "defect_dismiss": Action("Mangel verwerfen", JOB + "defect_dismiss", "defect_id", "reason", review=True),
    "defect_reopen": Action("Mangel wieder öffnen", JOB + "defect_reopen", "defect_id", review=True),
    "protocol_create": Action(
        "Prüfprotokoll erstellen oder korrigieren",
        PDF + "protocol_create",
        "job_id",
        "correction_reason",
        review=True,
    ),
    "protocol_archive": Action(
        "Archivierung im DMS erneut anstoßen", PDF + "protocol_archive", PROTOCOL, review=True
    ),
    "playground_create": Action("Spielplatz anlegen", SITE + "edit", fields=PLAYGROUND),
    "playground_edit": Action("Spielplatz bearbeiten", SITE + "edit", "playground_id", PLAYGROUND),
    "playground_coordinates": Action(
        "Koordinaten ermitteln, ggf. mit Geoapify", SITE + "fill_coordinates", "playground_id"
    ),
    "playground_assign": Action(
        "Prüfer für Spielplatzpläne und optional offene Aufträge ändern",
        SITE + "assign",
        fields="inspector_id scope playground_ids inspection_kind include_open_jobs reason",
    ),
    "playground_rebuild": Action(
        "Offene Prüfungen eines Spielplatzes abbrechen und neu erstellen",
        SITE + "rebuild",
        "playground_id",
        "reason",
    ),
    "playgrounds_rebuild": Action(
        "Offene Prüfungen aller Spielplätze abbrechen und neu erstellen", SITE + "rebuild", fields="reason"
    ),
    "equipment_create": Action("Gerät anlegen", SITE + "equipment_edit", "playground_id", EQUIPMENT),
    "equipment_edit": Action(
        "Gerät bearbeiten", SITE + "equipment_edit", "playground_id equipment_id", EQUIPMENT
    ),
    "inspection_labels": Action(
        "Prüfarten umbenennen", SITE + "save_inspection_labels", fields="visual operational annual"
    ),
    "block_create": Action("Prüfbaustein zuordnen", SITE + "blocks", fields=BLOCK),
    "block_edit": Action("Bausteinzuordnung ändern", SITE + "blocks", "block_id", BLOCK),
    "block_remove": Action("Bausteinzuordnung entfernen", SITE + "blocks", "block_id"),
    "type_create": Action("Gerätetyp anlegen", SITE + "types", fields=KIND),
    "type_edit": Action("Gerätetyp und Prüfbausteine ändern", SITE + "types", "type_id", KIND),
    "play_plan_bulk": Action(
        "Prüfpläne gesammelt anlegen und fällige Aufträge erzeugen",
        SITE + "bulk_plans",
        fields="scope playground_ids plans",
    ),
    "play_plan_create": Action(
        "Spielplatzplan anlegen und Prüfungen erzeugen", SITE + "plan_edit", "playground_id", PLAY_PLAN
    ),
    "play_plan_edit": Action(
        "Spielplatzplan ändern und Prüfungen erzeugen", SITE + "plan_edit", "playground_id plan_id", PLAY_PLAN
    ),
    "playground_generate": Action("Spielplatzprüfungen erzeugen", SITE + "generate", "playground_id"),
    "template_import": Action(
        "Prüfpunkte aus CSV oder Excel einlesen", PLAN + "template_import", VERSION, mode="post", file="file"
    ),
    "template_export": Action(
        "Plan als CSV oder Excel exportieren",
        PLAN + "template_export",
        VERSION,
        "file_format plan items",
        mode="post",
    ),
    "object_import": Action(
        "Prüfobjekte einlesen", PLAN + "group_import_objects", fields="object_level", mode="post", file="file"
    ),
    "surcharge_import": Action(
        "Zeitzuschläge einlesen",
        PLAN + "template_time_surcharges",
        "template_id",
        "default_minutes",
        mode="post",
        file="file",
    ),
    "object_search": Action("Objekte suchen", PLAN + "object_search", fields="q", mode="get"),
    "candidates": Action(
        "Verfügbare Prüfobjekte", PLAN + "group_candidates", fields="object_level", mode="get"
    ),
    "protocol_pdf": Action(
        "Prüfprotokoll als PDF", PDF + "protocol_document", PROTOCOL, review=True, mode="get"
    ),
    "category_icon": Action("Kategoriesymbol", PLAN + "category_icon", "category_id", mode="get"),
    "report": Action(
        "Prüfgruppenbericht als Excel",
        PLAN + "report",
        fields="period_mode group_scope start_date end_date group_id",
        review=True,
        mode="get",
    ),
}

GUIDE = {
    "Verfahren": "Zuerst inspection_view für den Bearbeitungsstand, dann inspection_preview. "
    "Nur der Nutzer entscheidet in der MachMa!-Karte. Eine Textantwort kann keine Änderung freigeben.",
    "Sammelfreigabe": "Alle Änderungen eines Auftrags zusammen als commands an inspection_preview senden. "
    "Jeder Eintrag enthält action und die passenden ids, fields und ggf. Uploads. "
    "Felder desselben Objekts in einer Aktion zusammenfassen. Acht Kategorien ergeben eine Liste mit acht "
    "category_create und eine einzige Karte. Bei Fehlern nicht in Einzelkarten aufteilen.",
    "Felder": "Nur Änderungen in fields. Schalter als true/false, Datum als JJJJ-MM-TT, optionale Werte mit leerem Text löschen.",
    "Prüfer": "Die Liste Handwerker in choices enthält alle verfügbaren aktiven Benutzer, auch ohne ERP-Handwerker-ID.",
    "Objekte": "object_level economic_unit, building oder use_unit. add_targets und remove_targets sind Listen von ERP-IDs. "
    "target_ids ersetzt die gesamte Liste. Überschneidungen sind unzulässig.",
    "Plan": "usage plan/component, allow_not_present yes/without_note/no. items ersetzt alle Zeilen einschließlich stable_key. "
    "Vorher die aktuelle Fassung abrufen. Jede Zeile hat title, row_type check/heading, description, help_text, "
    "catalog_position, required, allow_not_present, require_not_present_note, photo_required_no_defect, "
    "photo_required_not_present, photo_required_defect_info und photo_required_defect_urgent. "
    "minutes_by_template ordnet Plan-IDs individuelle Minuten zu.",
    "Zuschläge": "target als Liste von z. B. building:42, minutes als gleich lange Liste.",
    "Beauftragung": "building_id ist die lokale Gebäude-ID. Für die Objektlisten der Prüfgruppen sind dagegen ERP-IDs erforderlich.",
    "Spielplatz": "inspection_kind visual/operational/annual. scope selected mit playground_ids oder all. "
    "Beim Anlegen mit status active oder beim Wechsel zu active sind Datum, Nachweis und change_reason optional. "
    "Für andere Geräteänderungen ist change_reason erforderlich. "
    "requires_visual_inspection, requires_operational_inspection und requires_annual_inspection gelten je "
    "Gerätetyp und Gerät. false am Typ schließt die Prüfart auf allen Spielplätzen aus. "
    "profiles_* und equipment_types sind ID-Listen. target all/selected, placement before/after.",
    "Sammelanlage": "play_plan_bulk mit scope all (alle aktiven Plätze) oder selected und playground_ids. "
    "plans ist ein Objekt mit visual, operational und/oder annual. Je Prüfart template_id (Platzbaustein), "
    "schedule_id, first_period_start, department_id und/oder fallback_user_id. Optional automatic_archive "
    "(Standard true), due_at_period_start (Standard false) und alle drei corrective_* Felder wie play_plan_create. "
    "Mit inspection_view vorab prüfen. Vorhandene und blockierte Pläne werden übersprungen.",
    "Dateien": "inspection_upload verwenden. file_upload ist eine Datei, fields_upload ein vollständiges JSON-Objekt statt fields. "
    "Ein Import liefert Daten zur Prüfung, danach separat übernehmen. file_format csv/xlsx.",
    "Zeitplan": "frequency daily/weekly/monthly/yearly, generation_mode lead_days/previous_month_day.",
}
