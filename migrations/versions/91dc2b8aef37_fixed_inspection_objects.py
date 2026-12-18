import logging
import re
from collections import defaultdict, namedtuple

from alembic import op
import sqlalchemy as sa


revision = "91dc2b8aef37"
down_revision = "4f2c8a93de71"
branch_labels = None
depends_on = None

logger = logging.getLogger("alembic.runtime.migration")
Catalog = namedtuple("Catalog", "numbers parents occupied_ids")

groups = sa.table(
    "safety_inspection_group",
    sa.column("id"), sa.column("playground_id"), sa.column("object_level"),
    sa.column("selection_mode"), sa.column("id_num_regex"), sa.column("id_num_regex_action"),
    sa.column("include_vacancies", sa.Boolean),
)
targets = sa.table(
    "safety_inspection_group_target",
    sa.column("group_id"), sa.column("object_type"), sa.column("object_erp_id"),
    sa.column("included", sa.Boolean), sa.column("object_label"),
)


def _active_rows(connection, table, *columns):
    fields = ("id", "erp_id", "id_num", *columns)
    objects = sa.table(table, *(sa.column(name) for name in fields), sa.column("active", sa.Boolean))
    return connection.execute(sa.select(objects).where(objects.c.active.is_(True)))


def _catalog(connection):
    numbers = {"economic_unit": {}, "building": {}, "use_unit": {}}
    parents = {}
    agreements = sa.table(
        "wowi_license_agreement", sa.column("use_unit_id"), sa.column("active", sa.Boolean),
        sa.column("is_vacancy", sa.Boolean),
    )
    occupied = set(connection.scalars(sa.select(agreements.c.use_unit_id).distinct().where(
        agreements.c.active.is_(True), agreements.c.is_vacancy.is_(False),
    )))
    units = list(_active_rows(connection, "wowi_use_unit", "economic_unit_id", "building_id"))
    populated = {unit.building_id for unit in units}
    estates = {}
    buildings = {}
    for estate in _active_rows(connection, "wowi_economic_unit"):
        estates[estate.id] = ("economic_unit", estate.erp_id)
        numbers["economic_unit"][estate.erp_id] = estate.id_num
    for building in _active_rows(connection, "wowi_building", "economic_unit_id"):
        if building.id not in populated or building.economic_unit_id not in estates:
            continue
        key = ("building", building.erp_id)
        buildings[building.id] = key
        parents[key] = {estates[building.economic_unit_id]}
        numbers["building"][building.erp_id] = building.id_num
    occupied_ids = set()
    for unit in units:
        if unit.building_id not in buildings or unit.economic_unit_id not in estates:
            continue
        parents["use_unit", unit.erp_id] = {estates[unit.economic_unit_id], buildings[unit.building_id]}
        numbers["use_unit"][unit.erp_id] = unit.id_num
        if unit.id in occupied:
            occupied_ids.add(unit.erp_id)
    return Catalog(numbers, parents, occupied_ids)


def _preview(group, rules, catalog):
    numbers, parents, occupied = catalog
    level = group.object_level
    blacklist = group.selection_mode == "blacklist"
    if group.selection_mode not in {"whitelist", "blacklist"} or level not in numbers:
        raise ValueError(f"Unbekannte Auswahl oder Prüfebene in Prüfgruppe {group.id}.")
    available = numbers[level].keys()
    if level == "use_unit" and not group.include_vacancies:
        available = available & occupied
    result = set(available) if blacklist else set()
    expression = (group.id_num_regex or "").strip()
    if expression:
        try:
            pattern = re.compile(expression, re.IGNORECASE)
        except re.error as exc:
            raise ValueError(f"Ungültige RegEx in Prüfgruppe {group.id}: {exc}") from exc
        matches = {key for key in available if pattern.search(numbers[level][key] or "")}
        if group.id_num_regex_action == "include":
            result.update(matches)
        else:
            result.difference_update(matches)

    included = set()
    excluded = set()
    for rule in rules:
        key = (rule.object_type, rule.object_erp_id)
        if rule.included:
            included.add(key)
            included.update(parent for parent in parents.get(key, ()) if parent[0] == level)
        else:
            excluded.add(key)

    for erp_id in available:
        key = (level, erp_id)
        ancestors = parents.get(key, ())
        add = key in included or not included.isdisjoint(ancestors)
        remove = key in excluded or not excluded.isdisjoint(ancestors)
        if add and (blacklist or not remove):
            result.add(erp_id)
        elif remove:
            result.discard(erp_id)
    return result


def upgrade():
    connection = op.get_bind()
    pending = list(connection.execute(
        sa.select(groups).where(groups.c.playground_id.is_(None), groups.c.selection_mode != "fixed")
        .order_by(groups.c.id).with_for_update()
    ))
    if not pending:
        return
    rules = defaultdict(list)
    for row in connection.execute(
        sa.select(targets).join(groups, groups.c.id == targets.c.group_id)
        .where(groups.c.playground_id.is_(None), groups.c.selection_mode != "fixed").with_for_update()
    ):
        rules[row.group_id].append(row)
    catalog = _catalog(connection)
    expected = {group.id: _preview(group, rules[group.id], catalog) for group in pending}
    for group in pending:
        ids = sorted(expected[group.id])
        connection.execute(targets.delete().where(targets.c.group_id == group.id))
        for start in range(0, len(ids), 1000):
            connection.execute(targets.insert(), [
                dict(group_id=group.id, object_type=group.object_level, object_erp_id=erp_id,
                     included=True, object_label=catalog.numbers[group.object_level][erp_id])
                for erp_id in ids[start:start + 1000]
            ])
        connection.execute(
            groups.update().where(groups.c.id == group.id).values(
                selection_mode="fixed", include_vacancies=True, id_num_regex=None, id_num_regex_action=None,
            )
        )
        saved = list(connection.execute(sa.select(targets).where(targets.c.group_id == group.id)))
        if len(saved) != len(ids) or {
            row.object_erp_id for row in saved if row.object_type == group.object_level and row.included
        } != expected[group.id]:
            raise RuntimeError(f"Abweichung bei der Übernahme der Objekte für Prüfgruppe {group.id}.")
        logger.info("Prüfgruppe %s: %s %s übernommen und abgeglichen", group.id, len(ids), group.object_level)


def downgrade():
    op.get_bind().execute(
        groups.update().where(groups.c.playground_id.is_(None), groups.c.selection_mode == "fixed")
        .values(selection_mode="whitelist")
    )
