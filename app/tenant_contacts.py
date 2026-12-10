from __future__ import annotations

import hashlib
import json
import re
from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

from .wowiport import WowiportService


class TenantContactConflict(ValueError):
    pass


def contact_today() -> date:
    return datetime.now(ZoneInfo("Europe/Berlin")).date()


def positive_id(value: Any) -> int | None:
    if isinstance(value, bool) or not str(value).isdigit():
        return None
    result = int(value)
    return result if result > 0 else None


def valid_on(row: dict, start_key: str, end_key: str, today: date) -> bool:
    for key, is_start in ((start_key, True), (end_key, False)):
        value = row.get(key)
        if value in (None, ""):
            continue
        try:
            boundary = date.fromisoformat(str(value)[:10])
        except (TypeError, ValueError):
            return False
        if (is_start and boundary > today) or (not is_start and boundary < today):
            return False
    return True


def phone_revision(phone: dict) -> str:
    values = {key: phone.get(key) for key in (
        "Id", "Content", "Explanation", "RelatedAddressId", "CommunicationType", "IsStandard",
    )}
    return hashlib.sha256(json.dumps(values, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def person_name(person: dict) -> str:
    natural = person.get("NaturalPerson") or {}
    if person.get("IsNaturalPerson") and isinstance(natural, dict):
        name = ", ".join(str(natural[key]).strip() for key in ("LastName", "FirstName") if natural.get(key))
        if name:
            return " ".join(str(value).strip() for value in (natural.get("Title"), name) if value)
    return str(person.get("Name") or person.get("Shortname") or "Vertragspartner").strip()


class TenantContactService:
    def __init__(self, gateway: WowiportService | None = None):
        self.gateway = gateway if gateway is not None else WowiportService()

    def _load(self, agreement_id: int) -> tuple[dict, dict]:
        today = contact_today()
        agreements = self.gateway.read_all_rows("RentAccounting/LicenseAgreements", {
            "licenseAgreementId": agreement_id, "showNullValues": "true",
        }, paginate=False)
        agreement = next((row for row in agreements if positive_id(row.get("Id")) == agreement_id), None)
        if agreement is None:
            raise TenantContactConflict("Der Mietvertrag ist in Wowiport nicht mehr verfügbar. Bitte erneut laden.")
        restriction = agreement.get("RestrictionOfUse") or {}
        result = {"agreement_id": agreement_id, "partners": [], "incomplete": False}
        if (restriction.get("IsVacancy") or not valid_on(agreement, "StartContract", "EndOfContract", today)):
            return result, {}

        rows = self.gateway.read_all_rows("RentAccountingPersonDetails/Contractors", {
            "licenseAgreementId": agreement_id,
            "licenseAgreementActiveOn": today.isoformat(), "contractualUseActiveOn": today.isoformat(),
            "includePersonAddresses": "true", "includePersonCommunications": "true", "showNullValues": "true",
        })
        partners = {}
        entries = {}
        for row in rows:
            if (positive_id(row.get("LicenseAgreementId")) != agreement_id
                    or not valid_on(row, "ContractualUseValidFrom", "ContractualUseValidTo", today)):
                continue
            person = row.get("Person")
            if not isinstance(person, dict) or not valid_on(person, "ValidFrom", "ValidTo", today):
                continue
            person_id = positive_id(person.get("Id"))
            if person_id is None:
                result["incomplete"] = True
                continue
            partner = partners.setdefault(person_id, {"person_id": person_id, "name": person_name(person), "phones": []})
            addresses = {positive_id(item.get("Id")): item for item in person.get("Addresses") or [] if isinstance(item, dict)}
            for phone in person.get("Communications") or []:
                if not isinstance(phone, dict):
                    result["incomplete"] = True
                    continue
                communication_type = phone.get("CommunicationType") or {}
                type_id = positive_id(communication_type.get("Id"))
                if type_id not in (1, 3) or not phone.get("Content"):
                    continue
                address_id = phone.get("RelatedAddressId")
                if address_id is not None:
                    address = addresses.get(positive_id(address_id)) if positive_id(address_id) else None
                    if address is None:
                        result["incomplete"] = True
                        continue
                    if not valid_on(address, "ValidFrom", "ValidTo", today):
                        continue
                phone_id = positive_id(phone.get("Id"))
                if phone_id is None:
                    result["incomplete"] = True
                    continue
                key = (person_id, phone_id)
                if key in entries:
                    continue
                entries[key] = phone
                partner["phones"].append({
                    "id": phone_id, "type_id": type_id, "number": str(phone["Content"]),
                    "comment": str(phone.get("Explanation") or ""), "revision": phone_revision(phone),
                })
        result["partners"] = sorted(partners.values(), key=lambda item: (item["name"].casefold(), item["person_id"]))
        return result, entries

    def contacts(self, agreement_id: int) -> dict:
        return self._load(agreement_id)[0]

    def change(self, agreement_id: int, method: str, data: dict, actor_name: str) -> dict:
        person_id = positive_id(data.get("person_id"))
        phone_id = positive_id(data.get("phone_id"))
        if person_id is None or (method != "POST" and phone_id is None):
            raise ValueError("Bitte einen gültigen Vertragspartner und eine gültige Rufnummer auswählen.")
        payload, entries = self._load(agreement_id)
        if not any(item["person_id"] == person_id for item in payload["partners"]):
            raise TenantContactConflict("Der Vertragspartner ist aktuell nicht mehr verfügbar. Bitte erneut laden.")
        original = entries.get((person_id, phone_id)) if method != "POST" else None
        if method != "POST" and (original is None or data.get("revision") != phone_revision(original)):
            raise TenantContactConflict("Die Rufnummer oder ihre Gültigkeit wurde zwischenzeitlich geändert. Bitte erneut laden.")

        endpoint = f"PersonsWrite/Person/{person_id}/Communications"
        adapter = self.gateway.client._rest_adapter
        before = None if original is None else {
            "number": original["Content"], "type_id": original["CommunicationType"]["Id"],
            "comment": original.get("Explanation"), "related_address_id": original.get("RelatedAddressId"),
        }
        if method == "DELETE":
            adapter.delete(endpoint=f"{endpoint}/{phone_id}")
            after = None
        else:
            number = data.get("number")
            type_id = positive_id(data.get("type_id"))
            comment = data.get("comment", original.get("Explanation") or "" if original else "")
            if (not isinstance(number, str) or not re.fullmatch(r"[+0-9() /.*#-]{3,80}", number.strip())
                    or not any(character.isdigit() for character in number)):
                raise ValueError("Bitte eine gültige Rufnummer mit höchstens 80 Zeichen eingeben.")
            if type_id not in (1, 3):
                raise ValueError("Bitte Festnetz oder Mobil auswählen.")
            if not isinstance(comment, str) or len(comment) > 2000:
                raise ValueError("Der Kommentar darf höchstens 2000 Zeichen enthalten.")
            timestamp = datetime.now(ZoneInfo("Europe/Berlin")).strftime("%d.%m.%Y %H:%M:%S")
            explanation = "\n".join(value for value in (
                comment.strip(), f"Bearbeitet durch {actor_name} (datlaeuft, {timestamp})",
            ) if value)
            body = {"CommunicationTypeId": type_id, "Content": number.strip(), "Explanation": explanation,
                    "RelatedAddressId": original.get("RelatedAddressId") if original else None}
            if method == "POST":
                response = adapter.post(endpoint=endpoint, data=body)
                phone_id = positive_id(response.data)
            else:
                adapter.put(endpoint=f"{endpoint}/{phone_id}", data=body)
            after = {"number": body["Content"], "type_id": type_id, "comment": explanation,
                     "related_address_id": body["RelatedAddressId"]}
        return {"agreement_id": agreement_id, "person_id": person_id, "phone_id": phone_id,
                "before": before, "after": after}
