from __future__ import annotations

from copy import deepcopy
import json

from .tenant_contacts import TenantContactConflict, TenantContactService, positive_id, contact_today, valid_on


def normalize_preferred_contacts(value) -> list[dict[str, int]]:
    if value in (None, ""):
        return []
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError as exc:
            raise ValueError("Die Auswahl der bevorzugten Kontakte ist ungültig.") from exc
    if not isinstance(value, list) or len(value) > 100:
        raise ValueError("Bitte höchstens 100 bevorzugte Rufnummern auswählen.")
    identities = set()
    for item in value:
        if not isinstance(item, dict):
            raise ValueError("Die Auswahl der bevorzugten Kontakte ist ungültig.")
        identity = tuple(positive_id(item.get(key)) for key in ("agreement_id", "person_id", "phone_id"))
        if None in identity:
            raise ValueError("Die Auswahl der bevorzugten Kontakte ist ungültig.")
        identities.add(identity)
    return [dict(zip(("agreement_id", "person_id", "phone_id"), identity)) for identity in sorted(identities)]


def contact_identity(reference):
    return tuple(reference[key] for key in ("agreement_id", "person_id", "phone_id"))


def active_contact_references(payload) -> set[tuple[int, int, int]]:
    return {(payload["agreement_id"], partner["person_id"], phone["id"])
            for partner in payload["partners"] for phone in partner["phones"]}


def validate_preferred_contacts(value, agreement_id, service=None):
    references = normalize_preferred_contacts(value)
    if not references:
        return []
    if not agreement_id or any(item["agreement_id"] != agreement_id for item in references):
        raise ValueError("Bevorzugte Kontakte müssen zum ausgewählten Mietvertrag gehören.")
    try:
        payload = (service or TenantContactService()).contacts(agreement_id)
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError("Die bevorzugten Kontakte konnten nicht aktuell geprüft werden. Bitte erneut laden und den Auftrag anschließend speichern.") from exc
    available = active_contact_references(payload)
    if any(contact_identity(item) not in available for item in references):
        raise TenantContactConflict("Eine bevorzugte Rufnummer ist nicht mehr verfügbar. Bitte die Mieterkontakte erneut laden.")
    return references


def mark_preferred_contacts(payload, references):
    preferred = {contact_identity(item) for item in normalize_preferred_contacts(references)}
    available = active_contact_references(payload)
    payload["preferred_contact_refs"] = [dict(zip(("agreement_id", "person_id", "phone_id"), identity))
                                         for identity in sorted(preferred & available)]
    for partner in payload["partners"]:
        for phone in partner["phones"]:
            phone["is_preferred"] = (payload["agreement_id"], partner["person_id"], phone["id"]) in preferred
    return payload


def mobile_preferred_contacts(commission, items, *, modern=False):
    references = normalize_preferred_contacts(commission.preferred_contact_refs)
    preferred = {contact_identity(item) for item in references}
    result = deepcopy(items)
    today = contact_today()
    for item in result:
        agreement_id = item.get("license_agreement_id") or commission.license_agreement_id
        current = (item.get("is_future_contract") is not True
                   and valid_on(item, "contract_start", "contract_end", today))
        selected = []
        for phone in item.get("phones") or []:
            phone["is_preferred"] = current and (agreement_id, item.get("person_id"), phone["id"]) in preferred
            if phone["is_preferred"]:
                selected.append(phone)
        if not modern:
            item.pop("phones", None)
        if modern or not selected:
            continue
        summary = "; ".join(f"{'Mobil' if phone['type_id'] == 3 else 'Festnetz'} {phone['number']}" for phone in selected)
        item["role"] = "\n".join(value for value in (
            item.get("role"), f"★ Für diesen Auftrag bevorzugt: {summary}",
        ) if value)
        for field in ("phone", "mobile"):
            if any(phone["id"] == item.get(field + "_id") for phone in selected):
                item[field + "_comment"] = "\n".join(value for value in (
                    "★ Für diesen Auftrag bevorzugt", item.get(field + "_comment"),
                ) if value)
    return result
