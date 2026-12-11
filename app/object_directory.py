from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from itertools import zip_longest
import re
from typing import Any, Iterable
from zoneinfo import ZoneInfo
from flask import current_app
from sqlalchemy import and_, case, func, or_
from sqlalchemy.orm import joinedload, load_only, selectinload

from .extensions import db
from .models import (
    Commission,
    CraftActivity,
    CraftActivityDepartmentMapping,
    TimeTaskTemplate,
    User,
    WowiBuilding,
    WowiCompanyCode,
    WowiContractor,
    WowiDepartment,
    WowiEconomicUnit,
    WowiEconomicUnitJurisdiction,
    WowiLicenseAgreement,
    WowiUseUnit,
    utc_now,
    UserJurisdictionPersonMapping,
    WowiResponsibleOfficial
)
from .wowiport import WowiportService
from .blacklist import include_blacklisted, is_blacklisted
from .utils import contractor_valid_on, former_tenant_cutoff, use_unit_usage_values
from .settings import SettingKeys, settings, normalize_garage_usage_type_ids


@dataclass(frozen=True)
class CommissionObjectContext:
    economic_unit: WowiEconomicUnit
    building: WowiBuilding | None
    use_unit: WowiUseUnit | None
    license_agreement: WowiLicenseAgreement | None
    tenant_name: str | None


@dataclass(frozen=True)
class DepartmentAssignment:
    user: User | None
    department: WowiDepartment
    jurisdiction: (
        WowiEconomicUnitJurisdiction | None
    )
    responsible_official_erp_id: int | None


@dataclass(frozen=True)
class CommissionAssignment:
    user: User | None
    craft_activity: CraftActivity
    department: WowiDepartment
    jurisdiction: (
        WowiEconomicUnitJurisdiction | None
    )
    responsible_official_erp_id: int | None


def directory_today() -> date:
    return utc_now().astimezone(ZoneInfo("Europe/Berlin")).date()


