import re
from datetime import UTC, datetime

from alembic import op
import sqlalchemy as sa


revision = "df93c6b0a251"
down_revision = "ce82b58fe943"
branch_labels = None
depends_on = None


def whitespace_pattern(value):
    return r"\s+".join(re.escape(word) for word in value.split())


NOTICE_PATTERNS = (
    re.compile(
        r"INTERVALL\s+PRÜFEN:\s+Bestandsangabe\s+[^.]+?\.\s+"
        + whitespace_pattern(
            "Keine Bestätigung der DIN- oder Herstellerkonformität. "
            "Gefährdungsbeurteilung und Herstellerfristen prüfen; "
            "erforderlichenfalls sofort kürzer planen."
        )
    ),
    re.compile(whitespace_pattern(
        "Erste Prüfung ab Startdatum; frühere Prüfdaten unbekannt. "
        "Kürzere Hersteller- und Risikofristen haben Vorrang. "
        "Qualifikation vor Ort dokumentieren."
    )),
)
GROUPS = sa.table(
    "safety_inspection_group",
    sa.column("id", sa.Integer),
    sa.column("playground_id", sa.Integer),
    sa.column("description", sa.Text),
)
LOGS = sa.table(
    "audit_log",
    sa.column("id", sa.Integer),
    sa.column("action", sa.String(120)),
    sa.column("entity_type", sa.String(120)),
    sa.column("entity_id", sa.String(120)),
    sa.column("metadata_json", sa.JSON),
    sa.column("created_at", sa.DateTime(timezone=True)),
)
REMOVED_ACTION = "playground.imported_interval_notices_removed"
RESTORED_ACTION = "playground.imported_interval_notices_restored"


def remove_notices(description):
    updated = description
    for pattern in NOTICE_PATTERNS:
        updated = pattern.sub("", updated)
    if updated == description:
        return description
    return re.sub(r"\n(?:[ \t]*\n){2,}", "\n\n", updated).strip() or None


def write_audit(connection, action, plan_id, playground_id, before, after):
    connection.execute(LOGS.insert().values(
        action=action,
        entity_type="playground",
        entity_id=str(playground_id),
        metadata_json={
            "migration_revision": revision,
            "plan_id": plan_id,
            "playground_id": playground_id,
            "old_description": before,
            "new_description": after,
            "reason": (
                "Importierte Intervallhinweise entfernt"
                if action == REMOVED_ACTION else "Importierte Intervallhinweise wiederhergestellt"
            ),
        },
        created_at=datetime.now(UTC),
    ))


def upgrade():
    connection = op.get_bind()
    rows = connection.execute(
        sa.select(GROUPS).where(
            GROUPS.c.playground_id.is_not(None), GROUPS.c.description.is_not(None)
        ).order_by(GROUPS.c.id).with_for_update()
    ).mappings().all()
    for row in rows:
        before = row["description"]
        after = remove_notices(before)
        if before == after:
            continue
        result = connection.execute(GROUPS.update().where(
            GROUPS.c.id == row["id"],
            GROUPS.c.playground_id == row["playground_id"],
            GROUPS.c.description == before,
        ).values(description=after))
        if result.rowcount != 1:
            raise RuntimeError("Ein Prüfplan wurde während der Bereinigung geändert.")
        write_audit(connection, REMOVED_ACTION, row["id"], row["playground_id"], before, after)


def downgrade():
    connection = op.get_bind()
    entries = connection.execute(sa.select(LOGS.c.metadata_json).where(
        LOGS.c.action == REMOVED_ACTION,
        LOGS.c.entity_type == "playground",
    ).order_by(LOGS.c.id.desc())).scalars().all()
    processed = set()
    for entry in entries:
        if not isinstance(entry, dict) or entry.get("migration_revision") != revision:
            continue
        plan_id = entry["plan_id"]
        if plan_id in processed:
            continue
        processed.add(plan_id)
        result = connection.execute(GROUPS.update().where(
            GROUPS.c.id == plan_id,
            GROUPS.c.playground_id == entry["playground_id"],
            GROUPS.c.description == entry["new_description"],
        ).values(description=entry["old_description"]))
        if result.rowcount:
            write_audit(connection, RESTORED_ACTION, plan_id, entry["playground_id"],
                        entry["new_description"], entry["old_description"])
