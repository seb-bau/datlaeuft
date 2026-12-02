import importlib
import sys
import unittest
from datetime import UTC, date, datetime
from unittest.mock import patch

import test_completed_commission_time as fixtures


class FreeTimeChangesTests(unittest.TestCase):
    headers = fixtures.CompletedCommissionTimeTests.headers
    commission = fixtures.CompletedCommissionTimeTests.commission
    start_patch = fixtures.CompletedCommissionTimeTests.start_patch

    @classmethod
    def setUpClass(cls):
        fixtures.CompletedCommissionTimeTests.setUpClass.__func__(cls)
        cls.tables.extend([cls.models.AuditLog.__table__, cls.models.TimeTaskExpectedMaterial.__table__])
        sys.modules.pop(cls.package_name + ".audit", None)
        cls.audit = importlib.import_module(cls.package_name + ".audit")
        cls.api.audit = cls.audit.audit

    def setUp(self):
        fixtures.CompletedCommissionTimeTests.setUp(self)
        self.task = self.models.TimeTaskTemplate(code="FREE", title="Freie Arbeiten", free_time_enabled=True)
        self.db.session.add(self.task)
        self.db.session.commit()

    def payload(self, **changes):
        return {"task_template_id": self.task.id, "minutes": 30, "service_date": "2026-10-25", "note": "Ursprüngliche Notiz", **changes}

    def create_entry(self, user=None):
        response = self.client.post("/api/my-time/free", headers=self.headers(user), json=self.payload())
        self.assertEqual(response.status_code, 201, response.data)
        return self.db.session.get(self.models.TimeEntry, response.json["item"]["id"])

    def enable(self, days=0):
        self.settings.settings.set(self.settings.SettingKeys.TIME_ALLOW_FREE_ENTRY_CHANGES, True)
        self.settings.settings.set(self.settings.SettingKeys.TIME_FREE_ENTRY_CHANGE_DAYS, days)
        self.db.session.commit()

    def update_entry(self, entry, user=None, **changes):
        return self.client.patch(f"/api/my-time/free/{entry.id}", headers=self.headers(user), json=self.payload(**changes))

    def test_defaults_keep_changes_disabled_and_settings_validate_optional_day_limit(self):
        config = self.client.get("/api/mobile/config").json
        self.assertFalse(config["allow_free_time_changes"])
        self.assertEqual(config["free_time_change_days"], 0)
        key = self.settings.SettingKeys.TIME_FREE_ENTRY_CHANGE_DAYS
        self.settings.settings.set_from_form(key, "7")
        self.settings.settings.set_from_form(key, None)
        self.db.session.commit()
        self.assertEqual(self.client.get("/api/mobile/config").json["free_time_change_days"], 7)
        for value in ("-1", "1.5", "36501"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.settings.settings.set_from_form(key, value)
        self.settings.settings.set_from_form(key, "")
        self.assertEqual(self.settings.settings.get(key), 0)

    def test_disabled_changes_are_rejected_by_both_endpoints_and_summary_hides_actions(self):
        entry = self.create_entry()
        self.assertEqual(self.update_entry(entry, minutes=90).status_code, 403)
        self.assertEqual(self.client.delete(f"/api/my-time/free/{entry.id}", headers=self.headers()).status_code, 403)
        summary = self.client.get("/api/my-time?date=2026-10-25", headers=self.headers())
        self.assertFalse(summary.json["items"][0]["can_edit"])
        self.assertEqual(self.db.session.get(self.models.TimeEntry, entry.id).minutes, 30)
        self.assertEqual(self.models.AuditLog.query.filter(self.models.AuditLog.action.in_(["time.free.update", "time.free.delete"])).count(), 0)

    def test_own_changes_and_deletion_are_audited_and_totals_follow_the_changed_day(self):
        self.enable()
        entry = self.create_entry()
        original_created = entry.created_at
        response = self.update_entry(entry, minutes=75, service_date="2026-10-26", note="Korrigiert")
        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(response.json["item"]["can_edit"])
        self.assertEqual(response.json["item"]["work_minutes"], 75)
        self.assertEqual(entry.created_at, original_created)
        audit = self.models.AuditLog.query.filter_by(action="time.free.update").one()
        self.assertEqual(audit.actor_user_id, self.user.id)
        self.assertEqual(audit.metadata_json["before"]["minutes"], 30)
        self.assertEqual(audit.metadata_json["after"]["minutes"], 75)
        old = self.client.get("/api/my-time?date=2026-10-25", headers=self.headers()).json
        updated = self.client.get("/api/my-time?date=2026-10-26", headers=self.headers()).json
        self.assertEqual((old["recorded_minutes"], updated["recorded_minutes"]), (0, 75))
        identity = entry.id
        deleted = self.client.delete(f"/api/my-time/free/{identity}", headers=self.headers())
        self.assertEqual(deleted.status_code, 200)
        self.assertIsNone(self.db.session.get(self.models.TimeEntry, identity))
        audit = self.models.AuditLog.query.filter_by(action="time.free.delete").one()
        self.assertEqual(audit.actor_user_id, self.user.id)
        self.assertEqual(audit.metadata_json["user_id"], self.user.id)
        self.assertEqual(audit.metadata_json["minutes"], 75)
        self.assertEqual(audit.metadata_json["note"], "Korrigiert")
        self.assertEqual(audit.metadata_json["source"], "mobile")
        self.assertEqual(audit.metadata_json["task_title"], "Freie Arbeiten")

    def test_only_the_owner_can_change_free_entries_even_for_mobile_administrators(self):
        self.enable()
        entry = self.create_entry()
        self.other_user.is_admin = True
        self.db.session.commit()
        self.assertEqual(self.update_entry(entry, self.other_user).status_code, 404)
        self.assertEqual(self.client.delete(f"/api/my-time/free/{entry.id}", headers=self.headers(self.other_user)).status_code, 404)
        self.assertEqual(self.db.session.get(self.models.TimeEntry, entry.id).minutes, 30)

    def test_deadline_uses_original_creation_and_includes_last_german_calendar_day(self):
        self.enable(7)
        for created, last, next_day in (
            (datetime(2026, 10, 24, 22, 30, tzinfo=UTC), datetime(2026, 11, 1, 22, 59, tzinfo=UTC), datetime(2026, 11, 1, 23, tzinfo=UTC)),
            (datetime(2026, 3, 28, 23, 30, tzinfo=UTC), datetime(2026, 4, 5, 21, 59, tzinfo=UTC), datetime(2026, 4, 5, 22, tzinfo=UTC)),
        ):
            with self.subTest(created=created):
                entry = self.create_entry()
                entry.created_at = created
                self.db.session.commit()
                with patch.object(self.models, "utc_now", return_value=last):
                    response = self.update_entry(entry, service_date="2099-01-01")
                    self.assertEqual(response.status_code, 200, response.data)
                    self.assertEqual(datetime.fromisoformat(response.json["item"]["created_at"]), created)
                with patch.object(self.models, "utc_now", return_value=next_day):
                    self.assertEqual(self.update_entry(entry, service_date="2099-01-02").status_code, 403)
                    self.assertEqual(self.client.delete(f"/api/my-time/free/{entry.id}", headers=self.headers()).status_code, 403)
                self.assertEqual(entry.created_at.replace(tzinfo=UTC), created)

    def test_unlimited_changes_allow_old_entries_and_invalid_creation_is_locked_when_limited(self):
        self.enable()
        entry = self.create_entry()
        entry.created_at = datetime(2000, 1, 1)
        self.db.session.commit()
        self.assertEqual(self.update_entry(entry).status_code, 200)
        entry.created_at = None
        self.assertFalse(entry.allows_free_time_changes(enabled=True, max_days=7))
        self.db.session.rollback()

    def test_non_free_bookings_cannot_be_modified_through_free_endpoints(self):
        self.enable()
        commission = self.commission()
        entry = self.models.TimeEntry(commission=commission, user=self.user, service_date=date(2026, 10, 25), minutes=30)
        self.db.session.add(entry)
        self.db.session.commit()
        self.assertEqual(self.update_entry(entry).status_code, 404)
        self.assertEqual(self.client.delete(f"/api/my-time/free/{entry.id}", headers=self.headers()).status_code, 404)
        inspection = self.models.TimeEntry(safety_inspection_job_id=1, safety_inspection_protocol_id=2, user_id=self.user.id)
        self.assertFalse(inspection.is_free_time)
        self.assertFalse(inspection.allows_free_time_changes(enabled=True))

    def test_update_preserves_disabled_existing_task_but_rejects_other_disabled_tasks(self):
        self.enable()
        entry = self.create_entry()
        self.task.active = False
        self.task.free_time_enabled = False
        other = self.models.TimeTaskTemplate(code="DISABLED", title="Gesperrt", active=False)
        self.db.session.add(other)
        self.db.session.commit()
        self.assertEqual(self.update_entry(entry, note="Ergänzung").status_code, 200)
        self.assertEqual(self.update_entry(entry, task_template_id=other.id).status_code, 400)

    def test_invalid_payloads_do_not_change_entries(self):
        self.enable()
        entry = self.create_entry()
        for payload in (["invalid"], self.payload(minutes=True), self.payload(minutes=1.5), self.payload(minutes=0), self.payload(minutes=1441), self.payload(service_date="invalid")):
            with self.subTest(payload=payload):
                response = self.client.patch(f"/api/my-time/free/{entry.id}", headers=self.headers(), json=payload)
                self.assertEqual(response.status_code, 400, response.data)
        self.assertEqual(self.db.session.get(self.models.TimeEntry, entry.id).minutes, 30)

    def test_disabled_settings_take_effect_for_previously_loaded_entries(self):
        self.enable()
        entry = self.create_entry()
        self.assertTrue(self.api.serialize_time_entry(entry, viewer=self.user)["can_edit"])
        self.settings.settings.set(self.settings.SettingKeys.TIME_ALLOW_FREE_ENTRY_CHANGES, False)
        self.db.session.commit()
        self.assertEqual(self.update_entry(entry).status_code, 403)