@include_blacklisted()
def sync_object_directory() -> dict[str, int]:
    service = WowiportService()
    synced_at = utc_now()
    today = directory_today()
    former_cutoff = former_tenant_cutoff(today)
    result = {
        "departments": 0,
        "economic_units": 0,
        "jurisdictions": 0,
        "buildings": 0,
        "use_units": 0,
        "license_agreements": 0,
        "contractors": 0,
        "buildings_excluded": 0,
        "use_units_excluded": 0,
    }

    economic_rows = service.read_all_rows(
        "CommercialInventory/EconomicUnits",
        {
            "includeCompanyCode": "true",
            "showNullValues": "true",
        },
    )
    _require_rows(
        economic_rows,
        "Wirtschaftseinheiten",
    )

    building_rows = service.read_all_rows(
        "CommercialInventory/BuildingLands",
        {
            "buildingLandType": "Building",
            "showNullValues": "true",
        },
    )
    _require_rows(building_rows, "Gebäude")
    use_unit_rows = service.read_all_rows(
        "CommercialInventory/UseUnits",
        {"showNullValues": "true", "includeUseUnitTypes": "true"},
    )
    _require_rows(use_unit_rows, "Nutzungseinheiten")
    agreement_rows = service.read_all_rows(
        "RentAccounting/LicenseAgreements",
        {"showNullValues": "true"},
    )
    contractor_rows = service.read_all_rows(
        "RentAccountingPersonDetails/Contractors",
        {"showNullValues": "true"},
    )
    jurisdiction_rows = {}
    for row in economic_rows:
        erp_id = _as_int(_value(row, "Id", "id"))
        if erp_id is not None and erp_id not in jurisdiction_rows:
            jurisdiction_rows[erp_id] = service.read_all_rows(
                "CommercialInventory/EconomicUnit/Jurisdiction",
                {"economicUnitId": erp_id, "showNullValues": "true"},
            )
    official_rows = service.read_all_rows(
        "CommercialInventory/ResponsibleOfficial",
        {"showNullValues": "true", "includeMainCommunication": "true", "includePersonCommunications": "true"},
    )
    _require_rows(official_rows, "Sachbearbeiter")

    seen_economic_ids = set()

    for row in economic_rows:
        erp_id = _as_int(
            _value(row, "Id", "id")
        )

        if erp_id is None:
            continue

        company_code = _object(
            row,
            "CompanyCode",
            "companyCode",
        )
        universal_value = _value(
            row,
            "UniversalResponsibility",
            "universalResponsibility",
        )
        universal_object = (
            universal_value
            if isinstance(universal_value, dict)
            else {}
        )
        universal_official = _object(
            universal_object,
            "ResponsibleOfficial",
            "responsibleOfficial",
        ) or _object(
            row,
            "UniversalResponsibleOfficial",
            "UniversalResponsibilityOfficial",
            "ResponsibleOfficial",
        )
        universal_person = _object(
            universal_official,
            "Person",
            "person",
        )

        item = WowiEconomicUnit.query.filter_by(
            erp_id=erp_id
        ).one_or_none()

        if item is None:
            item = WowiEconomicUnit(
                erp_id=erp_id
            )
            db.session.add(item)

        item.id_num = _text(
            _value(row, "IdNum", "idNum")
        )
        item.name = _text(
            _value(row, "Name", "name")
        )
        item.location = _text(
            _value(row, "Location", "location")
        )
        item.company_code_erp_id = _as_int(
            _value(company_code, "Id", "id")
            or _value(
                row,
                "CompanyCodeId",
                "companyCodeId",
            )
        )

        company_code_code = _text(
            _value(
                company_code,
                "Code",
                "code",
                "IdNum",
                "idNum",
            )
            or _value(
                row,
                "CompanyCodeCode",
                "companyCodeCode",
            )
        )

        if (
            company_code_code is None
            and item.company_code_erp_id is not None
        ):
            local_company_code = (
                WowiCompanyCode.query.filter_by(
                    erp_id=item.company_code_erp_id
                ).one_or_none()
            )
            company_code_code = (
                local_company_code.code
                if local_company_code is not None
                else None
            )

        item.company_code_code = company_code_code
        item.universal_responsibility = (
            bool(universal_object)
            or _as_bool(universal_value)
        )
        item.universal_responsible_official_erp_id = (
            _as_int(
                _value(
                    universal_official,
                    "Id",
                    "id",
                )
                or _value(
                    row,
                    "UniversalResponsibleOfficialId",
                )
            )
        )
        item.universal_responsible_person_erp_id = (
            _as_int(
                _value(
                    universal_official,
                    "PersonId",
                    "personId",
                )
                or _value(
                    universal_person,
                    "Id",
                    "id",
                )
                or _value(
                    row,
                    "UniversalResponsiblePersonId",
                )
            )
        )
        item.active = True
        item.synced_at = synced_at

        seen_economic_ids.add(erp_id)
        result["economic_units"] += 1

    _deactivate_missing(
        WowiEconomicUnit,
        seen_economic_ids,
        synced_at,
    )
    db.session.flush()

    eligible_use_unit_rows = []
    use_unit_building_ids = set()

    for row in use_unit_rows:
        erp_id = _as_int(
            _value(row, "Id", "id")
        )

        if erp_id is None:
            continue

        if _row_has_exit_date(row):
            existing = (
                WowiUseUnit.query.filter_by(
                    erp_id=erp_id
                ).one_or_none()
            )

            if existing is not None:
                existing.exit_date = (
                    _row_exit_date(row)
                )
                existing.active = False
                existing.synced_at = synced_at

            continue

        building_erp_id = (
            _use_unit_building_erp_id(row)
        )

        if building_erp_id is None:
            continue

        eligible_use_unit_rows.append(row)
        use_unit_building_ids.add(
            building_erp_id
        )

    eligible_building_rows = []
    eligible_building_ids = set()

    for row in building_rows:
        erp_id = _as_int(
            _value(row, "Id", "id")
        )
        building_type = _text(
            _value(
                row,
                "BuildingLandType",
                "buildingLandType",
            )
        )

        if erp_id is None:
            continue

        if _row_has_exit_date(row):
            existing = (
                WowiBuilding.query.filter_by(
                    erp_id=erp_id
                ).one_or_none()
            )

            if existing is not None:
                existing.exit_date = (
                    _row_exit_date(row)
                )
                existing.active = False
                existing.synced_at = synced_at

            continue

        if (
                building_type is not None
                and building_type.lower()
                != "building"
        ):
            continue

        if erp_id not in use_unit_building_ids:
            continue

        eligible_building_rows.append(row)
        eligible_building_ids.add(erp_id)

    eligible_use_unit_rows = [
        row
        for row in eligible_use_unit_rows
        if (
                _use_unit_building_erp_id(row)
                in eligible_building_ids
        )
    ]

    result["buildings_excluded"] = (
            len(building_rows)
            - len(eligible_building_rows)
    )
    result["use_units_excluded"] = (
            len(use_unit_rows)
            - len(eligible_use_unit_rows)
    )

    seen_building_ids = set()

    for row in eligible_building_rows:
        erp_id = _as_int(
            _value(row, "Id", "id")
        )

        if erp_id is None:
            continue

        economic = _object(
            row,
            "EconomicUnit",
            "economicUnit",
        )
        economic_erp_id = _as_int(
            _value(economic, "Id", "id")
            or _value(
                row,
                "EconomicUnitId",
                "economicUnitId",
            )
        )
        economic_unit = _economic_unit(
            economic_erp_id
        )
        address = _object(
            row,
            "EstateAddress",
            "estateAddress",
            "Address",
            "address",
        )
        street = _text(
            _value(
                address,
                "StreetComplete",
                "streetComplete",
            )
            or _join(
                _value(
                    address,
                    "Street",
                    "street",
                ),
                _value(
                    address,
                    "HouseNumber",
                    "houseNumber",
                ),
            )
        )
        zip_code = _text(
            _value(
                address,
                "Zip",
                "zip",
                "PostalCode",
                "postalCode",
            )
        )
        town = _text(
            _value(
                address,
                "Town",
                "town",
                "City",
                "city",
            )
        )

        item = WowiBuilding.query.filter_by(
            erp_id=erp_id
        ).one_or_none()

        if item is None:
            item = WowiBuilding(
                erp_id=erp_id
            )
            db.session.add(item)

        item.id_num = _text(
            _value(row, "IdNum", "idNum")
        )
        item.economic_unit_erp_id = (
            economic_erp_id
        )
        item.economic_unit = economic_unit
        item.street = street
        item.zip_code = zip_code
        item.town = town
        item.address = _join(
            street,
            _join(zip_code, town),
            separator=", ",
        )
        item.exit_date = None
        item.active = True
        item.synced_at = synced_at

        seen_building_ids.add(erp_id)
        result["buildings"] += 1

    _deactivate_missing(
        WowiBuilding,
        seen_building_ids,
        synced_at,
    )
    db.session.flush()

    seen_use_unit_ids = set()

    for row in eligible_use_unit_rows:
        erp_id = _as_int(
            _value(row, "Id", "id")
        )

        if erp_id is None:
            continue

        building_object = _object(
            row,
            "BuildingLand",
            "buildingLand",
            "Building",
            "building",
        )
        building_erp_id = _as_int(
            _value(
                building_object,
                "Id",
                "id",
            )
            or _value(
                row,
                "BuildingLandId",
                "buildingLandId",
            )
        )
        building = (
            WowiBuilding.query.filter_by(
                erp_id=building_erp_id
            ).one_or_none()
            if building_erp_id is not None
            else None
        )
        economic = _object(
            row,
            "EconomicUnit",
            "economicUnit",
        )
        economic_erp_id = _as_int(
            _value(economic, "Id", "id")
            or _value(
                row,
                "EconomicUnitId",
                "economicUnitId",
            )
            or (
                building.economic_unit_erp_id
                if building
                else None
            )
        )
        floor = _object(
            row,
            "Floor",
            "floor",
        )
        position = _object(
            row,
            "Position",
            "position",
        )
        address_object = _object(
            row,
            "EstateAddress",
            "estateAddress",
            "Address",
            "address",
        )
        address = (
            _format_address(address_object)
            or (
                building.address
                if building
                else None
            )
        )

        item = WowiUseUnit.query.filter_by(
            erp_id=erp_id
        ).one_or_none()

        if item is None:
            item = WowiUseUnit(
                erp_id=erp_id
            )
            db.session.add(item)

        item.id_num = _text(
            _value(row, "IdNum", "idNum")
        )
        item.economic_unit_erp_id = (
            economic_erp_id
        )
        item.economic_unit = _economic_unit(
            economic_erp_id
        )
        item.building_erp_id = building_erp_id
        item.building = building
        item.floor_name = _text(
            _value(floor, "Name", "name")
            or _value(row, "FloorName")
        )
        item.position_name = _text(
            _value(position, "Name", "name")
            or _value(row, "PositionName")
        )
        item.description_of_position = _text(
            _value(
                row,
                "DescriptionOfPosition",
                "descriptionOfPosition",
            )
        )
        item.address = address
        for field, value in use_unit_usage_values(row, today).items():
            setattr(item, field, value)

        item.exit_date = None
        item.active = True
        item.synced_at = synced_at

        seen_use_unit_ids.add(erp_id)
        result["use_units"] += 1

    _deactivate_missing(
        WowiUseUnit,
        seen_use_unit_ids,
        synced_at,
    )
    db.session.flush()

    seen_agreement_ids = set()
    existing_agreements = {item.erp_id: item for item in WowiLicenseAgreement.query.all()}

    for row in agreement_rows:
        end_date = _as_date(_value(row, "EndOfContract", "endOfContract", "EndDate", "endDate"))
        erp_id = _as_int(
            _value(row, "Id", "id")
        )

        if erp_id is None:
            continue

        if end_date is not None and end_date <= former_cutoff:
            item = existing_agreements.get(erp_id)
            if item is not None:
                item.end_date = end_date
                item.active = False
            continue

        use_unit_object = _object(
            row,
            "UseUnit",
            "useUnit",
        )
        use_unit_erp_id = _as_int(
            _value(
                use_unit_object,
                "Id",
                "id",
            )
            or _value(
                row,
                "UseUnitId",
                "useUnitId",
            )
        )
        use_unit = (
            WowiUseUnit.query.filter_by(
                erp_id=use_unit_erp_id
            ).one_or_none()
            if use_unit_erp_id is not None
            else None
        )
        if (
            use_unit is None
            or not use_unit.active
            or use_unit.building is None
            or not use_unit.building.active
        ):
            continue
        restriction = _object(
            row,
            "RestrictionOfUse",
            "restrictionOfUse",
        )

        item = existing_agreements.get(erp_id)

        if item is None:
            item = WowiLicenseAgreement(
                erp_id=erp_id
            )
            db.session.add(item)
            existing_agreements[erp_id] = item

        item.id_num = _text(
            _value(row, "IdNum", "idNum")
        )
        item.use_unit_erp_id = use_unit_erp_id
        item.use_unit = use_unit
        item.start_date = _as_date(
            _value(
                row,
                "StartContract",
                "startContract",
                "StartDate",
                "startDate",
            )
        )
        item.end_date = end_date
        item.is_vacancy = _as_bool(
            _value(
                restriction,
                "IsVacancy",
                "isVacancy",
            )
            or _value(
                row,
                "IsVacancy",
                "isVacancy",
            )
        )
        item.active = end_date is None or end_date >= today
        item.synced_at = synced_at

        seen_agreement_ids.add(erp_id)
        result["license_agreements"] += 1

    _deactivate_missing(
        WowiLicenseAgreement,
        seen_agreement_ids,
        synced_at,
    )
    db.session.flush()

    result["contractors"] = _store_contractors(contractor_rows, synced_at, today, agreement_ids=seen_agreement_ids)
    result["tenant_names_updated"] = refresh_commission_tenant_names(today=today)

    seen_department_ids = set()
    seen_jurisdiction_ids = set()

    for economic_unit in (
        WowiEconomicUnit.query.filter_by(
            active=True
        ).all()
    ):
        response_rows = jurisdiction_rows[economic_unit.erp_id]
        rows = []

        for response_row in response_rows:
            universal_official = _object(
                response_row,
                "EconomicUnitUniversalResponsibleOfficial",
                "economicUnitUniversalResponsibleOfficial",
            )
            economic_unit.universal_responsibility = (
                _as_bool(
                    _value(
                        response_row,
                        "EconomicUnitUniversalResponsibility",
                        "economicUnitUniversalResponsibility",
                    )
                )
            )
            economic_unit.universal_responsible_official_erp_id = (
                _as_int(
                    _value(
                        universal_official,
                        "Id",
                        "id",
                    )
                )
            )
            economic_unit.universal_responsible_person_erp_id = (
                _as_int(
                    _value(
                        universal_official,
                        "PersonId",
                        "personId",
                    )
                )
            )
            economic_unit.universal_responsible_user_erp_id = _as_int(
                _value(universal_official, "UserId", "userId")
            )
            economic_unit.universal_responsible_name = (
                _person_name(_object(universal_official, "Person", "person"))
                or _text(_value(universal_official, "PersonName", "personName"))
            )
            jurisdiction_list = _value(
                response_row,
                "EconomicUnitJurisdictionList",
                "economicUnitJurisdictionList",
            )

            if isinstance(
                jurisdiction_list,
                list,
            ):
                rows.extend(
                    row
                    for row in jurisdiction_list
                    if isinstance(row, dict)
                )
            elif (
                _value(
                    response_row,
                    "Id",
                    "id",
                )
                is not None
            ):
                rows.append(response_row)

        for row in rows:
            erp_id = _as_int(
                _value(row, "Id", "id")
            )
            department = _object(
                row,
                "Department",
                "department",
            )
            department_type = _object(
                row,
                "DepartmentType",
                "departmentType",
            ) or _object(
                department,
                "DepartmentType",
                "departmentType",
            )
            official = _object(
                row,
                "ResponsibleOfficial",
                "responsibleOfficial",
            )
            person = _object(
                official,
                "Person",
                "person",
            )

            department_erp_id = _as_int(
                _value(
                    department,
                    "Id",
                    "id",
                )
                or _value(
                    row,
                    "DepartmentId",
                    "departmentId",
                )
            )
            department_type_erp_id = _as_int(
                _value(
                    department_type,
                    "Id",
                    "id",
                )
                or _value(
                    row,
                    "DepartmentTypeId",
                    "departmentTypeId",
                )
            )

            if (
                    erp_id is None
                    or department_erp_id is None
                    or department_type_erp_id is None
            ):
                continue

            department_name = _text(
                _value(
                    department,
                    "Name",
                    "name",
                )
            )

            cached_department = (
                WowiDepartment.query.filter_by(
                    erp_id=department_erp_id
                ).one_or_none()
            )

            if cached_department is None:
                cached_department = WowiDepartment(
                    erp_id=department_erp_id,
                    name=(
                            department_name
                            or str(department_erp_id)
                    ),
                )
                db.session.add(cached_department)

            cached_department.name = (
                    department_name
                    or cached_department.name
            )
            cached_department.active = True
            cached_department.synced_at = synced_at

            if (
                    department_erp_id
                    not in seen_department_ids
            ):
                result["departments"] += 1

            seen_department_ids.add(
                department_erp_id
            )

            item = (
                WowiEconomicUnitJurisdiction.query
                .filter_by(
                    erp_id=erp_id
                )
                .one_or_none()
            )

            if item is None:
                item = WowiEconomicUnitJurisdiction(
                    erp_id=erp_id,
                    economic_unit=economic_unit,
                    department_type_erp_id=(
                        department_type_erp_id
                    ),
                )
                db.session.add(item)

            item.economic_unit = economic_unit
            item.department_erp_id = department_erp_id
            item.department_name = department_name
            item.department_type_erp_id = (
                department_type_erp_id
            )
            item.department_type_name = _text(
                _value(
                    department_type,
                    "Name",
                    "name",
                )
            )
            item.responsible_official_erp_id = (
                _as_int(
                    _value(
                        official,
                        "Id",
                        "id",
                    )
                )
            )
            item.responsible_person_erp_id = (
                _as_int(
                    _value(
                        official,
                        "PersonId",
                        "personId",
                    )
                    or _value(
                        person,
                        "Id",
                        "id",
                    )
                )
            )
            item.responsible_user_erp_id = _as_int(
                _value(official, "UserId", "userId")
            )
            item.responsible_name = (
                    _person_name(person)
                    or _text(
                _value(
                    official,
                    "PersonName",
                    "personName",
                    "Name",
                    "name",
                )
            )
            )
            item.main_jurisdiction = _as_bool(
                _value(
                    row,
                    "MainJurisdiction",
                    "mainJurisdiction",
                )
            )
            item.active = True
            item.synced_at = synced_at

            seen_jurisdiction_ids.add(erp_id)
            result["jurisdictions"] += 1

    _deactivate_missing(
        WowiEconomicUnitJurisdiction,
        seen_jurisdiction_ids,
        synced_at,
    )
    _deactivate_missing(
        WowiDepartment,
        seen_department_ids,
        synced_at,
    )

    result["responsible_officials"] = sync_responsible_official_directory(service, synced_at, rows=official_rows)

    return result


