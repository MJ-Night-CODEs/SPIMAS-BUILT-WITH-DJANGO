"""Authentication: who gets a token, and when it stops working."""
from datetime import timedelta
from unittest.mock import patch

from django.conf import settings
from django.test import override_settings
from rest_framework_simplejwt.tokens import AccessToken, RefreshToken

from accounts.models import StaffLoginFailure, StaffMFAFailure
from accounts.staff_security import email_fingerprint, encrypt_secret, new_totp_secret, totp_code, totp_step
from audit.models import AuditLog

from .base import PASSWORD, ApiTestBase

URL, REFRESH, ME = "/api/v1/token/", "/api/v1/token/refresh/", "/api/v1/me/"


class CitizenTokenTests(ApiTestBase):
    def sign_in(self, username="0788 000 001", password=PASSWORD):
        return self.client.post(URL, {"username": username, "password": password})

    def test_sign_in_and_use_the_token(self):
        response = self.sign_in()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(set(response.data), {"access", "refresh"})
        self.assertEqual(response["Cache-Control"], "no-store")
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {response.data['access']}")
        self.assertEqual(self.client.get(ME).data["full_name"], "Aline Uwase")
        self.assertTrue(AuditLog.objects.filter(actor=self.aline, action="api_token_issued").exists())

    def test_wrong_password_and_unknown_phone_get_the_same_answer(self):
        wrong, unknown = self.sign_in(password="nope"), self.sign_in("0788999999")
        self.assertEqual((wrong.status_code, unknown.status_code), (401, 401))
        self.assertEqual(wrong.data, unknown.data)

    def test_missing_fields(self):
        response = self.client.post(URL, {})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(set(response.data), {"username", "password"})

    def test_unverified_phone_gets_no_token(self):
        self.aline.is_verified = False
        self.aline.save()
        self.assertEqual(self.sign_in().status_code, 403)

    def test_missing_or_broken_token(self):
        self.assertEqual(self.client.get(ME).status_code, 401)
        self.client.credentials(HTTP_AUTHORIZATION="Bearer not.a.token")
        self.assertEqual(self.client.get(ME).status_code, 401)

    def test_expired_token(self):
        token = AccessToken.for_user(self.aline)
        token.set_exp(lifetime=-timedelta(seconds=1))
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
        self.assertEqual(self.client.get(ME).status_code, 401)

    def test_lifetimes_follow_the_lecture(self):
        refresh = RefreshToken.for_user(self.aline)
        access = refresh.access_token
        self.assertEqual(refresh["exp"] - refresh["iat"], 24 * 3600)
        self.assertEqual(settings.SIMPLE_JWT["ACCESS_TOKEN_LIFETIME"], timedelta(minutes=30))
        self.assertLessEqual(access["exp"] - access["iat"], 1800)

    def test_refresh(self):
        refresh = self.sign_in().data["refresh"]
        response = self.client.post(REFRESH, {"refresh": refresh})
        self.assertEqual(response.status_code, 200)
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {response.data['access']}")
        self.assertEqual(self.client.get(ME).status_code, 200)

    def test_refresh_refuses_bad_and_access_tokens(self):
        for token in ("nonsense", str(AccessToken.for_user(self.aline))):
            self.assertEqual(self.client.post(REFRESH, {"refresh": token}).status_code, 401)

    def test_refresh_token_does_not_open_endpoints(self):
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {RefreshToken.for_user(self.aline)}")
        self.assertEqual(self.client.get(ME).status_code, 401)

    def test_deactivated_account_loses_access_at_once(self):
        refresh = str(RefreshToken.for_user(self.aline))
        self.as_user(self.aline)
        self.aline.is_active = False
        self.aline.save()
        self.assertEqual(self.client.get(ME).status_code, 401)
        self.assertEqual(self.client.post(REFRESH, {"refresh": refresh}).status_code, 401)

    def test_deleted_account_cannot_refresh(self):
        user = self.citizen("Gone", "+250788000009")
        refresh = str(RefreshToken.for_user(user))
        user.delete()
        self.assertEqual(self.client.post(REFRESH, {"refresh": refresh}).status_code, 401)

    def test_password_change_ends_every_token(self):
        refresh = str(RefreshToken.for_user(self.aline))
        self.as_user(self.aline)
        self.aline.set_password("Another-Strong-Password-12")
        self.aline.save()
        self.assertEqual(self.client.get(ME).status_code, 401)
        self.assertEqual(self.client.post(REFRESH, {"refresh": refresh}).status_code, 401)

    def test_company_accounts_cannot_sign_in_yet(self):
        self.assertEqual(self.sign_in("owner@build.rw").status_code, 401)

    def test_sign_in_is_limited_to_10_per_minute(self):
        with patch("api.tokens.check_citizen_password", return_value=(None, 0)):
            codes = [self.sign_in(password="nope").status_code for _ in range(11)]
        self.assertEqual(codes, [401] * 10 + [429])

    def test_forged_address_does_not_avoid_the_limit(self):
        with patch("api.tokens.check_citizen_password", return_value=(None, 0)):
            for number in range(10):
                self.client.post(URL, {"username": "0788000001", "password": "x"}, HTTP_X_FORWARDED_FOR=f"10.0.0.{number}")
            last = self.client.post(URL, {"username": "0788000001", "password": "x"}, HTTP_X_FORWARDED_FOR="10.0.0.99")
        self.assertEqual(last.status_code, 429)


