from copy import deepcopy
import unittest
from uuid import uuid4

import test_playgrounds as playground_fixtures

from app.extensions import db
from app.models import AuditLog, Playground, SafetyInspectionJob, User, utc_now
from app.playground_geocoding import playground_coordinate_token


class PlaygroundMobileCoordinateTests(unittest.TestCase):
    def setUp(self):
        self.fixture = playground_fixtures.PlaygroundTests("runTest")
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.playground = self.fixture.playground
        self.playground.latitude, self.playground.longitude = 51.6, 7.5
        self.job = self.fixture.generate()
        db.session.commit()
        self.path = f"/api/safety-inspections/{self.job.id}/playground-coordinates"
        self.payload = {"latitude": 51.61, "longitude": 7.52, "coordinate_token": playground_coordinate_token(self.playground)}

    def update(self, payload=None, user=None):
        return self.fixture.client.patch(self.path, json=self.payload if payload is None else payload, headers=self.fixture.auth(user))

    def clone_job(self, **fields):
        values = {column.name: deepcopy(getattr(self.job, column.name)) for column in SafetyInspectionJob.__table__.columns if column.name not in {"id", "public_id"}}
        values.update(public_id=str(uuid4()), scope_key=uuid4().hex, **fields)
        item = SafetyInspectionJob(**values)
        db.session.add(item)
        db.session.flush()
        return item

    def test_device_position_updates_master_data_and_matching_open_jobs_with_audit(self):
        self.job.status = "in_progress"
        self.job.scope_locked_at = utc_now()
        self.job.results[0].state = "no_defect"
        other = self.clone_job(status="planned")
        completed = self.clone_job(status="completed")
        canceled = self.clone_job(status="canceled")
        old_site = self.clone_job(object_address="Frühere Adresse 9")
        different_position = self.clone_job(latitude=52, longitude=8)
        db.session.commit()
        original_scope, version = deepcopy(self.job.scope_data), self.job.scope_version
        response = self.update()
        self.assertEqual(response.status_code, 200, response.json)
        self.assertEqual(response.json["item"]["updated_job_ids"], [self.job.id, other.id])
        self.assertNotEqual(response.json["item"]["coordinate_token"], self.payload["coordinate_token"])
        self.assertEqual((self.playground.latitude, self.playground.longitude), (51.61, 7.52))
        for item in (self.job, other):
            self.assertEqual((item.latitude, item.longitude), (51.61, 7.52))
        for item in (completed, canceled, old_site):
            self.assertEqual((item.latitude, item.longitude), (51.6, 7.5))
        self.assertEqual((different_position.latitude, different_position.longitude), (52, 8))
        self.assertEqual(self.job.scope_data, original_scope)
        self.assertEqual(self.job.scope_version, version)
        self.assertEqual(self.job.results[0].state, "no_defect")
        event = AuditLog.query.filter_by(action="playground.coordinates_updated").one()
        self.assertEqual(event.actor_user_id, self.fixture.manager.id)
        self.assertEqual(event.metadata_json["source"], "ios")
        self.assertEqual(event.metadata_json["previous"], [51.6, 7.5])

    def test_assigned_inspector_can_save_without_management_permissions(self):
        inspector = User(email="inspector@example.invalid", display_name="Prüfer")
        db.session.add(inspector)
        db.session.flush()
        self.job.assigned_user_id = inspector.id
        db.session.commit()
        self.assertEqual(self.update(user=inspector).status_code, 200)

    def test_another_inspector_cannot_change_or_discover_coordinates(self):
        outsider = User(email="outsider@example.invalid", display_name="Anderer Prüfer")
        db.session.add(outsider)
        db.session.commit()
        self.assertEqual(self.update(user=outsider).status_code, 403)
        self.assertEqual((self.playground.latitude, self.playground.longitude), (51.6, 7.5))

    def test_stale_missing_and_forged_tokens_cannot_overwrite_a_newer_position(self):
        self.playground.latitude = 52
        db.session.commit()
        for token in (self.payload["coordinate_token"], "invalid", None, ""):
            with self.subTest(token=token):
                response = self.update(dict(self.payload, coordinate_token=token))
                self.assertEqual(response.status_code, 409)
                self.assertEqual((self.playground.latitude, self.playground.longitude), (52, 7.5))
        self.assertEqual(AuditLog.query.filter_by(action="playground.coordinates_updated").count(), 0)

    def test_invalid_coordinate_pairs_are_rejected_without_writing(self):
        for latitude, longitude in ((None, 7), (51, None), (True, 7), ("51", 7), (91, 7), (51, -181), (float("nan"), 7), (51, float("inf")), (10**400, 7)):
            with self.subTest(latitude=latitude, longitude=longitude):
                self.assertEqual(self.update(dict(self.payload, latitude=latitude, longitude=longitude)).status_code, 400)
                self.assertEqual((self.playground.latitude, self.playground.longitude), (51.6, 7.5))
        self.assertEqual(self.update([]).status_code, 400)

    def test_terminal_jobs_inactive_playgrounds_and_other_object_types_are_rejected(self):
        self.job.status = "completed"
        db.session.commit()
        self.assertEqual(self.update().status_code, 409)
        self.job.status = "planned"
        self.playground.active = False
        db.session.commit()
        self.assertEqual(self.update().status_code, 409)
        self.playground.active = True
        self.job.object_level = "building"
        db.session.commit()
        self.assertEqual(self.update().status_code, 400)
        self.assertEqual(self.playground.latitude, 51.6)

    def test_list_detail_and_offline_details_supply_the_same_conflict_token(self):
        headers = self.fixture.auth()
        detail = self.fixture.client.get(f"/api/safety-inspections/{self.job.id}", headers=headers)
        offline = self.fixture.client.post("/api/safety-inspections/offline-details", json={"ids": [self.job.id]}, headers=headers)
        listing = self.fixture.client.get("/api/safety-inspections", headers=headers)
        for response, key in ((listing, "items"), (detail, "item"), (offline, "items")):
            self.assertEqual(response.status_code, 200, response.json)
            item = response.json[key][0] if key == "items" else response.json[key]
            self.assertEqual(item["playground"]["coordinate_token"], self.payload["coordinate_token"])

    def test_a_token_from_another_playground_and_unauthenticated_writes_are_rejected(self):
        other = Playground(name="Anderer Platz", economic_unit_erp_id=self.playground.economic_unit_erp_id, created_by_user_id=self.fixture.manager.id, latitude=51.6, longitude=7.5)
        db.session.add(other)
        db.session.commit()
        self.assertEqual(self.update(dict(self.payload, coordinate_token=playground_coordinate_token(other))).status_code, 409)
        self.assertEqual(self.fixture.client.patch(self.path, json=self.payload).status_code, 401)
