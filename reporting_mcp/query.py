from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field
from pymysql.constants import FIELD_TYPE as SQL

from .catalog import DATASETS, relations


class QueryError(ValueError):
    pass


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


Scalar = Annotated[str, Field(min_length=1, max_length=250)] | int | bool


class Filter(Request):
    field: str
    operator: Literal["eq", "ne", "gt", "gte", "lt", "lte", "contains", "in", "empty", "present"]
    value: Scalar | Annotated[list[Scalar], Field(min_length=1, max_length=30)] | None = None


class Related(Request):
    dataset: str
    exists: bool = True
    filters: list[Filter] = Field(default_factory=list, max_length=8)


class Page(Request):
    limit: int = Field(default=20, ge=1, le=50)
    offset: int = Field(default=0, ge=0, le=2147483647)


class Query(Page):
    dataset: str
    fields: list[str] = Field(default_factory=list, max_length=15)
    filters: list[Filter] = Field(default_factory=list, max_length=12)
    related: Related | None = None
    operation: Literal["list", "count", "sum", "avg", "min", "max"] = "list"
    measure: str | None = None
    group_by: list[str] = Field(default_factory=list, max_length=3)
    order_by: str | None = None
    descending: bool = False
    text_offset: int = Field(default=0, ge=0, le=16777215)


class Coverage(Page):
    plan_id: int = Field(gt=0, le=2147483647)
    show: Literal["missing", "multiple", "excluded", "covered"] = "missing"


OPERATORS = {"eq": "=", "ne": "<>", "lt": "<", "lte": "<=", "gt": ">", "gte": ">="}
AGGREGATES = {"count": "COUNT", "min": "MIN", "max": "MAX", "sum": "SUM", "avg": "AVG"}
NUMBER_TYPES = {"Ganzzahl", "Dezimalzahl"}
TEXT_LIMIT = 1000


def column_type(code):
    if code in {SQL.TINY, SQL.SHORT, SQL.LONG, SQL.LONGLONG, SQL.INT24}:
        return "Ganzzahl"
    if code in {SQL.NEWDECIMAL, SQL.DECIMAL, SQL.FLOAT, SQL.DOUBLE}:
        return "Dezimalzahl"
    if code in {SQL.TIMESTAMP, SQL.DATETIME}:
        return "Zeitpunkt"
    if code == SQL.DATE:
        return "Datum"
    if code == SQL.TIME:
        return "Uhrzeit"
    if code in {SQL.BLOB, SQL.TINY_BLOB, SQL.MEDIUM_BLOB, SQL.LONG_BLOB}:
        return "Langtext"
    if code in {SQL.STRING, SQL.VAR_STRING, SQL.VARCHAR}:
        return "Text"
    raise QueryError("Unbekannter Datentyp. Bitte die Installation prüfen.")


def describe(cursor, name, available):
    if name not in available:
        raise QueryError("Dieser Bereich ist nicht verfügbar.")
    columns = ", ".join(f"`{key}`" for key in DATASETS[name].fields)
    cursor.execute(f"SELECT {columns} FROM web_{name} LIMIT 0")
    return {item[0]: column_type(item[1]) for item in cursor.description}


def catalog(cursor, name, available):
    if not name:
        return {"Bereiche": {key: DATASETS[key].title for key in sorted(available)}}
    fields = describe(cursor, name, available)
    return {
        "Bereich": DATASETS[name].title,
        "Felder": fields,
        "Hinweise": DATASETS[name].guidance,
        "Verknüpfungen": {
            other: f"{name}.{left} = {other}.{right}"
            for other, (left, right) in relations(name, available).items()
        },
        "Filter": "Alle Bedingungen gelten gemeinsam. eq, ne, gt, gte, lt, lte, contains, in (Liste), "
        "empty (NULL), present (nicht NULL). Wahrheitswerte als 1 oder 0. ISO-Daten, "
        "Zeitpunkte in UTC ohne Zeitzonenangabe. Dezimalzahlen als Text mit Punkt.",
        "Auswertung": "list mit fields oder count, sum, avg, min, max mit optionalem group_by. "
        "Außer bei count braucht eine Kennzahl measure. Sortierung nach result oder Gruppenspalte. "
        "related prüft die Existenz mindestens eines passenden Datensatzes ohne Mehrfachzählung.",
    }


def typed_value(kind, value):
    try:
        if kind == "Ganzzahl":
            if type(value) in (int, bool) and -(2**63) <= value < 2**63:
                return int(value)
        elif kind == "Dezimalzahl" and type(value) in (int, str):
            number = Decimal(value)
            if (
                number.is_finite()
                and -25 <= number.as_tuple().exponent <= 25
                and number.adjusted() < 30
            ):
                return number
        elif isinstance(value, str):
            if kind in {"Text", "Langtext"}:
                return value
            if kind == "Datum":
                return date.fromisoformat(value)
            if kind == "Zeitpunkt":
                parsed = datetime.fromisoformat(value)
                if parsed.tzinfo is None:
                    return parsed
            if kind == "Uhrzeit":
                parsed = time.fromisoformat(value)
                if parsed.tzinfo is None and not parsed.microsecond:
                    return parsed
    except (ValueError, InvalidOperation, OverflowError):
        pass
    raise QueryError(f"Der Filter benötigt einen Wert vom Typ {kind}.")


