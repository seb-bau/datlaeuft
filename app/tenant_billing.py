from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from .models import (
    Invoice, InvoiceRecipientType, WowiCompanyCode, WowiEconomicUnit, WowiLicenseAgreement, WowiUseUnit,
)
from .utils import contractor_valid_on, is_recent_former_tenant


@dataclass(frozen=True)
class TenantBillingAgreement:
    erp_id: int
    id_num: str
    use_unit: WowiUseUnit


def tenant_billing_agreement(agreement_id: int, *, allow_former: bool = False, allow_existing_former: bool = False) -> WowiLicenseAgreement:
    from .object_directory import directory_today

    agreement = WowiLicenseAgreement.query.filter_by(
        erp_id=agreement_id, is_vacancy=False,
    ).one_or_none()
    if agreement is None or agreement.use_unit is None or agreement.use_unit.economic_unit is None:
        raise ValueError("Der ausgewählte Mietvertrag ist nicht verfügbar.")
    today = directory_today()
    ended = agreement.end_date is not None and agreement.end_date < today
    if ended and not allow_existing_former and allow_former and not is_recent_former_tenant(agreement.end_date, today):
        raise ValueError("Der ehemalige Mietvertrag wurde vor mindestens einem Jahr beendet und kann nicht neu ausgewählt werden.")
    if (ended or not agreement.active) and not (
        ended and (allow_existing_former or allow_former and is_recent_former_tenant(agreement.end_date, today))
        and agreement.use_unit.active and agreement.use_unit.economic_unit.active
        and agreement.use_unit.building is not None and agreement.use_unit.building.active
    ):
        raise ValueError("Der ausgewählte Mietvertrag ist nicht verfügbar.")
    return agreement


def agreement_company_code(agreement: WowiLicenseAgreement) -> WowiCompanyCode:
    company = WowiCompanyCode.query.filter_by(
        erp_id=agreement.use_unit.economic_unit.company_code_erp_id, active=True,
    ).one_or_none()
    if company is None:
        raise ValueError("Das Buchwerk des Mietvertrags ist nicht verfügbar.")
    return company


def agreement_uses_tenant_billing(agreement_id: int) -> bool:
    return WowiCompanyCode.query.join(
        WowiEconomicUnit, WowiEconomicUnit.company_code_erp_id == WowiCompanyCode.erp_id,
    ).join(
        WowiUseUnit, WowiUseUnit.economic_unit_id == WowiEconomicUnit.id,
    ).join(
        WowiLicenseAgreement, WowiLicenseAgreement.use_unit_id == WowiUseUnit.id,
    ).filter(
        WowiLicenseAgreement.erp_id == agreement_id,
        WowiCompanyCode.tenant_billing_issuer_id.is_not(None) | WowiCompanyCode.tenant_charge_letter_enabled.is_(True),
    ).first() is not None


def tenant_billing_issuer(company: WowiCompanyCode, *, existing_issuer_id: int | None = None) -> WowiCompanyCode:
    issuer = company.tenant_billing_issuer if company.tenant_billing_issuer_id is not None else company
    if issuer is None or not issuer.active or (
        issuer.document_creation_disabled and (existing_issuer_id is None or issuer.id != existing_issuer_id)
    ):
        raise ValueError("Für das ausstellende Buchwerk können keine neuen Rechnungen erstellt werden.")
    return issuer


def contract_recipients(service, agreement_id: int, *, on_date: date | None = None) -> list[dict]:
    from .object_directory import directory_today

    today = directory_today()
    reference_date = on_date or today
    options = {}
    if on_date is None:
        agreement = WowiLicenseAgreement.query.filter_by(erp_id=agreement_id).one_or_none()
        if agreement is None:
            options["allow_former"] = True
        else:
            if agreement.end_date is not None and agreement.end_date < today:
                reference_date = agreement.end_date
            elif agreement.start_date is not None and agreement.start_date > today:
                reference_date = agreement.start_date
    if reference_date != today:
        options["on_date"] = reference_date
    return [
        candidate for candidate in service.get_invoice_recipient_candidates(agreement_id, **options)
        if candidate.get("person_id") and str(candidate.get("name") or "").strip()
    ]


