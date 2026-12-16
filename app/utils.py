from __future__ import annotations

import gettext
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo
from typing import Any
from urllib.parse import urlsplit

import pycountry
from flask import request, url_for


def use_unit_usage_values(unit: Any, on_date: date | None = None) -> dict:
    today = on_date or datetime.now(ZoneInfo("Europe/Berlin")).date()
    empty = dict.fromkeys(("usage_type_erp_id", "usage_type_name", "usage_type_valid_from", "usage_type_valid_to"))

    def value(record, name):
        if isinstance(record, dict):
            key = name.replace("_", "").casefold()
            return next((item for field, item in record.items() if str(field).replace("_", "").casefold() == key), None)
        return getattr(record, name, None)

    def boundary(record, name):
        raw = value(record, name)
        if raw in (None, ""):
            return None
        if isinstance(raw, datetime):
            return raw.date()
        if isinstance(raw, date):
            return raw
        return date.fromisoformat(str(raw)[:10])

    def usage(record):
        if record is None:
            return None
        try:
            start, end = boundary(record, "valid_from"), boundary(record, "valid_to")
            if (start and start > today) or (end and end < today):
                return None
            kind = value(record, "use_unit_usage_type")
            identity = value(kind, "id_")
            if isinstance(identity, bool) or not str(identity).isdigit() or int(identity) <= 0:
                return None
            return {"usage_type_erp_id": int(identity), "usage_type_name": value(kind, "name"),
                    "usage_type_valid_from": start, "usage_type_valid_to": end}
        except (TypeError, ValueError):
            return None

    current = usage(value(unit, "current_use_unit_type"))
    if current:
        return current
    history = value(unit, "use_unit_types")
    candidates = [candidate for record in history or [] if (candidate := usage(record))] if isinstance(history, (list, tuple)) else []
    if len({candidate["usage_type_erp_id"] for candidate in candidates}) != 1:
        return empty
    return max(candidates, key=lambda candidate: candidate["usage_type_valid_from"] or date.min)


def former_tenant_cutoff(today: date) -> date:
    try:
        return today.replace(year=today.year - 1)
    except ValueError:
        return today.replace(year=today.year - 1, day=28)


def is_recent_former_tenant(end_date: date | None, today: date) -> bool:
    return end_date is not None and former_tenant_cutoff(today) < end_date < today


def contractor_valid_on(contractor: Any, on_date: date) -> bool:
    for names, is_start in (
        (("contractual_use_valid_from", "contractual_use_from", "valid_from"), True),
        (("contractual_use_valid_to", "contractual_use_to", "valid_to"), False),
    ):
        value = None
        for name in names:
            if isinstance(contractor, dict):
                normalized = name.replace("_", "").casefold()
                value = next((item for key, item in contractor.items() if str(key).replace("_", "").casefold() == normalized), None)
            else:
                value = getattr(contractor, name, None)
            if value not in (None, ""):
                break
        if value in (None, ""):
            continue
        try:
            boundary = value.date() if isinstance(value, datetime) else (
                value if isinstance(value, date) else date.fromisoformat(str(value)[:10])
            )
        except (TypeError, ValueError):
            return False
        if (is_start and boundary > on_date) or (not is_start and boundary < on_date):
            return False
    return True


def _list_return_url(endpoint: str, parameter: str, *other_endpoints: str) -> str:
    fallback = url_for(endpoint)
    value = request.values.get(parameter, "")
    if "\\" in value or any(ord(character) < 32 or ord(character) == 127 for character in value):
        return fallback
    try:
        parsed = urlsplit(value)
    except ValueError:
        return fallback
    if parsed.scheme or parsed.netloc:
        return fallback
    if parsed.path != fallback and not any(parsed.path == url_for(other) for other in other_endpoints):
        return fallback
    return parsed.path + ("?" + parsed.query if parsed.query else "")


def commission_list_return_url() -> str:
    return _list_return_url("admin.commissions", "return_to", "admin.commission_reviews")


def ticket_list_return_url() -> str:
    return _list_return_url("admin.tickets", "next")


def commission_detail_url(commission_id: int, anchor: str | None = None) -> str:
    return_url = commission_list_return_url()
    values = {"commission_id": commission_id}
    if return_url != url_for("admin.commissions"):
        values["return_to"] = return_url
    if anchor:
        values["_anchor"] = anchor
    return url_for("admin.commission_detail", **values)


def country_lookup_key(value: Any) -> str:
    return " ".join(
        str(value).strip().casefold().split()
    )


def build_country_code_lookup() -> dict[str, str]:
    translation = gettext.translation(
        "iso3166-1",
        pycountry.LOCALES_DIR,
        languages=["de"],
        fallback=True,
    )
    lookup: dict[str, str] = {}

    for country in pycountry.countries:
        country_code = country.alpha_2

        for attribute_name in (
            "alpha_2",
            "alpha_3",
            "numeric",
            "name",
            "official_name",
            "common_name",
        ):
            country_name = getattr(
                country,
                attribute_name,
                None,
            )

            if not country_name:
                continue

            lookup[
                country_lookup_key(country_name)
            ] = country_code

            translated_name = translation.gettext(
                str(country_name)
            )
            lookup[
                country_lookup_key(translated_name)
            ] = country_code

    lookup["kosovo"] = "XK"
    lookup["xk"] = "XK"

    return lookup


COUNTRY_CODE_LOOKUP = build_country_code_lookup()


def normalize_country_code(
    value: Any,
    default: str = "DE",
) -> str:
    text = str(value or "").strip()

    if not text:
        return default

    return COUNTRY_CODE_LOOKUP.get(
        country_lookup_key(text),
        text.upper(),
    )


def ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)

    return value.astimezone(timezone.utc)


def nested_value(data: dict[str, Any] | None, *keys: str, default: Any = None) -> Any:
    current: Any = data
    for key in keys:
        if not isinstance(current, dict):
            return default
        current = current.get(key)
    return default if current is None else current


def parse_datetime(value: Any) -> datetime | None:
    if value in (None, ""):
        return None

    if isinstance(value, datetime):
        return ensure_utc(value)

    text = str(value).replace("Z", "+00:00")

    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None

    return ensure_utc(parsed)


def parse_local_datetime(value: Any) -> datetime | None:
    if value in (None, ""):
        return None
    try:
        parsed = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=ZoneInfo("Europe/Berlin"))
    return ensure_utc(parsed)


def format_local_datetime(value: datetime | None, pattern: str = "%d.%m.%Y %H:%M") -> str:
    return ensure_utc(value).astimezone(ZoneInfo("Europe/Berlin")).strftime(pattern) if value else "–"


def iso_datetime(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.isoformat()

