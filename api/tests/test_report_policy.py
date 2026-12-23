"""Citizens edit and withdraw their own reports until the review starts, and nothing is ever deleted.

The API scenarios run in version 1 and in version 2.
"""
from unittest.mock import patch

from django.urls import reverse
from rest_framework.test import APIClient

from audit.models import AuditLog
from core import test_admin
from reports.models import Report, ReportHistory

from .base import ApiTestBase

LOCKED = ["under_review", "assigned", "in_progress", "resolved", "rejected", "withdrawn"]
VERSIONS = ["v1", "v2"]


class PolicyBase(ApiTestBase):
    def set_status(self, status):
        Report.objects.filter(pk=self.report.pk).update(status=status)

    def saved(self):
        return Report.objects.get(pk=self.report.pk)

    def audit(self, action):
        return AuditLog.objects.filter(action=action, entity_type="report", entity_id=self.report.pk)


class ApiPolicyTests(PolicyBase):
    def url(self, version, report=None):
        return f"/api/{version}/reports/{(report or self.report).pk}/"

    def attempts(self, version):
        """Every way to change a report."""
        url, tags = self.url(version), f"{self.url(version)}tags/"
        return {
            "patch": self.client.patch(url, {"description": "Changed"}), "put": self.client.put(url, self.report_data()),
            "delete": self.client.delete(url), "add tag": self.client.post(tags, {"tags": ["Flooding"]}),
            "set tags": self.client.put(tags, {"tags": ["Flooding"]}), "clear tags": self.client.delete(tags),
        }

    def assert_untouched(self, status="submitted"):
        report = self.saved()
        self.assertEqual((report.description, report.severity, report.status, report.tags.count()), ("Pothole", "minor", status, 0))
        self.assertFalse(self.audit("report_edited").exists() or self.audit("report_withdrawn").exists())

    def test_edit_records_who_what_and_when(self):
        self.as_user(self.aline)
        for version in VERSIONS:
            with self.subTest(version):
                before = self.saved().description
                response = self.client.patch(self.url(version), {"description": f"Edited in {version}", "severity": self.saved().severity})
                self.assertEqual(response.status_code, 200)
                entry = self.audit("report_edited").first()
                self.assertEqual(entry.actor, self.aline)
                self.assertIsNotNone(entry.created_at)
                self.assertEqual(entry.ip_address, "127.0.0.1")
                self.assertEqual((entry.old_value, entry.new_value), ({"description": before}, {"description": f"Edited in {version}"}))

    def test_replacing_and_tagging_are_recorded(self):
        self.as_user(self.aline)
        self.client.put(self.url("v1"), self.report_data(latitude="-1.95", longitude="30.1", district=self.huye.pk))
        entry = self.audit("report_edited").get()
        self.assertEqual(entry.new_value, {"district": "Huye", "latitude": "-1.950000", "longitude": "30.100000", "severity": "critical", "description": "Bridge is broken"})
        self.client.put(f"{self.url('v1')}tags/", {"tags": ["Flooding"]})
        latest = self.audit("report_edited").first()
        self.assertEqual((latest.old_value, latest.new_value), ({"tags": []}, {"tags": ["Flooding"]}))

    def test_saving_without_changes_or_with_errors_is_not_recorded(self):
        self.as_user(self.aline)
        self.assertEqual(self.client.patch(self.url("v1"), {"description": "Pothole"}).status_code, 200)
        self.assertEqual(self.client.patch(self.url("v1"), {"severity": "huge"}).status_code, 400)
        self.assert_untouched()

    def test_delete_withdraws_and_keeps_the_record(self):
        self.as_user(self.aline)
        for version in VERSIONS:
            with self.subTest(version):
                report = self.new_report(self.aline, photo="reports/kept.png")
                report.tags.add(self.flooding)
                total = Report.objects.count()
                self.assertEqual(self.client.delete(self.url(version, report)).status_code, 204)
                self.assertEqual(Report.objects.count(), total)
                report.refresh_from_db()
                self.assertEqual((report.status, report.photo.name, report.tags.count()), ("withdrawn", "reports/kept.png", 1))
                self.assertEqual(self.client.get(self.url(version, report)).data["status"], "withdrawn")
                entry = AuditLog.objects.get(action="report_withdrawn", entity_id=report.pk)
                self.assertEqual((entry.actor, entry.old_value, entry.new_value), (self.aline, {"status": "submitted"}, {"status": "withdrawn"}))
                step = ReportHistory.objects.get(report=report)
                self.assertEqual((step.actor, step.from_status, step.to_status), (self.aline, "submitted", "withdrawn"))

    def test_nothing_changes_once_the_review_started(self):
        self.as_user(self.aline)
        for version in VERSIONS:
            for status in LOCKED:
                self.set_status(status)
                for name, response in self.attempts(version).items():
                    self.assertEqual(response.status_code, 403, (version, status, name))
                    self.assertIn("withdrawn" if status == "withdrawn" else "already being handled", response.data["detail"])
                self.assert_untouched(status)

    def test_nobody_else_can_change_it(self):
        for version in VERSIONS:
            for user, code in ((None, 401), (self.bosco, 404), (self.engineer, 403), (self.pac, 403), (self.minister, 403), (self.admin, 403)):
                self.client.credentials()
                if user:
                    self.as_user(user)
                for name, response in self.attempts(version).items():
                    self.assertEqual(response.status_code, code, (version, user, name))
        self.assert_untouched()

    def test_status_cannot_be_set_by_editing(self):
        self.as_user(self.aline)
        self.client.patch(self.url("v1"), {"status": "withdrawn"})
        self.assertEqual(self.saved().status, "submitted")

    def test_review_that_starts_during_the_request_wins(self):
        """The first check still sees the old status, so the check on the locked row must refuse."""
        self.as_user(self.aline)
        self.set_status("under_review")
        with patch("api.permissions.why_locked", return_value=""):
            for name, response in self.attempts("v1").items():
                self.assertEqual(response.status_code, 403, name)
        self.assert_untouched("under_review")

    def test_staff_cannot_act_on_a_withdrawn_report(self):
        self.set_status("withdrawn")
        self.as_user(self.engineer)
        for action in ({"action": "review"}, {"action": "reject", "note": "No"}, {"action": "assign", "company": self.company.pk}, {"action": "resolve"}):
            self.assertEqual(self.client.post(f"{self.url('v1')}decision/", action).status_code, 400)
        self.assertEqual(self.client.get("/api/v1/reports/?status=withdrawn").data["count"], 1)

    def test_the_model_refuses_deletion(self):
        with self.assertRaises(ValueError):
            self.report.delete()

    def test_documentation_describes_the_withdrawal(self):
        for url, version in (("/api/schema/", "v1"), ("/api/schema/v2/", "v2")):
            operation = self.client.get(url, HTTP_ACCEPT="application/json").json()["paths"][f"/api/{version}/reports/{{id}}/"]["delete"]
            self.assertEqual(operation["summary"], "Withdraw a report")
            self.assertIn("never deleted", operation["description"])
            self.assertIn("403", operation["responses"])


