from dataclasses import dataclass, field


@dataclass(frozen=True)
class Dataset:
    title: str
    permission: str
    table: str
    columns: str
    derived: dict[str, str] = field(default_factory=dict)
    joins: str = ""
    condition: str = "1"
    guidance: str = ""

    @property
    def fields(self):
        return [*self.columns.split(), *self.derived]


POSITIONS = (
    "position_index source_type task_template_id inventory_item_id local_catalog_item_id "
    "description details quantity unit unit_price_net vat_rate net_amount vat_amount gross_amount"
)
BOOKING_JOIN = """
LEFT JOIN datlaeuft_mcp.visible_staff staff ON staff.id = r.user_id
LEFT JOIN wattnu.commission c ON c.id = r.commission_id
"""
BOOKING_FIELDS = {"employee": "staff.display_name", "commission_number": "c.erp_idnum"}
DOCUMENT_JOIN = "LEFT JOIN datlaeuft_mcp.visible_staff creator ON creator.id = r.created_by_user_id"
DOCUMENT_FIELDS = {"creator": "creator.display_name"}
ELIGIBLE_BUILDING = """
EXISTS (SELECT 1 FROM wattnu.wowi_economic_unit e WHERE e.id = r.economic_unit_id AND e.active = 1)
AND EXISTS (SELECT 1 FROM wattnu.wowi_use_unit u WHERE u.building_id = r.id AND u.active = 1)
"""
PUBLISHED_VERSION = """
(SELECT MAX(v.version_number) FROM wattnu.safety_inspection_template_version v
 WHERE v.template_id = r.id AND v.status = 'published')
"""

