import argparse
from collections import defaultdict
from itertools import permutations
from uuid import UUID

from .catalog import DATASETS
from .identity import Identity

OWNER = "'machma_web_view'@'localhost'"
READER = "'datlaeuft_mcp'@'localhost'"
GRAPH = {
    "user_account": {"user": "id", "person": "person_erp_id", "craftsman": "craftsman_erp_id"},
    "external_craftsman": {"external": "id", "craftsman": "craftsman_erp_id"},
    "wowi_responsible_official": {
        "official": "erp_id",
        "person": "person_erp_id",
        "erp_user": "user_erp_id",
    },
    "wowi_economic_unit_jurisdiction": {
        "official": "responsible_official_erp_id",
        "person": "responsible_person_erp_id",
        "erp_user": "responsible_user_erp_id",
    },
    "wowi_economic_unit": {
        "official": "universal_responsible_official_erp_id",
        "person": "universal_responsible_person_erp_id",
        "erp_user": "universal_responsible_user_erp_id",
    },
}
EXTRA = {
    "user_account": (
        "entra_oid can_manage_invoices can_manage_offers can_manage_safety_inspections "
        "can_review_safety_inspections internal_commission_approver_user_id external_commission_approver_user_id"
    ),
    "blacklist_entry": "target_type target_id",
    "wowi_economic_unit_jurisdiction": "id synced_at responsible_name",
    "commission": (
        "user_id craftsman_erp_id local_official_user_id responsible_official_repair_erp_id "
        "created_by_user_id approval_approver_user_id"
    ),
    "commission_position": "article_number code commission_text description",
    "wowi_commission_type": "erp_id code",
    "ticket_mirror": "deleted_at",
    "commission_appointment_request": "created_by_user_id",
    "wowi_economic_unit": "active",
    "wowi_building": "active economic_unit_id",
    "wowi_use_unit": "active building_id economic_unit_id",
    "wowi_license_agreement": "active use_unit_id",
    "safety_inspection_group": "fallback_user_id last_generation_error",
    "safety_inspection_job": "assigned_user_id",
    "inventory_movement": "user_id",
    "time_entry": "user_id safety_inspection_protocol_id",
    "invoice": "created_by_user_id responsible_user_id",
    "offer": "created_by_user_id",
}


def source_columns():
    tables = defaultdict(set)
    for dataset in DATASETS.values():
        tables[dataset.table].update(dataset.columns.split())
    for table, columns in EXTRA.items():
        tables[table].update(columns.split())
    for table, columns in GRAPH.items():
        tables[table].update(columns.values())
    return tables


def edges():
    for table, columns in GRAPH.items():
        for (start, left), (end, right) in permutations(columns.items(), 2):
            if {start, end} == {"person", "craftsman"}:
                continue
            yield (
                f"SELECT '{start}' AS src_kind, {left} AS src_id, '{end}' AS dst_kind, {right} AS dst_id "
                f"FROM wattnu.{table} WHERE {left} IS NOT NULL AND {right} IS NOT NULL"
            )


