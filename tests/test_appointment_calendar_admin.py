import unittest

import test_mobile_map_points_priority as mobile_fixtures

from app.extensions import db
from app.models import AuditLog, User


class AppointmentCalendarAdminTests(unittest.TestCase):
    setUp = mobile_fixtures.MobileMapPointsPriorityTests.setUp
    login = mobile_fixtures.MobileMapPointsPriorityTests.login

    def user_data(self, **changes):
        return {
            "email": self.admin.email, "display_name": self.admin.display_name,
            "is_admin": "on", "is_active_flag": "on", "appointment_calendar_preferences_present": "1",
            "appointment_calendar_email_enabled": "on", "appointment_calendar_copy_user_ids": [str(self.worker.id), str(self.other.id)],
            **changes,
        }

    def test_admin_can_save_clear_and_reopen_calendar_copy_preferences(self):
        path = f"/admin/users/{self.admin.id}"
        page = self.client.get(path)
        self.assertEqual(page.status_code, 200)
        self.assertIn("Kalendereinladungen und zusätzliche Empfänger", page.get_data(as_text=True))
        response = self.client.post(path, data=self.user_data())
        self.assertEqual(response.status_code, 302, response.get_data(as_text=True)[:800])
        db.session.expire_all()
        self.assertEqual(self.admin.appointment_calendar_copy_user_ids, [self.worker.id, self.other.id])
        self.assertTrue(self.admin.appointment_calendar_email_enabled)
        event = AuditLog.query.filter_by(action="user.update").one()
        self.assertEqual(event.metadata_json["appointment_calendar_copy_user_ids"], [self.worker.id, self.other.id])
        page = self.client.get(path).get_data(as_text=True)
        self.assertIn(f'name="appointment_calendar_copy_user_ids" value="{self.worker.id}" checked', page)
        self.assertNotIn(f'name="appointment_calendar_copy_user_ids" value="{self.admin.id}"', page)
        response = self.client.post(path, data=self.user_data(appointment_calendar_copy_user_ids=[]))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.admin.appointment_calendar_copy_user_ids, [])

    def test_inactive_recipients_are_rejected_and_non_admins_cannot_change_preferences(self):
        path = f"/admin/users/{self.admin.id}"
        self.other.is_active_flag = False
        db.session.commit()
        response = self.client.post(path, data=self.user_data())
        self.assertEqual(response.status_code, 200)
        self.assertIn("Kalenderempfänger ist nicht aktiv", response.get_data(as_text=True))
        self.assertFalse(self.admin.appointment_calendar_copy_user_ids)
        self.login(self.worker)
        self.assertEqual(self.client.get(path).status_code, 403)
        self.assertEqual(self.client.post(path, data=self.user_data()).status_code, 403)
        self.assertFalse(db.session.get(User, self.admin.id).appointment_calendar_copy_user_ids)
