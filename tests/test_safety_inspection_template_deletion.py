import unittest

from lxml import html

import test_safety_inspection_times as fixtures

from app.extensions import db
from app.models import (
    AuditLog, SafetyInspectionJob, SafetyInspectionTemplate, SafetyInspectionTemplateItem,
    SafetyInspectionTemplateVersion, User,
)
from app.safety_inspection_reset import reset_unprocessed_safety_inspection_jobs
from app.safety_inspection_service import create_safety_inspection_revision, create_safety_inspection_template


class SafetyInspectionTemplateDeletionTests(unittest.TestCase):
    web_client = fixtures.SafetyInspectionTimeTests.web_client
    list_url = "/admin/safety-inspections/templates"

    def setUp(self):
        fixtures.SafetyInspectionTimeTests.setUp(self)
        self.manager = self.web_client(self.manager_id)
        self.delete_url = self.template_url + "/delete"
        with self.app.app_context():
            db.session.connection().exec_driver_sql("PRAGMA foreign_keys=ON")
            job = db.session.get(SafetyInspectionJob, self.job_id)
            job.results[0].state = "not_checked"
            job.template_version.template.used_for_jobs = True
            self.group_id = job.group_id
            db.session.commit()

    def assert_deletion_blocked(self, reason):
        for url in (self.list_url, self.template_url):
            page = html.fromstring(self.manager.get(url).text)
            self.assertFalse(page.xpath('//form[@action=$url]', url=self.delete_url))
            button, = page.xpath(
                '//button[@disabled and normalize-space()="Löschen" and @aria-describedby=$target]',
                target=f"deleteReason-{self.template_id}",
            )
            message = page.get_element_by_id(button.get("aria-describedby")).text_content()
            self.assertIn(reason, message)
        response = self.manager.post(self.delete_url, follow_redirects=True)
        page = html.fromstring(response.text)
        self.assertIn(reason, page.xpath('string(//div[contains(@class, "alert-danger")])'))
        with self.app.app_context():
            self.assertIsNotNone(db.session.get(SafetyInspectionTemplate, self.template_id))
            self.assertEqual(AuditLog.query.filter_by(action="safety_inspection.template_deleted").count(), 0)

    def test_reset_and_removing_the_last_group_allow_deletion_despite_prior_use(self):
        with self.app.app_context():
            job = db.session.get(SafetyInspectionJob, self.job_id)
            group = job.group
            group.active = False
            user = db.session.get(User, self.manager_id)
            self.assertEqual(reset_unprocessed_safety_inspection_jobs(group, user), 1)
            db.session.commit()
        self.assert_deletion_blocked("Prüfgruppe")
        self.assertEqual(self.manager.post(f"/admin/safety-inspections/groups/{self.group_id}/delete").status_code, 302)
        with self.app.app_context():
            self.assertTrue(db.session.get(SafetyInspectionTemplate, self.template_id).used_for_jobs)
        for url in (self.list_url, self.template_url):
            page = html.fromstring(self.manager.get(url).text)
            self.assertTrue(page.xpath('//form[@action=$url and @method="post"]', url=self.delete_url))
        self.assertEqual(self.manager.post(self.delete_url).status_code, 302)
        with self.app.app_context():
            self.assertIsNone(db.session.get(SafetyInspectionTemplate, self.template_id))
            self.assertEqual(SafetyInspectionTemplateVersion.query.count(), 0)
            self.assertEqual(SafetyInspectionTemplateItem.query.count(), 0)
            log = AuditLog.query.filter_by(action="safety_inspection.template_deleted").one()
            self.assertEqual(log.entity_id, str(self.template_id))

    def test_job_on_an_older_version_blocks_deletion_even_without_flag_or_results(self):
        with self.app.app_context():
            job = db.session.get(SafetyInspectionJob, self.job_id)
            user = db.session.get(User, self.manager_id)
            template = job.template_version.template
            template.used_for_jobs = False
            job.template_version.status = "archived"
            job.results.clear()
            job.status = "completed"
            create_safety_inspection_revision(template, user)
            replacement, version = create_safety_inspection_template("Ersatz", None, None, user)
            version.status = "published"
            job.group.template = replacement
            db.session.commit()
        self.assert_deletion_blocked("Prüfauftrag")
