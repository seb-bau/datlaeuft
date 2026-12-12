from __future__ import annotations

import re
from datetime import date

from flask import current_app

from .audit import audit
from .models import Commission, WowiUseUnit
from .object_directory import directory_today, get_commission_object_choice
from .tenant_billing import TenantBillingAgreement, agreement_company_code, choose_contract_recipient, contract_recipients
from .utils import former_tenant_cutoff


def tenant_charge_object_choices(service, object_type, object_id, commission_type_id):
    if commission_type_id not in Commission.tenant_charge_type_ids():
        raise ValueError("Die ausgewählte Auftragsart ist nicht für eine Mieterbelastung eingerichtet.")
    if object_type not in {"license_agreement", "use_unit"} or not object_id:
        raise ValueError("Bitte eine Wohnung oder einen Mietvertrag auswählen.")
    choice = get_commission_object_choice(object_type, object_id)
    return tenant_charge_choices(
        service, (choice.get("use_unit") or {}).get("erp_id"),
        (choice.get("license_agreement") or {}).get("erp_id"),
    )


def tenant_charge_contracts(service, use_unit_id, current_agreement_id=None, *, required_target=None):
    if not use_unit_id:
        raise ValueError("Bitte eine Wohnung oder einen Mietvertrag auswählen.")
    agreements = service.get_tenant_charge_agreements(use_unit_id)
    today = directory_today()
    cutoff = former_tenant_cutoff(today)
    agreements = {agreement_id: entry for agreement_id, entry in agreements.items() if entry["end"] is None or entry["end"] > cutoff}
    reference_date = (agreements.get(current_agreement_id) or {}).get("start") or today
    previous = {
        agreement_id: entry["end"] for agreement_id, entry in agreements.items()
        if agreement_id != current_agreement_id and entry["end"] and entry["end"] < reference_date
    }
    latest_end = max(previous.values(), default=None)
    latest_ids = [agreement_id for agreement_id, end in previous.items() if end == latest_end]
    contracts = []
    for agreement_id, entry in sorted(
        agreements.items(), key=lambda pair: (pair[1]["start"] or date.min, pair[0]), reverse=True,
    ):
        if required_target and agreement_id != required_target["agreement_id"]:
            continue
        on_date = entry["end"] if entry["end"] is not None and entry["end"] < today else max(today, entry["start"] or today)
        recipients = {
            person["person_id"]: person["name"] for person in contract_recipients(service, agreement_id, on_date=on_date)
            if not required_target or person["person_id"] == required_target["person_id"]
        }
        if not recipients:
            continue
        start = entry["start"]
        end = entry["end"]
        status = "current"
        if end and end < today:
            status = "former"
        elif start and start > today:
            status = "future"
        if start and end:
            period = f"{start:%d.%m.%Y} bis {end:%d.%m.%Y}"
        elif start:
            period = f"ab {start:%d.%m.%Y}"
        else:
            period = f"bis {end:%d.%m.%Y}" if end else "laufend"
        contracts.append({
            "agreement_id": agreement_id,
            "label": f"Vertrag {entry['number']} · {period}",
            "status": status,
            "suggested": latest_ids == [agreement_id] and len(recipients) == 1,
            "recipients": [
                {"value": f"{agreement_id}:{person_id}", "name": name} for person_id, name in recipients.items()
            ],
        })
    return contracts


def tenant_charge_choices(service, use_unit_id, current_agreement_id=None):
    contracts = tenant_charge_contracts(service, use_unit_id, current_agreement_id)
    return {
        "current_available": any(
            contract["agreement_id"] == current_agreement_id and len(contract["recipients"]) == 1
            for contract in contracts
        ),
        "items": [
            {
                "value": recipient["value"],
                "label": f"{recipient['name']} · {contract['label']}",
                "suggested": contract["suggested"],
            }
            for contract in contracts for recipient in contract["recipients"]
        ],
    }


def resolve_tenant_charge_target(service, use_unit_id, current_agreement_id, selection, *, allow_existing_former=False):
    if not use_unit_id:
        raise ValueError("Bitte für die Mieterbelastung eine Wohnung oder einen Mietvertrag auswählen.")
    if selection == "current" and current_agreement_id:
        agreement_id, person_id = current_agreement_id, None
    elif isinstance(selection, str) and re.fullmatch(r"[1-9][0-9]{0,17}:[1-9][0-9]{0,17}", selection):
        agreement_id, person_id = map(int, selection.split(":"))
    else:
        raise ValueError("Bitte wählen Sie aus, wer belastet werden soll.")
    agreement = service.get_tenant_charge_agreements(use_unit_id, agreement_id=agreement_id).get(agreement_id)
    if agreement is None:
        raise ValueError("Der Mietvertrag für die Belastung gehört nicht zur ausgewählten Wohnung oder ist nicht verfügbar.")
    today = directory_today()
    if not allow_existing_former and agreement["end"] is not None and agreement["end"] <= former_tenant_cutoff(today):
        raise ValueError("Der ehemalige Mietvertrag wurde vor mindestens einem Jahr beendet und kann nicht neu ausgewählt werden.")
    former = agreement["end"] is not None and agreement["end"] < today
    on_date = agreement["end"] if former else max(today, agreement["start"] or today)
    recipients = {person["person_id"]: person for person in contract_recipients(service, agreement_id, on_date=on_date)}
    recipient = choose_contract_recipient(list(recipients.values()), person_id)
    return {
        "agreement_id": agreement_id,
        "agreement_number": agreement["number"],
        "person_id": recipient["person_id"],
        "name": recipient["name"],
    }, {**recipient, "bank_transfer_only": former}


def assign_tenant_charge_target(commission, target):
    commission.tenant_charge_target = target
    audit("commission.tenant_charge.update", "commission", commission.id, {
        "agreement_id": target["agreement_id"], "person_id": target["person_id"],
    })


def tenant_charge_invoice_recipient(commission, *, selection=None):
    from .wowiport import WowiportService

    target = commission.tenant_charge_target
    if selection is None and target is None:
        raise ValueError("Bitte wählen Sie aus, wer belastet werden soll.")
    use_unit = WowiUseUnit.query.filter_by(erp_id=commission.use_unit_id).one_or_none()
    if use_unit is None or use_unit.economic_unit is None:
        raise ValueError("Die Wohnung für die Mieterbelastung ist nicht verfügbar.")
    try:
        verified, recipient = resolve_tenant_charge_target(
            WowiportService(), use_unit.erp_id, commission.license_agreement_id,
            selection if selection is not None else f"{target['agreement_id']}:{target['person_id']}",
            allow_existing_former=selection is None,
        )
    except ValueError:
        raise
    except Exception as exc:
        current_app.logger.exception("tenant_charge_invoice_recipient_failed commission_id=%s", commission.id)
        raise ValueError("Die Empfängeranschrift konnte nicht aus Wowiport geladen werden.") from exc
    if not all(str(recipient.get(field) or "").strip() for field in ("name", "street", "postal_code", "town")):
        raise ValueError("Für die zu belastende Person fehlt eine vollständige Postanschrift in Wowiport.")
    agreement = TenantBillingAgreement(verified["agreement_id"], verified["agreement_number"], use_unit)
    return verified, agreement, agreement_company_code(agreement), recipient
