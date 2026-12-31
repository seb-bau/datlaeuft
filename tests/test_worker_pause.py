from datetime import datetime, time, timedelta, timezone
import unittest
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

from lxml import html

from app import erp_sync, ticket_ai_service
from app.extensions import db
from app.mobile_sync import process_mobile_deliveries
from app.models import HealthHeartbeat, MobileSyncDelivery, WebhookEvent, WorkflowNotification, utc_now
from app.settings import SettingKeys
from app.worker_pause import WowiportPause
from app.workflow_notifications import claim_workflow_notification
import test_commission_tab_order as fixtures


class WorkerPauseTimeTests(unittest.TestCase):
    def test_local_window_has_the_same_wall_time_in_winter_and_summer(self):
        pause = WowiportPause(time(4, 55), time(5, 10), ZoneInfo("Europe/Berlin"))
        for month, hour in ((1, 3), (7, 2)):
            with self.subTest(month=month):
                start = datetime(2026, month, 15, hour, 55, tzinfo=timezone.utc)
                self.assertFalse(pause.active(start - timedelta(seconds=1)))
                self.assertTrue(pause.active(start))
                self.assertTrue(pause.active(start + timedelta(minutes=14, seconds=59)))
                self.assertFalse(pause.active(start + timedelta(minutes=15)))
        self.assertTrue(pause.active(datetime(2026, 12, 31, 4, 1)))

    def test_utc_window_spans_midnight_and_equal_times_disable_it(self):
        pause = WowiportPause(time(23, 55), time(0, 10), ZoneInfo("UTC"))
        disabled = WowiportPause(time(5), time(5), ZoneInfo("UTC"))
        for hour, minute, expected in ((23, 54, False), (23, 55, True), (0, 0, True), (0, 10, False), (5, 0, False)):
            instant = datetime(2026, 7, 1, hour, minute, tzinfo=timezone.utc)
            self.assertEqual(pause.active(instant), expected)
            self.assertFalse(disabled.active(instant))


class WorkerPauseTests(unittest.TestCase):
    setUp = fixtures.CommissionTabOrderTests.setUp
    login = fixtures.CommissionTabOrderTests.login
    form = fixtures.CommissionTabOrderTests.form
    post = fixtures.CommissionTabOrderTests.post

    def test_admin_can_change_the_window_and_invalid_settings_roll_back(self):
        self.login(self.admin_id)
        default = WowiportPause(time(4, 55), time(5, 10), ZoneInfo("Europe/Berlin"))
        self.assertEqual(WowiportPause.configured(), default)
        page = html.fromstring(self.client.get("/admin/settings").data)
        start = SettingKeys.WOWI_WORKER_PAUSE_START.key
        end = SettingKeys.WOWI_WORKER_PAUSE_END.key
        zone = SettingKeys.WOWI_WORKER_PAUSE_ZONE.key
        for key, value in ((start, "04:55"), (end, "05:10")):
            self.assertEqual(page.xpath('//input[@type="time" and @name=$key]/@value', key=key), [value])
        self.assertEqual(page.xpath('//select[@name=$key]/option[@selected]/@value', key=zone), ["Europe/Berlin"])
        form = {**self.form(), start: "03:50", end: "04:15", zone: "UTC"}
        for key, invalid in ((start, "24:00"), (end, "05:60"), (end, ""), (zone, "unknown")):
            with self.subTest(key=key, invalid=invalid):
                self.assertEqual(self.post({**form, key: invalid}).status_code, 302)
                self.assertEqual(WowiportPause.configured(), default)
        self.assertEqual(self.post(form).status_code, 302)
        self.assertEqual(WowiportPause.configured(), WowiportPause(time(3, 50), time(4, 15), ZoneInfo("UTC")))

    def test_paused_webhook_stays_pending_until_next_round(self):
        event = WebhookEvent(payload={})
        db.session.add(event)
        db.session.commit()
        pause = Mock()
        pause.active.return_value = True
        with patch.object(erp_sync, "process_webhook_event") as handle:
            self.assertEqual(erp_sync.process_webhook_batch(1, pause=pause), 0)
            handle.assert_not_called()
            db.session.refresh(event)
            self.assertEqual(event.attempt_count, 0)
            self.assertIsNone(event.processing_at)
            pause.active.return_value = False
            self.assertEqual(erp_sync.process_webhook_batch(1, pause=pause), 1)
            handle.assert_called_once_with(event.id)
            db.session.refresh(event)
            self.assertTrue(event.processed)

    def test_process_sync_does_not_start_if_the_pause_begins_during_email_delivery(self):
        from app import process_info_service

        pause = Mock()
        pause.active.return_value = False

        def finish_email():
            pause.active.return_value = True
            return 1

        with patch.object(process_info_service, "process_one_info_email", side_effect=finish_email), \
                patch.object(process_info_service, "sync_next_due_process") as sync, \
                patch("app.process_info_notifications.process_office_info_work") as deliver:
            self.assertEqual(process_info_service.process_process_info_work(pause=pause), 1)
            sync.assert_not_called()
            deliver.assert_not_called()

    def test_mixed_queues_skip_only_deliveries_that_can_contact_wowiport(self):
        pause = Mock()
        pause.active.return_value = True
        earlier = utc_now() - timedelta(minutes=1)
        reply = WorkflowNotification(notification_key="reply", kind="ticket_reply", available_at=earlier)
        other = WorkflowNotification(notification_key="approval", kind="approval_request")
        db.session.add_all([reply, other])
        for kind in ("process_info", "commission_status", "appointment"):
            db.session.add(MobileSyncDelivery(
                id=kind, kind=kind, user_id=self.worker_id, payload={"appointment_id": 999},
                created_at=earlier if kind != "appointment" else utc_now(),
            ))
        db.session.commit()
        self.assertEqual(claim_workflow_notification(pause=pause), other.id)
        self.assertIsNone(claim_workflow_notification(pause=pause))
        self.assertEqual((reply.state, reply.attempt_count), ("pending", 0))
        self.assertEqual(process_mobile_deliveries(pause=pause), 1)
        self.assertEqual(db.session.get(MobileSyncDelivery, "appointment").state, "cancelled")
        for kind in ("process_info", "commission_status"):
            row = db.session.get(MobileSyncDelivery, kind)
            self.assertEqual((row.state, row.attempts, row.error), ("pending", 0, None))
        pause.active.return_value = False
        self.assertEqual(claim_workflow_notification(pause=pause), reply.id)

    def test_ai_worker_keeps_heartbeat_without_claiming_tickets(self):
        with patch.object(WowiportPause, "active", side_effect=[True, False]), \
                patch.object(ticket_ai_service, "process_ticket_ai", return_value=False) as process:
            ticket_ai_service.run_ticket_ai_worker(once=True)
            process.assert_not_called()
            self.assertIsNotNone(db.session.get(HealthHeartbeat, "ticket_ai_worker"))
            ticket_ai_service.run_ticket_ai_worker(once=True)
            process.assert_called_once_with()
