"""Password recovery, shared rate limits, email failures and staff tokens."""
import re
from concurrent.futures import ThreadPoolExecutor
from smtplib import SMTPException
from unittest.mock import patch

from django.core import mail
from django.core.cache import cache
from django.test import Client, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework_simplejwt.tokens import RefreshToken

from accounts.models import CitizenLoginFailure, OTPCode, StaffPasswordResetToken, User
from accounts.sms import SMSDeliveryError
from api.authentication import VERSION_CLAIM
from api.tests.base import PASSWORD, ApiTestBase
from audit.models import AuditLog
from core.ratelimit import over_limit
from core.test_admin import AdminAreaTests as StaffPages

sign_in_staff = StaffPages.sign_in
del StaffPages
NEW = "Quite-Another-Secret-73"
FORGOT, RESET = "/accounts/password/forgot/", "/accounts/password/reset/"
REAL_SMS = {"DEBUG": False, "AUTH_MODE": "production", "SMS_BACKEND": "africastalking"}


@override_settings(**REAL_SMS)
class PasswordRecoveryTests(ApiTestBase):
    def setUp(self):
        super().setUp()
        self.client, self.sent = Client(), []
        patcher = patch("accounts.services.send_sms", side_effect=lambda phone, text: self.sent.append((phone, text)))
        self.sms = patcher.start()
        self.addCleanup(patcher.stop)

    def ask(self, phone="0788000001"):
        return self.client.post(FORGOT, {"phone_number": phone}, follow=True)

    def code(self):
        return re.search(r"\b\d{6}\b", self.sent[-1][1])[0]

    def reset(self, code=None, password=NEW, again=None):
        return self.client.post(RESET, {"code": code or self.code(), "new_password": password, "confirm_password": again or password}, follow=True)

    def works(self, password, user=None):
        return (user or User.objects.get(pk=self.aline.pk)).check_password(password)

    def other_code(self):
        return f"{(int(self.code()) + 1) % 1_000_000:06d}"

    def test_reset_ends_sessions_tokens_and_the_lock(self):
        phone = Client()
        phone.force_login(self.aline, backend="accounts.backends.CitizenPhoneBackend")
        tokens = self.client.post("/api/v1/token/", {"username": "0788000001", "password": PASSWORD}).json()
        for _ in range(5):
            self.client.post(reverse("login"), {"username": "0788000001", "password": "wrong"})
        self.assertContains(self.ask(), "+250788000001")
        self.assertEqual(self.sent[0][0], "+250788000001")
        self.assertContains(self.reset(), "Your password was changed")
        self.assertFalse(self.works(PASSWORD))
        self.assertIn("was changed", self.sent[-1][1])
        self.assertEqual(phone.get(reverse("dashboard")).status_code, 302)
        self.assertEqual(self.client.get("/api/v1/me/", HTTP_AUTHORIZATION=f"Bearer {tokens['access']}").status_code, 401)
        self.assertEqual(self.client.post("/api/v1/token/refresh/", {"refresh": tokens["refresh"]}).status_code, 401)
        self.assertFalse(CitizenLoginFailure.objects.exists())
        self.assertRedirects(self.client.post(reverse("login"), {"username": "0788000001", "password": NEW}), reverse("dashboard"))
        entry = AuditLog.objects.get(action="citizen_password_reset_completed")
        self.assertEqual(entry.actor, self.aline)
        self.assertNotIn(NEW, str(AuditLog.objects.values_list("new_value", flat=True)))

    def test_code_works_once_and_only_the_newest(self):
        self.ask()
        first = self.code()
        OTPCode.objects.update(created_at=timezone.now() - timezone.timedelta(minutes=2))
        self.ask()
        if first != self.code():
            self.assertContains(self.reset(first), "wrong or no longer valid")
        used = self.code()
        self.reset(used)
        self.ask("0788000001")  # refused: less than a minute ago
        self.assertContains(self.reset(used, "Third-Secret-Phrase-55"), "wrong or no longer valid")
        self.assertTrue(self.works(NEW))

    def test_wrong_and_expired_codes(self):
        self.ask()
        wrong, right = self.other_code(), self.code()
        for _ in range(5):
            self.assertContains(self.reset(wrong), "wrong or no longer valid")
        self.assertContains(self.reset(right), "wrong or no longer valid")
        OTPCode.objects.update(attempts=0, expires_at=timezone.now())
        self.assertContains(self.reset(right), "wrong or no longer valid")
        self.assertTrue(self.works(PASSWORD))

    def test_answers_do_not_tell_who_has_an_account(self):
        def page(response):
            text = re.sub(r"\+2507\d+|nonce=\"[^\"]+\"|value=\"\w{64}\"", "", response.content.decode())
            return response.redirect_chain, response.status_code, text
        known, unknown = page(self.ask()), page(self.ask("0788999999"))
        self.assertEqual(known, unknown)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(page(self.reset("000000")), page(self.reset("000000")))

    def test_who_gets_no_code(self):
        self.engineer.phone_number = "+250788000009"
        self.engineer.save()
        User.objects.filter(pk=self.aline.pk).update(is_active=False)
        User.objects.filter(pk=self.bosco.pk).update(is_demo=True)
        for phone in ("0788000009", "0788000001", "0788000002"):
            self.ask(phone)
        self.assertEqual(self.sent, [])

    def test_limits_and_failed_sms(self):
        self.sms.side_effect = SMSDeliveryError("down")
        self.assertEqual(self.ask().status_code, 200)
        self.assertIsNotNone(OTPCode.objects.get().used_at)  # cancelled, because it never arrived
        OTPCode.objects.all().delete()
        self.sms.side_effect = lambda phone, text: self.sent.append((phone, text))
        for _ in range(8):
            self.ask()
            OTPCode.objects.update(created_at=timezone.now() - timezone.timedelta(minutes=2))
        self.assertEqual(len(self.sent), 5)

    def test_weak_passwords_do_not_use_up_the_code(self):
        self.ask()
        for password, again in (("short", None), ("password1234", None), (NEW, "Something-Else-11"), ("aline uwase!", None)):
            with self.subTest(password):
                self.assertEqual(self.reset(password=password, again=again).redirect_chain, [])
        self.assertTrue(self.works(PASSWORD))
        self.reset()
        self.assertTrue(self.works(NEW))

    def test_unverified_citizen_and_direct_visit(self):
        self.assertRedirects(self.client.get(RESET), FORGOT)
        User.objects.filter(pk=self.aline.pk).update(is_verified=False)
        self.ask()
        self.reset()
        self.assertTrue(User.objects.get(pk=self.aline.pk).is_verified)

    def test_verification_code_is_not_a_reset_code(self):
        self.ask()
        OTPCode.objects.update(purpose="verify_phone")
        self.assertContains(self.reset(), "wrong or no longer valid")

    def test_resend_accepts_the_local_number_format(self):
        User.objects.filter(pk=self.aline.pk).update(is_verified=False)
        self.assertRedirects(self.client.post(reverse("resend_phone_code"), {"phone_number": "0788000001"}), reverse("verify_phone"))


