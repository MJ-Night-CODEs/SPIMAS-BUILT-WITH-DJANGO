"""Tests for the citizen phone verification journey and the SMS safety rules."""
import io
import os
import re
import subprocess
import sys
from contextlib import redirect_stdout
from datetime import timedelta
from importlib import import_module
from unittest.mock import patch

from django.apps import apps
from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import OTPCode, User
from accounts.phone import normalize_rwanda_phone
from accounts.services import CodeResult, verify_phone_code
from accounts.sms import BACKENDS, INBOX_KEY, SMSDeliveryError, send_sms
from geography.models import District, Sector

PASSWORD = "A-really-strong-test-pass-42"
PHONE = "+250788123456"


@override_settings(DEBUG=True, AUTH_MODE="demo", SMS_BACKEND="console", DEV_SMS_INBOX=True, OTP_EXPIRY_MINUTES=10)
class CitizenJourneyTests(TestCase):
    def setUp(self):
        self.district = District.objects.create(name="Gasabo", province="Kigali City")
        self.sector = Sector.objects.create(name="Remera", district=self.district)
        self.terminal = io.StringIO()
        capture = redirect_stdout(self.terminal)
        capture.__enter__()
        self.addCleanup(capture.__exit__, None, None, None)

    def register(self, phone="0788 123 456"):
        return self.client.post(reverse("register"), {
            "full_name": "Test Citizen", "phone_number": phone, "national_id": "1199012345678901",
            "district": self.district.pk, "sector": self.sector.pk, "password": PASSWORD,
        })

    def user(self):
        return User.objects.get(phone_number=PHONE)

    def code(self):
        """The newest code, read where a developer reads it."""
        return re.findall(r"code is (\d{6})", self.terminal.getvalue())[-1]

    def wrong_code(self):
        return "000000" if self.code() != "000000" else "111111"

    def enter(self, code):
        return self.client.post(reverse("verify_phone"), {"code": code})

    def resend(self):
        return self.client.post(reverse("resend_phone_code"), {"phone_number": PHONE}, follow=True)

    def age_codes(self, **delta):
        OTPCode.objects.update(created_at=timezone.now() - timedelta(**delta))

    def test_registration_creates_unverified_account_with_hashed_password(self):
        self.assertRedirects(self.register(), reverse("verify_phone"))
        user = self.user()
        self.assertFalse(user.is_verified)
        self.assertNotIn(PASSWORD, user.password)
        self.assertTrue(user.check_password(PASSWORD))

    def test_phone_number_is_required(self):
        self.assertEqual(self.register(phone="").status_code, 200)
        self.assertFalse(User.objects.exists())

    def test_full_journey_then_login_with_phone_and_password(self):
        self.register()
        self.assertRedirects(self.enter(self.code()), reverse("dashboard"))
        self.assertTrue(self.user().is_verified)
        self.client.post(reverse("logout"))
        response = self.client.post(reverse("login"), {"username": "0788 123 456", "password": PASSWORD})
        self.assertRedirects(response, reverse("dashboard"))

    def test_wrong_codes_are_rejected_then_blocked(self):
        self.register()
        right, wrong = self.code(), self.wrong_code()
        for _ in range(4):
            self.assertContains(self.enter(wrong), "That code is wrong")
        self.assertContains(self.enter(wrong), "Too many wrong codes")
        self.assertContains(self.enter(right), "Too many wrong codes")
        self.assertFalse(self.user().is_verified)

    def test_expired_code_is_rejected(self):
        self.register()
        code = self.code()
        remaining = OTPCode.objects.get().expires_at - timezone.now()
        self.assertAlmostEqual(remaining.total_seconds(), 600, delta=30)
        OTPCode.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
        self.assertContains(self.enter(code), "expired")
        self.assertFalse(self.user().is_verified)

    def test_resend_waits_one_minute_and_old_code_stops_working(self):
        self.register()
        old = self.code()
        self.assertContains(self.resend(), "less than a minute ago")
        self.assertEqual(OTPCode.objects.count(), 1)
        self.age_codes(seconds=61)
        with patch("accounts.services._new_code", return_value="222222" if old != "222222" else "333333"):
            self.resend()
        self.assertEqual(OTPCode.objects.count(), 2)
        self.assertContains(self.enter(old), "That code is wrong")
        self.assertRedirects(self.enter(self.code()), reverse("dashboard"))

    def test_resend_is_limited_to_five_codes_per_hour(self):
        self.register()
        for _ in range(4):
            self.age_codes(minutes=2)
            self.resend()
        self.age_codes(minutes=2)
        self.assertContains(self.resend(), "Too many codes were requested")
        self.assertEqual(OTPCode.objects.count(), 5)

    def test_resend_from_a_new_browser_reaches_the_code_page(self):
        self.register()
        self.client = self.client_class()
        response = self.resend()
        self.assertEqual(response.redirect_chain[-1][0], reverse("verify_phone"))

    def test_failed_sms_does_not_crash_registration(self):
        with patch("accounts.services.send_sms", side_effect=SMSDeliveryError("down")) as sms:
            response = self.register()
        self.assertContains(self.client.get(response.url), "Press Resend code")
        self.assertContains(self.enter(re.search(r"\d{6}", sms.call_args[0][1])[0]), "expired")  # it never arrived, so it is cancelled
        self.age_codes(seconds=61)
        self.resend()
        self.assertRedirects(self.enter(self.code()), reverse("dashboard"))

    def test_code_is_only_in_the_terminal(self):
        answers = [self.register(), self.client.get(reverse("verify_phone"))]
        code = self.code()
        self.assertIn(f"To:      {PHONE}", self.terminal.getvalue())
        answers += [self.enter("000000" if code != "000000" else "111111"), self.client.get(reverse("resend_phone_code"), {"phone": PHONE})]
        answers += [self.client.get("/api/v1/me/"), self.client.post("/api/v1/token/", {"username": PHONE, "password": PASSWORD}), self.client.get(reverse("home"))]
        for answer in answers:
            self.assertNotContains(answer, code, status_code=answer.status_code)
        self.assertNotIn(code, str(dict(self.client.session)))
        self.assertNotIn(code, OTPCode.objects.get().code_hash)

    def test_reset_code_is_only_in_the_terminal(self):
        self.register()
        self.enter(self.code())
        page = self.client_class().post(reverse("password_forgot"), {"phone_number": PHONE}, follow=True)
        self.assertRegex(self.terminal.getvalue(), r"password reset code is \d{6}")
        self.assertNotContains(page, self.code())

    def test_codes_are_random(self):
        from accounts.services import _new_code
        codes = {_new_code() for _ in range(200)}
        self.assertGreater(len(codes), 190)
        self.assertTrue(all(re.fullmatch(r"\d{6}", code) for code in codes))

    def test_failed_verification_does_not_sign_in(self):
        self.register()
        self.enter(self.wrong_code())
        self.assertNotIn("_auth_user_id", self.client.session)
        page = self.client.post(reverse("login"), {"username": PHONE, "password": PASSWORD})
        self.assertContains(page, "not verified yet")  # the password alone is not enough
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_inbox_shows_messages_to_administrators_only(self):
        self.register()
        url, code = reverse("dev_sms_inbox"), self.code()
        self.assertTrue(self.client_class().get(url).url.startswith(reverse("staff_login")))
        self.enter(code)
        self.assertTrue(self.client.get(url).url.startswith(reverse("staff_login")))  # a citizen
        engineer = User.objects.create_user("Eng", User.Role.ENGINEER, PASSWORD, email="eng@gov.rw", district=self.district)
        admin = User.objects.create_superuser(email="root@gov.rw", password=PASSWORD, full_name="Root")
        with override_settings(STAFF_MFA_REQUIRED=False):
            for person, status in ((engineer, 403), (admin, 200)):
                self.sign_in_staff(person)
                page = self.client.get(url)
                self.assertEqual(page.status_code, status)
                (self.assertContains if status == 200 else self.assertNotContains)(page, code, status_code=status)
            self.assertIn("no-store", page["Cache-Control"])
            self.assertContains(self.client.get(reverse("admin_home")), url)
            for off in ({"DEBUG": False}, {"DEV_SMS_INBOX": False}, {"SMS_BACKEND": "africastalking"}, {"AUTH_MODE": "production"}):
                with self.subTest(off), override_settings(**off, STAFF_MFA_REQUIRED=True):
                    self.sign_in_staff(admin)
                    self.assertEqual(self.client.get(url).status_code, 404)

    def test_inbox_is_off_unless_asked_for(self):
        with override_settings(DEV_SMS_INBOX=False):
            self.register()
            self.assertIsNone(cache.get(INBOX_KEY))
        self.assertRegex(self.code(), r"\d{6}")

    def sign_in_staff(self, person):
        from core.test_admin import AdminAreaTests
        AdminAreaTests.sign_in(self, person)

    def test_another_provider_needs_no_change_in_the_sign_in_code(self):
        sent = []
        with patch.dict(BACKENDS, mtn=lambda phone, text: sent.append((phone, text))), override_settings(SMS_BACKEND="mtn", AUTH_MODE="production", DEBUG=False):
            self.register()
            self.assertEqual((sent[0][0], self.terminal.getvalue()), (PHONE, ""))
            self.assertRedirects(self.enter(re.search(r"\d{6}", sent[0][1])[0]), reverse("dashboard"))

    def test_used_code_and_older_codes_never_work_again(self):
        self.register()
        old = self.code()
        self.age_codes(seconds=61)
        with patch("accounts.services._new_code", return_value="222222" if old != "222222" else "333333"):
            self.resend()
        new = self.code()
        self.assertEqual(verify_phone_code(PHONE, new), (CodeResult.OK, self.user()))
        self.assertEqual(verify_phone_code(PHONE, new), (CodeResult.EXPIRED, None))
        self.assertEqual(verify_phone_code(PHONE, old), (CodeResult.EXPIRED, None))

    def test_registering_again_resumes_without_a_duplicate(self):
        self.register()
        self.age_codes(minutes=20)
        OTPCode.objects.update(expires_at=timezone.now() - timedelta(minutes=10))
        self.client = self.client_class()
        self.assertRedirects(self.register(), reverse("verify_phone"))
        self.assertEqual(User.objects.count(), 1)
        self.assertRedirects(self.enter(self.code()), reverse("dashboard"))

    def test_registering_again_needs_the_same_password(self):
        self.register()
        before = self.user().password
        self.client = self.client_class()
        response = self.client.post(reverse("register"), {
            "full_name": "Somebody Else", "phone_number": PHONE, "district": self.district.pk,
            "password": "Another-strong-pass-77",
        })
        self.assertRedirects(response, reverse("verify_phone"))  # the answer does not tell; the SMS does
        self.assertEqual((self.user().full_name, self.user().password), ("Test Citizen", before))
        self.assertEqual(User.objects.count(), 1)

    def test_verified_account_cannot_be_registered_again(self):
        self.register()
        self.enter(self.code())
        self.client = self.client_class()
        self.age_codes(seconds=61)
        self.assertRedirects(self.register(), reverse("verify_phone"))
        self.assertIn("it already has one", self.terminal.getvalue())
        self.assertEqual(User.objects.count(), 1)

    @override_settings(OTP_EXPIRY_MINUTES=3)
    def test_expiry_is_configurable_and_sent_to_the_countdown(self):
        self.register()
        page = self.client.get(reverse("verify_phone"))
        self.assertTrue(170 <= page.context["expires_in"] <= 180)
        self.assertTrue(50 <= page.context["resend_in"] <= 60)

    def test_code_must_be_digits_and_does_not_use_an_attempt(self):
        self.register()
        self.assertContains(self.enter("12a456"), "Enter the six digits")
        self.assertEqual(OTPCode.objects.get().attempts, 0)

    def test_opening_the_code_page_after_verifying_goes_to_dashboard(self):
        self.register()
        self.enter(self.code())
        self.assertRedirects(self.client.get(reverse("verify_phone")), reverse("dashboard"))

    def test_citizen_permissions(self):
        for name in ("dashboard", "reports", "report_create"):
            with self.subTest(anonymous=name):
                self.assertRedirects(self.client.get(reverse(name)), f"{reverse('login')}?next={reverse(name)}")
        self.register()
        self.assertEqual(self.client.get(reverse("dashboard")).status_code, 302)  # not verified yet
        self.enter(self.code())
        self.assertEqual(self.client.get(reverse("report_create")).status_code, 200)
        for name in ("admin_home", "admin_users", "staff_account_create", "admin_audit"):
            with self.subTest(citizen=name):  # the admin area only reads the separate staff session
                self.assertTrue(self.client.get(reverse(name)).url.startswith(reverse("staff_login")))


