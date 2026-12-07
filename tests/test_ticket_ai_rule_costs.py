import unittest
from unittest.mock import patch

from app.extensions import db
from app.models import AuditLog, TicketAiAssignmentRule, TicketAiJob, TicketMirror, utc_now
from app.settings import SettingKeys, settings
from app.ticket_ai_service import process_ticket_ai
import test_mobile_map_points_priority as app_fixtures


class TicketAiRuleCostTests(unittest.TestCase):
    login = app_fixtures.MobileMapPointsPriorityTests.login

    def setUp(self):
        app_fixtures.MobileMapPointsPriorityTests.setUp(self)
        for key, value in (
            (SettingKeys.OPENAI_ENABLED, True), (SettingKeys.OPENAI_API_KEY, "test-key"),
            (SettingKeys.OPENAI_MODEL, "test-model"), (SettingKeys.TICKET_AI_PREFETCH_ENABLED, True),
        ):
            settings.set(key, value)
        self.tickets = [
            TicketMirror(
                erp_id=1000 + offset, source_signature=f"ticket-{offset}",
                ai_state="ready", ai_title="Vorhandener Vorschlag",
                ai_input_hash=f"cached-{offset}", ai_generated_at=utc_now(),
            ) for offset in range(3)
        ]
        self.rule = TicketAiAssignmentRule(
            name="Wasserschaden", condition_text="Wasser tritt aus",
            target_assignment_type="internal", target_user_id=self.worker.id,
            enforcement_mode="suggest", active=True,
        )
        db.session.add_all([self.rule, *self.tickets])
        db.session.commit()
        self.cached_values = {
            ticket.id: (ticket.ai_title, ticket.ai_input_hash, ticket.ai_generated_at)
            for ticket in self.tickets
        }

    def assert_stale_without_paid_work(self, action):
        db.session.expire_all()
        for ticket in self.tickets:
            self.assertEqual(ticket.ai_state, "stale")
            self.assertEqual(
                (ticket.ai_title, ticket.ai_input_hash, ticket.ai_generated_at),
                self.cached_values[ticket.id],
            )
        self.assertEqual(TicketAiJob.query.count(), 0)
        entry = AuditLog.query.filter_by(action=action).order_by(AuditLog.id.desc()).first()
        self.assertEqual(entry.actor_user_id, self.admin.id)
        self.assertEqual(entry.metadata_json["stale_ticket_count"], 3)
        with patch("app.ticket_service.analyze_ticket_content") as analyze:
            self.assertFalse(process_ticket_ai())
            analyze.assert_not_called()

    def rule_form(self, **changes):
        return {
            "name": "Wasserschaden geändert", "condition_text": "Wasser tritt weiter aus",
            "target_assignment_type": "internal", "target_user_id": self.worker.id,
            "enforcement_mode": "suggest", "priority": "100", "active": "on", **changes,
        }

    def test_enabling_and_disabling_rules_only_invalidates_existing_suggestions(self):
        for active in (True, False):
            with self.subTest(previous_active=active):
                self.rule.active = active
                for ticket in self.tickets:
                    ticket.ai_state = "ready"
                db.session.commit()
                response = self.client.post(f"/admin/ticket-settings/assignment-rules/{self.rule.id}/toggle")
                self.assertEqual(response.status_code, 302)
                db.session.refresh(self.rule)
                self.assertEqual(self.rule.active, not active)
                self.assert_stale_without_paid_work("ticket.ai_assignment_rule.toggle")

    def test_saving_an_existing_rule_only_invalidates_existing_suggestions(self):
        response = self.client.post(
            "/admin/ticket-settings/assignment-rules/save",
            data=self.rule_form(rule_id=self.rule.id),
        )
        self.assertEqual(response.status_code, 302)
        db.session.refresh(self.rule)
        self.assertEqual(self.rule.name, "Wasserschaden geändert")
        self.assert_stale_without_paid_work("ticket.ai_assignment_rule.update")

    def test_creating_a_rule_only_invalidates_existing_suggestions(self):
        response = self.client.post(
            "/admin/ticket-settings/assignment-rules/save", data=self.rule_form(),
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(TicketAiAssignmentRule.query.count(), 2)
        self.assert_stale_without_paid_work("ticket.ai_assignment_rule.create")

    def test_single_ticket_regeneration_after_rule_change_only_queues_selected_ticket(self):
        response = self.client.post(f"/admin/ticket-settings/assignment-rules/{self.rule.id}/toggle")
        self.assertEqual(response.status_code, 302)
        target = self.tickets[0]
        response = self.client.post(f"/admin/tickets/{target.id}/regenerate")
        self.assertEqual(response.status_code, 302)
        job = TicketAiJob.query.one()
        self.assertEqual(job.ticket_id, target.id)
        self.assertFalse(job.automatic)
        self.assertEqual(job.actor_user_id, self.admin.id)
        for ticket in self.tickets[1:]:
            db.session.refresh(ticket)
            self.assertEqual(ticket.ai_state, "stale")
            self.assertEqual(ticket.ai_title, "Vorhandener Vorschlag")

    def test_rule_toggle_preserves_previously_requested_job(self):
        target = self.tickets[0]
        target.ai_state = "queued"
        db.session.add(TicketAiJob(
            ticket_id=target.id, source_signature=target.source_signature,
            automatic=False, actor_user_id=self.admin.id,
        ))
        db.session.commit()
        response = self.client.post(f"/admin/ticket-settings/assignment-rules/{self.rule.id}/toggle")
        self.assertEqual(response.status_code, 302)
        job = TicketAiJob.query.one()
        self.assertEqual(job.ticket_id, target.id)
        self.assertFalse(job.automatic)
        entry = AuditLog.query.filter_by(action="ticket.ai_assignment_rule.toggle").one()
        self.assertEqual(entry.metadata_json["stale_ticket_count"], 2)
