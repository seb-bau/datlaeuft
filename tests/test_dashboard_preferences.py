import importlib.util
import os
from pathlib import Path
import unittest
from unittest.mock import patch

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url
from werkzeug.datastructures import MultiDict

from app.extensions import db
from app.models import (
    Commission, InventoryItem, InventoryMovement, Invoice, TicketMirror,
    TimeEntry, User, WowiCompanyCode, WowiResponsibleOfficial, utc_now,
)
import test_dashboard_navigation as fixtures


class DashboardPreferenceTests(unittest.TestCase):
    login = fixtures.DashboardNavigationTests.login
    get = fixtures.DashboardNavigationTests.get
    link = fixtures.DashboardNavigationTests.link

    def setUp(self):
        fixtures.DashboardNavigationTests.setUp(self)
        with self.app.app_context():
            owner = db.session.get(User, self.foreman_id)
            owner.can_manage_invoices = True
            owner.person_erp_id = 101
            deputy = User(email="deputy@example.invalid", display_name="Stellvertretung", is_foreman=True,
                          can_manage_invoices=True, person_erp_id=102)
            other = User(email="other@example.invalid", display_name="Andere Person", is_foreman=True,
                         can_manage_invoices=True, person_erp_id=103)
            company = WowiCompanyCode(erp_id=1, code="TEST", name="Testbetrieb")
            db.session.add_all([deputy, other, company])
            db.session.flush()
            self.deputy_id, self.other_id, self.company_id = deputy.id, other.id, company.id
            db.session.add_all([
                WowiResponsibleOfficial(erp_id=21, user_erp_id=11, person_erp_id=101),
                WowiResponsibleOfficial(erp_id=22, user_erp_id=12, person_erp_id=102),
                WowiResponsibleOfficial(erp_id=23, user_erp_id=13, person_erp_id=103),
            ])
            db.session.commit()

    def save(self, visible, **values):
        payload = MultiDict([("visible", key) for key in visible])
        for key, value in values.items():
            payload.setlist(key, value if isinstance(value, list) else [value])
        return self.client.post("/admin/dashboard/preferences", data=payload)

    def invoice(self, user_id, **values):
        invoice = Invoice(company_code_id=self.company_id, company_code_erp_id=1, company_code_code="TEST",
                          created_by_user_id=self.foreman_id, responsible_user_id=user_id, **values)
        db.session.add(invoice)
        db.session.flush()
        return invoice

    def test_invoice_deputy_selection_matches_the_list_and_ignores_saved_list_filters(self):
        with self.app.app_context():
            own = self.invoice(self.foreman_id)
            deputy = self.invoice(self.deputy_id)
            self.invoice(self.other_id)
            self.invoice(self.deputy_id, completed_at=utc_now(), status="finalized")
            self.invoice(self.deputy_id, status="canceled")
            expected = {own.id, deputy.id}
            saved = {"invoices": {"filters": {"creator": [str(self.other_id)], "status": ["sent"]},
                                  "table": {"search": {"search": "Kein Treffer"}}, "table_version": "original"}}
            db.session.get(User, self.foreman_id).web_list_preferences = saved
            db.session.commit()
        self.assertEqual(self.save(["invoices"], scope_invoices="selected",
                                   users_invoices=[str(self.foreman_id), str(self.deputy_id), str(self.deputy_id)]).status_code, 302)
        dashboard, counts = self.get("/admin")
        self.assertEqual(counts["my_invoice_count"], 2)
        self.assertIn("Stellvertretung", dashboard.text_content())
        target = self.link(dashboard, "Rechnungen in Zuständigkeit")
        page, listing = self.get(target)
        self.assertEqual({item.id for item in listing["items"]}, expected)
        self.assertFalse(page.xpath("//table[@data-preferences-url]"))
        with self.app.app_context():
            self.assertEqual(db.session.get(User, self.foreman_id).web_list_preferences, saved)

    def test_preferences_belong_to_the_account_and_survive_another_browser_session(self):
        self.save(["invoices"], scope_invoices="selected", users_invoices=[str(self.deputy_id)])
        second = self.app.test_client()
        with second.session_transaction() as session:
            session["_user_id"] = str(self.foreman_id)
            session["_fresh"] = True
        self.assertIn("Stellvertretung", second.get("/admin").get_data(as_text=True))
        self.login(self.deputy_id)
        _, values = self.get("/admin")
        visible = [item["definition"].key for item in values["dashboard_tiles"] if item["visible"]]
        self.assertIn("tickets", visible)
        self.assertEqual(next(item["scope"] for item in values["dashboard_tiles"] if item["definition"].key == "invoices"), "mine")

    def test_hidden_tiles_keep_their_scope_and_are_not_calculated(self):
        self.save([], scope_invoices="selected", users_invoices=[str(self.deputy_id)])
        with patch("app.dashboard.tile_count", side_effect=AssertionError("Ausgeblendete Kachel berechnet")):
            page, _ = self.get("/admin")
        self.assertIn("Alle Kacheln sind ausgeblendet", page.text_content())
        self.assertTrue(page.xpath("//input[@name='users_invoices'][@checked][@value=$value]", value=str(self.deputy_id)))
        self.assertEqual(self.client.post("/admin/dashboard/preferences", data={"action": "reset"}).status_code, 302)
        _, values = self.get("/admin")
        self.assertTrue(all(item["visible"] for item in values["dashboard_tiles"]))
        with self.app.app_context():
            self.assertIsNone(db.session.get(User, self.foreman_id).dashboard_preferences)

    def test_empty_unknown_and_unavailable_selections_do_not_overwrite_preferences(self):
        self.save(["invoices"])
        with self.app.app_context():
            original = db.session.get(User, self.foreman_id).dashboard_preferences
        for values in ({"scope_invoices": "selected"},
                       {"scope_invoices": "selected", "users_invoices": ["999999"]},
                       {"scope_invoices": "invalid"},
                       {"scope_sync": "all"},
                       {"scope_invoices": "selected", "users_invoices": ["9" * 5000]}):
            with self.subTest(values=str(values)[:100]):
                response = self.save(["invoices"], **values)
                self.assertIn("configure=1", response.location)
                with self.app.app_context():
                    self.assertEqual(db.session.get(User, self.foreman_id).dashboard_preferences, original)

    def test_permission_changes_hide_saved_tiles_and_keep_list_endpoints_protected(self):
        self.save(["invoices"], scope_invoices="all")
        with self.app.app_context():
            user = db.session.get(User, self.foreman_id)
            user.can_manage_invoices = False
            user.is_foreman = False
            db.session.commit()
        _, values = self.get("/admin")
        self.assertNotIn("invoices", [item["definition"].key for item in values["dashboard_tiles"]])
        for path in ("/admin/invoices?responsible=all", "/admin/tickets?owner=all", "/admin/commission-reviews"):
            self.assertEqual(self.client.get(path).status_code, 403)
        self.assertIn("configure=1", self.save(["sync"]).location)

    def test_scope_uses_order_responsibility_instead_of_the_creator_and_respects_local_overrides(self):
        with self.app.app_context():
            local = Commission(local_status="open", local_official_user_id=self.deputy_id, created_by_user_id=self.other_id)
            imported = Commission(local_status="open", responsible_official_repair_erp_id=22)
            wrong_creator = Commission(local_status="open", local_official_user_id=self.other_id, created_by_user_id=self.deputy_id)
            overridden = Commission(local_status="open", local_official_user_id=self.other_id, responsible_official_repair_erp_id=22)
            db.session.add_all([local, imported, wrong_creator, overridden])
            db.session.commit()
            expected = {local.id, imported.id}
        self.save(["commissions"], scope_commissions="selected", users_commissions=[str(self.deputy_id)])
        page, values = self.get("/admin")
        self.assertEqual(values["open_count"], 2)
        _, listing = self.get(self.link(page, "Offene Aufträge"))
        self.assertEqual({item.id for item in listing["items"]}, expected)

    def test_existing_commission_official_cannot_be_replaced_or_cleared(self):
        with self.app.app_context():
            item = Commission(local_status="open", local_official_user_id=self.deputy_id, created_by_user_id=self.foreman_id)
            db.session.add(item)
            db.session.commit()
            commission_id = item.id

        path = f"/admin/commissions/{commission_id}"
        page, _ = self.get(path)
        self.assertFalse(page.xpath('//*[@id="sachbearbeitung" or @name="local_official_user_id"]'))
        self.assertTrue(page.xpath('//*[@id="zusatzinformationen"]'))
        for value in (str(self.other_id), ""):
            with self.subTest(value=value):
                response = self.client.post(path + "/local-official", data={"local_official_user_id": value})
                self.assertEqual(response.status_code, 404)
                with self.app.app_context():
                    self.assertEqual(db.session.get(Commission, commission_id).local_official_user_id, self.deputy_id)

    def test_review_and_approval_tiles_use_their_own_user_relationship(self):
        with self.app.app_context():
            rejected = Commission(local_status="completion_review", rejected_at=utc_now(),
                                  local_official_user_id=self.deputy_id, created_by_user_id=self.other_id)
            pending = Commission(local_status="recorded", approval_state="pending", approval_approver_user_id=self.deputy_id,
                                 local_official_user_id=self.other_id, created_by_user_id=self.foreman_id)
            db.session.add_all([rejected, pending, Commission(local_status="recorded", approval_state="pending",
                                                           approval_approver_user_id=self.other_id, local_official_user_id=self.deputy_id)])
            db.session.commit()
            expected = {"Abgelehnte Aufträge": {rejected.id}, "Freigabe ausstehend": {pending.id}}
        self.save(["rejected", "approval"], scope_rejected="selected", users_rejected=[str(self.deputy_id)],
                  scope_approval="selected", users_approval=[str(self.deputy_id)])
        page, values = self.get("/admin")
        self.assertEqual((values["rejected_review_count"], values["approval_review_count"]), (1, 1))
        for title, ids in expected.items():
            _, listing = self.get(self.link(page, title))
            self.assertEqual({item.id for item in listing["items"]}, ids)

    def test_ticket_scope_combines_accounts_without_counting_a_ticket_twice(self):
        with self.app.app_context():
            db.session.add_all([
                WowiResponsibleOfficial(erp_id=24, user_erp_id=11, person_erp_id=102),
                TicketMirror(erp_id=1, assigned_user_erp_id=11, subject="Gemeinsam"),
                TicketMirror(erp_id=2, assigned_user_erp_id=12, subject="Stellvertretung"),
                TicketMirror(erp_id=3, assigned_user_erp_id=13, subject="Andere"),
            ])
            db.session.commit()
        self.save(["tickets"], scope_tickets="selected", users_tickets=[str(self.foreman_id), str(self.deputy_id)])
        page, values = self.get("/admin")
        self.assertEqual(values["my_open_ticket_count"], 2)
        _, listing = self.get(self.link(page, "Offene Tickets"))
        self.assertEqual({item.subject for item in listing["pagination"].items}, {"Gemeinsam", "Stellvertretung"})

    def test_booking_scope_keeps_the_complete_review_position_and_matches_the_counter(self):
        with self.app.app_context():
            order = Commission(title="Gemischte Leistungsposition")
            unrelated = Commission(title="Andere Leistungsposition")
            material = InventoryItem(item_number="ONE", name="Material")
            db.session.add_all([
                TimeEntry(commission=order, user_id=self.deputy_id, minutes=10, review_status="needs_review"),
                TimeEntry(commission=order, user_id=self.other_id, minutes=20, review_status="needs_review"),
                TimeEntry(commission=unrelated, user_id=self.other_id, minutes=30, review_status="needs_review"),
                InventoryMovement(commission=order, item=material, user_id=self.other_id, movement_type="withdrawal", quantity=1, review_status="needs_review"),
            ])
            db.session.commit()
        self.save(["time", "material"], scope_time="selected", users_time=[str(self.deputy_id)],
                  scope_material="selected", users_material=[str(self.deputy_id)])
        page, values = self.get("/admin")
        self.assertEqual((values["review_count"], values["material_review_count"]), (1, 0))
        listing_page, listing = self.get(self.link(page, "Zu prüfende Stundenzettel"))
        self.assertEqual(len(listing["rows"]), 1)
        self.assertEqual({entry.user_id for entry in listing["rows"][0]["entries"]}, {self.deputy_id, self.other_id})
        self.assertIn("gesamte Leistungsposition", listing_page.text_content())

    def test_invalid_and_empty_list_scopes_never_expand_to_all_users(self):
        with self.app.app_context():
            self.invoice(self.foreman_id)
            db.session.commit()
        _, listing = self.get("/admin/invoices?responsible_present=1")
        self.assertEqual(listing["items"], [])
        _, saved_listing = self.get("/admin/invoices")
        self.assertEqual(saved_listing["items"], [])
        for path in ("/admin/invoices?responsible=garbage", "/admin/commissions?scope_user=-1", "/admin/tickets?scope_user=" + "9" * 100):
            self.assertEqual(self.client.get(path).status_code, 400)

    def test_dashboard_updates_require_csrf_protection(self):
        self.app.config["WTF_CSRF_ENABLED"] = True
        self.assertEqual(self.client.post("/admin/dashboard/preferences", data={"action": "reset"}).status_code, 400)