class WebsitePolicyTests(PolicyBase):
    def setUp(self):
        super().setUp()
        self.edit_url, self.detail_url = reverse("report_edit", args=[self.report.pk]), reverse("report_detail", args=[self.report.pk])
        self.sign_in(self.aline)

    def sign_in(self, user):
        self.client = APIClient()
        self.client.force_login(user, backend="accounts.backends.CitizenPhoneBackend")

    def save(self, **extra):
        return self.client.post(self.edit_url, self.report_data(description="Edited on the website", tags=[self.flooding.pk], **extra), format="multipart", follow=True)

    def test_edit_page_shows_and_saves_the_report(self):
        self.assertContains(self.client.get(self.edit_url), "Pothole")
        self.assertContains(self.save(), "Your changes were saved.")
        report = self.saved()
        self.assertEqual((report.description, report.submitted_by, report.status, report.tags.count()), ("Edited on the website", self.aline, "submitted", 1))
        entry = self.audit("report_edited").get()
        self.assertEqual(entry.actor, self.aline)
        self.assertEqual(entry.old_value, {"severity": "minor", "description": "Pothole", "tags": []})
        self.assertEqual(entry.new_value, {"severity": "critical", "description": "Edited on the website", "tags": ["Flooding"]})

    def test_buttons_follow_the_status(self):
        self.assertContains(self.client.get(self.detail_url), self.edit_url)
        self.assertContains(self.client.get(self.detail_url), "data-api-withdraw")
        for status in LOCKED:
            self.set_status(status)
            page = self.client.get(self.detail_url)
            self.assertNotContains(page, self.edit_url)
            self.assertNotContains(page, "data-api-withdraw")

    def test_edit_page_is_closed_once_the_review_started(self):
        for status in LOCKED:
            self.set_status(status)
            self.assertRedirects(self.client.get(self.edit_url), self.detail_url)
            self.assertContains(self.save(), "can no longer be changed")
        self.assertEqual(self.saved().description, "Pothole")
        self.assertFalse(self.audit("report_edited").exists())

    def test_nobody_else_can_open_or_save_it(self):
        self.sign_in(self.bosco)
        self.assertEqual((self.client.get(self.edit_url).status_code, self.save().status_code), (404, 404))
        test_admin.AdminAreaTests.sign_in(self, self.engineer)
        self.assertEqual((self.client.get(self.edit_url).status_code, self.save().status_code), (403, 403))
        self.client = APIClient()
        self.assertIn(reverse("login"), self.client.get(self.edit_url)["Location"])
        self.assertEqual(self.saved().description, "Pothole")

    def test_withdrawn_report_stays_listed_and_is_not_pending(self):
        self.assertEqual(self.client.get(reverse("dashboard")).context["pending"], 1)
        self.assertEqual(self.client.delete(f"/api/v1/reports/{self.report.pk}/").status_code, 204)
        dashboard = self.client.get(reverse("dashboard"))
        self.assertEqual((dashboard.context["total"], dashboard.context["pending"]), (1, 0))
        self.assertContains(self.client.get(self.detail_url), "Withdrawn by the reporter")
        self.assertContains(self.client.get(reverse("reports")), "status-withdrawn")
