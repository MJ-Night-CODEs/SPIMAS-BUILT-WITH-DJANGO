"""Regression tests for the issues found in the final security audit. See SECURITY_AUDIT.md."""
import os
import re
import subprocess
import sys
from unittest.mock import patch

from django.conf import settings
from django.contrib import admin
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, override_settings
from django.urls import get_resolver, reverse
from django.utils import timezone

from accounts.models import Profile, StaffLoginFailure, User
from api.tests.base import PASSWORD, ApiTestBase
from api.tests.test_endpoints import picture
from audit.models import AuditLog
from core.test_admin import AdminAreaTests as StaffPages
from reports.models import Report
from workorders.models import Evidence, WorkOrder

sign_in_staff = StaffPages.sign_in
del StaffPages  # or its tests would run a second time here


class CitizenSignInTests(ApiTestBase):
    def attempt(self, password, api=False, phone="0788000001"):
        if api:
            return self.client.post("/api/v1/token/", {"username": phone, "password": password})
        return self.client.post(reverse("login"), {"username": phone, "password": password})

    def test_website_locks_after_repeated_wrong_passwords(self):
        for _ in range(5):
            self.attempt("wrong")
        page = self.attempt(PASSWORD)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Too many failed attempts")
        self.assertFalse(StaffLoginFailure.objects.exists())  # citizens never lock the staff page

    def test_website_and_api_share_the_lock(self):
        for number in range(5):
            self.attempt("wrong", api=number % 2)
        self.assertEqual(self.attempt(PASSWORD, api=True).status_code, 429)
        self.assertEqual(self.attempt(PASSWORD, api=True, phone="0788000002").status_code, 200)  # other people are not affected

    def test_a_correct_password_clears_the_count(self):
        for _ in range(3):
            for _ in range(4):
                self.attempt("wrong")
            self.assertEqual(self.attempt(PASSWORD).status_code, 302)
            self.client.logout()


class AdminSiteTests(ApiTestBase):
    def test_hidden_admin_has_no_second_sign_in_form(self):
        page = self.client.post(f"/{settings.STAFF_ADMIN_URL}login/", {"username": "admin@gov.rw", "password": PASSWORD})
        self.assertRedirects(page, reverse("staff_login"), fetch_redirect_response=False)
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_audit_log_is_not_editable_there(self):
        self.assertNotIn(AuditLog, admin.site._registry)
        self.assertNotIn(Report, admin.site._registry)


class AuditLogTests(ApiTestBase):
    def setUp(self):
        super().setUp()
        self.entry = AuditLog.objects.create(actor=self.aline, action="login", entity_type="user", entity_id=self.aline.pk)

    def test_no_code_path_changes_or_deletes_entries(self):
        entries = AuditLog.objects.filter(pk=self.entry.pk)
        for change in (lambda: entries.update(action="x"), entries.delete, self.entry.delete, self.entry.save,
                       lambda: AuditLog.objects.bulk_update([self.entry], ["action"]), lambda: AuditLog.objects.all().delete()):
            with self.assertRaises(ValueError):
                change()
        self.assertEqual(AuditLog.objects.get(pk=self.entry.pk).action, "login")

    def test_no_api_address_exposes_it(self):
        names = [str(pattern.pattern) for pattern in get_resolver("api.urls").url_patterns]
        self.assertFalse([name for name in names if "audit" in name])
        for user in (self.aline, self.engineer, self.admin):
            self.as_user(user)
            for version in ("v1", "v2"):
                for method in ("get", "post", "put", "patch", "delete"):
                    self.assertEqual(getattr(self.client, method)(f"/api/{version}/audit/{self.entry.pk}/").status_code, 404)

    def test_website_page_is_read_only_and_for_administrators(self):
        self.client.force_login(self.aline, backend="accounts.backends.CitizenPhoneBackend")
        self.client.cookies[settings.STAFF_SESSION_COOKIE_NAME] = self.client.cookies[settings.SESSION_COOKIE_NAME].value
        self.assertEqual(self.client.get(reverse("admin_audit")).status_code, 403)
        sign_in_staff(self, self.admin)
        self.client.post(reverse("admin_audit"), {"action": "delete", "pk": self.entry.pk})
        self.client.delete(reverse("admin_audit"))
        self.assertTrue(AuditLog.objects.filter(pk=self.entry.pk, action="login", actor=self.aline).exists())