def helpers(user_id, tenant_id, group_id):
    return {
        "identity_edges": "\nUNION ALL\n".join(edges()),
        "blocked": """
WITH RECURSIVE blocked_ids(kind, ident) AS (
    SELECT target_type, target_id FROM wattnu.blacklist_entry
    UNION DISTINCT
    SELECT e.dst_kind, e.dst_id FROM datlaeuft_mcp.identity_edges e
    JOIN blocked_ids b ON b.kind = e.src_kind AND b.ident = e.src_id
)
SELECT kind, ident FROM blocked_ids
UNION ALL
SELECT 'incomplete', 0 FROM blocked_ids b
JOIN datlaeuft_mcp.identity_edges e ON b.kind = e.src_kind AND b.ident = e.src_id
WHERE NOT EXISTS (SELECT 1 FROM blocked_ids d WHERE d.kind = e.dst_kind AND d.ident = e.dst_id)""",
        "visible_staff": """
SELECT id, display_name FROM wattnu.user_account u
WHERE NOT EXISTS (SELECT 1 FROM datlaeuft_mcp.blocked b WHERE b.kind = 'user' AND b.ident = u.id)""",
        "visible_external": """
SELECT id, craftsman_erp_id, display_name FROM wattnu.external_craftsman x
WHERE NOT EXISTS (SELECT 1 FROM datlaeuft_mcp.blocked b WHERE b.kind = 'external' AND b.ident = x.id)""",
        "visible_official": """
SELECT official_id, responsible_name FROM (
    SELECT j.responsible_official_erp_id AS official_id, TRIM(j.responsible_name) AS responsible_name,
           ROW_NUMBER() OVER (PARTITION BY j.responsible_official_erp_id ORDER BY j.synced_at DESC, j.id) AS seq
    FROM wattnu.wowi_economic_unit_jurisdiction j
    WHERE j.responsible_official_erp_id IS NOT NULL AND NULLIF(TRIM(j.responsible_name), '') IS NOT NULL
      AND NOT EXISTS (SELECT 1 FROM datlaeuft_mcp.blocked b
                      WHERE (b.kind = 'official' AND b.ident = j.responsible_official_erp_id)
                         OR (b.kind = 'person' AND b.ident = j.responsible_person_erp_id)
                         OR (b.kind = 'erp_user' AND b.ident = j.responsible_user_erp_id))
) officials WHERE seq = 1""",
        "web_access": f"""
SELECT entra_oid, '{tenant_id}' AS tenant_id, '{group_id}' AS group_id,
       is_admin AS admin, (is_admin OR is_foreman) AS foreman,
       (is_admin OR is_foreman OR can_manage_safety_inspections) AS objects,
       (is_admin OR can_manage_invoices) AS invoices, (is_admin OR can_manage_offers) AS offers,
       (is_admin OR can_manage_safety_inspections) AS manage,
       (is_admin OR can_manage_safety_inspections OR can_review_safety_inspections) AS review,
       ((is_admin OR is_foreman) AND internal_commission_approver_user_id IS NULL
        AND external_commission_approver_user_id IS NULL) AS office
FROM wattnu.user_account u
WHERE is_active_flag = 1 AND entra_oid = '{UUID(user_id)}'
  AND NOT EXISTS (SELECT 1 FROM datlaeuft_mcp.blocked b WHERE b.kind = 'incomplete' OR (b.kind = 'user' AND b.ident = u.id))""",
    }


def definition(dataset):
    fields = [f"r.`{column}`" for column in dataset.columns.split()]
    fields.extend(f"({expression}) AS `{name}`" for name, expression in dataset.derived.items())
    return (
        f"SELECT {', '.join(fields)}\nFROM wattnu.`{dataset.table}` r\n"
        f"JOIN datlaeuft_mcp.web_access viewer ON viewer.`{dataset.permission}` = 1\n"
        f"{dataset.joins}\nWHERE {dataset.condition}"
    )


def provision(user_id, tenant_id, group_id):
    user = str(UUID(user_id))
    tenant = str(UUID(tenant_id))
    group = str(UUID(group_id)) if group_id else ""
    sources = helpers(user, tenant, group)
    check = f"""
SET @matched = (
    (SELECT COUNT(*) FROM wattnu.user_account WHERE entra_oid = '{user}' AND is_active_flag = 1) = 1
    AND (SELECT LOWER(TRIM(value_text)) FROM wattnu.app_setting WHERE `key` = 'entra.tenant_id') = '{tenant}'
    AND COALESCE((SELECT LOWER(TRIM(value_text)) FROM wattnu.app_setting
                  WHERE `key` = 'entra.allowed_group_id'), '') = '{group}'
);
EXECUTE IMMEDIATE IF(@matched,
    'DO 0', 'SIGNAL SQLSTATE ''45000'' SET MESSAGE_TEXT = ''Entra-Konfiguration oder Konto stimmt nicht''')
"""
    statements = [check.strip(), f"CREATE USER {OWNER} IDENTIFIED VIA unix_socket ACCOUNT LOCK"]
    for table, columns in sorted(source_columns().items()):
        quoted = ", ".join(f"`{column}`" for column in sorted(columns))
        statements.append(f"GRANT SELECT ({quoted}) ON wattnu.`{table}` TO {OWNER}")
    views = {**sources, **{f"web_{name}": definition(item) for name, item in DATASETS.items()}}
    for name, sql in views.items():
        statements.append(
            f"CREATE DEFINER = {OWNER} SQL SECURITY DEFINER VIEW datlaeuft_mcp.{name} AS\n{sql}"
        )
        if name in sources:
            statements.append(f"GRANT SELECT ON datlaeuft_mcp.{name} TO {OWNER}")
    for name in views:
        if name.startswith("web_"):
            statements.append(f"GRANT SELECT ON datlaeuft_mcp.{name} TO {READER}")
    return ";\n".join(statements) + ";\n"


