import ast
from datetime import date
import importlib
import importlib.util
import json
from pathlib import Path
import types
import unittest
from unittest.mock import Mock, patch

from alembic.migration import MigrationContext
from alembic.operations import Operations
from flask import jsonify, request
import sqlalchemy as sa

import test_commission_object_levels as fixtures


class GarageSearchTests(unittest.TestCase):
    object_sync_rows = fixtures.CommissionObjectLevelTests.object_sync_rows

    @classmethod
    def setUpClass(cls):
        fixtures.CommissionObjectLevelTests.setUpClass.__func__(cls)
        cls.utils = importlib.import_module(cls.package_name + ".utils")
        tree = ast.parse((cls.root / "app/admin.py").read_text())
        function = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "commission_object_search")
        function.decorator_list = []
        namespace = {"Any": object, "request": request, "jsonify": jsonify, "search_commission_objects": cls.directory.search_commission_objects}
        exec(compile(ast.Module(body=[function], type_ignores=[]), "admin.py", "exec"), namespace)
        cls.app.add_url_rule("/objects/search", view_func=namespace["commission_object_search"])

    def setUp(self):
        fixtures.CommissionObjectLevelTests.setUp(self)
        self.unit.usage_type_erp_id = 71
        self.unit.usage_type_name = "Garage"
        self.unit.usage_type_valid_from = date(2020, 1, 1)
        self.settings.settings.set(self.settings.SettingKeys.WOWI_GARAGE_USE_UNIT_TYPE_IDS, [71, 72])
        self.db.session.commit()

    def search(self, text, limit=30):
        return self.directory.search_commission_objects(text, "garage", limit=limit)

    def usage(self, identity=71, **fields):
        return {"Id": 999, "UseUnitUsageType": {"Id": identity, "Name": "Garage"}, "ValidFrom": "2020-01-01", **fields}

    def normal_contract(self, identity=4999, name="Max Normal", number="MV-NORMAL"):
        unit = self.models.WowiUseUnit(erp_id=identity + 10000, id_num="NE-Z-NORMAL-" + str(identity), usage_type_erp_id=1,
            address=self.unit.address, building=self.building, economic_unit=self.economic)
        agreement = self.models.WowiLicenseAgreement(erp_id=identity, id_num=number, use_unit=unit)
        tenant = self.models.WowiContractor(erp_id=identity + 20000, license_agreement=agreement,
            license_agreement_erp_id=identity, display_name=name)
        self.db.session.add_all([unit, agreement, tenant])
        self.db.session.commit()
        return agreement

    def test_normal_contracts_remain_searchable_by_name_address_and_number_with_garage_filter_configured(self):
        normal = self.normal_contract()
        for context in ("tenant", "agreement"):
            for text in ("Max Normal", "MV-NORMAL", "COMMON Straße 1"):
                with self.subTest(context=context, text=text):
                    choices = self.directory.search_commission_objects(text, context)
                    self.assertIn(normal.id, [item["object_id"] for item in choices if item["object_type"] == "license_agreement"])
        self.assertEqual(self.search("Max Normal"), [])
        self.assertEqual(self.search("MV-NORMAL"), [])

    def test_garage_contracts_cannot_fill_the_limit_before_normal_contracts_and_units(self):
        for index in range(35):
            unit = self.models.WowiUseUnit(erp_id=3200 + index, id_num=f"NE-COMMON-GAR-{index:02}", usage_type_erp_id=71,
                address=self.unit.address, building=self.building, economic_unit=self.economic)
            agreement = self.models.WowiLicenseAgreement(erp_id=4200 + index, id_num=f"MV-COMMON-GAR-{index:02}", use_unit=unit)
            tenant = self.models.WowiContractor(erp_id=5200 + index, license_agreement=agreement,
                license_agreement_erp_id=4200 + index, display_name="Erika COMMON")
            self.db.session.add_all([unit, agreement, tenant])
        self.db.session.commit()
        normal = self.normal_contract(name="Erika COMMON", number="MV-COMMON-Z-WOHNUNG")
        for context in ("tenant", "agreement", "use_unit"):
            with self.subTest(context=context):
                choices = self.directory.search_commission_objects("COMMON", context, limit=3)
                self.assertIn(normal.id, [item["object_id"] for item in choices if item["object_type"] == "license_agreement"])
        garage_choices = self.search("COMMON")
        self.assertTrue(garage_choices)
        self.assertTrue(all(item["use_unit"]["erp_id"] != normal.use_unit.erp_id for item in garage_choices))

    def test_result_limit_counts_contracts_instead_of_multiple_contract_partners(self):
        first = self.normal_contract(identity=4800, name="AA COMMON", number="MV-COMMON-FIRST")
        for index in range(35):
            self.db.session.add(self.models.WowiContractor(erp_id=7000 + index, license_agreement=first,
                license_agreement_erp_id=first.erp_id, display_name=f"AA COMMON {index:02}"))
        self.db.session.commit()
        second = self.normal_contract(identity=4801, name="ZZ COMMON", number="MV-COMMON-SECOND")
        choices = self.directory.search_commission_objects("COMMON", "tenant", limit=2)
        self.assertEqual([item["object_id"] for item in choices], [first.id, second.id])

    def test_normal_reference_search_handles_number_suffixes_and_keeps_explicit_garage_contracts_findable(self):
        normal = self.normal_contract(number="MV 7")
        normal.use_unit.id_num = "NE 8"
        self.db.session.commit()
        for context in ("tenant", "agreement"):
            for text in ("MV 7", "NE 8"):
                with self.subTest(context=context, text=text):
                    choices = self.directory.search_commission_objects(text, context)
                    self.assertIn(normal.id, [item["object_id"] for item in choices])
            choices = self.directory.search_commission_objects("MV-COMMON", context, limit=1)
            self.assertEqual([item["object_id"] for item in choices], [self.agreement.id])

    def test_normal_search_excludes_expired_partners_and_filters_inactive_units_before_the_limit(self):
        first = self.normal_contract(identity=4800, name="AA COMMON", number="MV-COMMON-FIRST")
        former = self.models.WowiContractor(erp_id=7999, license_agreement=first,
            license_agreement_erp_id=4800, display_name="Ausgeschiedene Wohnungsmieterin", contractual_use_to=date(2026, 11, 12))
        self.db.session.add(former)
        self.db.session.commit()
        for context in ("tenant", "agreement"):
            self.assertEqual(self.directory.search_commission_objects("Ausgeschiedene", context), [])
        first.use_unit.active = False
        self.db.session.commit()
        second = self.normal_contract(identity=4801, name="ZZ COMMON", number="MV-COMMON-SECOND")
        for context in ("tenant", "agreement"):
            choices = self.directory.search_commission_objects("COMMON", context, limit=1)
            self.assertEqual([item["object_id"] for item in choices], [second.id])
        second.end_date = date(2026, 11, 12)
        self.db.session.commit()
        for context in ("tenant", "agreement"):
            self.assertEqual(self.directory.search_commission_objects("MV-COMMON-SECOND", context), [])

    def test_settings_accept_a_numeric_array_and_reject_invalid_values_without_overwriting_it(self):
        definition = self.settings.SettingKeys.WOWI_GARAGE_USE_UNIT_TYPE_IDS
        self.settings.settings.set_from_form(definition, "[72, 71, 72]")
        self.db.session.commit()
        self.assertEqual(self.settings.settings.get(definition), [71, 72])
        for value in (None, {}, "71", ["71"], [True], [0], [-1], [1.5], [[71]]):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.settings.settings.set(definition, value)
        self.assertEqual(self.settings.settings.get(definition), [71, 72])
        self.settings.settings.set(definition, [])
        self.db.session.commit()
        self.assertEqual(self.search("COMMON"), [])

    def test_usage_import_handles_raw_and_sdk_values_and_current_date_boundaries(self):
        raw = {"CurrentUseUnitType": self.usage(ValidFrom="2026-11-13", ValidTo="2026-11-13")}
        values = self.utils.use_unit_usage_values(raw, date(2026, 11, 13))
        self.assertEqual(values["usage_type_erp_id"], 71)
        self.assertEqual(values["usage_type_valid_from"], date(2026, 11, 13))
        self.assertEqual(values["usage_type_valid_to"], date(2026, 11, 13))
        sdk = types.SimpleNamespace(current_use_unit_type=types.SimpleNamespace(
            valid_from=date(2020, 1, 1), valid_to=None,
            use_unit_usage_type=types.SimpleNamespace(id_=72, name="Garagenbox")))
        values = self.utils.use_unit_usage_values(sdk, date(2026, 11, 13))
        self.assertEqual((values["usage_type_erp_id"], values["usage_type_name"]), (72, "Garagenbox"))
        raw = {"UseUnitTypes": [self.usage(1, ValidTo="2026-11-12"), self.usage(72), self.usage(3, ValidFrom="2027-01-01")]}
        self.assertEqual(self.utils.use_unit_usage_values(raw, date(2026, 11, 13))["usage_type_erp_id"], 72)
        for raw in ({}, {"CurrentUseUnitType": self.usage(True)},
                    {"CurrentUseUnitType": self.usage(ValidTo="kaputt")},
                    {"CurrentUseUnitType": self.usage(ValidFrom="2027-01-01")},
                    {"UseUnitTypes": [self.usage(71), self.usage(72)]}):
            self.assertIsNone(self.utils.use_unit_usage_values(raw, date(2026, 11, 13))["usage_type_erp_id"])

    def test_full_sync_imports_usage_and_clears_obsolete_values_when_wowiport_has_no_type(self):
        rows = self.object_sync_rows()
        rows["CommercialInventory/UseUnits"][0]["CurrentUseUnitType"] = self.usage(72)
        service = Mock()
        service.read_all_rows.side_effect = lambda endpoint, parameters: rows.get(endpoint, [])
        with patch.object(self.directory, "WowiportService", return_value=service):
            self.directory.sync_object_directory()
            self.db.session.commit()
            self.assertEqual(self.unit.usage_type_erp_id, 72)
            self.assertEqual(self.unit.usage_type_name, "Garage")
            self.assertEqual(self.unit.usage_type_valid_from, date(2020, 1, 1))
            del rows["CommercialInventory/UseUnits"][0]["CurrentUseUnitType"]
            self.directory.sync_object_directory()
            self.db.session.commit()
            self.assertIsNone(self.unit.usage_type_erp_id)
        parameters = next(call.args[1] for call in service.read_all_rows.call_args_list if call.args[0] == "CommercialInventory/UseUnits")
        self.assertEqual(parameters["includeUseUnitTypes"], "true")

    def test_individual_unit_refresh_uses_the_same_usage_mapping_and_removes_old_classification(self):
        unit = types.SimpleNamespace(id_=3003, building_land=types.SimpleNamespace(id_=2002),
                                     current_use_unit_type=types.SimpleNamespace(valid_from=date(2020, 1, 1), valid_to=None,
                                         use_unit_usage_type=types.SimpleNamespace(id_=72, name="Garagenbox")))
        self.location.upsert_wowi_use_unit(unit)
        self.db.session.commit()
        self.assertEqual(self.unit.usage_type_erp_id, 72)
        unit.current_use_unit_type = None
        self.location.upsert_wowi_use_unit(unit)
        self.db.session.commit()
        self.assertIsNone(self.unit.usage_type_erp_id)

    def test_name_address_and_both_idnums_find_the_garage_without_the_same_tenants_apartment(self):
        tenant_name = self.tenant.display_name
        apartment = self.models.WowiUseUnit(erp_id=3010, id_num="NE-APARTMENT", usage_type_erp_id=1,
                                           address=self.unit.address, building=self.building, economic_unit=self.economic)
        agreement = self.models.WowiLicenseAgreement(erp_id=4010, id_num="MV-APARTMENT", use_unit=apartment)
        tenant = self.models.WowiContractor(erp_id=5010, license_agreement=agreement,
                                           license_agreement_erp_id=4010, display_name=tenant_name)
        self.db.session.add_all([apartment, agreement, tenant])
        self.db.session.commit()
        for query in ("Erika", "COMMON Straße 1", "NE-COMMON", "MV-COMMON", "Erika COMMON Straße 1"):
            with self.subTest(query=query):
                choices = self.search(query)
                self.assertEqual([(item["object_type"], item["object_id"]) for item in choices],
                                 [("use_unit", self.unit.id), ("license_agreement", self.agreement.id)])
                self.assertTrue(all(item["is_garage"] for item in choices))
        self.assertEqual(self.search("COMMON Straße 10"), [])
        response = self.client.get("/objects/search", query_string={"context": "garage", "q": "Erika"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.json["items"]), 2)
        self.assertEqual(self.client.get("/objects/search?context=unknown&q=Erika").status_code, 400)

    def test_empty_garages_and_multiple_configured_types_are_visible_and_configuration_changes_apply_immediately(self):
        empty = self.models.WowiUseUnit(erp_id=3011, id_num="NE-EMPTY", usage_type_erp_id=72,
                                       address=self.unit.address, building=self.building, economic_unit=self.economic)
        self.db.session.add(empty)
        self.db.session.commit()
        self.assertEqual([item["use_unit"]["erp_id"] for item in self.search("NE-EMPTY")], [3011])
        self.assertEqual({item["use_unit"]["erp_id"] for item in self.search("COMMON Straße 1")}, {3003, 3011})
        self.settings.settings.set(self.settings.SettingKeys.WOWI_GARAGE_USE_UNIT_TYPE_IDS, [72])
        self.db.session.commit()
        self.assertEqual([item["use_unit"]["erp_id"] for item in self.search("COMMON Straße 1")], [3011])

    def test_expired_contracts_and_former_contract_partners_do_not_create_name_or_contract_hits(self):
        self.tenant.contractual_use_to = date(2026, 11, 12)
        self.db.session.commit()
        self.assertEqual(self.search("Erika"), [])
        self.agreement.end_date = date(2026, 11, 12)
        self.db.session.commit()
        self.assertEqual(self.search("MV-COMMON"), [])
        self.assertEqual([item["object_type"] for item in self.search("NE-COMMON")], ["use_unit"])

    def test_future_contracts_use_their_start_date_for_partner_validity_and_prefer_matching_children_at_the_limit(self):
        future = self.models.WowiLicenseAgreement(erp_id=4020, id_num="MV-FUTURE", use_unit=self.unit, start_date=date(2027, 1, 1))
        tenant = self.models.WowiContractor(erp_id=5020, license_agreement=future, license_agreement_erp_id=4020,
            display_name="Künftige Garagenmieterin", contractual_use_from=date(2027, 1, 1))
        former = self.models.WowiContractor(erp_id=5021, license_agreement=future, license_agreement_erp_id=4020,
            display_name="Ausgeschiedener Garagenmieter", contractual_use_to=date(2026, 11, 12))
        self.db.session.add_all([future, tenant, former])
        self.db.session.commit()
        choices = self.search("MV-FUTURE", limit=2)
        self.assertEqual([item["object_id"] for item in choices], [self.unit.id, future.id])
        self.assertTrue(choices[1]["is_future"])
        self.assertEqual(choices[1]["tenant_name"], tenant.display_name)
        self.assertEqual(self.search("Ausgeschiedener"), [])
        self.assertEqual(self.search("Künftige", limit=1)[0]["object_type"], "use_unit")
        choices = self.search("Künftige")
        self.assertEqual(choices[1]["object_id"], future.id)

    def test_unknown_expired_or_future_types_and_inactive_objects_are_not_garages(self):
        updates = ({"usage_type_erp_id": None}, {"usage_type_valid_from": date(2026, 11, 14)},
                   {"usage_type_valid_to": date(2026, 11, 12)}, {"active": False})
        for values in updates:
            with self.subTest(values=values):
                original = {key: getattr(self.unit, key) for key in values}
                for key, value in values.items():
                    setattr(self.unit, key, value)
                self.db.session.commit()
                self.assertEqual(self.search("Erika"), [])
                for key, value in original.items():
                    setattr(self.unit, key, value)
                self.db.session.commit()
        self.building.active = False
        self.db.session.commit()
        self.assertEqual(self.search("Erika"), [])

    def test_invalid_stored_configuration_does_not_turn_the_filter_into_an_unrestricted_search(self):
        definition = self.settings.SettingKeys.WOWI_GARAGE_USE_UNIT_TYPE_IDS
        row = self.models.AppSetting.query.filter_by(key=definition.key).one()
        row.value_text = json.dumps("71")
        self.db.session.commit()
        self.assertEqual(self.search("COMMON"), [])
        self.assertTrue(self.directory.search_commission_objects("Erika", "tenant"))

    def test_garage_hydration_uses_bounded_queries_and_no_live_wowiport_search(self):
        for index in range(40):
            unit = self.models.WowiUseUnit(erp_id=3100 + index, id_num=f"GAR-{index:03}", usage_type_erp_id=71,
                                           address=self.unit.address, building=self.building, economic_unit=self.economic)
            agreement = self.models.WowiLicenseAgreement(erp_id=4100 + index, id_num=f"MV-GAR-{index}", use_unit=unit)
            tenant = self.models.WowiContractor(erp_id=5100 + index, license_agreement=agreement,
                                               license_agreement_erp_id=4100 + index, display_name="Garagenmieter")
            self.db.session.add_all([unit, agreement, tenant])
        self.db.session.commit()
        self.db.session.expire_all()
        statements = []
        def track(connection, cursor, statement, parameters, context, executemany):
            if statement.lstrip().upper().startswith("SELECT"):
                statements.append(statement)
        sa.event.listen(self.db.engine, "before_cursor_execute", track)
        self.addCleanup(sa.event.remove, self.db.engine, "before_cursor_execute", track)
        with patch.object(self.directory, "WowiportService") as service:
            choices = self.search("COMMON Straße 1", limit=30)
        self.assertEqual(len(choices), 30)
        self.assertLessEqual(len(statements), 12)
        service.assert_not_called()
        parents = set()
        for choice in choices:
            identity = choice["use_unit"]["erp_id"]
            if choice["object_type"] == "use_unit":
                parents.add(identity)
            else:
                self.assertIn(identity, parents)

    def test_legacy_building_sync_accepts_garage_number_ranges_and_still_skips_retired_buildings(self):
        service = Mock()
        building = types.SimpleNamespace(id_=2900, id_num="90.999", exit_date=None, estate_address=None)
        service.client.get_building_lands.return_value = [building]
        service.read_all_rows.return_value = [{"Id": 3900, "BuildingLand": {"Id": 2900}}]
        with patch.object(self.location, "WowiportService", return_value=service):
            self.location.sync_wowi_buildings()
        self.assertTrue(self.models.WowiBuilding.query.filter_by(erp_id=2900).one().active)
        service.client.get_building_lands.assert_called_once_with(building_land_type="Building", fetch_all=True)
        building.exit_date = "2026-01-01"
        self.assertTrue(self.location._skip_building(building))


