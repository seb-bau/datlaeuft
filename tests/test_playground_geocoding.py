from copy import deepcopy
from unittest.mock import patch
import unittest
from uuid import uuid4
import re

from flask import Flask
import requests
import test_playgrounds as playground_fixtures

from app.extensions import db
from app.geocoding import geocode_address
from app.models import AuditLog, Playground, SafetyInspectionJob, WowiBuilding, utc_now
from app.settings import SettingKeys


class PlaygroundGeocodingTests(unittest.TestCase):
    def setUp(self):
        self.fixture = playground_fixtures.PlaygroundTests("runTest")
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.playground = self.fixture.playground
        self.client = self.fixture.web()
        self.path = f"/admin/safety-inspections/playgrounds/{self.playground.id}/coordinates"

    def post(self, revision=None):
        return self.client.post(self.path, data={"revision": revision or self.playground.revision})

    def building(self, **fields):
        item = WowiBuilding(erp_id=99, economic_unit_erp_id=self.fixture.unit.erp_id, active=True, address="Musterweg 1, 12345 Musterstadt", **fields)
        db.session.add(item)
        self.playground.building_erp_id = item.erp_id
        db.session.commit()
        return item

    def clone_job(self, job, **fields):
        values = {column.name: deepcopy(getattr(job, column.name)) for column in SafetyInspectionJob.__table__.columns if column.name not in {"id", "public_id"}}
        values.update(public_id=str(uuid4()), scope_key=uuid4().hex, **fields)
        item = SafetyInspectionJob(**values)
        db.session.add(item)
        db.session.flush()
        return item

    def test_address_lookup_fills_matching_open_jobs_without_changing_their_scope_or_results(self):
        self.playground.address = "Musterweg 1, 12345 Musterstadt"
        job = self.fixture.generate()
        job.status = "in_progress"
        job.scope_locked_at = utc_now()
        job.results[0].state = "no_defect"
        completed = self.clone_job(job, status="completed")
        canceled = self.clone_job(job, status="canceled")
        old_site = self.clone_job(job, object_address="Frühere Adresse 9")
        located = self.clone_job(job, latitude=52, longitude=8)
        db.session.commit()
        original_scope, version = deepcopy(job.scope_data), job.scope_version
        expected_revision = self.playground.revision
        with patch("app.playground_geocoding.geocoding_is_available", return_value=True), patch("app.playground_geocoding.geocode_address", return_value=(51.61, 7.52)) as lookup:
            response = self.post()
            self.assertEqual(response.status_code, 200, response.json)
            self.assertEqual(response.json["status"], "updated")
            lookup.assert_called_once_with(self.playground.address, require_precise=True)
            repeated = self.post(expected_revision)
            self.assertEqual(repeated.json["status"], "skipped")
            self.assertEqual(lookup.call_count, 1)
        self.assertEqual((self.playground.latitude, self.playground.longitude), (51.61, 7.52))
        self.assertEqual(self.playground.revision, expected_revision)
        self.assertEqual(self.playground.site_revision, 1)
        self.assertEqual((job.latitude, job.longitude), (51.61, 7.52))
        self.assertEqual(job.scope_data, original_scope)
        self.assertEqual(job.scope_version, version)
        self.assertIsNotNone(job.scope_locked_at)
        self.assertEqual(job.results[0].state, "no_defect")
        for item in (completed, canceled, old_site):
            self.assertEqual((item.latitude, item.longitude), (None, None))
        self.assertEqual((located.latitude, located.longitude), (52, 8))
        event = AuditLog.query.filter_by(action="playground.coordinates_filled").one()
        self.assertEqual(event.actor_user_id, self.fixture.manager.id)
        self.assertEqual(event.metadata_json["updated_job_ids"], [job.id])
        self.assertEqual(event.metadata_json["source"], "geoapify")

    def test_building_coordinates_are_reused_without_an_external_service(self):
        self.building(latitude=51.6, longitude=7.5)
        with patch("app.playground_geocoding.geocoding_is_available", return_value=False), patch("app.playground_geocoding.geocode_address") as lookup:
            response = self.post()
            self.assertEqual(response.json["source"], "building")
            lookup.assert_not_called()
        self.assertEqual((self.playground.latitude, self.playground.longitude), (51.6, 7.5))

    def test_a_different_playground_address_takes_precedence_over_the_building(self):
        self.building(latitude=51.6, longitude=7.5)
        self.playground.address = "Anderer Weg 2, 12345 Musterstadt"
        db.session.commit()
        with patch("app.playground_geocoding.geocoding_is_available", return_value=True), patch("app.playground_geocoding.geocode_address", return_value=(51.7, 7.6)) as lookup:
            self.assertEqual(self.post().json["status"], "updated")
            lookup.assert_called_once_with("Anderer Weg 2, 12345 Musterstadt", require_precise=True)

    def test_missing_building_coordinates_use_its_address_when_the_playground_has_none(self):
        building = self.building()
        with patch("app.playground_geocoding.geocoding_is_available", return_value=True), patch("app.playground_geocoding.geocode_address", return_value=(51.6, 7.5)) as lookup:
            self.assertEqual(self.post().json["status"], "updated")
            lookup.assert_called_once_with(building.address, require_precise=True)

    def test_missing_partial_and_unresolved_positions_do_not_overwrite_data(self):
        with patch("app.playground_geocoding.geocoding_is_available", return_value=True), patch("app.playground_geocoding.geocode_address", return_value=(None, None)) as lookup:
            self.assertEqual(self.post().json["status"], "unresolved")
            lookup.assert_not_called()
            self.playground.address = "Musterweg 1, 12345 Musterstadt"
            db.session.commit()
            self.assertEqual(self.post().json["status"], "unresolved")
            self.assertEqual((self.playground.latitude, self.playground.longitude), (None, None))
            self.playground.latitude = 51.6
            db.session.commit()
            self.assertEqual(self.post().json["status"], "skipped")
            self.assertEqual((self.playground.latitude, self.playground.longitude), (51.6, None))
            self.assertEqual(lookup.call_count, 1)
        self.assertEqual(AuditLog.query.filter_by(action="playground.coordinates_filled").count(), 0)

    def test_concurrent_manual_coordinates_or_address_changes_win_over_the_lookup(self):
        self.playground.address = "Musterweg 1, 12345 Musterstadt"
        db.session.commit()
        playground_id = self.playground.id
        def lookup(address, **kwargs):
            self.assertFalse(db.session().in_transaction())
            item = db.session.get(Playground, playground_id)
            item.latitude, item.longitude = 52.1, 8.1
            db.session.commit()
            return 51.6, 7.5
        with patch("app.playground_geocoding.geocoding_is_available", return_value=True), patch("app.playground_geocoding.geocode_address", side_effect=lookup):
            self.assertEqual(self.post().json["status"], "skipped")
        self.assertEqual((self.playground.latitude, self.playground.longitude), (52.1, 8.1))
        self.playground.latitude = self.playground.longitude = None
        db.session.commit()
        def changed_address(address, **kwargs):
            item = db.session.get(Playground, playground_id)
            item.address = "Neuer Weg 9"
            item.revision += 1
            db.session.commit()
            return 51.6, 7.5
        with patch("app.playground_geocoding.geocoding_is_available", return_value=True), patch("app.playground_geocoding.geocode_address", side_effect=changed_address):
            self.assertEqual(self.post().json["status"], "skipped")
        self.assertEqual((self.playground.latitude, self.playground.longitude), (None, None))

    def test_provider_errors_are_reported_without_exposing_credentials_and_remain_retryable(self):
        self.playground.address = "Musterweg 1, 12345 Musterstadt"
        db.session.commit()
        with patch("app.playground_geocoding.geocoding_is_available", return_value=True), patch("app.playground_geocoding.geocode_address", side_effect=requests.HTTPError("https://example.invalid/?apiKey=secret-key")):
            response = self.post()
        self.assertEqual(response.status_code, 503)
        self.assertNotIn("secret-key", response.get_data(as_text=True))
        self.assertIsNone(self.playground.latitude)

    def test_the_page_lists_only_missing_coordinates_and_requires_management_permissions(self):
        complete = Playground(name="Bereits verorteter Platz", economic_unit_erp_id=self.fixture.unit.erp_id, created_by_user_id=self.fixture.manager.id, latitude=51.6, longitude=7.5)
        db.session.add(complete)
        db.session.commit()
        path = "/admin/safety-inspections/playgrounds/coordinates"
        page = self.client.get(path)
        self.assertEqual(page.status_code, 200)
        self.assertIn(self.playground.name, page.get_data(as_text=True))
        self.assertNotIn(complete.name, page.get_data(as_text=True))
        reader = self.fixture.web(self.fixture.reader)
        self.assertEqual(reader.get(path).status_code, 403)
        self.assertEqual(reader.post(self.path, data={"revision": self.playground.revision}).status_code, 403)

    def test_manual_gps_corrections_update_matching_open_jobs_without_changing_scope(self):
        self.playground.latitude, self.playground.longitude = 51.6, 7.5
        job = self.fixture.generate()
        job.scope_locked_at = utc_now()
        db.session.commit()
        scope_version = job.scope_version
        playground_revision = self.playground.revision
        response = self.client.post(f"/admin/safety-inspections/playgrounds/{self.playground.id}/edit", data={
            "revision": self.playground.revision, "name": self.playground.name,
            "economic_unit_erp_id": self.playground.economic_unit_erp_id,
            "latitude": "51.7", "longitude": "7.6", "active": "on",
        })
        self.assertEqual(response.status_code, 302)
        self.assertEqual((job.latitude, job.longitude), (51.7, 7.6))
        self.assertEqual(self.playground.revision, playground_revision)
        self.assertEqual(job.scope_version, scope_version)
        self.assertIsNotNone(job.scope_locked_at)
        self.assertEqual(AuditLog.query.filter_by(action="playground.coordinates_updated").count(), 1)

    def test_an_older_edit_form_cannot_clear_coordinates_filled_in_the_meantime(self):
        path = f"/admin/safety-inspections/playgrounds/{self.playground.id}/edit"
        page = self.client.get(path).get_data(as_text=True)
        token = re.search(r'name="coordinate_token" value="([^"]+)"', page).group(1)
        self.playground.latitude, self.playground.longitude = 51.6, 7.5
        db.session.commit()
        data = {
            "revision": self.playground.revision, "coordinate_token": token,
            "name": self.playground.name, "economic_unit_erp_id": self.playground.economic_unit_erp_id,
            "latitude": "", "longitude": "", "active": "on",
        }
        for attempt in range(2):
            response = self.client.post(path, data=data)
            self.assertIn("GPS-Koordinaten wurden zwischenzeitlich geändert".encode(), response.data)
            self.assertEqual((self.playground.latitude, self.playground.longitude), (51.6, 7.5))