def _store_contractors(rows: list[dict[str, Any]], synced_at: datetime, today: date, *, agreement_ids: set[int] | None = None) -> int:
    agreements = {item.erp_id: item for item in WowiLicenseAgreement.query.all() if agreement_ids is None or item.erp_id in agreement_ids}
    former_cutoff = former_tenant_cutoff(today)
    existing = {(item.erp_id, item.license_agreement_erp_id): item for item in WowiContractor.query.all()}
    seen = set()
    for row in rows:
        erp_id = _as_int(_value(row, "Id", "id"))
        agreement_object = _object(row, "LicenseAgreement", "licenseAgreement")
        agreement_id = _as_int(_value(agreement_object, "Id", "id") or _value(row, "LicenseAgreementId", "licenseAgreementId"))
        agreement = agreements.get(agreement_id)
        name = _person_name(_object(row, "Person", "person")) or _text(_value(row, "Name", "name"))
        if erp_id is None or agreement is None or name is None:
            continue
        end_date = _as_date(_value(row, "EndOfContract", "endOfContract")) or agreement.end_date
        if end_date is not None and end_date <= former_cutoff:
            continue
        key = (erp_id, agreement_id)
        item = existing.get(key)
        if item is None:
            item = WowiContractor(erp_id=erp_id, license_agreement_erp_id=agreement_id, display_name=name)
            db.session.add(item)
            existing[key] = item
        item.license_agreement = agreement
        item.person_erp_id = _as_int(_value(_object(row, "Person", "person"), "Id", "id") or _value(row, "PersonId", "personId"))
        item.display_name = name
        item.contractual_use_from = _as_date(_value(row, "ContractualUseValidFrom", "contractualUseValidFrom", "ContractualUseFrom", "contractualUseFrom"))
        item.contractual_use_to = _as_date(_value(row, "ContractualUseValidTo", "contractualUseValidTo", "ContractualUseTo", "contractualUseTo"))
        reference_date = max(today, agreement.start_date or today, item.contractual_use_from or today)
        item.active = agreement.active and contractor_valid_on(row, reference_date)
        item.synced_at = synced_at
        seen.add(key)
    for key, item in existing.items():
        if key not in seen and item.active:
            item.active = False
            item.synced_at = synced_at
    return len(seen)


def refresh_commission_tenant_names(*, today: date | None = None) -> int:
    today = today or directory_today()
    agreements = WowiLicenseAgreement.query.filter(
        or_(WowiLicenseAgreement.end_date.is_(None), WowiLicenseAgreement.end_date >= today),
    ).options(selectinload(WowiLicenseAgreement.contractors)).all()
    names = {}
    for agreement in agreements:
        reference_date = max(today, agreement.start_date or today)
        names[agreement.erp_id] = ", ".join(sorted({
            item.display_name for item in agreement.contractors
            if agreement.active and not agreement.is_vacancy and item.active and contractor_valid_on(item, reference_date)
        })) or None
    if not names:
        return 0
    commissions = Commission.query.options(load_only(
        Commission.id, Commission.license_agreement_id, Commission.tenant_name,
    )).filter(Commission.license_agreement_id.in_(names)).all()
    updated = 0
    for commission in commissions:
        name = names[commission.license_agreement_id]
        if commission.tenant_name != name:
            commission.tenant_name = name
            updated += 1
    return updated


@include_blacklisted()
def sync_contract_partners() -> dict[str, int]:
    service = WowiportService()
    rows = service.read_all_rows("RentAccountingPersonDetails/Contractors", {"showNullValues": "true"})
    _require_rows(rows, "Vertragspartner")
    today = directory_today()
    count = _store_contractors(rows, utc_now(), today)
    updated = refresh_commission_tenant_names(today=today)
    return {"contractors": count, "tenant_names_updated": updated}


@include_blacklisted()
def sync_responsible_official_directory(
    service: WowiportService,
    synced_at: datetime,
    *,
    rows: list[dict[str, Any]] | None = None,
) -> int:
    from .user_sync import sync_responsible_official_contact

    if rows is None:
        rows = service.read_all_rows(
            "CommercialInventory/ResponsibleOfficial",
            {"showNullValues": "true", "includeMainCommunication": "true", "includePersonCommunications": "true"},
        )
    _require_rows(rows, "Sachbearbeiter")
    records = {}
    for row in rows:
        erp_id = _as_int(_value(row, "Id", "id"))
        if erp_id is None or erp_id <= 0:
            raise RuntimeError("Wowiport hat eine ungültige Sachbearbeiter-ID geliefert.")
        if erp_id in records and records[erp_id] != row:
            raise RuntimeError("Wowiport hat widersprüchliche Sachbearbeiterdaten geliefert.")
        records[erp_id] = row

    existing = {item.erp_id: item for item in WowiResponsibleOfficial.query.all()}
    for erp_id, row in records.items():
        item = existing.get(erp_id)
        if item is None:
            item = WowiResponsibleOfficial(erp_id=erp_id)
            db.session.add(item)
        person = _object(row, "Person", "person")
        name = _person_name(person) or _text(_value(row, "PersonName", "personName"))
        item.user_erp_id = _as_int(_value(row, "UserId", "userId"))
        item.person_erp_id = _as_int(
            _value(person, "Id", "id") or _value(row, "PersonId", "personId")
        )
        item.name = name[:500] if name else None
        item.active = True
        item.synced_at = synced_at
        sync_responsible_official_contact(row)

    _deactivate_missing(WowiResponsibleOfficial, set(records), synced_at)
    current_app.logger.info("responsible_official_directory_synced count=%s", len(records))
    return len(records)


def resolve_commission_object(
    data: dict[str, Any],
    require_address: bool = False,
) -> CommissionObjectContext:
    object_type = _text(
        data.get("object_type")
    )
    object_id = _as_int(
        data.get("object_id")
    )
    agreement = None
    use_unit = None
    building = None
    economic_unit = None

    if object_type and object_id:
        if object_type == "license_agreement":
            agreement = db.session.get(
                WowiLicenseAgreement,
                object_id,
            )

            if (
                agreement is None
                or not _agreement_is_available(agreement)
            ):
                raise ValueError(
                    "Der ausgewählte Mietvertrag "
                    "ist nicht mehr verfügbar."
                )

            use_unit = agreement.use_unit
            if (
                use_unit is None
                or not use_unit.active
            ):
                raise ValueError(
                    "Die Nutzungseinheit des "
                    "Mietvertrags ist nicht mehr "
                    "verfügbar."
                )

        elif object_type == "use_unit":
            use_unit = db.session.get(
                WowiUseUnit,
                object_id,
            )

            if (
                use_unit is None
                or not use_unit.active
            ):
                raise ValueError(
                    "Die ausgewählte Nutzungseinheit "
                    "ist nicht mehr verfügbar."
                )

        elif object_type == "building":
            building = db.session.get(
                WowiBuilding,
                object_id,
            )

            if (
                building is None
                or not building.active
            ):
                raise ValueError(
                    "Das ausgewählte Gebäude "
                    "ist nicht mehr verfügbar."
                )

        elif object_type == "economic_unit":
            economic_unit = db.session.get(WowiEconomicUnit, object_id)
            if economic_unit is None or not economic_unit.active:
                raise ValueError("Die ausgewählte Wirtschaftseinheit ist nicht mehr verfügbar.")

        else:
            raise ValueError(
                "Die ausgewählte Objektart ist ungültig."
            )

    else:
        agreement_idnum = _text(
            data.get("license_agreement_idnum")
        )
        use_unit_idnum = _text(
            data.get("use_unit_idnum")
        )
        building_idnum = _text(
            data.get("building_idnum")
        )

        if agreement_idnum:
            agreement = _single_by_idnum(
                WowiLicenseAgreement,
                agreement_idnum,
                "Mietvertrag",
            )
            use_unit = agreement.use_unit

        if use_unit_idnum:
            selected_use_unit = _single_by_idnum(
                WowiUseUnit,
                use_unit_idnum,
                "Nutzungseinheit",
            )

            if (
                use_unit is not None
                and use_unit.id
                != selected_use_unit.id
            ):
                raise ValueError(
                    "Mietvertrag und Nutzungseinheit "
                    "gehören nicht zusammen."
                )

            use_unit = selected_use_unit

        if building_idnum:
            building = _single_by_idnum(
                WowiBuilding,
                building_idnum,
                "Gebäude",
            )

    if agreement is not None and not _agreement_is_available(agreement):
        raise ValueError("Der ausgewählte Mietvertrag ist nicht mehr verfügbar.")

    if use_unit is not None:
        if (
            building is not None
            and use_unit.building_id
            != building.id
        ):
            raise ValueError(
                "Nutzungseinheit und Gebäude "
                "gehören nicht zusammen."
            )

        building = use_unit.building

        if (
                building is None
                or not building.active
        ):
            raise ValueError(
                "Das zugehörige Gebäude ist "
                "nicht mehr verfügbar."
            )

    economic_unit = economic_unit or (
        use_unit.economic_unit
        if (
            use_unit is not None
            and use_unit.economic_unit is not None
        )
        else (
            building.economic_unit
            if building is not None
            else None
        )
    )

    if (
        economic_unit is None
        or not economic_unit.active
    ):
        raise ValueError(
            "Für das ausgewählte Objekt ist keine "
            "aktive Wirtschaftseinheit hinterlegt."
        )

    if (
        economic_unit.company_code_erp_id is None
        or not economic_unit.company_code_code
    ):
        raise ValueError(
            "Für die Wirtschaftseinheit ist "
            "kein Buchwerk hinterlegt."
        )

    requested_company_code = _text(
        data.get("company_code_code")
    )

    if (
        requested_company_code
        and requested_company_code
        != economic_unit.company_code_code
    ):
        raise ValueError(
            "Das übergebene Buchwerk gehört "
            "nicht zum ausgewählten Objekt."
        )

    tenant_names = []

    if object_type == "economic_unit" and require_address:
        building = resolve_commission_address_building(economic_unit)

    if (
        agreement is not None
        and not agreement.is_vacancy
    ):
        tenant_names = [
            contractor.display_name
            for contractor in agreement.contractors
            if contractor.active and contractor_valid_on(contractor, max(directory_today(), agreement.start_date or directory_today()))
        ]

    return CommissionObjectContext(
        economic_unit=economic_unit,
        building=building,
        use_unit=use_unit,
        license_agreement=agreement,
        tenant_name=(
            ", ".join(
                sorted(set(tenant_names))
            )
            or None
        ),
    )