@override_settings(STAFF_MFA_REQUIRED=True)
class StaffTokenTests(ApiTestBase):
    def setUp(self):
        super().setUp()
        self.secret = new_totp_secret()
        self.engineer.mfa_secret, self.engineer.mfa_enabled = encrypt_secret(self.secret), True
        self.engineer.save()

    def sign_in(self, password=PASSWORD, **extra):
        return self.client.post(URL, {"username": "Engineer@gov.rw", "password": password, **extra})

    def code(self):
        return totp_code(self.secret, totp_step(self.secret))

    def test_password_and_code(self):
        self.assertEqual(self.sign_in(otp=self.code()).status_code, 200)

    def test_password_alone_is_not_enough(self):
        response = self.sign_in()
        self.assertEqual((response.status_code, response.data["detail"].code), (401, "otp_required"))

    def test_a_code_works_only_once(self):
        code = self.code()
        self.assertEqual(self.sign_in(otp=code).status_code, 200)
        self.assertEqual(self.sign_in(otp=code).status_code, 401)

    def test_wrong_codes_lock(self):
        for _ in range(5):
            StaffMFAFailure.objects.create(user=self.engineer, ip_address="127.0.0.1")
        self.assertEqual(self.sign_in(otp=self.code()).status_code, 429)

    def test_wrong_code_is_recorded(self):
        self.assertEqual(self.sign_in(otp="abc").status_code, 401)
        self.assertEqual(StaffMFAFailure.objects.filter(user=self.engineer).count(), 1)

    def test_authenticator_must_be_set_up_first(self):
        self.engineer.mfa_enabled = False
        self.engineer.save()
        self.assertEqual(self.sign_in().status_code, 403)

    def test_failures_share_the_website_lockout(self):
        for _ in range(4):
            StaffLoginFailure.objects.create(identifier_hash=email_fingerprint("engineer@gov.rw"), ip_address="127.0.0.1")
        self.assertEqual(self.sign_in(password="wrong").status_code, 401)
        self.assertEqual(self.sign_in(otp=self.code()).status_code, 429)  # the right password, but locked

    def test_temporary_password_must_be_changed_first(self):
        self.engineer.must_change_password = True
        self.engineer.save()
        self.assertEqual(self.sign_in(otp=self.code()).status_code, 403)
        self.as_user(self.engineer)
        self.assertEqual(self.client.get(ME).status_code, 401)