DATASETS = {
    "commissions": Dataset(
        "Aufträge",
        "foreman",
        "commission",
        "id erp_idnum title assignment_type local_status recording_date execution_from execution_to "
        "completed_at code source status_code approval_state is_high_priority company_code_code "
        "commission_type_erp_id economic_unit_erp_id economic_unit_idnum building_erp_id building_idnum "
        "use_unit_id use_unit_idnum apartment_address apartment_location completion_reason damage_location "
        "accepted_appointment_from accepted_appointment_to status_changed_at release_date rejected_at "
        "review_resolved_at completion_submitted_at completion_successful erp_sync_state synced_at "
        "playground_id playground_equipment_id review_resolution reissued_from_commission_id deleted_at",
        {
            "active": "r.deleted_at IS NULL AND r.review_resolved_at IS NULL "
            "AND r.local_status NOT IN ('done','canceled','deleted')",
            "display_status": "IF(r.rejected_at IS NULL, r.local_status, 'rejected')",
            "craftsman": "COALESCE(worker.display_name, ext.display_name)",
            "craftsman_key": "COALESCE(CONCAT('user:', worker.id), CONCAT('erp:', ext.craftsman_erp_id))",
            "official": "IF(r.local_official_user_id IS NULL, official.responsible_name, local_staff.display_name)",
            "official_key": "IF(r.local_official_user_id IS NULL, CONCAT('erp:', official.official_id), "
            "CONCAT('user:', local_staff.id))",
            "creator": "creator.display_name",
            "creator_id": "creator.id",
            "approver": "approver.display_name",
            "commission_type": "ct.code",
        },
        DOCUMENT_JOIN
        + """
LEFT JOIN datlaeuft_mcp.visible_staff worker ON worker.id = r.user_id
LEFT JOIN datlaeuft_mcp.visible_external ext ON worker.id IS NULL AND r.assignment_type = 'external'
    AND ext.craftsman_erp_id = r.craftsman_erp_id
LEFT JOIN datlaeuft_mcp.visible_staff local_staff ON local_staff.id = r.local_official_user_id
    AND NOT EXISTS (SELECT 1 FROM datlaeuft_mcp.blocked b WHERE b.kind = 'official'
                    AND b.ident = r.responsible_official_repair_erp_id)
LEFT JOIN datlaeuft_mcp.visible_official official ON official.official_id = r.responsible_official_repair_erp_id
LEFT JOIN datlaeuft_mcp.visible_staff approver ON approver.id = r.approval_approver_user_id
LEFT JOIN wattnu.wowi_commission_type ct ON ct.erp_id = r.commission_type_erp_id
""",
        guidance=(
            "Alle einschließlich gelöschter Aufträge. active=1 entspricht der Ansicht Offene Aufträge. "
            "Für den engeren Status Nicht abgeschlossen zusätzlich display_status=completion_review filtern. "
            "open heißt Beauftragt, in_progress In Bearbeitung, awaiting_invoice Rechnungseingang erwartet. "
            "craftsman = ausführender Handwerker, official = Sachbearbeiter, creator = Ersteller. "
            "Bei unklarer Rolle oder mehrdeutigen Namen nachfragen, Schlüssel gruppieren. "
            "erp_idnum ist die Auftragsnummer, id die lokale ID."
        ),
    ),
    "commission_positions": Dataset(
        "Auftragspositionen",
        "foreman",
        "commission_position",
        "id commission_id position_index position_number internal_description units service_catalog_erp_id craft_activity_erp_id",
        {
            "article_number": "COALESCE(r.article_number, r.code)",
            "commission_text": "COALESCE(NULLIF(r.commission_text, ''), r.description)",
        },
    ),
    "tickets": Dataset(
        "Tickets",
        "foreman",
        "ticket_mirror",
        "id erp_id id_num subject received_at status_code priority_code source_code department_name "
        "state commission_id ai_state content_excerpt synced_at",
        {
            "open_ticket": "r.state <> 'ignored' AND LOWER(TRIM(COALESCE(r.status_code,''))) "
            "NOT IN ('erledigt','beauftragt') AND r.commission_id IS NULL AND NOT EXISTS "
            "(SELECT 1 FROM wattnu.commission_ticket_link l WHERE l.ticket_erp_id = r.erp_id)"
        },
        condition="r.deleted_at IS NULL",
        guidance="open_ticket=1 entspricht der Ansicht Offene Tickets ohne Auftragsverknüpfung.",
    ),
    "ticket_links": Dataset(
        "Verknüpfungen von Tickets und Aufträgen",
        "foreman",
        "commission_ticket_link",
        "ticket_erp_id commission_id",
        {"id": "CONCAT(r.ticket_erp_id, ':', r.commission_id)"},
        "JOIN wattnu.ticket_mirror t ON t.erp_id = r.ticket_erp_id AND t.deleted_at IS NULL",
    ),
    "appointments": Dataset(
        "Terminanfragen",
        "foreman",
        "commission_appointment_request",
        "id commission_id status sent_at responded_at expires_at created_at",
        DOCUMENT_FIELDS,
        DOCUMENT_JOIN,
        guidance="Angenommene Termine stehen auch direkt am Auftrag unter accepted_appointment_from und _to.",
    ),
    "proposals": Dataset(
        "Terminvorschläge",
        "foreman",
        "commission_appointment_proposal",
        "id appointment_request_id proposed_date start_time end_time window_name accepted",
    ),
    "windows": Dataset(
        "Terminfenster",
        "foreman",
        "appointment_window",
        "id code name start_time end_time active",
    ),
    "units": Dataset(
        "Aktive Wirtschaftseinheiten",
        "objects",
        "wowi_economic_unit",
        "id erp_id id_num name location company_code_code synced_at",
        condition="r.active = 1",
    ),
    "buildings": Dataset(
        "Aktive Gebäude",
        "objects",
        "wowi_building",
        "id erp_id id_num address street zip_code town economic_unit_erp_id synced_at",
        {"eligible": ELIGIBLE_BUILDING},
        condition="r.active = 1 AND (viewer.manage = 1 OR EXISTS (SELECT 1 FROM wattnu.wowi_economic_unit e "
        "WHERE e.id = r.economic_unit_id AND e.active = 1))",
        guidance="eligible=1 erfordert eine aktive Wirtschaftseinheit und mindestens eine aktive Nutzungseinheit.",
    ),
    "use_units": Dataset(
        "Aktive Nutzungseinheiten",
        "objects",
        "wowi_use_unit",
        "id erp_id id_num address building_erp_id economic_unit_erp_id usage_type_name "
        "floor_name position_name description_of_position synced_at",
        condition="r.active = 1 AND EXISTS (SELECT 1 FROM wattnu.wowi_economic_unit e "
        "WHERE e.id = r.economic_unit_id AND e.active = 1) AND EXISTS "
        "(SELECT 1 FROM wattnu.wowi_building h JOIN wattnu.wowi_economic_unit e "
        "ON e.id = h.economic_unit_id AND e.active = 1 WHERE h.id = r.building_id AND h.active = 1)",
    ),
    "agreements": Dataset(
        "Aktive Verträge und Leerstände",
        "foreman",
        "wowi_license_agreement",
        "id erp_id id_num use_unit_erp_id start_date end_date is_vacancy synced_at",
        condition="r.active = 1 AND (r.end_date IS NULL OR r.end_date >= CURRENT_DATE) "
        "AND EXISTS (SELECT 1 FROM wattnu.wowi_use_unit u JOIN wattnu.wowi_building h "
        "ON h.id = u.building_id JOIN wattnu.wowi_economic_unit e "
        "ON e.id = COALESCE(u.economic_unit_id, h.economic_unit_id) "
        "WHERE u.id = r.use_unit_id AND u.active = 1 AND h.active = 1 AND e.active = 1)",
        guidance="Enthält auch künftige Verträge. Für laufende Verträge das Anfangsdatum beachten.",
    ),
    "plans": Dataset(
        "Prüfdetailpläne und Bausteine",
        "manage",
        "safety_inspection_template",
        "id name usage active category_id description legal_reference requires_duration time_allowance_minutes updated_at",
        {"published_version": PUBLISHED_VERSION},
        guidance="Für die Gebäudeabdeckung den genauen Plan mit usage=plan anhand von name und id bestimmen.",
    ),
    "categories": Dataset(
        "Prüfkategorien",
        "manage",
        "safety_inspection_category",
        "id name",
    ),
    "versions": Dataset(
        "Versionen der Prüfdetailpläne",
        "manage",
        "safety_inspection_template_version",
        "id template_id version_number status change_note created_at published_at",
    ),
    "checklist": Dataset(
        "Prüfpunkte je Planversion",
        "manage",
        "safety_inspection_template_item",
        "id template_version_id row_type position_index catalog_position title description help_text required "
        "allow_not_present require_not_present_note photo_required_no_defect photo_required_not_present "
        "photo_required_defect_info photo_required_defect_urgent",
    ),
    "schedules": Dataset(
        "Prüfzeitpläne",
        "manage",
        "safety_inspection_schedule",
        "id name frequency interval_value generation_mode generation_lead_days generation_day_of_month "
        "due_start_offset_days due_end_offset_days warning_days grace_days active",
    ),
    "groups": Dataset(
        "Prüfgruppen und Spielplatzpläne",
        "manage",
        "safety_inspection_group",
        "id name template_id schedule_id object_level active first_period_start ends_on description selection_mode "
        "playground_id inspection_kind department_id include_vacancies last_generation_at",
        {
            "generation_error": "NULLIF(TRIM(r.last_generation_error), '') IS NOT NULL",
            "valid_targets": "r.selection_mode = 'fixed' AND NOT EXISTS "
            "(SELECT 1 FROM wattnu.safety_inspection_group_target x WHERE x.group_id = r.id "
            "AND (x.included <> 1 OR x.object_type <> r.object_level))",
            "fallback_employee": "staff.display_name",
        },
        "LEFT JOIN datlaeuft_mcp.visible_staff staff ON staff.id = r.fallback_user_id",
        guidance="Die Gebäudeabdeckung nutzt aktuelle feste Zuordnungen. Erledigte Prüfungen stehen in jobs.",
    ),
    "targets": Dataset(
        "Feste Prüfobjekte je Gruppe",
        "manage",
        "safety_inspection_group_target",
        "id group_id object_type object_erp_id object_label included",
        guidance="object_erp_id bezieht sich nur bei object_type=building auf die ERP-ID eines Gebäudes.",
    ),
    "jobs": Dataset(
        "Prüfaufträge",
        "review",
        "safety_inspection_job",
        "id group_id template_version_id status period_start period_end due_from due_to warning_on missed_on "
        "object_level object_erp_id economic_unit_erp_id economic_unit_idnum building_erp_id building_idnum "
        "use_unit_erp_id use_unit_idnum object_address object_location playground_id duration_minutes "
        "started_at completed_at missed_at canceled_at overall_note",
        {
            "employee": "staff.display_name",
            "template_id": "v.template_id",
            "plan": "p.name",
            "active": "r.status IN ('planned','in_progress')",
        },
        """LEFT JOIN datlaeuft_mcp.visible_staff staff ON staff.id = r.assigned_user_id
JOIN wattnu.safety_inspection_template_version v ON v.id = r.template_version_id
JOIN wattnu.safety_inspection_template p ON p.id = v.template_id""",
        guidance="active=1 heißt geplant oder in Bearbeitung. Für überfällige Aufträge zusätzlich due_to vor heute.",
    ),
    "results": Dataset(
        "Prüfergebnisse",
        "review",
        "safety_inspection_result",
        "id job_id section_title item_title state checked_at equipment_id equipment_label "
        "item_catalog_position position_index note immediate_action",
    ),
    "defects": Dataset(
        "Prüfmängel",
        "review",
        "safety_inspection_defect",
        "id job_id result_id severity status created_at resolved_at dismissed_at description immediate_action review_note",
        {"active": "r.status IN ('open','commission_created','in_progress','review_required')"},
    ),
    "defect_links": Dataset(
        "Mängel und Folgeaufträge",
        "review",
        "safety_inspection_defect_commission",
        "id defect_id commission_id primary_link created_at",
    ),
    "protocols": Dataset(
        "Prüfprotokolle und Archivstatus",
        "review",
        "safety_inspection_protocol",
        "id job_id version_number dms_archive_status dms_archived_at created_at",
    ),
    "playgrounds": Dataset(
        "Spielplätze",
        "review",
        "playground",
        "id name address location economic_unit_erp_id building_erp_id active updated_at",
    ),
    "equipment": Dataset(
        "Spielgeräte",
        "review",
        "playground_equipment",
        "id playground_id equipment_type_id identifier name manufacturer model location status "
        "installed_on active_from inventory_recorded_on removed_on "
        "requires_visual_inspection requires_operational_inspection requires_annual_inspection",
        {
            f"effective_{kind}_inspection": f"r.requires_{kind}_inspection AND et.requires_{kind}_inspection"
            for kind in ("visual", "operational", "annual")
        },
        "JOIN wattnu.playground_equipment_type et ON et.id = r.equipment_type_id",
        guidance="Die Felder effective_* berücksichtigen die Vorgaben von Gerät und Gerätetyp.",
    ),
    "equipment_types": Dataset(
        "Spielgerätetypen",
        "manage",
        "playground_equipment_type",
        "id name description active requires_visual_inspection requires_operational_inspection requires_annual_inspection",
    ),
    "items": Dataset(
        "Lagerartikel",
        "foreman",
        "inventory_item",
        "id item_number name unit stock_quantity reorder_level active item_type_id ean",
        {"low": "r.reorder_level > 0 AND r.stock_quantity < r.reorder_level"},
    ),
    "locations": Dataset(
        "Lagerorte",
        "foreman",
        "inventory_location",
        "id code name location_type is_default active",
    ),
    "stock": Dataset(
        "Bestände je Lagerort",
        "foreman",
        "inventory_stock",
        "id item_id location_id quantity",
    ),
    "item_groups": Dataset(
        "Artikelgruppen",
        "foreman",
        "inventory_item_group",
        "id code name active",
    ),
    "item_types": Dataset(
        "Artikeltypen",
        "foreman",
        "inventory_item_type",
        "id group_id code name unit serial_number_required active",
    ),
    "movements": Dataset(
        "Materialbuchungen",
        "office",
        "inventory_movement",
        "id item_id commission_id movement_type quantity occurred_at source_location_id target_location_id "
        "task_template_id usage_status review_status reviewed_at",
        BOOKING_FIELDS,
        BOOKING_JOIN,
    ),
    "time_entries": Dataset(
        "Zeitbuchungen zu Aufträgen und Prüfungen",
        "office",
        "time_entry",
        "id commission_id safety_inspection_job_id service_date minutes review_status task_template_id "
        "started_at ended_at work_minutes waiting_minutes material_minutes travel_minutes documentation_minutes "
        "extra_minutes deviation_minutes reviewed_at",
        BOOKING_FIELDS,
        BOOKING_JOIN,
        "r.safety_inspection_job_id IS NOT NULL OR (c.id IS NOT NULL AND c.deleted_at IS NULL)",
    ),
    "free_time": Dataset(
        "Freie Zeitbuchungen",
        "admin",
        "time_entry",
        "id service_date minutes task_template_id started_at ended_at review_status",
        {"employee": "staff.display_name"},
        "LEFT JOIN datlaeuft_mcp.visible_staff staff ON staff.id = r.user_id",
        "r.commission_id IS NULL AND r.safety_inspection_job_id IS NULL AND r.safety_inspection_protocol_id IS NULL",
    ),
    "tasks": Dataset(
        "Leistungsvorlagen",
        "foreman",
        "time_task_template",
        "id code title suggested_minutes craft_activity_id active free_time_enabled source",
        condition="r.craft_activity_id IS NULL OR EXISTS (SELECT 1 FROM wattnu.craft_activity a "
        "WHERE a.id = r.craft_activity_id AND a.active = 1 AND a.app_enabled = 1)",
    ),
    "expected_material": Dataset(
        "Sollmaterial je Leistung",
        "foreman",
        "time_task_expected_material",
        "id task_template_id item_id item_type_id quantity required",
        condition="EXISTS (SELECT 1 FROM wattnu.time_task_template t LEFT JOIN wattnu.craft_activity a "
        "ON a.id = t.craft_activity_id WHERE t.id = r.task_template_id "
        "AND (t.craft_activity_id IS NULL OR (a.active = 1 AND a.app_enabled = 1)))",
    ),
    "invoices": Dataset(
        "Rechnungen",
        "invoices",
        "invoice",
        "id invoice_number invoice_date status invoice_kind document_type company_code_code due_date "
        "service_date_from service_date_to currency_code total_net total_vat total_gross created_at "
        "finalized_at completed_at canceled_at dms_archive_status",
        {
            **DOCUMENT_FIELDS,
            "responsible": "staff.display_name",
            "active": "r.status IN ('draft','finalized') AND r.completed_at IS NULL",
            "sent": "r.status = 'finalized' AND r.completed_at IS NOT NULL",
        },
        DOCUMENT_JOIN
        + " LEFT JOIN datlaeuft_mcp.visible_staff staff ON staff.id = r.responsible_user_id",
        guidance="active=1 entspricht den offenen Rechnungen. sent=1 bedeutet versendet, keine Aussage zum Zahlungseingang.",
    ),
    "invoice_positions": Dataset(
        "Rechnungspositionen",
        "invoices",
        "invoice_position",
        "id invoice_id " + POSITIONS,
    ),
    "invoice_links": Dataset(
        "Zuordnung Rechnungen zu Aufträgen",
        "invoices",
        "invoice_commission",
        "id invoice_id commission_id",
    ),
    "offers": Dataset(
        "Angebote",
        "offers",
        "offer",
        "id offer_number offer_date title status valid_until company_code_code craft_activity_id "
        "economic_unit_erp_id building_erp_id use_unit_erp_id object_address currency_code total_net "
        "total_vat total_gross commission_id invoice_id created_at released_at accepted_at rejected_at "
        "canceled_at invoiced_at",
        DOCUMENT_FIELDS,
        DOCUMENT_JOIN,
        guidance="Gespeicherter Status. Für abgelaufene Fristen zusätzlich valid_until beachten.",
    ),
    "offer_positions": Dataset(
        "Angebotspositionen",
        "offers",
        "offer_position",
        "id offer_id " + POSITIONS,
    ),
    "users": Dataset(
        "Interne Benutzer",
        "admin",
        "user_account",
        "id display_name is_active_flag is_foreman is_admin",
        condition="NOT EXISTS (SELECT 1 FROM datlaeuft_mcp.blocked b WHERE b.kind = 'user' AND b.ident = r.id)",
    ),
    "external": Dataset(
        "Externe Handwerker",
        "admin",
        "external_craftsman",
        "id craftsman_erp_id display_name assignment_enabled portal_enabled wowi_active",
        condition="NOT EXISTS (SELECT 1 FROM datlaeuft_mcp.blocked b WHERE b.kind = 'external' AND b.ident = r.id)",
    ),
    "trades": Dataset(
        "Gewerke",
        "admin",
        "craft_activity",
        "id erp_id code name active app_enabled default_assignment_type",
    ),
    "departments": Dataset(
        "Abteilungen",
        "admin",
        "wowi_department",
        "id erp_id name active synced_at",
    ),
    "companies": Dataset(
        "Buchungskreise",
        "admin",
        "wowi_company_code",
        "id erp_id code name active synced_at",
    ),
    "transfers": Dataset(
        "ERP-Übertragungen",
        "admin",
        "erp_outbox_operation",
        "id commission_id operation_type state attempt_count available_at created_at completed_at",
    ),
}