def choose_contract_recipient(candidates: list[dict], person_id: int | None) -> dict:
    if person_id is not None:
        for candidate in candidates:
            if candidate["person_id"] == person_id:
                return candidate
        raise ValueError("Die ausgewählte Person gehört nicht zum Mietvertrag.")
    if len(candidates) == 1:
        return candidates[0]
    if not candidates:
        raise ValueError("Für den Mietvertrag wurde keine Empfängeranschrift gefunden.")
    raise ValueError("Bitte wählen Sie einen Vertragspartner aus.")


def apply_contract_recipient(invoice: Invoice, agreement: WowiLicenseAgreement | TenantBillingAgreement, candidate: dict) -> None:
    invoice.recipient_license_agreement_erp_id = agreement.erp_id
    invoice.recipient_license_agreement_idnum = agreement.id_num
    invoice.recipient_person_erp_id = candidate.get("person_id")
    invoice.recipient_type = candidate.get("recipient_type") or InvoiceRecipientType.PRIVATE.value
    invoice.recipient_name = candidate.get("name")
    invoice.recipient_name_addition = candidate.get("name_addition")
    invoice.recipient_street = candidate.get("street")
    invoice.recipient_postal_code = candidate.get("postal_code")
    invoice.recipient_town = candidate.get("town")
    invoice.recipient_country_code = candidate.get("country_code") or "DE"
    invoice.recipient_email = candidate.get("email")
    invoice.recipient_vat_id = candidate.get("vat_id")


def apply_tenant_billing(
    invoice: Invoice, agreement: WowiLicenseAgreement | TenantBillingAgreement, company: WowiCompanyCode, candidate: dict,
) -> None:
    tenant_name = candidate.get("name")
    if not tenant_name:
        from .object_directory import directory_today

        reference_date = max(directory_today(), getattr(agreement, "start_date", None) or directory_today())
        end_date = getattr(agreement, "end_date", None)
        former = end_date is not None and end_date < directory_today()
        if former:
            reference_date = end_date
        tenant_name = ", ".join(dict.fromkeys(
            contractor.display_name for contractor in getattr(agreement, "contractors", ())
            if (former or contractor.active) and contractor.display_name and contractor_valid_on(contractor, reference_date)
        ))
    unit = agreement.use_unit
    building = unit.building
    property_address = unit.address or (building.address if building else None)
    if not property_address and building:
        locality = " ".join(part for part in (building.zip_code, building.town) if part)
        property_address = ", ".join(part for part in (building.street, locality) if part)

    if not all(str(value or "").strip() for value in (tenant_name, property_address, agreement.id_num)):
        raise ValueError("Im Mietvertrag fehlen Name, Objektanschrift oder Vertragsnummer.")
    self_billing = company.tenant_billing_issuer_id is None
    if not self_billing and not all(
        str(value or "").strip() for value in (company.seller_street, company.seller_postal_code, company.seller_town)
    ):
        raise ValueError(f"Bitte hinterlegen Sie die Rechnungsanschrift für das Buchwerk {company.code}.")

    invoice.tenant_billing_reference = {
        "company_code_id": company.id,
        "self_billing": self_billing,
        "agreement_erp_id": agreement.erp_id,
        "agreement_number": agreement.id_num,
        "tenant_name": tenant_name,
        "property_address": property_address,
        "person_erp_id": candidate.get("person_id"),
        "tenant_address": {
            field: candidate.get(field)
            for field in ("name", "name_addition", "street", "postal_code", "town", "country_code")
        },
    }
    invoice.due_date = None
    invoice.payment_information = None
    invoice.payment_reference = None
    if self_billing:
        apply_contract_recipient(invoice, agreement, candidate)
        invoice.recipient_name = tenant_name
        return
    invoice.recipient_license_agreement_erp_id = None
    invoice.recipient_license_agreement_idnum = None
    invoice.recipient_person_erp_id = None
    invoice.recipient_type = InvoiceRecipientType.BUSINESS.value
    invoice.recipient_name = company.seller_name or company.name
    invoice.recipient_name_addition = None
    invoice.recipient_street = company.seller_street
    invoice.recipient_postal_code = company.seller_postal_code
    invoice.recipient_town = company.seller_town
    invoice.recipient_country_code = company.seller_country_code
    invoice.recipient_email = company.tenant_billing_recipient_email
    invoice.recipient_vat_id = company.seller_vat_id
