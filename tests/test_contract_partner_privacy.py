from datetime import date, datetime
import json
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import test_commission_object_levels as fixtures


class PartnerDateTime(datetime):
    @classmethod
    def now(cls, tz=None):
        return cls(2026, 11, 13, 12, tzinfo=tz)


class ContractPartnerPrivacyTests(unittest.TestCase):
    create_order = fixtures.CommissionObjectLevelTests.create_order
    contact_tenant = fixtures.CommissionObjectLevelTests.contact_tenant
    contact_agreement = fixtures.CommissionObjectLevelTests.contact_agreement

    @classmethod
    def setUpClass(cls):
        fixtures.CommissionObjectLevelTests.setUpClass.__func__(cls)

    def setUp(self):
        fixtures.CommissionObjectLevelTests.setUp(self)
        clock = patch.object(self.gateway, "datetime", PartnerDateTime)
        clock.start()
        self.addCleanup(clock.stop)

    def party(self, person_id, name, *, start=None, end=None, agreement_id=4004):
        item = self.contact_tenant(person_id, name, end=end)
        item.license_agreement_id = agreement_id
        item.contractual_use_valid_from = start
        item.start_contract = "2020-01-01"
        item.end_of_contract = None
        item.default_address = SimpleNamespace(street_complete="Postweg 2", zip_="12345", town="Teststadt")
        item.person.first_email_communication = SimpleNamespace(content=f"person{person_id}@example.invalid")
        return item

    def gateway_for(self, parties, *, embedded=False, start="2020-01-01", end=None):
        service = self.gateway.WowiportService.__new__(self.gateway.WowiportService)
        service.client = Mock()
        agreement = self.contact_agreement(4004, start=start, end=end)
        agreement.contractors = parties if embedded else []
        service.client.get_license_agreements.return_value = [agreement]
        service.client.get_contractors.return_value = parties
        return service

    def test_departed_and_not_yet_valid_partners_are_absent_from_contacts_and_recipients(self):
        parties = [
            self.party(1, "Aktuelle Mieterin", start="2026-11-13"),
            self.party(2, "Ausgeschiedener Partner", end="2026-11-12"),
            self.party(3, "Künftiger Partner", start="2026-11-14"),
            self.party(4, "Fremder Vertrag", agreement_id=9999),
            self.party(5, "Ungültiger Zeitraum", start="ungültig"),
        ]
        for embedded in (False, True):
            with self.subTest(embedded=embedded):
                service = self.gateway_for(parties, embedded=embedded)
                contacts = service.get_commission_contact_items(9200, {"LicenseAgreementId": 4004})
                unit_contacts = service.get_use_unit_contact_items(3003)
                recipients = service.get_invoice_recipient_candidates(4004)
                for items in (contacts, unit_contacts, recipients):
                    self.assertEqual([item["person_id"] for item in items], [1])
                    payload = json.dumps(items)
                    self.assertNotIn("Ausgeschiedener Partner", payload)
                    self.assertNotIn("person2@example.invalid", payload)

    def test_partnership_boundaries_are_inclusive(self):
        party = self.party(1, "Am Stichtag gültig", start="2026-11-13", end="2026-11-13")
        service = self.gateway_for([party])
        self.assertEqual(len(service.get_invoice_recipient_candidates(4004)), 1)
        self.assertEqual(len(service.get_commission_contact_items(9200, {"LicenseAgreementId": 4004})), 1)

    def test_a_future_contract_uses_its_start_date_for_partners(self):
        parties = [
            self.party(1, "Künftige Mieterin", start="2027-01-01"),
            self.party(2, "Vorheriger Partner", end="2026-12-31"),
            self.party(3, "Späterer Partner", start="2028-01-01"),
        ]
        for party in parties:
            party.start_contract = "2027-01-01"
        service = self.gateway_for(parties, start="2027-01-01")
        contacts = service.get_commission_contact_items(9200, {"LicenseAgreementId": 4004})
        self.assertEqual([item["person_id"] for item in contacts], [1])
        self.assertEqual([item["person_id"] for item in service.get_invoice_recipient_candidates(4004)], [1])

    def test_former_invoice_context_uses_only_partners_valid_at_contract_end(self):
        parties = [
            self.party(1, "Letzte Mieterin", end="2025-12-31"),
            self.party(2, "Früher ausgeschieden", end="2025-03-31"),
        ]
        for party in parties:
            party.end_of_contract = "2025-12-31"
        service = self.gateway_for(parties, end="2025-12-31")
        self.assertEqual(service.get_invoice_recipient_candidates(4004), [])
        self.assertEqual([item["person_id"] for item in service.get_invoice_recipient_candidates(4004, on_date=date(2025, 12, 31))], [1])
        self.assertEqual([item["person_id"] for item in service.get_invoice_recipient_candidates(4004, allow_former=True)], [1])

    def test_live_searches_and_saved_order_context_use_only_current_partners(self):
        self.tenant.display_name = "Aktuelle Person"
        self.tenant.contractual_use_from = date(2026, 11, 13)
        self.db.session.add_all([
            self.models.WowiContractor(erp_id=5006, license_agreement=self.agreement, license_agreement_erp_id=4004,
                                       display_name="Ausgeschiedene Person", active=True, contractual_use_to=date(2026, 11, 12)),
            self.models.WowiContractor(erp_id=5007, license_agreement=self.agreement, license_agreement_erp_id=4004,
                                       display_name="Künftige Person", active=True, contractual_use_from=date(2027, 1, 1)),
        ])
        self.db.session.commit()
        for name in ("Ausgeschiedene Person", "Künftige Person"):
            self.assertEqual(self.directory.search_commission_objects(name, "tenant"), [])
            self.assertEqual(self.directory.search_mobile_commission_objects(name, 30), [])
            self.assertEqual(self.directory.search_invoice_contracts(name, [77]), [])
        choice = self.directory.get_commission_object_choice("license_agreement", self.agreement.id)
        self.assertEqual(choice["tenant_name"], "Aktuelle Person")
        context = self.directory.resolve_commission_object({"object_type": "license_agreement", "object_id": self.agreement.id})
        self.assertEqual(context.tenant_name, "Aktuelle Person")

    def test_former_search_does_not_include_partners_who_left_before_contract_end(self):
        self.agreement.active = False
        self.agreement.end_date = date(2025, 12, 31)
        self.tenant.active = False
        self.tenant.display_name = "Letzte Mieterin"
        self.tenant.contractual_use_to = self.agreement.end_date
        self.db.session.add(self.models.WowiContractor(
            erp_id=5006, license_agreement=self.agreement, license_agreement_erp_id=4004,
            display_name="Früher ausgeschieden", active=False, contractual_use_to=date(2025, 3, 31),
        ))
        self.db.session.commit()
        self.assertEqual(self.directory.search_invoice_contracts("Früher ausgeschieden", [77], former_tenants=True), [])
        items = self.directory.search_invoice_contracts("MV-COMMON", [77], former_tenants=True)
        self.assertEqual(items[0]["tenant_name"], "Letzte Mieterin")

    def test_targeted_partner_sync_repairs_cached_names_and_preserves_object_data(self):
        commission = self.create_order("license_agreement", self.agreement.id)
        commission.tenant_name = "Ausgeschieden, Aktuelle Mieterin"
        self.db.session.commit()
        rows = [
            {"Id": 5005, "LicenseAgreementId": 4004, "PersonId": 21, "Name": "Ausgeschieden", "ContractualUseValidTo": "2026-11-12"},
            {"Id": 5006, "LicenseAgreementId": 4004, "PersonId": 22, "Name": "Aktuelle Mieterin", "ContractualUseValidFrom": "2026-11-13"},
            {"Id": 5007, "LicenseAgreementId": 4004, "PersonId": 23, "Name": "Künftige Person", "ContractualUseValidFrom": "2027-01-01"},
        ]
        service = Mock()
        service.read_all_rows.return_value = rows
        previous = (self.unit.address, self.building.address, self.company.code, commission.created_by.id)
        with patch.object(self.directory, "WowiportService", return_value=service):
            result = self.directory.sync_contract_partners()
        self.db.session.commit()
        self.assertEqual(result, {"contractors": 3, "tenant_names_updated": 1})
        self.assertEqual(commission.tenant_name, "Aktuelle Mieterin")
        self.assertFalse(self.tenant.active)
        self.assertEqual((self.unit.address, self.building.address, self.company.code, commission.created_by.id), previous)
        service.read_all_rows.assert_called_once_with("RentAccountingPersonDetails/Contractors", {"showNullValues": "true"})
        self.assertEqual(self.directory.refresh_commission_tenant_names(), 0)

    def test_an_empty_live_contact_result_clears_a_previous_cached_name(self):
        commission = self.create_order("license_agreement", self.agreement.id)
        self.gateway.apply_commission_context(commission, {"tenant_name": None})
        self.assertIsNone(commission.tenant_name)


if __name__ == "__main__":
    unittest.main()
