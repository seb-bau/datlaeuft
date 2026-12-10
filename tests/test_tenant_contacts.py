import ast
from copy import deepcopy
from datetime import date
from functools import wraps
import importlib
import json
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import Mock, patch

from flask import Flask, abort, g, redirect, request, url_for
from flask_login import LoginManager, current_user
from flask_sqlalchemy import SQLAlchemy
from flask_wtf.csrf import CSRFProtect, generate_csrf
from jinja2 import ChoiceLoader, DictLoader, Environment, FileSystemLoader


class TenantContactTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = Path(__file__).resolve().parents[1]
        cls.app = Flask(__name__, template_folder=str(cls.root / "app/templates"))
        cls.app.config.update(TESTING=True, SECRET_KEY="tenant-contact-test", SQLALCHEMY_DATABASE_URI="sqlite://")
        cls.db = SQLAlchemy(cls.app)
        cls.manager = LoginManager(cls.app)
        CSRFProtect(cls.app)
        package_name = "_tenant_contact_test_app"
        package = types.ModuleType(package_name)
        package.__path__ = [str(cls.root / "app")]
        extensions = types.ModuleType(package_name + ".extensions")
        extensions.db = cls.db
        extensions.jwt = Mock()
        gateway = types.ModuleType(package_name + ".wowiport")
        gateway.WowiportService = Mock()
        auth = types.ModuleType(package_name + ".auth")
        source = ast.parse((cls.root / "app/auth.py").read_text())
        functions = [node for node in source.body if isinstance(node, ast.FunctionDef) and node.name in {"commission_planning_required", "foreman_required"}]
        namespace = {"F": object, "Any": object, "wraps": wraps, "current_user": current_user,
                     "abort": abort, "redirect": redirect, "request": request, "url_for": url_for}
        exec(compile(ast.Module(body=functions, type_ignores=[]), "auth.py", "exec"), namespace)
        auth.commission_planning_required = namespace["commission_planning_required"]
        auth.foreman_required = namespace["foreman_required"]
        module_patch = patch.dict(sys.modules, {package_name: package, extensions.__name__: extensions,
                                               gateway.__name__: gateway, auth.__name__: auth})
        module_patch.start()
        cls.addClassCleanup(module_patch.stop)
        cls.models = importlib.import_module(package_name + ".models")
        cls.service = importlib.import_module(package_name + ".tenant_contacts")
        cls.web = importlib.import_module(package_name + ".tenant_contacts_web")
        cls.app.register_blueprint(cls.web.tenant_contacts_bp)
        cls.app.add_url_rule("/login", endpoint="auth.login", view_func=lambda: "Login")
        cls.app.add_url_rule("/csrf", view_func=lambda: {"token": generate_csrf()})
        cls.manager.user_loader(lambda identity: cls.db.session.get(cls.models.User, int(identity)))
        cls.tables = [model.__table__ for model in (
            cls.models.User, cls.models.BlacklistEntry, cls.models.ExternalCraftsman, cls.models.Commission, cls.models.AuditLog,
            cls.models.WowiCompanyCode, cls.models.WowiEconomicUnit, cls.models.WowiBuilding,
            cls.models.WowiUseUnit, cls.models.WowiLicenseAgreement,
        )]

    def setUp(self):
        context = self.app.app_context()
        context.push()
        self.addCleanup(context.pop)
        self.addCleanup(self.db.session.remove)
        self.app.config["WTF_CSRF_ENABLED"] = False
        self.db.metadata.drop_all(self.db.engine, tables=self.tables)
        self.db.metadata.create_all(self.db.engine, tables=self.tables)
        self.user = self.models.User(email="office@example.invalid", display_name="Anna Sachbearbeitung", is_foreman=True)
        self.agreement = self.models.WowiLicenseAgreement(erp_id=404, id_num="MV-404")
        self.db.session.add_all([self.user, self.agreement])
        self.db.session.commit()
        self.client = self.app.test_client()
        with self.client.session_transaction() as session:
            session["_user_id"] = str(self.user.id)
            session["_fresh"] = True
        self.contract = {"Id": 404, "StartContract": "2020-01-01", "EndOfContract": None,
                         "RestrictionOfUse": {"IsVacancy": False}}
        self.rows = [self.partner(11, "Aktive Mieterin")]
        self.gateway = Mock()
        self.gateway.read_all_rows.side_effect = lambda endpoint, *args, **kwargs: (
            [deepcopy(self.contract)] if endpoint == "RentAccounting/LicenseAgreements" else deepcopy(self.rows)
        )
        self.gateway.client._rest_adapter.post.return_value = types.SimpleNamespace(data=73)
        for target, attribute, value in ((self.service, "contact_today", date(2026, 12, 10)),
                                          (self.service, "WowiportService", self.gateway)):
            replacement = patch.object(target, attribute, return_value=value)
            replacement.start()
            self.addCleanup(replacement.stop)

    def phone(self, identity, number="02306 123", type_id=1, address_id=None, **extra):
        return {"Id": identity, "Content": number, "CommunicationType": {"Id": type_id, "Name": "Telefon"},
                "RelatedAddressId": address_id, "Explanation": "Bisheriger Hinweis", "IsStandard": identity == 1, **extra}

    def partner(self, identity, name, **extra):
        return {"Id": identity + 100, "LicenseAgreementId": 404,
                "ContractualUseValidFrom": "2020-01-01", "ContractualUseValidTo": None,
                "Person": {"Id": identity, "Name": name, "Communications": [self.phone(1)], "Addresses": []}, **extra}

    def url(self, **context):
        values = context or {"object_id": self.agreement.id}
        return "/admin/tenant-contacts?" + "&".join(f"{key}={value}" for key, value in values.items())

    def data(self):
        phone = self.client.get(self.url()).json["partners"][0]["phones"][0]
        return {"person_id": 11, "phone_id": phone["id"], "revision": phone["revision"],
                "number": "0171 1234567", "type_id": 3}

    def order(self, **fields):
        order = self.models.Commission(license_agreement_id=404, raw_payload={"commission_scope": {"object_type": "license_agreement"}}, **fields)
        self.db.session.add(order)
        self.db.session.commit()
        return order

    def reference(self, phone_id=1, **fields):
        return {"agreement_id": 404, "person_id": 11, "phone_id": phone_id, **fields}

    def test_preferences_are_multiple_per_order_audited_and_never_written_to_wowiport(self):
        self.rows[0]["Person"]["Communications"].append(self.phone(2))
        order = self.order()
        other = self.order()
        endpoint = f"/admin/commissions/{order.id}/preferred-contacts"
        for identity in (1, 2):
            response = self.client.post(endpoint, json={**self.reference(identity), "preferred": True})
            self.assertEqual(response.status_code, 200)
        self.assertEqual(order.preferred_contact_refs, [self.reference(), self.reference(2)])
        self.assertIsNone(other.preferred_contact_refs)
        self.assertTrue(all(phone["is_preferred"] for phone in response.json["partners"][0]["phones"]))
        self.assertEqual(self.models.AuditLog.query.count(), 2)
        record = self.models.AuditLog.query.first()
        self.assertEqual(record.action, "tenant_contact.preference")
        self.assertEqual(record.actor_user_id, self.user.id)
        response = self.client.post(endpoint, json={**self.reference(), "preferred": False})
        self.assertEqual(response.json["preferred_contact_refs"], [self.reference(2)])
        self.assertFalse(response.json["partners"][0]["phones"][0]["is_preferred"])
        self.gateway.client._rest_adapter.post.assert_not_called()
        self.gateway.client._rest_adapter.put.assert_not_called()
        self.gateway.client._rest_adapter.delete.assert_not_called()

    def test_preferences_reject_wrong_contract_person_phone_and_expired_contacts(self):
        order = self.order()
        endpoint = f"/admin/commissions/{order.id}/preferred-contacts"
        for reference in (self.reference(99), self.reference(person_id=99), self.reference(agreement_id=405)):
            self.assertEqual(self.client.post(endpoint, json={**reference, "preferred": True}).status_code, 409)
        self.rows[0]["Person"]["Communications"][0]["RelatedAddressId"] = 20
        self.rows[0]["Person"]["Addresses"] = [{"Id": 20, "ValidTo": "2026-12-09"}]
        self.assertEqual(self.client.post(endpoint, json={**self.reference(), "preferred": True}).status_code, 409)
        self.assertIsNone(order.preferred_contact_refs)
        self.assertEqual(self.models.AuditLog.query.count(), 0)

    def test_preferences_are_filtered_after_deletion_without_selecting_an_equal_number(self):
        self.rows[0]["Person"]["Communications"] = [self.phone(2)]
        order = self.order(preferred_contact_refs=[self.reference()])
        response = self.client.get(self.url(commission_id=order.id))
        self.assertEqual(response.json["preferred_contact_refs"], [])
        self.assertFalse(response.json["partners"][0]["phones"][0]["is_preferred"])
        self.rows[0]["ContractualUseValidTo"] = "2026-12-09"
        self.assertEqual(self.client.get(self.url(commission_id=order.id)).json["partners"], [])

    def test_preference_writes_require_office_access_valid_input_and_csrf(self):
        order = self.order()
        endpoint = f"/admin/commissions/{order.id}/preferred-contacts"
        for value in ([], {}, {**self.reference(), "preferred": 1}, {**self.reference(phone_id=True), "preferred": True}):
            self.assertEqual(self.client.post(endpoint, json=value).status_code, 400)
        self.app.config["WTF_CSRF_ENABLED"] = True
        self.assertEqual(self.client.post(endpoint, json={**self.reference(), "preferred": True}).status_code, 400)
        self.app.config["WTF_CSRF_ENABLED"] = False
        self.user.is_foreman = False
        self.user.can_manage_offers = True
        self.db.session.commit()
        self.assertEqual(self.client.post(endpoint, json={**self.reference(), "preferred": True}).status_code, 403)

    def test_preference_audit_failure_rolls_back_the_selection(self):
        order = self.order()
        with patch.object(self.web, "audit", side_effect=RuntimeError("Protokoll nicht verfügbar")):
            with self.assertLogs(self.app.logger, level="ERROR"):
                response = self.client.post(f"/admin/commissions/{order.id}/preferred-contacts", json={**self.reference(), "preferred": True})
        self.assertEqual(response.status_code, 502)
        self.assertIsNone(order.preferred_contact_refs)

    def test_normalization_and_live_validation_reject_unavailable_draft_preferences(self):
        helpers = importlib.import_module(self.web.__package__ + ".preferred_contacts")
        self.assertEqual(helpers.normalize_preferred_contacts(json.dumps([self.reference(2), self.reference(), self.reference()])), [self.reference(), self.reference(2)])
        for value in ("invalid", {}, [None], [self.reference(phone_id=False)], [self.reference()] * 101):
            with self.assertRaises(ValueError):
                helpers.normalize_preferred_contacts(value)
        gateway = Mock()
        self.assertEqual(helpers.validate_preferred_contacts([], None, gateway), [])
        gateway.contacts.assert_not_called()
        with self.assertRaises(ValueError):
            helpers.validate_preferred_contacts([self.reference()], None, gateway)
        gateway.contacts.return_value = self.client.get(self.url()).json
        self.assertEqual(helpers.validate_preferred_contacts([self.reference()], 404, gateway), [self.reference()])
        with self.assertRaises(self.service.TenantContactConflict):
            helpers.validate_preferred_contacts([self.reference(2)], 404, gateway)

    def test_mobile_projection_preserves_dialable_numbers_and_keeps_legacy_hints_out_of_modern_payloads(self):
        helpers = importlib.import_module(self.web.__package__ + ".preferred_contacts")
        order = self.order(preferred_contact_refs=[self.reference(), self.reference(3)])
        source = [{"license_agreement_id": 404, "person_id": 11, "role": "Mieterin", "phone": "0123 456", "phone_id": 1,
                   "phone_comment": "Abends", "mobile": "0171 123", "mobile_id": 2, "additional_numbers": ["0999"],
                   "phones": [{"id": 1, "type_id": 1, "number": "0123 456"}, {"id": 2, "type_id": 3, "number": "0171 123"},
                              {"id": 3, "type_id": 1, "number": "0999"}]}]
        modern = helpers.mobile_preferred_contacts(order, source, modern=True)
        self.assertEqual([phone["is_preferred"] for phone in modern[0]["phones"]], [True, False, True])
        self.assertEqual(modern[0]["role"], "Mieterin")
        self.assertEqual(modern[0]["phone_comment"], "Abends")
        legacy = helpers.mobile_preferred_contacts(order, source)[0]
        self.assertNotIn("phones", legacy)
        self.assertIn("Festnetz 0999", legacy["role"])
        self.assertIn("bevorzugt", legacy["phone_comment"])
        for field in ("phone", "mobile", "additional_numbers"):
            self.assertEqual(legacy[field], source[0][field])
        self.assertNotIn("is_preferred", source[0]["phones"][0])
        other = self.order()
        self.assertEqual(helpers.mobile_preferred_contacts(other, source, modern=True)[0]["phones"][0]["is_preferred"], False)
        for metadata in ({"license_agreement_id": 405}, {"person_id": 12}, {"contract_end": "2000-01-01"}, {"is_future_contract": True}):
            projected = helpers.mobile_preferred_contacts(order, [{**source[0], **metadata}], modern=True)[0]
            self.assertFalse(any(phone["is_preferred"] for phone in projected["phones"]))

    def test_only_current_partners_and_current_or_addressless_phone_numbers_are_disclosed(self):
        self.rows += [
            self.partner(12, "Ausgezogen", ContractualUseValidTo="2026-12-09"),
            self.partner(13, "Noch nicht eingezogen", ContractualUseValidFrom="2026-12-11"),
            self.partner(14, "Anderer Vertrag", LicenseAgreementId=999),
            self.partner(15, "Ungültiges Datum", ContractualUseValidFrom="kaputt"),
        ]
        self.rows[0]["ContractualUseValidFrom"] = self.rows[0]["ContractualUseValidTo"] = "2026-12-10"
        person = self.rows[0]["Person"]
        person["Addresses"] = [
            {"Id": 10, "ValidFrom": "2026-12-10", "ValidTo": "2026-12-10"},
            {"Id": 20, "ValidTo": "2026-12-09"}, {"Id": 30, "ValidFrom": "2026-12-11"},
            {"Id": 40, "ValidTo": "kaputt"},
        ]
        person["Communications"] = [self.phone(1), self.phone(2, type_id=3), self.phone(3, address_id=10),
                                    self.phone(4, address_id=20), self.phone(5, address_id=30),
                                    self.phone(6, address_id=40), self.phone(7, address_id=999), self.phone(8, type_id=5)]
        response = self.client.get(self.url())
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response.headers["Cache-Control"])
        self.assertEqual([item["person_id"] for item in response.json["partners"]], [11])
        self.assertEqual([phone["id"] for phone in response.json["partners"][0]["phones"]], [1, 2, 3])
        self.assertTrue(response.json["incomplete"])
        self.assertNotIn("Ausgezogen", json.dumps(response.json))
        params = self.gateway.read_all_rows.call_args.args[1]
        self.assertEqual(params["contractualUseActiveOn"], "2026-12-10")
        self.assertEqual(params["includePersonAddresses"], "true")
        self.assertEqual(params["includePersonCommunications"], "true")

    def test_future_expired_vacant_contracts_and_invalid_people_do_not_disclose_contacts(self):
        for update in ({"StartContract": "2026-12-11"}, {"EndOfContract": "2026-12-09"},
                       {"RestrictionOfUse": {"IsVacancy": True}}, {"StartContract": "kaputt"}):
            with self.subTest(update=update):
                original = deepcopy(self.contract)
                self.contract.update(update)
                self.assertEqual(self.client.get(self.url()).json["partners"], [])
                self.contract = original
        self.rows[0]["Person"]["ValidTo"] = "2026-12-09"
        self.assertEqual(self.client.get(self.url()).json["partners"], [])

    def test_all_numbers_keep_individual_ids_even_with_equal_contents_and_duplicate_roles(self):
        self.rows[0]["Person"]["Communications"] += [self.phone(2), self.phone(3, type_id=3)]
        self.rows.append(deepcopy(self.rows[0]))
        self.rows.append(self.partner(12, "Zweite Person"))
        payload = self.client.get(self.url()).json
        self.assertEqual(len(payload["partners"]), 2)
        self.assertEqual(len(payload["partners"][0]["phones"]), 3)

    def test_add_and_edit_write_the_selected_type_and_automatically_include_the_authenticated_user(self):
        self.rows[0]["Person"]["Addresses"] = [{"Id": 10, "ValidFrom": "2020-01-01"}]
        self.rows[0]["Person"]["Communications"][0]["RelatedAddressId"] = 10
        response = self.client.put(self.url(), json={**self.data(), "RelatedAddressId": 999, "actor_name": "Fälschung"})
        self.assertEqual(response.status_code, 200)
        call = self.gateway.client._rest_adapter.put.call_args.kwargs
        self.assertEqual(call["endpoint"], "PersonsWrite/Person/11/Communications/1")
        self.assertEqual(call["data"]["RelatedAddressId"], 10)
        self.assertEqual(call["data"]["CommunicationTypeId"], 3)
        self.assertIn("Bisheriger Hinweis", call["data"]["Explanation"])
        self.assertIn(self.user.display_name, call["data"]["Explanation"])
        self.assertNotIn("Fälschung", call["data"]["Explanation"])
        response = self.client.post(self.url(), json={"person_id": 11, "number": "+49 171 9876543", "type_id": 3, "comment": ""})
        self.assertEqual(response.status_code, 201)
        body = self.gateway.client._rest_adapter.post.call_args.kwargs["data"]
        self.assertIsNone(body["RelatedAddressId"])
        self.assertIn(self.user.display_name, body["Explanation"])
        self.assertEqual(self.models.AuditLog.query.count(), 2)

    def test_deletion_is_targeted_and_logged_without_a_wowiport_comment_update(self):
        with self.assertLogs(self.app.logger, level="INFO") as captured:
            response = self.client.delete(self.url(), json=self.data())
        self.assertEqual(response.status_code, 200)
        self.gateway.client._rest_adapter.delete.assert_called_once_with(endpoint="PersonsWrite/Person/11/Communications/1")
        self.gateway.client._rest_adapter.put.assert_not_called()
        log = "\n".join(captured.output)
        self.assertIn("tenant_contact.delete", log)
        self.assertIn(self.user.display_name, log)
        self.assertIn("02306 123", log)
        record = self.models.AuditLog.query.one()
        self.assertEqual(record.actor_user_id, self.user.id)
        self.assertEqual(record.metadata_json["phone_id"], 1)

    def test_stale_content_comments_types_or_address_bindings_cannot_be_overwritten(self):
        original = deepcopy(self.rows[0]["Person"]["Communications"][0])
        for update in ({"Content": "Andere Nummer"}, {"Explanation": "Anderer Kommentar"},
                       {"CommunicationType": {"Id": 3}}, {"RelatedAddressId": 999}):
            with self.subTest(update=update):
                self.rows[0]["Person"]["Communications"][0] = deepcopy(original)
                data = self.data()
                self.rows[0]["Person"]["Communications"][0].update(update)
                self.assertEqual(self.client.put(self.url(), json=data).status_code, 409)
        self.gateway.client._rest_adapter.put.assert_not_called()

    def test_a_partner_or_phone_that_becomes_invalid_after_loading_cannot_be_changed(self):
        data = self.data()
        self.rows[0]["ContractualUseValidTo"] = "2026-12-09"
        for method in ("POST", "PUT", "DELETE"):
            self.assertEqual(self.client.open(self.url(), method=method, json=data).status_code, 409)
        self.rows[0]["ContractualUseValidTo"] = None
        self.rows[0]["Person"]["Communications"][0]["RelatedAddressId"] = 20
        self.rows[0]["Person"]["Addresses"] = [{"Id": 20, "ValidTo": "2026-12-09"}]
        self.assertEqual(self.client.delete(self.url(), json=data).status_code, 409)
        self.gateway.client._rest_adapter.delete.assert_not_called()

    def test_wrong_person_phone_and_missing_revision_never_write(self):
        data = self.data()
        self.rows.append(self.partner(12, "Andere Person"))
        self.rows[1]["Person"]["Communications"] = [self.phone(99)]
        for update in ({"person_id": 12}, {"phone_id": 999}, {"revision": None}):
            self.assertEqual(self.client.put(self.url(), json={**data, **update}).status_code, 409)
        self.gateway.client._rest_adapter.put.assert_not_called()

    def test_invalid_input_is_rejected_without_writing(self):
        data = self.data()
        for update in ({"number": ""}, {"number": "0123\n456"}, {"type_id": 5}, {"comment": "a" * 2001},
                       {"person_id": True}, {"phone_id": -1}):
            self.assertEqual(self.client.put(self.url(), json={**data, **update}).status_code, 400)
        self.assertEqual(self.client.post(self.url(), json=[]).status_code, 400)
        self.gateway.client._rest_adapter.put.assert_not_called()

    def test_saved_orders_work_without_an_erp_order_id_and_use_their_own_contract(self):
        order = self.models.Commission(license_agreement_id=404, erp_id=None, raw_payload={"commission_scope": {"object_type": "license_agreement"}})
        self.db.session.add(order)
        self.db.session.commit()
        url = self.url(commission_id=order.id)
        self.assertEqual(self.client.get(url).json["partners"][0]["person_id"], 11)
        self.assertEqual(self.client.delete(url, json=self.data()).status_code, 200)
        record = self.models.AuditLog.query.one()
        self.assertEqual((record.entity_type, record.entity_id), ("commission", str(order.id)))
        order.raw_payload = {"commission_scope": {"object_type": "building"}}
        self.db.session.commit()
        self.assertEqual(self.client.get(url).status_code, 400)

    def test_authentication_roles_context_and_csrf_protect_read_and_write_routes(self):
        self.user.is_foreman = False
        self.db.session.commit()
        self.assertEqual(self.client.get(self.url()).status_code, 403)
        self.user.can_manage_offers = True
        self.db.session.commit()
        self.assertEqual(self.client.get(self.url()).status_code, 200)
        self.assertEqual(self.client.get(self.url(commission_id=123)).status_code, 403)
        self.user.is_foreman = True
        self.db.session.commit()
        self.assertEqual(self.client.get(self.url(object_id=1, commission_id=2)).status_code, 400)
        self.assertEqual(self.client.get("/admin/tenant-contacts").status_code, 400)
        self.app.config["WTF_CSRF_ENABLED"] = True
        self.assertEqual(self.client.post(self.url(), json={"person_id": 11}).status_code, 400)
        token = self.client.get("/csrf").json["token"]
        self.assertEqual(self.client.post(self.url(), json={"person_id": 11, "type_id": 1, "number": "123456"},
                                          headers={"X-CSRFToken": token}).status_code, 201)
        with self.client.session_transaction() as session:
            session.clear()
        g.pop("_login_user", None)
        self.assertEqual(self.client.get(self.url()).status_code, 302)

    def test_uncertain_write_and_readback_failures_do_not_claim_success_or_retry(self):
        self.gateway.client._rest_adapter.put.side_effect = RuntimeError("Zeitlimit")
        with self.assertLogs(self.app.logger, level="ERROR"):
            response = self.client.put(self.url(), json=self.data())
        self.assertEqual(response.status_code, 502)
        self.assertTrue(response.json["refresh_required"])
        self.assertEqual(self.gateway.client._rest_adapter.put.call_count, 1)
        self.assertEqual(self.models.AuditLog.query.count(), 0)
        self.gateway.read_all_rows.side_effect = RuntimeError("Nicht erreichbar")
        with self.assertLogs(self.app.logger, level="ERROR"):
            response = self.client.get(self.url())
        self.assertEqual(response.status_code, 502)

    def test_an_audit_database_failure_does_not_repeat_a_successful_erp_write(self):
        data = self.data()
        with patch.object(self.web, "audit", side_effect=RuntimeError("Protokoll nicht verfügbar")):
            with self.assertLogs(self.app.logger, level="INFO") as captured:
                response = self.client.delete(self.url(), json=data)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json["saved"])
        self.gateway.client._rest_adapter.delete.assert_called_once()
        self.assertIn("tenant_contact.delete", "\n".join(captured.output))

    def test_both_web_templates_render_the_shared_component_without_loading_erp_data(self):
        environment = Environment(loader=ChoiceLoader([
            DictLoader({"base.html": "{% block content %}{% endblock %}{% block scripts %}{% endblock %}",
                        "admin/_document_preview.html": ""}),
            FileSystemLoader(self.root / "app/templates"),
        ]), autoescape=True)
        environment.globals.update(url_for=lambda endpoint, **values: values.get("filename") or "/" + endpoint,
                                   csrf_token=lambda: "csrf-token", current_user=self.user,
                                   request=types.SimpleNamespace(method="GET"))
        form = environment.get_template("admin/commission_form.html").render(
            form_values={}, selected_object={"object_type": "license_agreement", "object_id": self.agreement.id},
            commission_types=[], service_positions=[], position_rows=[], source_ticket=None, source_offer=None,
        )
        self.assertIn('id="tenantContacts"', form)
        self.assertLess(form.index("js/tenant_contacts.js"), form.index("js/commission_form.js"))
        order = self.models.Commission(id=37, license_agreement_id=404, tenant_name="Ausgezogener ALT",
                                       local_status="open", positions=[])
        detail = environment.get_template("admin/commission_detail.html").render(
            item=order, photos=[], attachments=[], history_entries=[], process_infos=[], appointment_requests=[],
            office_users=[], format_execution_datetime=lambda value: "–", local_status_labels={},
        )
        self.assertIn('data-commission-id="37"', detail)
        self.assertIn("js/tenant_contacts.js", detail)
        self.assertNotIn("Ausgezogener ALT", detail)
        self.gateway.read_all_rows.assert_not_called()


if __name__ == "__main__":
    unittest.main()