class PhotoAccessTests(ApiTestBase):
    def setUp(self):
        super().setUp()
        self.report.photo.save("street.png", SimpleUploadedFile("street.png", picture().read()))
        self.url = self.report.photo.url

    def status(self, user=None, url=None):
        self.client.credentials()
        if user:
            self.as_user(user)
        return self.client.get(url or self.url).status_code

    def test_photo_follows_the_rules_of_its_report(self):
        self.assertEqual(self.status(), 401)
        self.assertEqual(self.status(self.bosco), 404)
        self.assertEqual([self.status(user) for user in (self.aline, self.engineer, self.pac, self.admin)], [200] * 4)
        self.engineer.district = self.huye
        self.engineer.save()
        self.assertEqual(self.status(self.engineer), 404)

    def test_work_photo_follows_the_rules_of_its_order(self):
        order = WorkOrder.objects.create(report=self.report, company=self.company, assigned_by=self.engineer)
        photo = Evidence.objects.create(order=order, image=SimpleUploadedFile("work.png", picture().read())).image.url
        self.assertEqual((self.status(None, photo), self.status(self.bosco, photo), self.status(self.engineer, photo)), (401, 404, 200))

    def test_website_session_and_unknown_files(self):
        client = Client()
        client.force_login(self.aline, backend="accounts.backends.CitizenPhoneBackend")
        self.assertEqual(client.get(self.url)["Content-Type"], "image/png")
        for path in ("reports/missing.png", "../db.sqlite3", "%2e%2e/db.sqlite3"):
            self.assertEqual(client.get(f"/media/{path}").status_code, 404)

    def test_website_refuses_very_large_photos(self):
        self.client.force_login(self.aline, backend="accounts.backends.CitizenPhoneBackend")
        big = SimpleUploadedFile("big.png", picture().read() + b"0" * (5 * 1024 * 1024))
        page = self.client.post(reverse("report_create"), self.report_data(photo=big), format="multipart")
        self.assertContains(page, "5 MB or smaller")


class TokenRevocationTests(ApiTestBase):
    @override_settings(STAFF_MFA_REQUIRED=False, DEBUG=True, AUTH_MODE="demo", SMS_BACKEND="console")
    def test_ending_sessions_ends_tokens(self):
        for end in (self.admin_ends_sessions, self.staff_ends_own_sessions):
            with self.subTest(end.__name__):
                self.client = self.client_class()
                tokens = self.client.post("/api/v1/token/", {"username": "engineer@gov.rw", "password": PASSWORD}).data
                self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {tokens['access']}")
                self.assertEqual(self.client.get("/api/v1/me/").status_code, 200)
                end()
                self.client = self.client_class()
                self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {tokens['access']}")
                self.assertEqual(self.client.get("/api/v1/me/").status_code, 401)
                self.assertEqual(self.client_class().post("/api/v1/token/refresh/", {"refresh": tokens["refresh"]}).status_code, 401)

    def admin_ends_sessions(self):
        sign_in_staff(self, self.admin)
        self.client.post(reverse("admin_user", args=[self.engineer.pk]), {"action": "end_sessions"})

    def staff_ends_own_sessions(self):
        sign_in_staff(self, self.engineer)
        self.client.post(reverse("staff_sessions"))