class GeoapifyPrecisionTests(unittest.TestCase):
    def test_only_confident_building_or_amenity_results_are_accepted_for_playgrounds(self):
        app = Flask(__name__)
        values = {SettingKeys.GEOAPIFY_API_KEY.key: "test-key", SettingKeys.GEOCODING_ENABLED.key: True, SettingKeys.GEOCODING_REQUEST_INTERVAL_SECONDS.key: 0}
        for kind, confidence, latitude, longitude, accepted in (
            ("building", 0.99, 51.6, 7.5, True), ("amenity", 0.95, 51.6, 7.5, True),
            ("building", 0.5, 51.6, 7.5, False), ("street", 1, 51.6, 7.5, False),
            ("city", 1, 51.6, 7.5, False), ("building", 1, float("nan"), 7.5, False),
            ("building", 1, 51.6, float("inf"), False), ("building", 1, 100, 7.5, False),
        ):
            with self.subTest(kind=kind, confidence=confidence, latitude=latitude), app.app_context(), patch("app.geocoding.settings.get", side_effect=lambda definition: values[definition.key]), patch("app.geocoding.requests.get") as request:
                request.return_value.json.return_value = {"results": [{"lat": latitude, "lon": longitude, "result_type": kind, "rank": {"confidence": confidence}}]}
                self.assertEqual(geocode_address("Musterweg 1", require_precise=True), (51.6, 7.5) if accepted else (None, None))
        with app.app_context(), patch("app.geocoding.settings.get", side_effect=lambda definition: values[definition.key]), patch("app.geocoding.requests.get") as request:
            request.return_value.json.return_value = {"results": [{"lat": 51.6, "lon": 7.5, "result_type": "street"}]}
            self.assertEqual(geocode_address("Musterweg 1"), (51.6, 7.5))
