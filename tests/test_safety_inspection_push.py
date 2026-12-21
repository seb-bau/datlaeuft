from datetime import timedelta
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

import test_safety_inspection_times as fixtures

from app.extensions import db
from app.models import (
    AppSetting,
    PushDelivery,
    PushDevice,
    PushEventType,
    SafetyInspectionJob,
    User,
    WowiEconomicUnit,
)
from app.push_preferences import is_push_event_enabled, push_default
from app.push_service import (
    enqueue_safety_inspection_push,
    enqueue_urgent_safety_defect_push,
    process_push_batch,
)
from app.safety_inspection_service import (
    SafetyInspectionObjectContext,
    create_safety_inspection_job,
    reconcile_safety_inspection_assignments,
)
from app.settings import SettingKeys, settings


class SafetyInspectionPushTests(unittest.TestCase):
    web_client = fixtures.SafetyInspectionTimeTests.web_client

    def setUp(self):
        fixtures.SafetyInspectionTimeTests.setUp(self)
        context = self.app.app_context()
        context.push()
        self.addCleanup(context.pop)
        self.addCleanup(db.session.remove)
        self.job = db.session.get(SafetyInspectionJob, self.job_id)
        self.user = db.session.get(User, self.craftsman_id)
        self.manager = db.session.get(User, self.manager_id)
        self.disabled_events = (
            PushEventType.NEW_SAFETY_INSPECTION,
            PushEventType.CHANGED_SAFETY_INSPECTION,
        )
        self.user.push_event_preferences = {
            event.value: True for event in self.disabled_events
        }
        self.device = PushDevice(
            user=self.user, installation_id=str(uuid4()), device_token="a" * 64,
        )
        self.manager_device = PushDevice(
            user=self.manager, installation_id=str(uuid4()), device_token="b" * 64,
        )
        self.unit = WowiEconomicUnit(erp_id=7, id_num="0007", name="Testanlage")
        db.session.add_all([self.device, self.manager_device, self.unit])
        settings.set(SettingKeys.PUSH_RELAY_URL, "https://push.example.invalid")
        settings.set(SettingKeys.PUSH_RELAY_API_KEY, "test-key")
        for event in self.disabled_events:
            db.session.add(AppSetting(
                key="push.default." + event.value, value_text="true",
                value_type="bool", label="Bisherige Push-Einstellung",
                group="Push-Standardwerte", is_secret=False,
            ))
        db.session.commit()
        response = Mock(status_code=202)
        response.json.return_value = {"accepted": True}
        request_patch = patch("app.push_service.requests.post", return_value=response)
        self.post = request_patch.start()
        self.addCleanup(request_patch.stop)

    def test_new_and_changed_inspections_ignore_enabled_legacy_preferences(self):
        for legacy_enabled in (False, True):
            self.user.push_safety_inspection_enabled = legacy_enabled
            for event in self.disabled_events:
                with self.subTest(event=event, legacy_enabled=legacy_enabled):
                    self.assertFalse(push_default(event))
                    self.assertFalse(is_push_event_enabled(self.user, event))
                    batch = enqueue_safety_inspection_push(self.job, event)
                    self.assertEqual(batch.queued_count, 0)
        db.session.commit()
        self.assertEqual(PushDelivery.query.count(), 0)
        self.assertEqual(process_push_batch(), 0)
        self.post.assert_not_called()

    def test_pending_and_retrying_inspection_notifications_are_discarded(self):
        for event in self.disabled_events:
            for state in ("pending", "failed"):
                db.session.add(PushDelivery(
                    batch_id=str(uuid4()), device=self.device, user=self.user,
                    safety_inspection_job=self.job, device_token=self.device.device_token,
                    event_type=event.value, title="Prüfauftrag", body="Testprüfung",
                    payload={"event_type": event.value, "safety_inspection_job_id": self.job.id},
                    state=state,
                ))
        db.session.commit()
        self.assertEqual(process_push_batch(), 4)
        self.assertEqual(
            {delivery.state for delivery in PushDelivery.query.all()}, {"discarded"},
        )
        self.assertEqual(self.job.status, "planned")
        self.assertEqual(self.job.assigned_user_id, self.user.id)
        self.post.assert_not_called()

    def test_creating_an_assigned_inspection_does_not_queue_push(self):
        self.job.group.fallback_user = self.user
        period_start = self.job.period_start + timedelta(days=40)
        job, created = create_safety_inspection_job(
            group=self.job.group, template_version=self.job.template_version,
            context=SafetyInspectionObjectContext(
                object_level="economic_unit", object_erp_id=self.unit.erp_id,
                economic_unit=self.unit, building=None, use_unit=None,
                address="Testweg 7", location=None, latitude=None,
                longitude=None, object_id_num=self.unit.id_num,
            ),
            period_start=period_start, period_end=period_start,
            due_from=period_start, due_to=period_start, missed_on=period_start,
        )
        db.session.commit()
        self.assertTrue(created)
        self.assertEqual(job.assigned_user_id, self.user.id)
        self.assertEqual(len(job.results), 1)
        self.assertEqual(PushDelivery.query.count(), 0)

    def test_automatic_assignment_does_not_queue_push(self):
        self.job.assigned_user = None
        self.job.group.fallback_user = self.user
        db.session.commit()
        result = reconcile_safety_inspection_assignments()
        db.session.commit()
        self.assertEqual(result["assigned"], 1)
        self.assertEqual(self.job.assigned_user_id, self.user.id)
        self.assertEqual(PushDelivery.query.count(), 0)

    def test_manual_assignment_does_not_queue_push(self):
        self.job.assigned_user = None
        db.session.commit()
        response = self.web_client(self.manager_id).post(
            self.job_url + "/assign", data={"user_id": str(self.user.id)},
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.job.assigned_user_id, self.user.id)
        self.assertEqual(PushDelivery.query.count(), 0)

    def test_urgent_defect_notifications_are_still_sent(self):
        self.assertEqual(enqueue_urgent_safety_defect_push(self.job), 1)
        db.session.commit()
        self.assertEqual(process_push_batch(), 1)
        delivery = PushDelivery.query.one()
        self.assertEqual(delivery.event_type, "urgent_safety_defect")
        self.assertEqual(delivery.user_id, self.manager.id)
        self.assertEqual(delivery.state, "succeeded")
        self.post.assert_called_once()
        self.assertEqual(
            self.post.call_args.kwargs["json"]["payload"]["event_type"],
            "urgent_safety_defect",
        )

    def test_urgent_defect_opt_out_still_applies(self):
        self.manager.push_safety_inspection_enabled = False
        self.assertEqual(enqueue_urgent_safety_defect_push(self.job), 0)
        self.manager.push_safety_inspection_enabled = True
        self.manager.push_event_preferences = {"urgent_safety_defect": False}
        self.assertEqual(enqueue_urgent_safety_defect_push(self.job), 0)
        db.session.commit()
        self.assertEqual(PushDelivery.query.count(), 0)
        self.post.assert_not_called()


if __name__ == "__main__":
    unittest.main()