class WithdrawnReportTests(ApiTestBase):
    """There is no way back from "withdrawn": not by editing, reviewing, assigning, or through a work order."""
    def setUp(self):
        super().setUp()
        Report.objects.filter(pk=self.report.pk).update(status="withdrawn")

    def tearDown(self):
        self.report.refresh_from_db()
        self.assertEqual((self.report.status, self.report.description, self.report.validated_by), ("withdrawn", "Pothole", None))
        super().tearDown()

    ACTIONS = ({"action": "review"}, {"action": "reject", "note": "x"}, {"action": "resolve"}, {"action": "submitted"}, {"action": "restore"})

    def test_website(self):
        for user in (self.engineer, self.admin, self.minister):
            sign_in_staff(self, user)
            for data in (*self.ACTIONS, {"action": "assign", "company": self.company.pk}):
                page = self.client.post(reverse("report_decision", args=[self.report.pk]), data, follow=True)
                self.assertContains(page, "not valid for this report")
        self.assertFalse(WorkOrder.objects.exists())

    def test_api(self):
        for version in ("v1", "v2"):
            url = f"/api/{version}/reports/{self.report.pk}/"
            for user in (self.engineer, self.admin, self.minister):
                self.as_user(user)
                for data in (*self.ACTIONS, {"action": "assign", "company": self.company.pk}):
                    self.assertEqual(self.client.post(f"{url}decision/", data).status_code, 400)
                self.assertEqual(self.client.patch(url, {"status": "submitted"}).status_code, 403)
            self.as_user(self.aline)
            self.assertEqual(self.client.patch(url, {"status": "submitted"}).status_code, 403)
        self.assertFalse(WorkOrder.objects.exists())

    def test_work_order_cannot_reopen_it(self):
        order = WorkOrder.objects.create(report=self.report, company=self.company, assigned_by=self.engineer)
        self.as_user(self.admin)
        self.assertEqual(self.client.patch(f"/api/v1/workorders/{order.pk}/", {"status": "cancelled"}).status_code, 400)
        sign_in_staff(self, self.admin)
        self.assertContains(self.client.post(reverse("workorder_update", args=[order.pk]), {"status": "cancelled"}, follow=True), "closed and cannot be changed")
        # The service checks the saved row itself, for a page that was opened before the report closed.
        from workorders.services import WorkOrderClosed, save_work_order
        order.status = "cancelled"
        with self.assertRaises(WorkOrderClosed):
            save_work_order(order, actor=self.admin)


class ProductionSettingsTests(ApiTestBase):
    GOOD = {
        "DJANGO_SETTINGS_MODULE": "config.settings.prod", "SECRET_KEY": "k9" * 30, "DEBUG": "False", "ALLOWED_HOSTS": "spimas.example",
        "AUTH_MODE": "production", "SMS_BACKEND": "africastalking", "DEV_SMS_INBOX": "False", "AT_API_KEY": "x", "AT_USERNAME": "live",
        "STAFF_ADMIN_URL": "staff-control-aaaaaaaaaaaaaaaaaaaa/", "STAFF_EMAIL_DOMAINS": "gov.rw", "STAFF_MFA_REQUIRED": "True",
        "DATABASE_URL": "postgres://spimas:x@db.example/spimas", "CACHE_URL": "redis://127.0.0.1:6379/0", "EMAIL_BACKEND": "django.core.mail.backends.smtp.EmailBackend", "TRUSTED_PROXY_CIDRS": "127.0.0.1/32",
    }

    def start(self, **changes):
        code = ("from django.conf import settings as s; assert not s.DEBUG and s.SECURE_SSL_REDIRECT and s.SESSION_COOKIE_SECURE and s.CSRF_COOKIE_SECURE"
                " and s.SECURE_HSTS_SECONDS and s.SESSION_COOKIE_HTTPONLY; print('STARTED')")
        done = subprocess.run([sys.executable, "-c", code], env={**os.environ, **self.GOOD, **changes}, cwd=settings.BASE_DIR, capture_output=True, text=True)
        return done.stdout + done.stderr.replace("print('STARTED')", "")

    def test_safe_settings_start_and_unsafe_ones_do_not(self):
        self.assertIn("STARTED", self.start())
        for changes, message in (
            ({"SECRET_KEY": "replace-with-a-long-random-secret"}, "SECRET_KEY"), ({"SECRET_KEY": "short"}, "SECRET_KEY"),
            ({"DATABASE_URL": "sqlite:///db.sqlite3"}, "PostgreSQL"), ({"ALLOWED_HOSTS": "*"}, "ALLOWED_HOSTS"), ({"ALLOWED_HOSTS": ""}, "ALLOWED_HOSTS"),
            ({"CACHE_URL": "locmemcache://"}, "Redis"), ({"EMAIL_BACKEND": "django.core.mail.backends.console.EmailBackend"}, "EMAIL_BACKEND"),
            ({"EMAIL_USE_TLS": "False", "EMAIL_HOST": "mail.example"}, "EMAIL_USE_TLS"), ({"AT_API_URL": "http://sms.example/"}, "AT_API_URL"),
        ):
            with self.subTest(changes):
                output = self.start(**changes)
                self.assertNotIn("STARTED", output)
                self.assertIn(message, output)