class PhoneFormatTests(TestCase):
    def test_all_common_formats_become_one_format(self):
        for value in ("0788123456", "788123456", "+250 788 123 456", "250788123456", "00250788123456", "+250 0788 123 456"):
            with self.subTest(value):
                self.assertEqual(normalize_rwanda_phone(value), PHONE)

    def test_old_saved_number_is_repaired_so_login_works(self):
        user = User.objects.create_user("Old", User.Role.CITIZEN, PASSWORD, phone_number=PHONE, is_verified=True)
        User.objects.filter(pk=user.pk).update(phone_number="0788123456")  # how old accounts were saved
        data = {"username": "0788123456", "password": PASSWORD}
        self.assertEqual(self.client.post(reverse("login"), data).status_code, 200)
        import_module("accounts.migrations.0008_normalize_citizen_phones").normalize_phones(apps, None)
        self.assertRedirects(self.client.post(reverse("login"), data), reverse("dashboard"))


class SMSSafetyTests(SimpleTestCase):
    REAL_SMS = {"SMS_BACKEND": "africastalking", "AT_API_KEY": "test-key", "AT_USERNAME": "test-user"}

    def start_app(self, module, **env):
        values = {
            "DJANGO_SETTINGS_MODULE": module, "SECRET_KEY": "test-only-" + "x" * 50, "ALLOWED_HOSTS": "example.rw",
            "STAFF_ADMIN_URL": "staff-control-0123456789abcdef/", "STAFF_EMAIL_DOMAINS": "gov.rw",
            "AUTH_MODE": "production", "SMS_BACKEND": "", "DEV_SMS_INBOX": "False", "AT_API_KEY": "", "AT_USERNAME": "",
            "OTP_EXPIRY_MINUTES": "5", "STAFF_MFA_REQUIRED": "True",
            "DATABASE_URL": "postgres://spimas:x@db.example/spimas", "CACHE_URL": "redis://127.0.0.1:6379/0", "EMAIL_BACKEND": "django.core.mail.backends.smtp.EmailBackend", **env,
        }
        return subprocess.run([sys.executable, "-c", "import django; django.setup()"], cwd=settings.BASE_DIR,
                              env={**os.environ, **values}, capture_output=True, text=True)

    def test_app_refuses_to_start_with_dev_options_when_debug_is_false(self):
        for module in ("config.settings.prod", "config.settings.dev"):
            for options, message in (
                ({"AUTH_MODE": "demo"}, "AUTH_MODE=demo is for local development only"),
                ({"AUTH_MODE": "other"}, "AUTH_MODE must be"),
                ({"SMS_BACKEND": "console"}, "needs a real SMS provider"),
                ({}, "needs a real SMS provider"),
                ({**self.REAL_SMS, "DEV_SMS_INBOX": "True"}, "DEV_SMS_INBOX only works with AUTH_MODE=demo"),
                ({"SMS_BACKEND": "mock"}, "needs a real SMS provider"),
                ({**self.REAL_SMS, "STAFF_MFA_REQUIRED": "False"}, "STAFF_MFA_REQUIRED=False only works with AUTH_MODE=demo"),
                ({"AUTH_MODE": "demo", "STAFF_MFA_REQUIRED": "False"}, "AUTH_MODE=demo is for local development only"),
                ({"SMS_BACKEND": "africastalking"}, "needs AT_API_KEY and AT_USERNAME"),
                ({**self.REAL_SMS, "AT_USERNAME": "sandbox"}, "needs AT_API_KEY and AT_USERNAME"),
                ({**self.REAL_SMS, "OTP_EXPIRY_MINUTES": "0"}, "OTP_EXPIRY_MINUTES must be"),
            ):
                with self.subTest(module=module, options=options):
                    result = self.start_app(module, DEBUG="False", **options)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(message, result.stderr)

    def test_app_starts_with_safe_settings(self):
        for module, env in (("config.settings.prod", {"DEBUG": "False", **self.REAL_SMS}),
                            ("config.settings.dev", {"DEBUG": "True", **self.REAL_SMS}),
                            ("config.settings.dev", {"DEBUG": "True", "AUTH_MODE": "demo", "SMS_BACKEND": "console", "DEV_SMS_INBOX": "True"})):
            with self.subTest(module):
                result = self.start_app(module, **env)
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_development_uses_the_console_when_nothing_is_set(self):
        code = "import django; django.setup(); from django.conf import settings as s; print(s.SMS_BACKEND, s.AUTH_MODE, s.DEV_SMS_INBOX)"
        values = {"DJANGO_SETTINGS_MODULE": "config.settings.dev", "SECRET_KEY": "x" * 50, "SMS_BACKEND": "", "DEBUG": "True"}
        environment = {key: value for key, value in os.environ.items() if key not in ("AUTH_MODE", "DEV_SMS_INBOX")}
        # Without the .env file, so the result does not depend on this computer.
        patch_env = "import environ; environ.Env.read_env = staticmethod(lambda *a, **k: None); "
        result = subprocess.run([sys.executable, "-c", patch_env + code], cwd=settings.BASE_DIR, env={**environment, **values}, capture_output=True, text=True)
        self.assertEqual(result.stdout.strip(), "console demo False", result.stderr)

    def test_demo_mode_refuses_a_real_sms_provider(self):
        result = self.start_app("config.settings.dev", DEBUG="True", AUTH_MODE="demo", SMS_BACKEND="africastalking")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("AUTH_MODE=demo never sends real SMS", result.stderr)

    @override_settings(DEBUG=False, AUTH_MODE="demo", SMS_BACKEND="console")
    def test_console_sms_never_prints_when_debug_is_false(self):
        output = io.StringIO()
        with redirect_stdout(output), self.assertRaises(ImproperlyConfigured):
            send_sms(PHONE, "secret code 482901")
        self.assertEqual(output.getvalue(), "")