def resolve_commission_creator_official_id(
    user: User | None,
) -> int | None:
    if user is None or user.id is None or is_blacklisted("user", user.id):
        return None

    mappings = (
        UserJurisdictionPersonMapping.query
        .filter_by(user_id=user.id, active=True)
        .all()
    )

    if len(mappings) > 1:
        return None

    if mappings:
        person_id = mappings[0].jurisdiction_person_erp_id
    else:
        person_id = user.person_erp_id
        if person_id is not None:
            owner = UserJurisdictionPersonMapping.query.filter_by(
                jurisdiction_person_erp_id=person_id,
                active=True,
            ).one_or_none()
            if owner is not None and owner.user_id != user.id:
                return None

    if person_id is None or is_blacklisted("person", person_id):
        return None
    jurisdictions = (
        WowiEconomicUnitJurisdiction.query
        .join(
            WowiEconomicUnit,
            WowiEconomicUnit.id
            == WowiEconomicUnitJurisdiction.economic_unit_id,
        )
        .filter(
            WowiEconomicUnit.active.is_(True),
            WowiEconomicUnit.universal_responsibility.is_(False),
            WowiEconomicUnitJurisdiction.active.is_(True),
            WowiEconomicUnitJurisdiction.responsible_person_erp_id
            == person_id,
        )
        .all()
    )
    economic_units = (
        WowiEconomicUnit.query
        .filter(
            WowiEconomicUnit.active.is_(True),
            WowiEconomicUnit.universal_responsibility.is_(True),
            WowiEconomicUnit.universal_responsible_person_erp_id
            == person_id,
        )
        .all()
    )
    official_ids = {
        item.responsible_official_erp_id
        for item in jurisdictions
        if item.responsible_official_erp_id is not None
    }
    official_ids.update(
        item.universal_responsible_official_erp_id
        for item in economic_units
        if item.universal_responsible_official_erp_id is not None
    )

    official_ids.update(
        official.erp_id
        for official in (
            WowiResponsibleOfficial.query
            .filter(
                WowiResponsibleOfficial.active.is_(True),
                WowiResponsibleOfficial.person_erp_id == person_id,
            )
            .all()
        )
    )

    official_ids = {
        official_id
        for official_id in official_ids
        if not is_blacklisted("official", official_id)
    }

    return next(iter(official_ids)) if len(official_ids) == 1 else None


def resolve_department_assignment(
    economic_unit: WowiEconomicUnit,
    department: WowiDepartment,
    *,
    require_user: bool = True,
    require_responsible_official: bool = True,
) -> DepartmentAssignment:
    if not department.active:
        raise ValueError(
            "Die ausgewählte Abteilung ist "
            "nicht aktiv."
        )

    jurisdiction = None

    if economic_unit.universal_responsibility:
        responsible_official_erp_id = (
            economic_unit
            .universal_responsible_official_erp_id
        )
        responsible_person_erp_id = (
            economic_unit
            .universal_responsible_person_erp_id
        )
    else:
        jurisdictions = (
            WowiEconomicUnitJurisdiction.query
            .filter_by(
                economic_unit_id=(
                    economic_unit.id
                ),
                department_erp_id=(
                    department.erp_id
                ),
                active=True,
            )
            .all()
        )
        main_jurisdictions = [
            item
            for item in jurisdictions
            if item.main_jurisdiction
        ]
        candidates = (
            main_jurisdictions
            or jurisdictions
        )

        if len(candidates) != 1:
            raise ValueError(
                "Für Wirtschaftseinheit und "
                "Abteilung ist keine eindeutige "
                "Zuständigkeit hinterlegt."
            )

        jurisdiction = candidates[0]
        responsible_official_erp_id = (
            jurisdiction
            .responsible_official_erp_id
        )
        responsible_person_erp_id = (
            jurisdiction
            .responsible_person_erp_id
        )

    if (
        is_blacklisted("official", responsible_official_erp_id)
        or is_blacklisted("person", responsible_person_erp_id)
    ):
        responsible_official_erp_id = None
        responsible_person_erp_id = None

    if require_responsible_official and responsible_official_erp_id is None:
        raise ValueError(
            "In der Zuständigkeit fehlt der "
            "zuständige Sachbearbeiter."
        )

    if (
        require_user
        and responsible_person_erp_id is None
    ):
        raise ValueError(
            "In der Zuständigkeit fehlt "
            "die verantwortliche Person."
        )

    assigned_user: User | None = None

    if require_user:
        manual_mapping = (
            UserJurisdictionPersonMapping.query
            .filter_by(
                jurisdiction_person_erp_id=(
                    responsible_person_erp_id
                ),
                active=True,
            )
            .one_or_none()
        )

        if manual_mapping is not None:
            assigned_user = manual_mapping.user

            if (
                assigned_user is None
                or not assigned_user.is_active
                or assigned_user.craftsman_erp_id
                is None
            ):
                raise ValueError(
                    "Die manuell zugeordnete "
                    "Wowiport-Person verweist nicht "
                    "auf einen aktiven Handwerker."
                )
        else:
            users = User.query.filter_by(
                person_erp_id=(
                    responsible_person_erp_id
                ),
                is_active_flag=True,
            ).all()
            users = [
                user
                for user in users
                if user.craftsman_erp_id
                is not None
            ]

            if len(users) != 1:
                raise ValueError(
                    "Die zuständige Wowiport-Person "
                    "ist keinem eindeutigen aktiven "
                    "Handwerker zugeordnet."
                )

            assigned_user = users[0]

    return DepartmentAssignment(
        user=assigned_user,
        department=department,
        jurisdiction=jurisdiction,
        responsible_official_erp_id=(
            responsible_official_erp_id
        ),
    )


def resolve_commission_assignment(
    service_positions: Iterable[
        TimeTaskTemplate
    ],
    object_context: CommissionObjectContext,
    *,
    require_user: bool = True,
) -> CommissionAssignment:
    positions = list(service_positions)

    if not positions:
        raise ValueError(
            "Mindestens eine Leistung ist erforderlich."
        )

    if any(
        position.craft_activity_id is None
        for position in positions
    ):
        raise ValueError(
            "Mindestens einer Leistung ist "
            "kein Gewerk zugeordnet."
        )

    craft_activity_ids = {
        position.craft_activity_id
        for position in positions
    }

    if len(craft_activity_ids) != 1:
        raise ValueError(
            "Alle Positionen eines Auftrags müssen "
            "demselben Gewerk angehören."
        )

    craft_activity_id = next(
        iter(craft_activity_ids)
    )
    mapping = (
        CraftActivityDepartmentMapping.query
        .filter_by(
            craft_activity_id=craft_activity_id
        )
        .one_or_none()
    )

    if (
        mapping is None
        or not mapping.department.active
    ):
        craft_activity = db.session.get(
            CraftActivity,
            craft_activity_id,
        )
        craft_name = (
            craft_activity.name
            if craft_activity is not None
            else str(craft_activity_id)
        )

        raise ValueError(
            f"Für das Gewerk „{craft_name}“ "
            "ist keine aktive Abteilung hinterlegt."
        )

    assignment = resolve_department_assignment(
        object_context.economic_unit,
        mapping.department,
        require_user=require_user,
        require_responsible_official=False,
    )

    return CommissionAssignment(
        user=assignment.user,
        craft_activity=mapping.craft_activity,
        department=assignment.department,
        jurisdiction=assignment.jurisdiction,
        responsible_official_erp_id=(
            assignment
            .responsible_official_erp_id
        ),
    )


def commission_service_positions():
    return (
        TimeTaskTemplate.query
        .filter(
            TimeTaskTemplate.active.is_(True),
            TimeTaskTemplate
            .erp_service_catalogue_id
            .isnot(None),
            TimeTaskTemplate
            .craft_activity_id
            .isnot(None),
            TimeTaskTemplate.craft_activity.has(
                CraftActivity.active.is_(True)
                & CraftActivity.app_enabled.is_(
                    True
                )
                & CraftActivity.erp_id.isnot(None)
            ),
        )
    )


def commission_creation_tasks():
    return (
        commission_service_positions()
        .join(
            CraftActivityDepartmentMapping,
            (
                CraftActivityDepartmentMapping
                .craft_activity_id
                == TimeTaskTemplate.craft_activity_id
            ),
        )
        .join(
            WowiDepartment,
            (
                WowiDepartment.id
                == CraftActivityDepartmentMapping
                .department_id
            ),
        )
        .filter(
            WowiDepartment.active.is_(True),
        )
    )