def conditions(filters, types, alias, params):
    parts = []
    for item in filters:
        if item.field not in types:
            raise QueryError("Unbekanntes Filterfeld. Bitte den Katalog prüfen.")
        kind = types[item.field]
        field = f"{alias}.`{item.field}`"
        op = item.operator
        value = item.value
        if op in {"empty", "present"} and value is None:
            parts.append(field + (" IS NULL" if op == "empty" else " IS NOT NULL"))
        elif op == "in" and isinstance(value, list):
            parts.append(f"{field} IN ({', '.join(['%s'] * len(value))})")
            params.extend(typed_value(kind, element) for element in value)
        elif op == "contains" and kind in {"Text", "Langtext"}:
            parts.append(f"LOCATE(%s, {field}) > 0")
            params.append(typed_value(kind, value))
        elif op in OPERATORS:
            parts.append(f"{field} {OPERATORS[op]} %s")
            params.append(typed_value(kind, value))
        else:
            raise QueryError("Filterwert und Operator passen nicht zusammen.")
    return " AND ".join(parts) or "1"


def selection(query, types):
    columns = query.fields if query.operation == "list" else query.group_by
    if len(set(columns)) != len(columns) or not set(columns) <= types.keys():
        raise QueryError("Unbekannte oder doppelte Spalte.")
    if query.operation == "list":
        if query.group_by or query.measure or (query.text_offset and query.limit != 1):
            raise QueryError("Für Listen fields verwenden. text_offset erfordert limit=1.")
        columns = columns or list(types)[:6]
        expressions = []
        for key in columns:
            expression = f"r.`{key}`"
            if types[key] in {"Text", "Langtext"}:
                expression = f"SUBSTRING({expression}, {query.text_offset + 1}, {TEXT_LIMIT + 1})"
            expressions.append(f"{expression} AS `{key}`")
        return expressions, ["id"], set(types)
    if query.fields or query.text_offset or any(types[key] == "Langtext" for key in columns):
        raise QueryError(
            "Auswertungen brauchen group_by ohne Langtexte und keine fields oder text_offset."
        )
    if query.operation == "count":
        if query.measure is not None:
            raise QueryError("count zählt Datensätze und benötigt kein measure.")
        measure = "*"
    else:
        kind = types.get(query.measure)
        if kind not in NUMBER_TYPES and not (
            query.operation in {"min", "max"} and kind in {"Datum", "Zeitpunkt", "Uhrzeit"}
        ):
            raise QueryError(
                "Für diese Kennzahl ein passendes Zahlen- oder Zeitfeld als measure wählen."
            )
        measure = f"r.`{query.measure}`"
    expressions = [f"r.`{key}`" for key in columns]
    expressions.append(f"{AGGREGATES[query.operation]}({measure}) AS result")
    return expressions, columns, {*columns, "result"}


def compile_query(query, types, related_types=None):
    if query.dataset not in DATASETS:
        raise QueryError("Dieser Bereich ist nicht verfügbar.")
    expressions, keys, sortable = selection(query, types)
    params = []
    where = conditions(query.filters, types, "r", params)
    relation = query.related
    if relation:
        link = relations(query.dataset, DATASETS).get(relation.dataset)
        if link is None or related_types is None:
            raise QueryError("Diese Verknüpfung ist nicht verfügbar.")
        left, right = link
        matches = conditions(relation.filters, related_types, "other", params)
        predicate = "EXISTS" if relation.exists else "NOT EXISTS"
        where += (
            f" AND {predicate} (SELECT 1 FROM web_{relation.dataset} other "
            f"WHERE other.`{right}` = r.`{left}` AND {matches})"
        )
    sql = f"SELECT {', '.join(expressions)} FROM web_{query.dataset} r WHERE {where}"
    if query.group_by:
        sql += " GROUP BY " + ", ".join(f"r.`{key}`" for key in keys)
    order = []
    if query.order_by is not None:
        key = query.order_by
        if key not in sortable or types.get(key) == "Langtext":
            raise QueryError("Unzulässiges Sortierfeld.")
        order.append(
            ("result" if key == "result" else f"r.`{key}`")
            + (" DESC" if query.descending else " ASC")
        )
    elif query.descending:
        raise QueryError("Für absteigende Sortierung ein Feld wählen.")
    order.extend(f"r.`{key}`" for key in keys if key != query.order_by)
    if order:
        sql += " ORDER BY " + ", ".join(order)
    return sql + " LIMIT %s OFFSET %s", [*params, query.limit + 1, query.offset]
