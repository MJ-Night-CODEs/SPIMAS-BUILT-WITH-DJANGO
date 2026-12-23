"""The website's own pages use the API with the session cookie, so cookies and CSRF matter here."""
from datetime import timedelta

from django.conf import settings
from django.contrib.sessions.backends.db import SessionStore
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import User
from core import test_admin
from reports.models import Report

from .base import ApiTestBase

sign_in_staff = test_admin.AdminAreaTests.sign_in


class CitizenPagesTests(ApiTestBase):
    def setUp(self):
        super().setUp()
        self.client = APIClient(enforce_csrf_checks=True)
        self.client.force_login(self.aline, backend="accounts.backends.CitizenPhoneBackend")

    def token(self, page):
        self.assertEqual(page.status_code, 200)
        return str(page.context["csrf_token"])

    def test_profile_page_saves_through_the_api(self):
        token = self.token(self.client.get(reverse("profile")))
        self.assertEqual(self.client.post("/api/v1/profiles/", {"bio": "Hi"}).status_code, 403)  # no CSRF token
        self.assertEqual(self.client.post("/api/v1/profiles/", {"bio": "Hi"}, HTTP_X_CSRFTOKEN=token).status_code, 201)

    def test_change_controls_disappear_when_the_review_starts(self):
        url = reverse("report_detail", args=[self.report.pk])
        self.assertContains(self.client.get(url), "Withdraw report")
        Report.objects.filter(pk=self.report.pk).update(status="under_review")
        self.assertNotContains(self.client.get(url), "Withdraw report")

    def test_report_form_saves_the_ticked_tags(self):
        token = self.token(self.client.get(reverse("report_create")))
        data = self.report_data(description="With tags", tags=[self.flooding.pk, self.traffic.pk], csrfmiddlewaretoken=token)
        page = self.client.post(reverse("report_create"), data, format="multipart", follow=True)
        self.assertEqual(Report.objects.get(description="With tags").tags.count(), 2)
        self.assertContains(page, "Blocks traffic, Flooding")


class StaffSessionTests(ApiTestBase):
    def session(self, **values):
        session = SessionStore(self.client.cookies[settings.STAFF_SESSION_COOKIE_NAME].value)
        session.update(values)
        session.save()

    def review(self):
        return self.client.post(f"/api/v1/reports/{self.report.pk}/decision/", {"action": "review"})

    def test_session_that_passed_the_authenticator_works(self):
        sign_in_staff(self, self.engineer)
        self.assertEqual(self.review().status_code, 200)

    def test_unfinished_sign_in_gets_json_not_a_page(self):
        sign_in_staff(self, self.engineer)
        self.session(staff_mfa_verified_at=None)
        response = self.client.get("/api/v1/me/")
        self.assertEqual((response.status_code, response.json()["code"]), (403, "staff_mfa"))

    def test_changes_need_a_recent_authenticator_code(self):
        sign_in_staff(self, self.engineer)
        self.session(staff_mfa_verified_at=1)
        with self.settings(STAFF_MFA_REQUIRED=True):
            self.assertEqual(self.review().status_code, 403)
        self.report.refresh_from_db()
        self.assertEqual(self.report.status, "submitted")

    def test_password_expiry_notice_does_not_break_the_page(self):
        """It did: the notice was added before Django's messages were ready."""
        User.objects.filter(pk=self.admin.pk).update(password_changed_at=timezone.now() - timedelta(days=80))
        sign_in_staff(self, self.admin)
        self.assertContains(self.client.get(reverse("admin_home")), "password expires in")