class DashboardPreferenceMigrationTests(unittest.TestCase):
    def test_upgrade_and_downgrade_preserve_accounts_and_list_preferences(self):
        url = make_url(os.environ.get("DATLAEUFT_TEST_DATABASE_URL", "sqlite://"))
        if url.get_backend_name() != "sqlite" and not (url.database or "").startswith("datlaeuft_test_"):
            self.fail("Migrationstests benötigen eine separate datlaeuft_test-Datenbank.")
        engine = create_engine(url)
        self.addCleanup(engine.dispose)
        if inspect(engine).has_table("user_account"):
            self.skipTest("Die Migration benötigt eine eigene leere Testtabelle.")
        self.addCleanup(self.drop_accounts, engine)
        path = Path(__file__).resolve().parents[1] / "migrations/versions/5d9a3b7c1e82_dashboard_preferences.py"
        spec = importlib.util.spec_from_file_location("dashboard_migration", path)
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        with engine.begin() as connection:
            connection.execute(text("CREATE TABLE user_account (id INTEGER PRIMARY KEY, web_list_preferences JSON)"))
            connection.execute(text("INSERT INTO user_account VALUES (1, '{}')"))
            with Operations.context(MigrationContext.configure(connection)):
                migration.upgrade()
                self.assertEqual(connection.execute(text("SELECT id, web_list_preferences, dashboard_preferences FROM user_account")).one(), (1, "{}", None))
                self.assertTrue(next(column for column in inspect(connection).get_columns("user_account") if column["name"] == "dashboard_preferences")["nullable"])
                migration.downgrade()
            self.assertEqual(connection.execute(text("SELECT id, web_list_preferences FROM user_account")).one(), (1, "{}"))

    @staticmethod
    def drop_accounts(engine):
        with engine.begin() as connection:
            connection.execute(text("DROP TABLE IF EXISTS user_account"))