def update_equipment():
    names = ("equipment_types", "equipment")
    flags = ("requires_visual_inspection", "requires_operational_inspection", "requires_annual_inspection")
    required = ", ".join(f"'{key}'" for key in flags)
    columns = ", ".join(f"`{key}`" for key in flags)
    check = f"""
SET SESSION lock_wait_timeout = 5;
SET @ready = (
    (SELECT COUNT(*) FROM information_schema.COLUMNS
     WHERE TABLE_SCHEMA = 'wattnu'
       AND TABLE_NAME IN ('playground_equipment','playground_equipment_type')
       AND COLUMN_NAME IN ({required})) = 6
    AND (SELECT COUNT(*) FROM information_schema.VIEWS
         WHERE TABLE_SCHEMA = 'datlaeuft_mcp'
           AND TABLE_NAME IN ('web_equipment','web_equipment_types','web_access')
           AND DEFINER = 'machma_web_view@localhost' AND SECURITY_TYPE = 'DEFINER') = 3
    AND EXISTS (SELECT 1 FROM mysql.global_priv
                WHERE User = 'machma_web_view' AND Host = 'localhost'
                  AND JSON_VALUE(Priv, '$.account_locked') = 1)
);
EXECUTE IMMEDIATE IF(@ready, 'DO 0',
    'SIGNAL SQLSTATE ''45000'' SET MESSAGE_TEXT = ''Pruefarten, MachMa-Sichten oder gesperrtes Definer-Konto fehlen''')
"""
    statements = [check.strip()]
    for name in names:
        table = DATASETS[name].table
        statements.append(f"GRANT SELECT ({columns}) ON wattnu.`{table}` TO {OWNER}")
    for name in names:
        statements.append(
            f"ALTER DEFINER = {OWNER} SQL SECURITY DEFINER VIEW datlaeuft_mcp.web_{name} AS\n"
            f"{definition(DATASETS[name])}"
        )
    return ";\n".join(statements) + ";\n"


def remove():
    names = [f"web_{name}" for name in DATASETS] + list(reversed(helpers(str(UUID(int=0)), "", "")))
    statements = []
    for name in names:
        if name.startswith("web_"):
            statements.append(f"REVOKE SELECT ON datlaeuft_mcp.{name} FROM {READER}")
        statements.append(f"DROP VIEW IF EXISTS datlaeuft_mcp.{name}")
    statements.append(f"DROP USER {OWNER}")
    return ";\n".join(statements) + ";\n"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="SQL für die optionalen MachMa!-Leseansichten ausgeben."
    )
    parser.add_argument("action", choices=["install", "update-equipment", "remove"])
    action = parser.parse_args().action
    if action == "install":
        identity = Identity.from_environment()
        if not identity.details:
            parser.error("Die Installation erfordert MCP_ENABLE_DETAILS=1.")
        print(provision(identity.user_id, identity.tenant_id, identity.group_id))
    elif action == "update-equipment":
        print(update_equipment())
    else:
        print(remove())