class GarageUsageMigrationTests(unittest.TestCase):
    def test_upgrade_and_downgrade_preserve_existing_units_and_index_the_type_id(self):
        path = Path(__file__).resolve().parents[1] / "migrations/versions/91f3d7c5a2b8_use_unit_usage_type.py"
        spec = importlib.util.spec_from_file_location("garage_usage_migration", path)
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        engine = sa.create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        with engine.begin() as connection:
            connection.execute(sa.text("CREATE TABLE wowi_use_unit (id INTEGER PRIMARY KEY, id_num TEXT)"))
            connection.execute(sa.text("INSERT INTO wowi_use_unit VALUES (1, 'GAR-1')"))
            with Operations.context(MigrationContext.configure(connection)):
                migration.upgrade()
                table = sa.Table("wowi_use_unit", sa.MetaData(), autoload_with=connection)
                self.assertIsNone(connection.execute(sa.select(table.c.usage_type_erp_id)).scalar())
                connection.execute(table.update().values(usage_type_erp_id=71, usage_type_name="Garage", usage_type_valid_from=date(2020, 1, 1)))
                self.assertEqual(connection.execute(sa.select(table.c.usage_type_valid_from)).scalar(), date(2020, 1, 1))
                self.assertTrue(any(index["column_names"] == ["usage_type_erp_id"] for index in sa.inspect(connection).get_indexes("wowi_use_unit")))
                migration.downgrade()
            self.assertEqual(connection.execute(sa.text("SELECT id_num FROM wowi_use_unit")).scalar(), "GAR-1")