class RegistrationPasswordTests(ApiTestBase):
    def test_weak_passwords_are_refused(self):
        for password in ("password1234", "claude niyonzima"):
            page = self.client.post(reverse("register"), {"full_name": "Claude Niyonzima", "phone_number": "0788000077", "password": password, "district": self.gasabo.pk, "sector": self.remera.pk})
            self.assertContains(page, "password is too")
        self.assertFalse(User.objects.filter(phone_number="+250788000077").exists())


class RateLimitTests(ApiTestBase):
    def test_simultaneous_requests_never_pass_together(self):
        with ThreadPoolExecutor(20) as pool:
            refused = list(pool.map(lambda _: over_limit("test", "someone", 10, 60), range(100)))
        self.assertEqual(refused.count(False), 10)
        self.assertFalse(over_limit("test", "somebody else", 10, 60))

    def test_counter_ends(self):
        self.assertFalse(over_limit("test", "x", 1, 1))
        self.assertTrue(over_limit("test", "x", 1, 1))
        cache.clear()
        with patch.object(cache, "add", return_value=False):  # it expired just before the count
            self.assertTrue(over_limit("test", "x", 1, 1))  # cannot count: refuse

    def test_without_cache_sign_in_is_refused_and_reading_works(self):
        with patch.object(cache, "incr", side_effect=ConnectionError), self.assertLogs("spimas.security", "ERROR"):
            self.assertEqual(self.client.post("/api/v1/token/", {"username": "0788000001", "password": PASSWORD}).status_code, 429)
            self.assertEqual(self.client.get("/api/v1/tags/").status_code, 200)
            self.assertContains(self.client.post(reverse("login"), {"username": "0788000001", "password": PASSWORD}), "Too many failed attempts")

    def test_pages_are_limited_per_address(self):
        codes = [self.client.post(FORGOT, {"phone_number": "0788999999"}).status_code for _ in range(61)]
        self.assertEqual((codes[59], codes[60]), (302, 429))

    def test_authenticator_codes_are_limited_across_addresses(self):
        with override_settings(TRUSTED_PROXY_CIDRS=["127.0.0.1/32"]):
            User.objects.filter(pk=self.engineer.pk).update(mfa_enabled=True)
            data = {"username": "engineer@gov.rw", "password": PASSWORD, "otp": "000000"}
            with patch("api.tokens.decrypt_secret"), patch("api.tokens.verify_totp", return_value=None):
                codes = [self.client.post("/api/v1/token/", data, HTTP_X_FORWARDED_FOR=f"10.0.0.{n}").status_code for n in range(21)]
        self.assertEqual(codes, [401] * 20 + [429])


class StaffTests(ApiTestBase):
    @override_settings(STAFF_MFA_REQUIRED=False, DEBUG=True, AUTH_MODE="demo", SMS_BACKEND="console")
    def test_staff_refresh_token_ends_with_the_working_day(self):
        for name, hours in (("engineer@gov.rw", 8), ("0788000001", 24)):
            token = RefreshToken(self.client.post("/api/v1/token/", {"username": name, "password": PASSWORD}).data["refresh"])
            self.assertEqual(token["exp"] - token["iat"], hours * 3600)
            self.assertEqual(token[VERSION_CLAIM], 0)

    def test_reset_email_and_its_failure(self):
        sign_in_staff(self, self.admin)
        url = reverse("staff_issue_password_reset", args=[self.engineer.pk])
        self.assertContains(self.client.post(url, follow=True), "reset link was sent")
        self.assertEqual(mail.outbox[-1].to, ["engineer@gov.rw"])
        for error in (SMTPException("no"), ConnectionRefusedError()):
            with patch("core.background.send_mail", side_effect=error), self.assertLogs("spimas.notifications", "WARNING"):
                self.assertContains(self.client.post(url, follow=True), "could not be sent")
            self.assertFalse(StaffPasswordResetToken.objects.filter(used_at__isnull=True).exists())