class OneTimeCodeTests(ApiTestBase):
    """Two requests that arrive together must not both sign in with the same code."""
    def setUp(self):
        super().setUp()
        self.client = Client()
        self.client.post(reverse("staff_login"), {"username": "engineer@gov.rw", "password": PASSWORD})
        self.engineer.refresh_from_db()

    def send_code(self, code="123456"):
        return self.client.post(reverse("staff_mfa"), {"code": code}).status_code == 302  # 200 shows the form again

    def test_authenticator_code(self):
        def other_request_wins(*args):
            User.objects.filter(pk=self.engineer.pk).update(last_totp_step=500)
            return 500
        with patch("core.views.verify_totp", side_effect=other_request_wins):
            self.assertFalse(self.send_code())
        with patch("core.views.verify_totp", return_value=501):
            self.assertTrue(self.send_code())

    def test_recovery_code(self):
        def other_request_wins(*args):
            self.engineer.staff_recovery_codes.update(used_at=timezone.now())
            return True
        with patch("core.views.check_password", side_effect=other_request_wins):
            self.assertFalse(self.send_code("AAAAAAAAAA"))
        self.engineer.staff_recovery_codes.update(used_at=None)
        with patch("core.views.check_password", return_value=True):
            self.assertTrue(self.send_code("AAAAAAAAAA"))
        self.assertEqual(self.engineer.staff_recovery_codes.filter(used_at__isnull=False).count(), 1)


class EveryApiAddressTests(ApiTestBase):
    PUBLIC_READ = {"tags", "categories", "districts", "sectors"}

    def test_nothing_private_or_writable_without_signing_in(self):
        from api.urls import router
        order = WorkOrder.objects.create(report=self.report, company=self.company, assigned_by=self.engineer)
        ids = {"reports": self.report.pk, "workorders": order.pk, "companies": self.company.pk, "users": self.aline.pk, "tags": self.flooding.pk,
               "categories": self.road.pk, "districts": self.gasabo.pk, "sectors": self.remera.pk,
               "profiles": Profile.objects.get_or_create(user=self.aline)[0].pk}
        checked = 0
        for version in ("v1", "v2"):
            for prefix, view, _ in router.registry:
                key = ids[prefix]
                paths = [f"{prefix}/", f"{prefix}/{key}/"] + [f"{prefix}/{key}/{re.sub(r"[(].*[)]", "1", action.url_path)}/" for action in view.get_extra_actions() if action.detail]
                for path in paths:
                    for method in ("get", "post", "put", "patch", "delete"):
                        code = getattr(self.client, method)(f"/api/{version}/{path}", {}).status_code
                        expected = {200} if method == "get" and prefix in self.PUBLIC_READ else {401, 405}
                        self.assertIn(code, expected, (version, method, path))
                        checked += 1
        self.assertGreater(checked, 150)