LINKS = (
    ("commissions", "id", "commission_positions", "commission_id"),
    ("commissions", "id", "ticket_links", "commission_id"),
    ("commissions", "id", "appointments", "commission_id"),
    ("commissions", "id", "movements", "commission_id"),
    ("commissions", "id", "time_entries", "commission_id"),
    ("commissions", "id", "invoice_links", "commission_id"),
    ("commissions", "id", "defect_links", "commission_id"),
    ("commissions", "id", "offers", "commission_id"),
    ("commissions", "id", "transfers", "commission_id"),
    ("tickets", "erp_id", "ticket_links", "ticket_erp_id"),
    ("appointments", "id", "proposals", "appointment_request_id"),
    ("units", "erp_id", "buildings", "economic_unit_erp_id"),
    ("units", "erp_id", "commissions", "economic_unit_erp_id"),
    ("buildings", "erp_id", "commissions", "building_erp_id"),
    ("buildings", "erp_id", "use_units", "building_erp_id"),
    ("buildings", "erp_id", "jobs", "building_erp_id"),
    ("buildings", "erp_id", "playgrounds", "building_erp_id"),
    ("use_units", "erp_id", "agreements", "use_unit_erp_id"),
    ("categories", "id", "plans", "category_id"),
    ("plans", "id", "versions", "template_id"),
    ("versions", "id", "checklist", "template_version_id"),
    ("plans", "id", "groups", "template_id"),
    ("schedules", "id", "groups", "schedule_id"),
    ("groups", "id", "targets", "group_id"),
    ("groups", "id", "jobs", "group_id"),
    ("plans", "id", "jobs", "template_id"),
    ("jobs", "id", "results", "job_id"),
    ("jobs", "id", "defects", "job_id"),
    ("jobs", "id", "protocols", "job_id"),
    ("jobs", "id", "time_entries", "safety_inspection_job_id"),
    ("results", "id", "defects", "result_id"),
    ("defects", "id", "defect_links", "defect_id"),
    ("playgrounds", "id", "equipment", "playground_id"),
    ("playgrounds", "id", "jobs", "playground_id"),
    ("equipment_types", "id", "equipment", "equipment_type_id"),
    ("item_groups", "id", "item_types", "group_id"),
    ("item_types", "id", "items", "item_type_id"),
    ("items", "id", "stock", "item_id"),
    ("items", "id", "movements", "item_id"),
    ("locations", "id", "stock", "location_id"),
    ("tasks", "id", "time_entries", "task_template_id"),
    ("tasks", "id", "expected_material", "task_template_id"),
    ("invoices", "id", "invoice_positions", "invoice_id"),
    ("invoices", "id", "invoice_links", "invoice_id"),
    ("offers", "id", "offer_positions", "offer_id"),
    ("trades", "id", "tasks", "craft_activity_id"),
)


def relations(name, available):
    result = {}
    for parent, key, child, reference in LINKS:
        if parent == name and child in available:
            result[child] = (key, reference)
        if child == name and parent in available:
            result[parent] = (reference, key)
    return result