def _agreement_is_available(agreement: WowiLicenseAgreement, today: date | None = None) -> bool:
    today = today or directory_today()
    return agreement.active and (agreement.end_date is None or agreement.end_date >= today)


def _available_agreement_filter(today: date):
    return and_(
        WowiLicenseAgreement.active.is_(True),
        or_(WowiLicenseAgreement.end_date.is_(None), WowiLicenseAgreement.end_date >= today),
    )


def _current_agreement_filter(today: date):
    return and_(
        _available_agreement_filter(today),
        or_(WowiLicenseAgreement.start_date.is_(None), WowiLicenseAgreement.start_date <= today),
    )


def _current_contractor_filter(today: date):
    return and_(
        WowiContractor.active.is_(True),
        or_(WowiContractor.contractual_use_from.is_(None), WowiContractor.contractual_use_from <= today),
        or_(WowiContractor.contractual_use_to.is_(None), WowiContractor.contractual_use_to >= today),
    )


def _available_contractor_filter(today: date):
    reference_date = case((WowiLicenseAgreement.start_date > today, WowiLicenseAgreement.start_date), else_=today)
    return _current_contractor_filter(reference_date)


def search_commission_reporters(search_text: str, limit: int = 20) -> list[dict[str, Any]]:
    normalized = " ".join(search_text.split())
    if len(normalized) < 2:
        return []
    today = directory_today()
    address_text, house_number = _address_search_parts(normalized)
    patterns = _search_patterns(address_text)
    unit_matches = [_unit_search_pattern(pattern) for pattern in patterns]
    current_tenant = _current_contractor_filter(today)
    tenant_match = WowiLicenseAgreement.contractors.any(and_(
        current_tenant,
        *(or_(_search_patterns_filter([pattern], WowiContractor.display_name), unit_match)
          for pattern, unit_match in zip(patterns, unit_matches)),
    ))
    agreements = (
        WowiLicenseAgreement.query.join(WowiLicenseAgreement.use_unit)
        .join(WowiUseUnit.building).join(WowiUseUnit.economic_unit)
        .filter(
            _current_agreement_filter(today), WowiLicenseAgreement.is_vacancy.is_(False),
            WowiUseUnit.active.is_(True), WowiBuilding.active.is_(True), WowiEconomicUnit.active.is_(True),
            WowiLicenseAgreement.contractors.any(current_tenant),
            or_(
                _search_patterns_filter(_search_patterns(normalized), WowiLicenseAgreement.id_num),
                and_(_building_house_number_filter(house_number), or_(and_(*unit_matches), tenant_match)),
            ),
        )
        .order_by(WowiLicenseAgreement.id_num.asc(), WowiLicenseAgreement.id.asc())
        .limit(limit).all()
    )
    items = []
    for agreement in agreements:
        choice = get_commission_object_choice("license_agreement", agreement.id)
        tenants = WowiContractor.query.filter(
            WowiContractor.license_agreement_id == agreement.id, current_tenant,
        ).order_by(WowiContractor.display_name.asc(), WowiContractor.erp_id.asc()).all()
        choice["tenants"] = [{"contractor_id": tenant.erp_id, "name": tenant.display_name} for tenant in tenants]
        choice["label"] = agreement.id_num or "Mietvertrag"
        choice["tenant_name"] = ", ".join(tenant.display_name for tenant in tenants)
        items.append(choice)
    return items


def resolve_commission_reporter(data: dict[str, Any]) -> tuple[str | None, dict[str, Any] | None]:
    values = [data.get("reporter_agreement_id"), data.get("reporter_contractor_id")]
    if all(value is None or value == "" for value in values):
        if str(data.get("reporter") or "").strip():
            raise ValueError("Bitte den Melder über die Mietersuche auswählen.")
        return None, None
    if any(isinstance(value, bool) or not isinstance(value, (int, str)) or not str(value).strip().isdigit() or int(value) <= 0 for value in values):
        raise ValueError("Bitte genau einen gültigen Mieter als Melder auswählen.")
    reporter_text = data.get("reporter")
    if reporter_text is not None and not isinstance(reporter_text, str):
        raise ValueError("Die Angaben zum Melder müssen als Text eingegeben werden.")
    agreement_id, contractor_id = (int(value) for value in values)
    get_commission_object_choice("license_agreement", agreement_id)
    today = directory_today()
    tenant = WowiContractor.query.join(WowiContractor.license_agreement).filter(
        WowiContractor.license_agreement_id == agreement_id, WowiContractor.erp_id == contractor_id,
        _current_contractor_filter(today), _current_agreement_filter(today),
        WowiLicenseAgreement.is_vacancy.is_(False),
    ).one_or_none()
    if tenant is None:
        raise ValueError("Der ausgewählte Mieter ist nicht mehr als Melder verfügbar. Bitte erneut suchen.")
    contact = WowiportService().get_reporter_contact_item(
        tenant.license_agreement_erp_id, contractor_id, on_date=today,
    )
    if "reporter" in data:
        reporter_text = (reporter_text or "").strip() or None
    else:
        reporter_text = contact["text"]
    return reporter_text, {
        "agreement_id": agreement_id, "contractor_id": contractor_id,
        "name": contact["name"], "agreement_number": contact["agreement_number"],
    }


def _search_patterns_filter(patterns: list[str], *columns):
    return and_(*(or_(*(column.ilike(pattern, escape="\\") for column in columns)) for pattern in patterns))


