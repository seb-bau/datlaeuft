import re
import unittest
from copy import deepcopy
from unittest.mock import patch

import test_playgrounds as fixtures
from sqlalchemy.exc import OperationalError

from app.extensions import db
from app.models import (
    AuditLog,
    Playground,
    PlaygroundEquipmentProfile,
    SafetyInspectionGroup,
    SafetyInspectionJob,
    SafetyInspectionPhoto,
    SafetyInspectionTemplateItem,
    SafetyInspectionTemplateVersion,
    utc_now,
)
from app.playground_service import (
    generate_playground_inspections,
    record_playground_change,
)


class PlaygroundRebuildTests(unittest.TestCase):
    setUp = fixtures.PlaygroundTests.setUp
    component = fixtures.PlaygroundTests.component
    equipment = fixtures.PlaygroundTests.equipment
    generate = fixtures.PlaygroundTests.generate
    auth = fixtures.PlaygroundTests.auth
    web = fixtures.PlaygroundTests.web

    def second_job(self):
        playground = Playground(name="Weiterer Testplatz", economic_unit_erp_id=self.unit.erp_id, created_by_user_id=self.manager.id)
        group = SafetyInspectionGroup(
            name="Weiterer Testplan", playground=playground, inspection_kind="visual",
            object_level="playground", template=self.base, schedule=self.group.schedule,
            fallback_user=self.manager, created_by=self.manager, first_period_start=self.today,
        )
        db.session.add(group)
        db.session.flush()
        stats = generate_playground_inspections(self.today)
        self.assertEqual(stats["errors"], 0)
        db.session.commit()
        return SafetyInspectionJob.query.filter_by(group_id=group.id).one()

    def revised(self, template, title):
        previous = max(template.versions, key=lambda value: value.version_number)
        version = SafetyInspectionTemplateVersion(
            template=template,
            version_number=max(item.version_number for item in template.versions) + 1,
            status="published", created_by=self.manager,
        )
        db.session.add(version)
        for position, item in enumerate(previous.items):
            version.items.append(SafetyInspectionTemplateItem(title=item.title, position_index=position))
        version.items.append(SafetyInspectionTemplateItem(title=title, position_index=len(version.items)))
        db.session.add(version)
        db.session.commit()
        return version

    def preview(self, playground_id=None, client=None):
        client = client or self.web()
        path = "/admin/safety-inspections/playgrounds/"
        if playground_id is not None:
            path += f"{playground_id}/"
        path += "rebuild"
        response = client.get(path)
        self.assertEqual(response.status_code, 200, response.data)
        token = re.search(r'name="preview_token" value="([^"]+)"', response.get_data(as_text=True))
        return client, path, token.group(1) if token else None, response

    def confirm(self, client, path, token, **fields):
        return client.post(path, data={
            "preview_token": token, "reason": "Prüfvorgaben aktualisiert", "confirmed": "yes", **fields,
        })

    def test_button_replaces_all_open_jobs_with_latest_site_and_device_checks(self):
        first, second = self.equipment("A"), self.equipment("B")
        old = self.generate()
        dates = old.due_from, old.due_to, old.period_start, old.period_end
        old_titles = [item.item_title for item in old.results]
        self.revised(self.base, "Neuer Platzpunkt")
        self.revised(self.device, "Neuer Gerätepunkt")
        client, path, token, preview = self.preview()
        self.assertIn(b"6 Pr", preview.data)
        self.assertEqual(old.status, "planned")
        response = self.confirm(client, path, token)
        self.assertEqual(response.status_code, 302)
        replacement = db.session.get(SafetyInspectionJob, old.replacement_job_id)
        self.assertIsNotNone(replacement)
        self.assertEqual(old.status, "canceled")
        self.assertEqual([item.item_title for item in old.results], old_titles)
        self.assertEqual(len(replacement.results), 6)
        self.assertEqual((replacement.due_from, replacement.due_to, replacement.period_start, replacement.period_end), dates)
        self.assertEqual({item.equipment_id for item in replacement.results}, {None, first.id, second.id})
        self.assertTrue(all(item.state == "not_checked" for item in replacement.results))
        generate_playground_inspections(self.today)
        self.assertEqual(SafetyInspectionJob.query.count(), 2)

    def test_started_and_prepared_jobs_keep_results_and_photos_on_the_old_job(self):
        self.equipment("A")
        old = self.generate()
        old.scope_locked_at = utc_now()
        old.status, old.started_at = "in_progress", utc_now()
        result = old.results[0]
        result.state, result.note, result.checked_at = "defect_info", "Bereits erfasster Befund", utc_now()
        photo = SafetyInspectionPhoto(
            result=result, uploaded_by_user_id=self.manager.id,
            original_filename="Nachweis.jpg", storage_name="test-original.jpg",
            thumbnail_storage_name="test-thumbnail.jpg", size_bytes=123, content_sha256="0" * 64,
        )
        db.session.add(photo)
        db.session.commit()
        snapshot = deepcopy(old.scope_data)
        client, path, token, _ = self.preview()
        self.assertEqual(self.confirm(client, path, token).status_code, 302)
        replacement = old.replacement_job
        self.assertEqual(old.scope_data, snapshot)
        self.assertEqual(result.note, "Bereits erfasster Befund")
        self.assertEqual(result.photos[0].id, photo.id)
        self.assertTrue(all(not item.photos and item.checked_at is None for item in replacement.results))
        response = self.client.post(
            f"/api/safety-inspections/{old.id}/complete",
            headers=self.auth(), json={"scope_version": 1},
        )
        self.assertGreaterEqual(response.status_code, 400)
        self.assertEqual(old.status, "canceled")
        self.assertEqual(result.note, "Bereits erfasster Befund")
        payload = self.client.get(f"/api/safety-inspections/{old.id}", headers=self.auth()).json["item"]
        self.assertEqual(payload["playground"]["replacement_job_id"], replacement.id)

    def test_completed_job_and_protocol_stay_unchanged_while_open_supplement_is_replaced(self):
        self.equipment("A")
        old = self.generate()
        for result in old.results:
            result.state = "no_defect"
        db.session.commit()
        response = self.client.post(
            f"/api/safety-inspections/{old.id}/complete", headers=self.auth(), json={"scope_version": 1},
        )
        self.assertEqual(response.status_code, 200, response.json)
        scope, digest = deepcopy(old.scope_data), old.protocols[0].document_sha256
        added = self.equipment("B")
        record_playground_change(self.playground, self.manager, "Neues Testgerät", added)
        db.session.commit()
        supplement = old.supplements[0]
        self.revised(self.device, "Weiterer Prüfpunkt")
        client, path, token, _ = self.preview()
        self.assertEqual(self.confirm(client, path, token).status_code, 302)
        self.assertEqual(old.status, "completed")
        self.assertIsNone(old.replacement_job_id)
        self.assertEqual(old.scope_data, scope)
        self.assertEqual(old.protocols[0].document_sha256, digest)
        self.assertEqual(supplement.status, "canceled")
        self.assertEqual(supplement.replacement_job.parent_job_id, old.id)
        self.assertIn("Weiterer Prüfpunkt", [item.item_title for item in supplement.replacement_job.results])
        before = SafetyInspectionJob.query.count()
        generate_playground_inspections(self.today)
        self.assertEqual(SafetyInspectionJob.query.count(), before)

    def test_repeated_confirmation_is_idempotent_and_later_rebuilds_form_a_chain(self):
        old = self.generate()
        client, path, token, _ = self.preview()
        self.assertEqual(self.confirm(client, path, token).status_code, 302)
        first = old.replacement_job
        self.assertEqual(self.confirm(client, path, token).status_code, 302)
        self.assertEqual(SafetyInspectionJob.query.count(), 2)
        client, path, token, _ = self.preview(client=client)
        self.assertEqual(self.confirm(client, path, token).status_code, 302)
        current = first.replacement_job
        self.assertIsNotNone(current)
        generate_playground_inspections(self.today)
        self.assertEqual(SafetyInspectionJob.query.count(), 3)
        self.assertEqual(current.status, "planned")
        added = self.equipment("Neu")
        record_playground_change(self.playground, self.manager, "Nach Neuerstellung ergänzt", added)
        self.assertEqual(len(current.results), 2)
        self.assertEqual(len(old.results), 1)

    def test_template_change_after_preview_requires_a_fresh_confirmation(self):
        old = self.generate()
        client, path, token, _ = self.preview()
        self.revised(self.base, "Nach Vorschau geändert")
        response = self.confirm(client, path, token)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(old.status, "planned")
        self.assertEqual(SafetyInspectionJob.query.count(), 1)

    def test_result_change_after_preview_requires_a_fresh_confirmation(self):
        old = self.generate()
        client, path, token, _ = self.preview()
        old.results[0].note = "Nach Vorschau gespeichert"
        old.results[0].version += 1
        db.session.commit()
        response = self.confirm(client, path, token)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(old.results[0].note, "Nach Vorschau gespeichert")
        self.assertEqual(old.status, "planned")

    def test_failed_preflight_keeps_all_open_jobs(self):
        self.equipment("A")
        old = self.generate()
        client, path, token, _ = self.preview()
        PlaygroundEquipmentProfile.query.delete()
        db.session.commit()
        response = self.confirm(client, path, token)
        self.assertEqual(response.status_code, 409)
        self.assertIsNone(old.replacement_job_id)
        self.assertEqual(old.status, "planned")
        self.assertEqual(SafetyInspectionJob.query.count(), 1)

    def test_failure_after_new_job_creation_rolls_the_entire_request_back(self):
        old = self.generate()
        other = self.second_job()
        client, path, token, _ = self.preview()
        from app.playground_rebuild import create_playground_job
        calls = 0

        def fail_after_creation(*args, **kwargs):
            nonlocal calls
            calls += 1
            result = create_playground_job(*args, **kwargs)
            if calls == 2:
                raise ValueError("Testfehler nach Auftragserstellung")
            return result

        with patch("app.playground_rebuild.create_playground_job", side_effect=fail_after_creation):
            response = self.confirm(client, path, token)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(SafetyInspectionJob.query.count(), 2)
        self.assertEqual(db.session.get(SafetyInspectionJob, old.id).status, "planned")
        self.assertEqual(db.session.get(SafetyInspectionJob, other.id).status, "planned")

    def test_individual_scope_and_global_rebuild_use_the_current_open_jobs(self):
        first = self.generate()
        second = self.second_job()
        client, path, token, _ = self.preview(self.playground.id)
        self.assertEqual(self.confirm(client, path, token).status_code, 302)
        self.assertEqual(first.status, "canceled")
        self.assertEqual(second.status, "planned")
        self.revised(self.base, "Zentral ergänzter Prüfpunkt")
        client, path, token, _ = self.preview(client=client)
        self.assertEqual(self.confirm(client, path, token).status_code, 302)
        self.assertEqual(first.replacement_job.replacement_job.status, "planned")
        self.assertEqual(second.replacement_job.status, "planned")
        for current in (first.replacement_job.replacement_job, second.replacement_job):
            self.assertIn("Zentral ergänzter Prüfpunkt", [result.item_title for result in current.results])

    def test_temporary_database_conflict_retries_after_rolling_back_the_attempt(self):
        old = self.generate()
        db.session.commit()
        client, path, token, _ = self.preview()
        from app.playground_rebuild import create_playground_job
        calls = 0

        def conflict_after_creation(*args, **kwargs):
            nonlocal calls
            calls += 1
            result = create_playground_job(*args, **kwargs)
            if calls == 1:
                raise OperationalError("rebuild", {}, Exception(1020, "Testkonflikt"))
            return result

        with patch("app.playground_rebuild.create_playground_job", side_effect=conflict_after_creation):
            response = self.confirm(client, path, token)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(calls, 2)
        self.assertEqual(SafetyInspectionJob.query.count(), 2)
        self.assertEqual(old.status, "canceled")
        self.assertEqual(old.replacement_job.status, "planned")
        self.assertEqual(AuditLog.query.filter_by(entity_type="playground_rebuild").count(), 1)

    def test_inactive_plan_is_canceled_without_creating_a_new_job(self):
        old = self.generate()
        self.group.active = False
        db.session.commit()
        client, path, token, preview = self.preview()
        self.assertIn(b"Abbruch ohne neuen Auftrag", preview.data)
        self.assertEqual(self.confirm(client, path, token).status_code, 302)
        self.assertEqual(old.status, "canceled")
        self.assertIsNone(old.replacement_job_id)
        self.assertEqual(SafetyInspectionJob.query.count(), 1)
        self.assertEqual(self.confirm(client, path, token).status_code, 302)
        self.assertEqual(AuditLog.query.filter_by(entity_type="playground_rebuild").count(), 1)

    def test_permission_and_explicit_confirmation_are_required(self):
        old = self.generate()
        reader = self.web(self.reader)
        path = "/admin/safety-inspections/playgrounds/rebuild"
        self.assertEqual(reader.get(path).status_code, 403)
        self.assertEqual(reader.post(path).status_code, 403)
        client, path, token, _ = self.preview()
        self.assertEqual(self.confirm(client, path, token, confirmed="").status_code, 409)
        self.assertEqual(old.status, "planned")
        self.assertEqual(self.confirm(client, path, token, reason="").status_code, 409)
        self.app.config["WTF_CSRF_ENABLED"] = True
        self.assertEqual(self.confirm(client, path, token).status_code, 400)

    def test_scope_and_signed_preview_cannot_be_changed(self):
        old = self.generate()
        client, path, token, _ = self.preview()
        individual = f"/admin/safety-inspections/playgrounds/{self.playground.id}/rebuild"
        self.assertEqual(self.confirm(client, individual, token).status_code, 409)
        self.assertEqual(self.confirm(client, path, token + "bad").status_code, 409)
        self.assertEqual(old.status, "planned")

    def test_expired_and_completed_jobs_are_not_selected(self):
        old = self.generate()
        old.status = "missed"
        old.missed_at = utc_now()
        db.session.commit()
        _, _, token, response = self.preview()
        self.assertIsNone(token)
        self.assertIn("keine offenen".encode(), response.data)
        self.assertEqual(old.status, "missed")
