import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import test_playground_rebuild as fixtures
from sqlalchemy import text

from app.extensions import db
from app.models import SafetyInspectionJob, User
from app.playground_rebuild import rebuild_open_playground_jobs, rebuild_preview
from app.playground_service import generate_playground_inspections


@unittest.skipUnless(os.environ.get("DATLAEUFT_TEST_DATABASE_URL"), "MariaDB-Testdatenbank nicht konfiguriert")
class PlaygroundRebuildMariaDBTests(unittest.TestCase):
    component = fixtures.PlaygroundRebuildTests.component
    generate = fixtures.PlaygroundRebuildTests.generate
    equipment = fixtures.PlaygroundRebuildTests.equipment
    revised = fixtures.PlaygroundRebuildTests.revised
    preview = fixtures.PlaygroundRebuildTests.preview
    confirm = fixtures.PlaygroundRebuildTests.confirm
    web = fixtures.PlaygroundRebuildTests.web
    auth = fixtures.PlaygroundRebuildTests.auth
    second_job = fixtures.PlaygroundRebuildTests.second_job
    test_failure_rolls_all_replacements_back = fixtures.PlaygroundRebuildTests.test_failure_after_new_job_creation_rolls_the_entire_request_back
    test_global_and_individual_rebuilds = fixtures.PlaygroundRebuildTests.test_individual_scope_and_global_rebuild_use_the_current_open_jobs

    def setUp(self):
        self.database_url = os.environ["DATLAEUFT_TEST_DATABASE_URL"]
        fixtures.PlaygroundRebuildTests.setUp(self)
        self.addCleanup(self.clear_database)

    def clear_database(self):
        db.session.remove()
        with db.engine.begin() as connection:
            connection.execute(text("SET FOREIGN_KEY_CHECKS=0"))
            try:
                db.metadata.drop_all(connection)
            finally:
                connection.execute(text("SET FOREIGN_KEY_CHECKS=1"))

    def concurrent_rebuilds(self, same_operation):
        old = self.generate()
        db.session.commit()
        fingerprint = rebuild_preview()["fingerprint"]
        actor_id, old_id = self.manager.id, old.id
        db.session.rollback()
        barrier = Barrier(2)
        operation = uuid4().hex

        def execute(operation_id):
            with self.app.app_context():
                try:
                    user = db.session.get(User, actor_id)
                    barrier.wait(timeout=15)
                    result = rebuild_open_playground_jobs(user, "Paralleltest", fingerprint, operation_id)
                    db.session.commit()
                    return result
                except ValueError as exc:
                    db.session.rollback()
                    if "zwischenzeitlich" not in str(exc):
                        raise
                    return {"stale": True}
                finally:
                    db.session.remove()

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(execute, operation), pool.submit(execute, operation if same_operation else uuid4().hex)]
            results = [future.result(timeout=30) for future in futures]
        self.assertEqual(SafetyInspectionJob.query.count(), 2)
        self.assertEqual(db.session.get(SafetyInspectionJob, old_id).status, "canceled")
        self.assertEqual(sum(bool(result.get("repeated")) for result in results), int(same_operation))
        self.assertEqual(sum(bool(result.get("stale")) for result in results), int(not same_operation))
        self.assertEqual(sum(result.get("created", 0) for result in results if not result.get("repeated")), 1)
        generate_playground_inspections(self.today)
        self.assertEqual(SafetyInspectionJob.query.count(), 2)

    def test_parallel_repeated_confirmation_creates_one_replacement(self):
        self.concurrent_rebuilds(same_operation=True)

    def test_parallel_independent_confirmations_reject_the_stale_preview(self):
        self.concurrent_rebuilds(same_operation=False)

    def test_offline_details_retry_reads_the_concurrently_updated_job(self):
        job = self.generate()
        db.session.commit()
        self.assertIsNone(job.overall_note)
        with db.engine.begin() as writer:
            writer.execute(
                text("UPDATE safety_inspection_job SET overall_note = :note WHERE id = :id"),
                {"note": "Parallel gespeichert", "id": job.id},
            )

        with self.assertLogs(self.app.logger, level="WARNING") as logs:
            response = self.client.post(
                "/api/safety-inspections/offline-details", json={"ids": [job.id]}, headers=self.auth()
            )
        self.assertEqual(response.status_code, 200, response.json)
        self.assertEqual(response.json["items"][0]["overall_note"], "Parallel gespeichert")
        self.assertIsNotNone(job.scope_locked_at)
        self.assertEqual([record.levelname for record in logs.records], ["WARNING"])
        self.assertIn("1020", logs.output[0])
