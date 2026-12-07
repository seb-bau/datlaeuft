from copy import deepcopy
import unittest
from unittest.mock import Mock, patch

import test_ticket_webhook_transactions as webhook_fixtures


class TicketAiFullSyncTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        webhook_fixtures.TicketWebhookTransactionTests.setUpClass.__func__(cls)

    def setUp(self):
        webhook_fixtures.TicketWebhookTransactionTests.setUp(self)
        self.rows = []
        self.configuration = {
            name: [] for name in (
                "crafts", "craft_options", "service_positions",
                "service_position_options", "assignment_rules", "assignment_rule_options",
            )
        }
        configuration_patch = patch.object(
            self.ticket_service, "ticket_analysis_configuration",
            return_value=self.configuration,
        )
        configuration_patch.start()
        self.addCleanup(configuration_patch.stop)
        for offset in range(3):
            row = deepcopy(self.row)
            row["Id"] += offset
            row["Comments"] = [{
                "Id": 100 + offset, "Content": "Termin wurde vereinbart.",
                "InboundComment": True,
            }]
            self.rows.append(row)
            ticket = self.ticket_service.upsert_ticket_row(row, queue_analysis=False)
            ticket.ai_state = self.models.TicketAiState.READY.value
            ticket.ai_title = "Vorhandener Vorschlag"
            ticket.ai_input_hash = self.ticket_service.ticket_analysis_input_hash(ticket)
        self.db.session.commit()
        self.original_hashes = {
            ticket.erp_id: (ticket.source_signature, ticket.ai_input_hash)
            for ticket in self.models.TicketMirror.query.all()
        }
        self.remote = Mock()
        self.remote.get_ticket_rows.side_effect = self.fetch_rows

    def fetch_rows(self, *, ticket_erp_id=None, include_comments=False):
        rows = [
            deepcopy(row) for row in self.rows
            if ticket_erp_id is None or row["Id"] == ticket_erp_id
        ]
        if not include_comments:
            for row in rows:
                row.pop("Comments", None)
        return rows

    def sync(self):
        result = self.ticket_service.sync_all_ticket_mirrors(self.remote)
        self.db.session.commit()
        return result

    def assert_only_changed_ticket_queued(self):
        jobs = self.models.TicketAiJob.query.all()
        self.assertEqual(len(jobs), 1)
        changed = self.models.TicketMirror.query.filter_by(erp_id=self.rows[0]["Id"]).one()
        self.assertEqual(jobs[0].ticket_id, changed.id)
        self.assertTrue(jobs[0].automatic)
        self.assertEqual(changed.ai_state, self.models.TicketAiState.QUEUED.value)
        for row in self.rows[1:]:
            ticket = self.models.TicketMirror.query.filter_by(erp_id=row["Id"]).one()
            self.assertEqual(ticket.ai_state, self.models.TicketAiState.READY.value)
            self.assertEqual(
                (ticket.source_signature, ticket.ai_input_hash),
                self.original_hashes[ticket.erp_id],
            )

    def test_repeated_full_sync_keeps_unchanged_analyses_without_model_requests(self):
        with patch.object(self.ticket_service, "analyze_ticket_content") as analyze:
            for _ in range(2):
                self.assertEqual(self.sync(), {"seen": 3, "created": 0, "updated": 3})
                self.assertEqual(self.models.TicketAiJob.query.count(), 0)
                self.assertFalse(self.ai_service.process_ticket_ai())
                for ticket in self.models.TicketMirror.query.all():
                    self.assertEqual(ticket.ai_state, self.models.TicketAiState.READY.value)
                    self.assertEqual(ticket.ai_title, "Vorhandener Vorschlag")
                    self.assertEqual(
                        (ticket.source_signature, ticket.ai_input_hash),
                        self.original_hashes[ticket.erp_id],
                    )
            analyze.assert_not_called()

    def test_changed_comment_queues_only_affected_ticket(self):
        self.rows[0]["Comments"][0]["Content"] = "Ein Ersatzteil wird benötigt."
        self.sync()
        self.assert_only_changed_ticket_queued()

    def test_rule_changes_remain_stale_across_unchanged_full_syncs(self):
        self.assertEqual(self.ticket_service.mark_ticket_analyses_stale(), 3)
        self.db.session.commit()
        for _ in range(2):
            self.sync()
            self.assertEqual(self.models.TicketAiJob.query.count(), 0)
            self.assertFalse(self.ai_service.process_ticket_ai())
            for ticket in self.models.TicketMirror.query.all():
                self.assertEqual(ticket.ai_state, self.models.TicketAiState.STALE.value)
                self.assertEqual(ticket.ai_title, "Vorhandener Vorschlag")
                self.assertEqual(
                    (ticket.source_signature, ticket.ai_input_hash),
                    self.original_hashes[ticket.erp_id],
                )

    def test_added_comment_queues_only_affected_ticket(self):
        self.rows[0]["Comments"].append({
            "Id": 500, "Content": "Ein weiterer Termin wurde vereinbart.",
            "InboundComment": False,
        })
        self.sync()
        self.assert_only_changed_ticket_queued()

    def test_removed_comments_queue_only_affected_ticket(self):
        self.rows[0]["Comments"] = []
        self.sync()
        self.assert_only_changed_ticket_queued()

    def test_new_ticket_is_analyzed_once_across_repeated_full_syncs(self):
        row = deepcopy(self.rows[0])
        row["Id"] += 3
        self.rows.append(row)
        self.assertEqual(self.sync(), {"seen": 4, "created": 1, "updated": 3})
        result = {
            "is_commission_candidate": False, "classification": "other",
            "title": "Neuer Vorschlag", "missing_information": [],
            "matched_assignment_rule_ids": [],
        }
        with patch.object(self.ticket_service, "WowiportService", return_value=self.remote), patch.object(
            self.ticket_service, "analyze_ticket_content", return_value=(result, "test-model"),
        ) as analyze:
            self.assertTrue(self.ai_service.process_ticket_ai())
            ticket = self.models.TicketMirror.query.filter_by(erp_id=row["Id"]).one()
            self.assertEqual(ticket.ai_state, self.models.TicketAiState.READY.value)
            self.assertEqual(ticket.ai_title, "Neuer Vorschlag")
            for _ in range(2):
                self.sync()
                self.assertEqual(self.models.TicketAiJob.query.count(), 0)
                self.assertFalse(self.ai_service.process_ticket_ai())
            self.assertEqual(analyze.call_count, 1)
