from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from flask import Flask, render_template
from lxml import html

from app import create_app
from app.extensions import db
from app.models import Commission, InventoryItem, InventoryMovement, TimeEntry, User


class DashboardNavigationTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        flask_app = Flask("app", instance_path=directory.name, instance_relative_config=True)
        with patch("app.Flask", return_value=flask_app), patch("app.configure_logging"):
            self.app = create_app()
        self.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
        with self.app.app_context():
            db.create_all()
            foreman = User(email="foreman@example.invalid", display_name="Vorarbeiter", is_foreman=True)
            worker = User(email="worker@example.invalid", display_name="Handwerker")
            db.session.add_all([foreman, worker])
            db.session.commit()
            self.foreman_id = foreman.id
            self.worker_id = worker.id
        self.client = self.app.test_client()
        self.login(self.foreman_id)

    def login(self, user_id):
        with self.client.session_transaction() as session:
            session["_user_id"] = str(user_id)
            session["_fresh"] = True

    def get(self, path):
        with patch("app.admin.render_template", wraps=render_template) as render:
            response = self.client.get(path)
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        return html.fromstring(response.data), render.call_args.kwargs

    def link(self, page, title):
        links = page.xpath("//a[normalize-space(.)=$title]", title=title)
        self.assertEqual(len(links), 1)
        return links[0].get("href")

    def test_open_orders_tile_opens_the_active_orders_in_its_counter(self):
        with self.app.app_context():
            included = [Commission(title="Offener Auftrag", local_status=status) for status in (
                "recorded", "waiting_for_acceptance", "open", "in_progress", "awaiting_invoice",
            )]
            excluded = [Commission(title="Abgeschlossener Auftrag", local_status=status) for status in (
                "done", "canceled", "deleted",
            )]
            excluded.extend([
                Commission(title="Gelöscht", local_status="open", deleted_at=db.func.now()),
                Commission(title="Prüfung abgeschlossen", local_status="open", review_resolved_at=db.func.now()),
            ])
            db.session.add_all(included + excluded)
            db.session.commit()
            expected = {item.id for item in included}
        dashboard, counts = self.get("/admin")
        target = self.link(dashboard, "Offene Aufträge")
        self.assertEqual(parse_qs(urlsplit(target).query), {"view": ["active"], "dashboard": ["commissions"], "scope_user": ["all"], "scope_present": ["1"]})
        _, listing = self.get(target)
        self.assertEqual({item.id for item in listing["items"]}, expected)
        self.assertEqual(len(listing["items"]), counts["open_count"])

    def test_time_and_material_tiles_open_the_existing_pending_review_workflow(self):
        with self.app.app_context():
            time_order = Commission(code="TIME-REVIEW", title="Zeitprüfung")
            material_order = Commission(code="MATERIAL-REVIEW", title="Materialprüfung")
            item = InventoryItem(item_number="REVIEW", name="Prüfmaterial")
            db.session.add_all([
                TimeEntry(commission=time_order, user_id=self.worker_id, minutes=10, review_status="needs_review"),
                InventoryMovement(commission=material_order, item=item, user_id=self.worker_id,
                                  movement_type="withdrawal", quantity=1, review_status="needs_review"),
            ])
            db.session.commit()
            expected = {"Zu prüfende Stundenzettel": {time_order.id}, "Zu prüfende Materialbuchungen": {material_order.id}}
        dashboard, counts = self.get("/admin")
        self.assertEqual(counts["review_count"], 1)
        self.assertEqual(counts["material_review_count"], 1)
        for title in ("Zu prüfende Stundenzettel", "Zu prüfende Materialbuchungen"):
            with self.subTest(title=title):
                target = self.link(dashboard, title)
                self.assertEqual(urlsplit(target).path, "/admin/performance-reviews")
                self.assertEqual(parse_qs(urlsplit(target).query)["status"], ["needs_review"])
                _, listing = self.get(target)
                self.assertEqual(listing["status_filter"], "needs_review")
                self.assertEqual({row["commission"].id for row in listing["rows"]}, expected[title])

    def test_low_stock_counter_filter_and_warning_agree_at_the_threshold(self):
        with self.app.app_context():
            items = [InventoryItem(item_number=str(index), name=name, stock_quantity=stock, reorder_level=level)
                     for index, (name, stock, level) in enumerate([
                         ("Zu wenig", 2, 5), ("Leer", 0, 5), ("Genau Mindestbestand", 5, 5),
                         ("Ausreichend", 6, 5), ("Ohne Mindestbestand", 0, 0),
                         ("Negativer Bestand ohne Mindestbestand", -1, 0), ("Kein positiver Mindestbestand", -2, -1),
                     ])]
            db.session.add_all(items)
            db.session.commit()
            expected = {item.id for item in items if item.is_below_reorder_level}
            all_ids = {item.id for item in items}
        dashboard, counts = self.get("/admin")
        target = self.link(dashboard, "Artikel unter Mindestbestand")
        page, listing = self.get(target)
        self.assertEqual(listing["stock_filter"], "low")
        self.assertEqual({item.id for item in listing["items"]}, expected)
        self.assertEqual(counts["low_stock_count"], 2)
        self.assertEqual(len(listing["items"]), counts["low_stock_count"])
        self.assertTrue(page.xpath("//select[@name='stock']/option[@value='low'][@selected]"))
        reset = self.link(page, "Filter zurücksetzen")
        for path in (reset, "/admin/inventory?stock=unknown"):
            with self.subTest(path=path):
                _, listing = self.get(path)
                self.assertEqual(listing["stock_filter"], "all")
                self.assertEqual({item.id for item in listing["items"]}, all_ids)

    def test_dashboard_only_links_to_pages_the_user_may_open(self):
        self.login(self.worker_id)
        page, _ = self.get("/admin")
        for title in ("Offene Aufträge", "Artikel unter Mindestbestand",
                      "Zu prüfende Stundenzettel", "Zu prüfende Materialbuchungen"):
            self.assertFalse(page.xpath("//a[normalize-space(.)=$title]", title=title))
        for path in ("/admin/commissions?view=active", "/admin/inventory?stock=low",
                     "/admin/performance-reviews?status=needs_review"):
            self.assertEqual(self.client.get(path).status_code, 403)

        with self.app.app_context():
            db.session.get(User, self.foreman_id).internal_commission_approver_user_id = self.worker_id
            db.session.commit()
        self.login(self.foreman_id)
        page, _ = self.get("/admin")
        for title in ("Offene Aufträge", "Artikel unter Mindestbestand"):
            self.get(self.link(page, title))
        for title in ("Zu prüfende Stundenzettel", "Zu prüfende Materialbuchungen"):
            self.assertFalse(page.xpath("//a[normalize-space(.)=$title]", title=title))
        self.assertEqual(self.client.get("/admin/performance-reviews?status=needs_review").status_code, 403)