def _search_patterns(text: str) -> list[str]:
    return ["%" + term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%" for term in text.split()]


def _unit_search_pattern(pattern: str):
    return or_(
        _search_patterns_filter([pattern], WowiUseUnit.id_num, WowiUseUnit.address,
                                WowiUseUnit.floor_name, WowiUseUnit.position_name, WowiUseUnit.description_of_position),
        WowiUseUnit.building.has(_search_patterns_filter([pattern], WowiBuilding.id_num, WowiBuilding.address)),
    )


def _address_search_parts(text: str):
    matches = list(re.finditer(r"(?<![\w./-])([0-9]{1,4}(?:\s*[a-z])?(?:\s*[-–/]\s*[0-9]{1,4}(?:\s*[a-z])?)?)(?=\s|,|$)", text, re.IGNORECASE))
    if not matches:
        return text, None
    match = matches[-1]
    remainder = re.sub(r"\s*,\s*", " ", text[:match.start()] + " " + text[match.end():]).strip()
    if not any(character.isalpha() for character in remainder):
        return text, None
    house_number = re.sub(r"\s+", "", match.group(1)).casefold().replace("–", "-")
    return remainder, house_number


def _building_house_number_filter(house_number):
    if house_number is None:
        return True
    parts = re.findall(r"[0-9]+|[a-z]|[-/]", house_number)
    pattern = r"(^|[ \t])" + r"[ \t]*".join(
        "0*" + str(int(part)) if part.isdigit() else "[-–]" if part == "-" else re.escape(part)
        for part in parts
    ) + r"[ \t]*(,|$)"
    street = func.coalesce(func.nullif(func.trim(WowiBuilding.street), ""), WowiBuilding.address)
    return func.lower(street).regexp_match(pattern)


def search_invoice_contracts(search_text: str, company_erp_ids: list[int], limit: int = 50, *, former_tenants: bool = False, current_agreement_id: int | None = None) -> list[dict[str, Any]]:
    normalized = " ".join(search_text.split())
    if len(normalized) < 2 or not company_erp_ids:
        return []

    number_match = _search_patterns_filter(_search_patterns(normalized), WowiLicenseAgreement.id_num)
    address_text, house_number = _address_search_parts(normalized)
    patterns = _search_patterns(address_text)
    unit_matches = [_unit_search_pattern(pattern) for pattern in patterns]
    today = directory_today()
    former_filter = and_(WowiLicenseAgreement.end_date > former_tenant_cutoff(today), WowiLicenseAgreement.end_date < today)
    agreement_filter = former_filter if former_tenants else _available_agreement_filter(today)
    selected_former = former_filter if former_tenants else False
    if current_agreement_id is not None and not former_tenants:
        selected_former = and_(WowiLicenseAgreement.erp_id == current_agreement_id, WowiLicenseAgreement.end_date < today)
        agreement_filter = or_(agreement_filter, selected_former)
    reference_date = case(
        (selected_former, WowiLicenseAgreement.end_date),
        (WowiLicenseAgreement.start_date > today, WowiLicenseAgreement.start_date),
        else_=today,
    )
    tenant_filter = [
        or_(WowiContractor.active.is_(True), selected_former),
        or_(WowiContractor.contractual_use_from.is_(None), WowiContractor.contractual_use_from <= reference_date),
        or_(WowiContractor.contractual_use_to.is_(None), WowiContractor.contractual_use_to >= reference_date),
    ]
    tenant_match = WowiLicenseAgreement.contractors.any(and_(
        *tenant_filter,
        *(or_(_search_patterns_filter([pattern], WowiContractor.display_name), unit_match)
          for pattern, unit_match in zip(patterns, unit_matches)),
    ))
    address_match = and_(_building_house_number_filter(house_number), or_(and_(*unit_matches), tenant_match))
    agreements = (
        WowiLicenseAgreement.query.join(WowiLicenseAgreement.use_unit)
        .join(WowiUseUnit.building).join(WowiUseUnit.economic_unit)
        .filter(
            agreement_filter,
            WowiLicenseAgreement.is_vacancy.is_(False),
            WowiUseUnit.active.is_(True), WowiBuilding.active.is_(True), WowiEconomicUnit.active.is_(True),
            WowiEconomicUnit.company_code_erp_id.in_(company_erp_ids),
            or_(number_match, address_match),
        )
        .order_by(
            case((func.lower(WowiLicenseAgreement.id_num) == normalized.lower(), 0), (number_match, 1), else_=2),
            WowiLicenseAgreement.id_num.asc(), WowiLicenseAgreement.id.asc(),
        )
        .limit(limit)
        .all()
    )
    choices = []
    seen = set()
    for agreement in agreements:
        ended = agreement.end_date is not None and agreement.end_date < today
        _append_choice(choices, seen, ("license_agreement", agreement.id), former_tenants=ended)
    return choices


def _garage_usage_type_ids() -> list[int]:
    try:
        return normalize_garage_usage_type_ids(settings.get(SettingKeys.WOWI_GARAGE_USE_UNIT_TYPE_IDS))
    except (TypeError, ValueError):
        return []


def _garage_unit_filter(today: date, type_ids: list[int]):
    return and_(
        WowiUseUnit.usage_type_erp_id.in_(type_ids),
        or_(WowiUseUnit.usage_type_valid_from.is_(None), WowiUseUnit.usage_type_valid_from <= today),
        or_(WowiUseUnit.usage_type_valid_to.is_(None), WowiUseUnit.usage_type_valid_to >= today),
    )


def _search_agreements(search_text: str, context: str, today: date, limit: int, garage_priority):
    if limit <= 0:
        return []
    original_patterns = _search_patterns(search_text)
    address_text, house_number = _address_search_parts(search_text)
    patterns = _search_patterns(address_text)
    terms = address_text.split()
    unit_matches = [WowiLicenseAgreement.use_unit.has(_unit_search_pattern(pattern)) for pattern in patterns]
    text_matches = [or_(unit_match, _search_patterns_filter([pattern], WowiLicenseAgreement.id_num))
                    for pattern, unit_match in zip(patterns, unit_matches)]
    partner_match = WowiLicenseAgreement.contractors.any(and_(
        _available_contractor_filter(today),
        *(or_(text_match, _search_patterns_filter([pattern], WowiContractor.display_name))
          for pattern, text_match in zip(patterns, text_matches)),
    ))
    vacancy_match = and_(WowiLicenseAgreement.is_vacancy.is_(True),
                         *(or_(text_match, "leerstand".startswith(term.casefold()))
                           for term, text_match in zip(terms, text_matches)))
    reference_match = or_(
        _search_patterns_filter(original_patterns, WowiLicenseAgreement.id_num),
        WowiLicenseAgreement.use_unit.has(_search_patterns_filter(original_patterns, WowiUseUnit.id_num)),
    )
    house_match = WowiLicenseAgreement.use_unit.has(
        WowiUseUnit.building.has(_building_house_number_filter(house_number))) if house_number else True
    first_partner = db.session.query(func.min(WowiContractor.display_name)).filter(
        WowiContractor.license_agreement_id == WowiLicenseAgreement.id,
        _available_contractor_filter(today),
    ).correlate(WowiLicenseAgreement).scalar_subquery()
    query = WowiLicenseAgreement.query.options(
        joinedload(WowiLicenseAgreement.use_unit).joinedload(WowiUseUnit.economic_unit),
        joinedload(WowiLicenseAgreement.use_unit).joinedload(WowiUseUnit.building).joinedload(WowiBuilding.economic_unit),
        selectinload(WowiLicenseAgreement.contractors),
    ).filter(
        _available_agreement_filter(today),
        WowiLicenseAgreement.use_unit.has(and_(
            WowiUseUnit.active.is_(True), WowiUseUnit.building.has(WowiBuilding.active.is_(True)),
            or_(WowiUseUnit.economic_unit.has(WowiEconomicUnit.active.is_(True)),
                and_(WowiUseUnit.economic_unit_id.is_(None),
                     WowiUseUnit.building.has(WowiBuilding.economic_unit.has(WowiEconomicUnit.active.is_(True))))),
        )),
        or_(reference_match, and_(house_match, or_(and_(*text_matches), partner_match, vacancy_match))),
    )
    ordering = [case((func.lower(WowiLicenseAgreement.id_num) == search_text.lower(), 0), else_=1), garage_priority]
    if context != "agreement":
        ordering.extend((WowiLicenseAgreement.is_vacancy.asc(), func.coalesce(first_partner, WowiLicenseAgreement.id_num, "")))
    return query.order_by(*ordering, WowiLicenseAgreement.id_num, WowiLicenseAgreement.id).limit(limit).all()


def _search_garage_objects(search_text: str, limit: int, include_use_units: bool) -> list[dict[str, Any]]:
    type_ids = _garage_usage_type_ids()
    if not type_ids or limit <= 0:
        return []
    today = directory_today()
    address_text, house_number = _address_search_parts(search_text)
    patterns = _search_patterns(address_text)
    unit_patterns = [_unit_search_pattern(pattern) for pattern in patterns]
    agreement_match = and_(
        _available_agreement_filter(today),
        *(or_(unit_match,
              _search_patterns_filter([pattern], WowiLicenseAgreement.id_num),
              WowiLicenseAgreement.contractors.any(and_(
                  _available_contractor_filter(today), _search_patterns_filter([pattern], WowiContractor.display_name),
              ))) for pattern, unit_match in zip(patterns, unit_patterns)),
    )
    units = WowiUseUnit.query.options(
        joinedload(WowiUseUnit.economic_unit),
        joinedload(WowiUseUnit.building).joinedload(WowiBuilding.economic_unit),
        selectinload(WowiUseUnit.license_agreements).selectinload(WowiLicenseAgreement.contractors),
    ).filter(
        WowiUseUnit.active.is_(True), _garage_unit_filter(today, type_ids),
        WowiUseUnit.building.has(WowiBuilding.active.is_(True)),
        or_(WowiUseUnit.economic_unit.has(WowiEconomicUnit.active.is_(True)),
            and_(WowiUseUnit.economic_unit_id.is_(None),
                 WowiUseUnit.building.has(WowiBuilding.economic_unit.has(WowiEconomicUnit.active.is_(True))))),
        WowiUseUnit.building.has(_building_house_number_filter(house_number)) if house_number else True,
        or_(and_(*unit_patterns), WowiUseUnit.license_agreements.any(agreement_match)),
    ).order_by(WowiUseUnit.id_num, WowiUseUnit.id).limit(limit).all()
    if not units:
        return []
    matching_ids = {identity for (identity,) in WowiLicenseAgreement.query.join(WowiUseUnit).filter(
        WowiUseUnit.id.in_([unit.id for unit in units]), agreement_match,
    ).with_entities(WowiLicenseAgreement.id).all()}
    choices = []
    seen = set()
    for unit in units:
        if len(choices) >= limit:
            break
        if include_use_units:
            before = len(choices)
            _append_choice(choices, seen, ("use_unit", unit.id))
            if len(choices) == before:
                continue
        agreements = sorted((agreement for agreement in unit.license_agreements if _agreement_is_available(agreement, today)),
                            key=lambda agreement: (agreement.id not in matching_ids, agreement.start_date or date.min, agreement.id))
        for agreement in agreements:
            if len(choices) >= limit:
                break
            _append_choice(choices, seen, ("license_agreement", agreement.id))
    for choice in choices:
        choice["is_garage"] = True
    return choices


def search_commission_objects(
    search_text: str,
    search_context: str = "tenant",
    limit: int = 30,
    *,
    include_use_units: bool = True,
) -> list[dict[str, Any]]:
    normalized = " ".join(
        search_text.split()
    )

    if len(normalized) < 2:
        return []
    if search_context == "garage":
        return _search_garage_objects(normalized, limit, include_use_units)

    original_patterns = _search_patterns(normalized)
    address_text, house_number = _address_search_parts(normalized) if search_context in {"tenant", "address", "use_unit", "all"} else (normalized, None)
    terms = address_text.split()
    patterns = _search_patterns(address_text)
    house_match = _building_house_number_filter(house_number)
    unit_house_match = WowiUseUnit.building.has(house_match) if house_number else True
    today = directory_today()
    choices = []
    seen = set()

    unit_match = and_(*(_unit_search_pattern(pattern) for pattern in patterns), unit_house_match)

    garage_unit = _garage_unit_filter(today, _garage_usage_type_ids())
    garage_unit_priority = case((garage_unit, 1), else_=0)
    garage_agreement_priority = case((WowiLicenseAgreement.use_unit.has(garage_unit), 1), else_=0)
    if search_context in {"tenant", "agreement", "all"}:
        for agreement in _search_agreements(normalized, search_context, today, limit, garage_agreement_priority):
            _append_choice(choices, seen, ("license_agreement", agreement.id))

    if search_context in {
        "use_unit",
        "all",
    }:
        use_units = (
            WowiUseUnit.query
            .filter(
                WowiUseUnit.active.is_(True),
                WowiUseUnit.building.has(
                    WowiBuilding.active.is_(True)
                ),
                unit_match,
            )
            .order_by(
                case((func.lower(WowiUseUnit.id_num) == normalized.lower(), 0), else_=1),
                garage_unit_priority, WowiUseUnit.id_num.asc(), WowiUseUnit.id,
            )
            .limit(limit)
            .all()
        )

        for use_unit in use_units:
            if include_use_units:
                _append_choice(choices, seen, ("use_unit", use_unit.id))
            for agreement in sorted(use_unit.license_agreements, key=lambda item: (item.start_date or date.min, item.id)):
                if _agreement_is_available(agreement, today):
                    _append_choice(choices, seen, ("license_agreement", agreement.id))

    if search_context in {
        "address",
        "all",
    }:
        buildings = (
            WowiBuilding.query
            .filter(
                WowiBuilding.active.is_(True),
                _search_patterns_filter(patterns, WowiBuilding.id_num, WowiBuilding.address),
                house_match,
            )
            .order_by(
                WowiBuilding.id_num.asc()
            )
            .limit(limit)
            .all()
        )

        for building in buildings:
            key = (
                "building",
                building.id,
            )
            _append_choice(
                choices,
                seen,
                key,
            )

        if search_context == "address" and buildings:
            building_ids = [building.id for building in buildings]
            agreements = WowiLicenseAgreement.query.join(WowiUseUnit).filter(
                _available_agreement_filter(today), WowiUseUnit.active.is_(True),
                WowiUseUnit.building_id.in_(building_ids),
            ).order_by(
                garage_agreement_priority, WowiUseUnit.id_num.asc(), WowiLicenseAgreement.start_date.asc(), WowiLicenseAgreement.id.asc(),
            ).limit(limit).all()
            for agreement in agreements:
                _append_choice(choices, seen, ("license_agreement", agreement.id))

    if include_use_units and search_context in {"tenant", "address"}:
        vacancy_unit_match = and_(*(or_(
            _unit_search_pattern(pattern), "leerstand".startswith(term.casefold()),
        ) for term, pattern in zip(terms, patterns)))
        if search_context == "address":
            vacancy_unit_match = WowiUseUnit.building_id.in_([building.id for building in buildings])
        vacant_units = WowiUseUnit.query.filter(
            WowiUseUnit.active.is_(True), WowiUseUnit.building.has(WowiBuilding.active.is_(True)),
            ~WowiUseUnit.license_agreements.any(_current_agreement_filter(today)), vacancy_unit_match, unit_house_match,
        ).order_by(garage_unit_priority, WowiUseUnit.id_num.asc(), WowiUseUnit.id).limit(limit).all()
        for use_unit in vacant_units:
            _append_choice(choices, seen, ("use_unit", use_unit.id))

    if search_context in {"economic_unit", "all"}:
        economic_units = WowiEconomicUnit.query.filter(
            WowiEconomicUnit.active.is_(True),
            _search_patterns_filter(original_patterns, WowiEconomicUnit.id_num, WowiEconomicUnit.name, WowiEconomicUnit.location),
        ).order_by(WowiEconomicUnit.id_num.asc()).limit(limit).all()
        economic_buildings = []
        economic_agreements = []
        if search_context == "economic_unit" and economic_units:
            economic_buildings = WowiBuilding.query.filter(
                WowiBuilding.active.is_(True), WowiBuilding.economic_unit_id.in_([item.id for item in economic_units]),
            ).order_by(WowiBuilding.id_num.asc(), WowiBuilding.id.asc()).limit(limit).all()
            economic_agreements = WowiLicenseAgreement.query.join(WowiUseUnit).filter(
                _available_agreement_filter(today), WowiUseUnit.active.is_(True),
                WowiUseUnit.building_id.in_([item.id for item in economic_buildings]),
            ).order_by(WowiUseUnit.id_num.asc(), WowiLicenseAgreement.start_date.asc(), WowiLicenseAgreement.id.asc()).limit(limit).all()
        for economic_unit in economic_units:
            _append_choice(choices, seen, ("economic_unit", economic_unit.id))
            for building in economic_buildings:
                if building.economic_unit_id != economic_unit.id:
                    continue
                _append_choice(choices, seen, ("building", building.id))
                for agreement in economic_agreements:
                    if agreement.use_unit.building_id == building.id:
                        _append_choice(choices, seen, ("license_agreement", agreement.id))

    if search_context == "address":
        grouped = []
        for parent in choices:
            if parent["object_type"] != "building":
                continue
            grouped.append(parent)
            grouped.extend(item for item in choices if item["object_type"] != "building" and item["building"]["erp_id"] == parent["building"]["erp_id"])
        choices = grouped

    if search_context == "all":
        object_types = ("license_agreement", "use_unit", "building", "economic_unit")
        groups = [
            [item for item in choices if item["object_type"] == object_type]
            for object_type in object_types
        ]
        choices = [item for group in zip_longest(*groups) for item in group if item is not None]

    return choices[:limit]


def search_mobile_commission_objects(search_text: str, limit: int) -> list[dict[str, Any]]:
    normalized = " ".join(search_text.split())
    if len(normalized) < 2:
        return []

    exact = normalized.lower()
    today = directory_today()
    address_text, house_number = _address_search_parts(normalized)
    house_match = _building_house_number_filter(house_number)
    original_patterns = _search_patterns(normalized)
    terms = address_text.split()
    patterns = _search_patterns(address_text)
    unit_patterns = [_unit_search_pattern(pattern) for pattern in patterns]
    active_economic_unit = WowiEconomicUnit.active.is_(True)
    has_active_building = WowiUseUnit.building.has(WowiBuilding.active.is_(True))
    active_unit = and_(
        WowiUseUnit.active.is_(True),
        has_active_building,
        or_(
            WowiUseUnit.economic_unit.has(active_economic_unit),
            and_(
                WowiUseUnit.economic_unit_id.is_(None),
                WowiUseUnit.building.has(WowiBuilding.economic_unit.has(active_economic_unit)),
            ),
        ),
    )
    unit_house_match = WowiUseUnit.building.has(house_match) if house_number else True
    unit_match = and_(unit_house_match, *unit_patterns)
    vacancy_match = and_(
        unit_house_match,
        *(or_(match, "leerstand".startswith(term.casefold())) for term, match in zip(terms, unit_patterns)),
    )
    tenant_match = WowiLicenseAgreement.contractors.any(and_(
        _available_contractor_filter(today),
        *(or_(_search_patterns_filter([pattern], WowiContractor.display_name), address_match)
          for pattern, address_match in zip(patterns, unit_patterns)),
    ))
    exact_tenant = WowiLicenseAgreement.contractors.any(and_(
        _available_contractor_filter(today),
        func.lower(WowiContractor.display_name) == exact,
    ))
    exact_building_address = or_(func.lower(WowiBuilding.street) == exact, func.lower(WowiBuilding.address) == exact)
    exact_unit_address = or_(
        func.lower(WowiUseUnit.address) == exact,
        WowiUseUnit.building.has(exact_building_address),
    )

    def candidates(object_type, model, query, exact_address=False, exact_name=False):
        rank = case(
            (func.lower(model.id_num) == exact, 0),
            (exact_address, 1),
            (exact_name, 2),
            else_=3,
        )
        return [
            (object_type, object_id, priority)
            for object_id, priority in query.with_entities(model.id, rank)
            .order_by(rank, model.id_num, model.id).limit(limit)
        ]

    groups = (
        candidates("economic_unit", WowiEconomicUnit, WowiEconomicUnit.query.filter(
            active_economic_unit,
            _search_patterns_filter(original_patterns, WowiEconomicUnit.id_num, WowiEconomicUnit.name, WowiEconomicUnit.location),
        ), exact_name=func.lower(WowiEconomicUnit.name) == exact),
        candidates("building", WowiBuilding, WowiBuilding.query.filter(
            WowiBuilding.active.is_(True),
            WowiBuilding.economic_unit.has(active_economic_unit),
            or_(
                func.lower(WowiBuilding.id_num) == exact,
                and_(house_match, _search_patterns_filter(patterns, WowiBuilding.id_num, WowiBuilding.address)),
            ),
        ), exact_address=exact_building_address),
        candidates("license_agreement", WowiLicenseAgreement, WowiLicenseAgreement.query.join(WowiLicenseAgreement.use_unit).filter(
            active_unit,
            _available_agreement_filter(today),
            or_(
                _search_patterns_filter(original_patterns, WowiLicenseAgreement.id_num),
                unit_match,
                and_(unit_house_match, tenant_match),
                and_(WowiLicenseAgreement.is_vacancy.is_(True), vacancy_match),
            ),
        ), exact_address=exact_unit_address, exact_name=exact_tenant),
    )
    matches = [item for group in zip_longest(*groups) for item in group if item is not None]
    selected = sorted(matches, key=lambda item: item[2])[:limit]
    queries = (
        ("economic_unit", WowiEconomicUnit, ()),
        ("building", WowiBuilding, (joinedload(WowiBuilding.economic_unit),)),
        ("license_agreement", WowiLicenseAgreement, (
            joinedload(WowiLicenseAgreement.use_unit).joinedload(WowiUseUnit.economic_unit),
            joinedload(WowiLicenseAgreement.use_unit).joinedload(WowiUseUnit.building).joinedload(WowiBuilding.economic_unit),
            selectinload(WowiLicenseAgreement.contractors),
        )),
    )
    loaded = {}
    for object_type, model, loaders in queries:
        ids = [object_id for kind, object_id, _ in selected if kind == object_type]
        if ids:
            loaded.update(
                ((object_type, row.id), row)
                for row in model.query.options(*loaders).filter(model.id.in_(ids))
            )

    choices = []
    for object_type, object_id, _ in selected:
        if (object_type, object_id) in loaded:
            try:
                choices.append(_serialize_choice(object_type, object_id, mobile_context=True))
            except ValueError:
                continue
    return choices


def resolve_commission_address_building(economic_unit: WowiEconomicUnit | None) -> WowiBuilding:
    if economic_unit is None or not economic_unit.active:
        raise ValueError("Die Wirtschaftseinheit ist nicht mehr verfügbar.")
    buildings = WowiBuilding.query.filter(
        WowiBuilding.economic_unit_id == economic_unit.id,
        WowiBuilding.active.is_(True),
        WowiBuilding.address.is_not(None),
    ).order_by(WowiBuilding.id_num.asc(), WowiBuilding.id.asc()).all()
    for building in buildings:
        if building.address.strip():
            return building
    raise ValueError("Für diese Wirtschaftseinheit ist keine aktive Gebäudeadresse hinterlegt. Bitte den Objektspiegel prüfen.")


def get_commission_object_choice(
    object_type: str,
    object_id: int,
) -> dict[str, Any]:
    return _serialize_choice(
        object_type,
        object_id,
    )


def _append_choice(
    choices: list[dict[str, Any]],
    seen: set[tuple[str, int]],
    key: tuple[str, int],
    *,
    former_tenants: bool = False,
) -> None:
    if key in seen:
        return

    try:
        choice = _serialize_choice(*key, former_tenants=former_tenants)
    except ValueError:
        return

    choices.append(choice)
    seen.add(key)


def _serialize_choice(
    object_type: str,
    object_id: int,
    *,
    mobile_context: bool = False,
    former_tenants: bool = False,
) -> dict[str, Any]:
    economic_unit = None
    today = directory_today()
    if object_type == "license_agreement":
        agreement = db.session.get(
            WowiLicenseAgreement,
            object_id,
        )

        if (
            agreement is None
            or not (
                agreement.end_date is not None and agreement.end_date < today
                if former_tenants else _agreement_is_available(agreement, today)
            )
        ):
            raise ValueError(
                "Der Mietvertrag ist nicht verfügbar."
            )

        use_unit = agreement.use_unit
        if (
            use_unit is None
            or not use_unit.active
        ):
            raise ValueError(
                "Die Nutzungseinheit des "
                "Mietvertrags ist nicht "
                "verfügbar."
            )
        building = (
            use_unit.building
            if use_unit
            else None
        )
        tenant_names = (
            [
                contractor.display_name
                for contractor
                in agreement.contractors
                if (former_tenants or contractor.active) and contractor_valid_on(
                    contractor, agreement.end_date if former_tenants else max(today, agreement.start_date or today),
                )
            ]
            if not agreement.is_vacancy
            else []
        )
        tenant_name = (
            ", ".join(
                sorted(set(tenant_names))
            )
            or None
        )
        is_vacancy = agreement.is_vacancy

    elif object_type == "use_unit":
        agreement = None
        use_unit = db.session.get(
            WowiUseUnit,
            object_id,
        )

        if (
            use_unit is None
            or not use_unit.active
        ):
            raise ValueError(
                "Die Nutzungseinheit "
                "ist nicht verfügbar."
            )

        building = use_unit.building
        tenant_name = None
        is_vacancy = not any(
            _agreement_is_available(item, today) and not item.is_vacancy
            and (item.start_date is None or item.start_date <= today)
            for item in use_unit.license_agreements
        )

    elif object_type == "building":
        agreement = None
        use_unit = None
        building = db.session.get(
            WowiBuilding,
            object_id,
        )

        if (
            building is None
            or not building.active
        ):
            raise ValueError(
                "Das Gebäude ist nicht verfügbar."
            )

        tenant_name = None
        is_vacancy = False

    elif object_type == "economic_unit":
        agreement = None
        use_unit = None
        building = None
        economic_unit = db.session.get(WowiEconomicUnit, object_id)
        tenant_name = None
        is_vacancy = False

    else:
        raise ValueError(
            "Die Objektart ist ungültig."
        )

    if use_unit is not None:
        if not use_unit.active:
            raise ValueError(
                "Die Nutzungseinheit ist "
                "nicht verfügbar."
            )

        building = use_unit.building

    if (
        object_type != "economic_unit"
        and (building is None or not building.active)
    ):
        raise ValueError(
            "Das Gebäude ist nicht verfügbar."
        )

    economic_unit = economic_unit or (
        use_unit.economic_unit
        if (
            use_unit is not None
            and use_unit.economic_unit is not None
        )
        else (
            building.economic_unit
            if building is not None
            else None
        )
    )

    if (
        economic_unit is None
        or not economic_unit.active
    ):
        raise ValueError(
            "Die Wirtschaftseinheit "
            "ist nicht verfügbar."
        )

    economic_address = None
    if object_type == "economic_unit":
        if mobile_context:
            economic_address = economic_unit.location
        else:
            try:
                economic_address = resolve_commission_address_building(economic_unit).address
            except ValueError:
                economic_address = economic_unit.location

    if agreement is not None:
        label = (
            tenant_name
            or (
                "Leerstand"
                if is_vacancy
                else "Mietvertrag"
            )
        )
    elif use_unit is not None:
        label = use_unit.id_num or use_unit.description_of_position or "Wohnung / Nutzungseinheit"
        if is_vacancy:
            label = f"Leerstand · {label}"
    elif building is not None:
        label = building.address or building.id_num or "Gebäude"
    else:
        label = economic_unit.name or economic_unit.id_num or "Wirtschaftseinheit"

    choice = {
        "object_type": object_type,
        "object_id": object_id,
        "label": label,
        "tenant_name": tenant_name,
        "is_vacancy": is_vacancy,
        "is_future": bool(agreement is not None and agreement.start_date is not None and agreement.start_date > today),
        "company_code": {
            "erp_id": (
                economic_unit.company_code_erp_id
            ),
            "code": (
                economic_unit.company_code_code
            ),
        },
        "economic_unit": {
            "erp_id": economic_unit.erp_id,
            "id_num": economic_unit.id_num,
            "name": economic_unit.name,
            "address": economic_address,
        },
        "building": (
            {
                "erp_id": building.erp_id,
                "id_num": building.id_num,
                "address": building.address,
            }
            if building is not None
            else None
        ),
        "use_unit": (
            {
                "erp_id": use_unit.erp_id,
                "id_num": use_unit.id_num,
                "floor": use_unit.floor_name,
                "position": (
                    use_unit.position_name
                ),
                "description": (
                    use_unit
                    .description_of_position
                ),
                "address": use_unit.address,
            }
            if use_unit is not None
            else None
        ),
        "license_agreement": (
            {
                "erp_id": agreement.erp_id,
                "id_num": agreement.id_num,
                "start_date": agreement.start_date.isoformat() if agreement.start_date else None,
                "end_date": agreement.end_date.isoformat() if agreement.end_date else None,
            }
            if agreement is not None
            else None
        ),
    }
    if mobile_context:
        choice["economic_unit"]["object_id"] = economic_unit.id
        if building is not None and building.economic_unit_id == economic_unit.id:
            choice["building"]["object_id"] = building.id
    return choice


def _single_by_idnum(
    model,
    id_num: str,
    label: str,
):
    items = (
        model.query
        .filter_by(
            id_num=id_num,
            active=True,
        )
        .limit(2)
        .all()
    )

    if len(items) != 1:
        raise ValueError(
            f"{label} wurde nicht "
            "eindeutig gefunden."
        )

    return items[0]


def _row_has_exit_date(
    row: dict[str, Any],
) -> bool:
    value = _value(
        row,
        "ExitDate",
        "exitDate",
    )
    return value not in (None, "")


def _row_exit_date(
    row: dict[str, Any],
) -> datetime | None:
    return _as_datetime(
        _value(
            row,
            "ExitDate",
            "exitDate",
        )
    )


def _use_unit_building_erp_id(
    row: dict[str, Any],
) -> int | None:
    building = _object(
        row,
        "BuildingLand",
        "buildingLand",
        "Building",
        "building",
    )
    return _as_int(
        _value(building, "Id", "id")
        or _value(
            row,
            "BuildingLandId",
            "buildingLandId",
        )
    )


def _economic_unit(
    erp_id: int | None,
) -> WowiEconomicUnit | None:
    if erp_id is None:
        return None

    return WowiEconomicUnit.query.filter_by(
        erp_id=erp_id
    ).one_or_none()


def _deactivate_missing(
    model,
    seen_ids: set[int],
    synced_at: datetime,
) -> None:
    query = model.query.filter(
        model.active.is_(True)
    )

    if seen_ids:
        query = query.filter(
            model.erp_id.notin_(seen_ids)
        )

    for item in query.all():
        item.active = False
        item.synced_at = synced_at


def _require_rows(
    rows: list[dict[str, Any]],
    label: str,
) -> None:
    if not rows:
        raise RuntimeError(
            f"OpenWowi hat keine {label} geliefert."
        )


def _value(
    source: Any,
    *names: str,
) -> Any:
    if not isinstance(source, dict):
        return None

    for name in names:
        if name in source:
            return source[name]

    lower_items = {
        str(key).lower(): value
        for key, value in source.items()
    }

    for name in names:
        if name.lower() in lower_items:
            return lower_items[name.lower()]

    return None


def _object(
    source: Any,
    *names: str,
) -> dict[str, Any]:
    value = _value(
        source,
        *names,
    )

    return (
        value
        if isinstance(value, dict)
        else {}
    )


def _as_int(
    value: Any,
) -> int | None:
    try:
        return (
            int(value)
            if value not in (None, "")
            else None
        )
    except (TypeError, ValueError):
        return None


def _as_bool(
    value: Any,
) -> bool:
    if isinstance(value, bool):
        return value

    if isinstance(value, str):
        return (
            value.strip().lower()
            in {
                "1",
                "true",
                "yes",
                "ja",
            }
        )

    return bool(value)


def _as_date(
    value: Any,
) -> date | None:
    if isinstance(value, datetime):
        return value.date()

    if isinstance(value, date):
        return value

    if not value:
        return None

    try:
        return datetime.fromisoformat(
            str(value).replace(
                "Z",
                "+00:00",
            )
        ).date()
    except ValueError:
        return None


def _as_datetime(
    value: Any,
) -> datetime | None:
    if isinstance(value, datetime):
        return value

    if not value:
        return None

    try:
        return datetime.fromisoformat(
            str(value).replace(
                "Z",
                "+00:00",
            )
        )
    except ValueError:
        return None


def _text(
    value: Any,
) -> str | None:
    if value is None:
        return None

    result = str(value).strip()

    return result or None


def _join(
    *values: Any,
    separator: str = " ",
) -> str | None:
    items = [
        _text(value)
        for value in values
    ]

    return (
        separator.join(
            item
            for item in items
            if item
        )
        or None
    )


def _format_address(
    address: dict[str, Any],
) -> str | None:
    street = (
        _value(
            address,
            "StreetComplete",
            "streetComplete",
        )
        or _join(
            _value(
                address,
                "Street",
                "street",
            ),
            _value(
                address,
                "HouseNumber",
                "houseNumber",
            ),
        )
    )
    zip_code = _value(
        address,
        "Zip",
        "zip",
        "PostalCode",
        "postalCode",
    )
    town = _value(
        address,
        "Town",
        "town",
        "City",
        "city",
    )

    return _join(
        street,
        _join(zip_code, town),
        separator=", ",
    )


def _person_name(
    person: dict[str, Any],
) -> str | None:
    natural = _object(
        person,
        "NaturalPerson",
        "naturalPerson",
    )
    legal = _object(
        person,
        "LegalPerson",
        "legalPerson",
    )
    first_name = _text(
        _value(
            natural,
            "FirstName",
            "firstName",
        )
    )
    last_name = _text(
        _value(
            natural,
            "LastName",
            "lastName",
        )
    )

    if first_name or last_name:
        return _join(
            last_name,
            first_name,
            separator=", ",
        )

    return _text(
        _value(
            legal,
            "LongName1",
            "longName1",
            "Name",
            "name",
        )
        or _value(
            person,
            "Name",
            "name",
        )
    )
