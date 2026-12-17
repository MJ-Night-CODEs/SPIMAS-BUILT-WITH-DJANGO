import re
import time
from datetime import timedelta
from unittest.mock import patch
from django.test import TestCase
from django.urls import reverse
from django.contrib.staticfiles import finders
from django.test import override_settings
from django.conf import settings
from django.contrib.sessions.backends.db import SessionStore
from django.utils import timezone
from accounts.models import User
from accounts.models import StaffLoginFailure, StaffSession, StaffPasswordResetToken
from accounts.staff_security import (encrypt_secret, email_fingerprint, client_ip, session_fingerprint,
                                     new_totp_secret, totp_code, verify_totp, decrypt_secret)
from geography.models import District


class AdministratorCreationTests(TestCase):
    def test_create_superuser_makes_an_administrator(self):
        user = User.objects.create_superuser("Admin", "Very-Strong-Staff-Password-89", email="admin@gov.rw")
        self.assertTrue(user.is_superuser and user.is_staff)
        self.assertEqual(user.role, User.Role.ADMIN)


class ReportFormPageTests(TestCase):
    def open_form(self, **options):
        user = User.objects.create_user("Citizen", User.Role.CITIZEN, "A-really-strong-test-pass-42", phone_number="+250788123456", is_verified=True, is_approved=True)
        self.client.force_login(user, backend="accounts.backends.CitizenPhoneBackend")
        with override_settings(**options):
            return self.client.get(reverse("report_create"))

    def test_google_maps_is_allowed_on_this_page_only(self):
        page = self.open_form(GOOGLE_MAPS_API_KEY="test-key")
        self.assertContains(page, 'data-key="test-key"')
        self.assertIn("https://maps.googleapis.com", page["Content-Security-Policy"])
        self.assertEqual(page["Referrer-Policy"], "strict-origin-when-cross-origin")
        other = self.client.get(reverse("dashboard"))
        self.assertNotIn("googleapis", other["Content-Security-Policy"])
        self.assertEqual(other["Referrer-Policy"], "same-origin")

    def test_production_without_a_key_does_not_contact_google(self):
        page = self.open_form(GOOGLE_MAPS_API_KEY="", DEBUG=False)
        self.assertContains(page, 'data-load="false"')
        self.assertNotIn("googleapis", page["Content-Security-Policy"])


class PublicPageRenderingTests(TestCase):
    def test_homepage_contains_all_primary_sections(self):
        response = self.client.get(reverse("home"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "See an issue.")
        self.assertContains(response, "Public snapshot")
        self.assertContains(response, "Reports received")
        self.assertContains(response, "You report it")
        self.assertContains(response, "The repair is verified")
        self.assertContains(response, "Report an issue")

    def test_public_auth_pages_render_content(self):
        for url, phrase in [
            ("login", "Sign in"),
            ("staff_login", "Staff sign in"),
            ("register", "Create a citizen account"),
        ]:
            with self.subTest(url=url):
                response = self.client.get(reverse(url))
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, phrase)

    def test_homepage_styles_and_scripts_are_discoverable(self):
        for path in [
            "/static/core/tokens.css",
            "/static/core/components.css",
            "/static/core/app.js",
            "/static/core/report-map.js",
            "/static/core/icons.svg",
        ]:
            with self.subTest(path=path):
                static_path = path.removeprefix("/static/")
                self.assertIsNotNone(finders.find(static_path))


class CitizenAuthenticationFlowTests(TestCase):
    def setUp(self):
        self.district = District.objects.create(name="Gasabo", province="Kigali City")
        self.register_url = reverse("register")
        self.login_url = reverse("login")

    def register_user(self, phone="0788123456", password="A-really-strong-test-pass-42"):
        captured = {}
        data = {"full_name": "Test Citizen", "phone_number": phone, "national_id": "1199012345678901", "district": self.district.pk, "sector": "", "password": password}
        with patch("accounts.services.send_sms", side_effect=lambda _phone, message: captured.update(code=re.search(r"\d{6}", message).group())):
            response = self.client.post(self.register_url, data)
        self.assertRegex(captured.get("code", ""), r"^\d{6}$", "The SMS service should receive an OTP without logging it.")
        return response, captured["code"], ""

    def test_registration_verification_then_login_succeeds(self):
        response, code, _ = self.register_user()
        self.assertRedirects(response, reverse("verify_phone"))
        user = User.objects.get(phone_number="+250788123456")
        self.assertTrue(user.is_active)
        self.assertFalse(user.is_verified)
        verified = self.client.post(reverse("verify_phone"), {"code": code})
        self.assertRedirects(verified, reverse("dashboard"))
        user.refresh_from_db()
        self.assertTrue(user.is_verified)
        self.client.post(reverse("logout"))
        logged_in = self.client.post(self.login_url, {"username": "0788123456", "password": "A-really-strong-test-pass-42"})
        self.assertRedirects(logged_in, reverse("dashboard"))
        from django.conf import settings
        self.assertIn(settings.SESSION_COOKIE_NAME, logged_in.cookies)

    def test_login_before_verification_shows_resend_action(self):
        self.register_user()
        self.client.post(reverse("logout"))
        response = self.client.post(self.login_url, {"username": "+250788123456", "password": "A-really-strong-test-pass-42"})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Your phone number is not verified yet. Verify it to continue")
        self.assertContains(response, "Resend code")

    def test_wrong_password_shows_generic_error(self):
        self.register_user()
        user = User.objects.get(phone_number="+250788123456")
        user.is_verified = True
        user.save(update_fields=["is_verified"])
        response = self.client.post(self.login_url, {"username": "0788123456", "password": "wrong-password"})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Wrong phone number or password.")

    def test_login_accepts_all_supported_phone_formats(self):
        user = User.objects.create_user("Citizen", User.Role.CITIZEN, "A-really-strong-test-pass-42", phone_number="+250788123456", is_verified=True, is_approved=True)
        self.assertTrue(user.check_password("A-really-strong-test-pass-42"))
        for number in ["0788123456", "788123456", "+250788123456", "250788123456"]:
            with self.subTest(number=number):
                response = self.client.post(self.login_url, {"username": number, "password": "A-really-strong-test-pass-42"})
                self.assertRedirects(response, reverse("dashboard"))
                self.client.post(reverse("logout"))

    def test_logout_is_post_only_audited_and_redirects_home(self):
        user = User.objects.create_user("Citizen", User.Role.CITIZEN, "A-really-strong-test-pass-42", phone_number="+250788123456", is_verified=True, is_approved=True)
        self.client.force_login(user, backend="accounts.backends.CitizenPhoneBackend")
        get_response = self.client.get(reverse("logout"))
        self.assertEqual(get_response.status_code, 405)
        post_response = self.client.post(reverse("logout"), follow=True)
        self.assertEqual(post_response.status_code, 200)
        self.assertEqual(post_response.redirect_chain[-1][0], reverse("home"))
        self.assertContains(post_response, "You have been signed out.")
        from audit.models import AuditLog
        self.assertTrue(AuditLog.objects.filter(actor=user, action="logout").exists())


@override_settings(STAFF_EMAIL_DOMAINS=["gov.rw", "parliament.gov.rw", "mininfra.gov.rw"])
class StaffPortalSecurityTests(TestCase):
    password = "Very-Strong-Staff-Password-89"

    def make_staff(self, role=User.Role.ENGINEER, email="staff@gov.rw"):
        return User.objects.create_user("Test Staff", role, self.password, email=email, is_active=True, is_approved=True, is_verified=True)

    def form_data(self, email="staff@gov.rw", password=None, **extra):
        if settings.STAFF_SESSION_COOKIE_NAME not in self.client.cookies:
            self.client.get(reverse("staff_login"))
        return {"username": email, "password": password or self.password, **extra}

    def force_staff_login(self, user):
        self.client.force_login(user, backend="accounts.backends.StaffEmailBackend")
        self.client.cookies[settings.STAFF_SESSION_COOKIE_NAME] = self.client.cookies[settings.SESSION_COOKIE_NAME].value
        self.client.cookies["spimas_portal"] = "staff"

    def staff_session(self):
        return SessionStore(self.client.cookies[settings.STAFF_SESSION_COOKIE_NAME].value)

    def test_staff_form_is_institutional_email_only(self):
        page = self.client.get(reverse("staff_login"))
        self.assertContains(page, "Institutional email")
        self.assertNotContains(page, "Email or phone")
        self.assertNotContains(page, 'name="phone_number"')
        self.assertContains(page, 'autocomplete="current-password"')
        failed = self.client.post(reverse("staff_login"), self.form_data(password="wrong-password"))
        self.assertIn(settings.STAFF_SESSION_COOKIE_NAME, failed.cookies)
        self.assertIn("Content-Security-Policy", page.headers)
        self.assertEqual(page.headers["Cache-Control"], "no-store, no-cache, must-revalidate, max-age=0")

    def test_honeypot_is_rejected(self):
        self.make_staff()
        response = self.client.post(reverse("staff_login"), self.form_data(website="filled"))
        self.assertContains(response, "Invalid credentials or account unavailable")

    def test_submitting_the_sign_in_form_twice_still_signs_in(self):
        self.make_staff()
        data = self.form_data()
        second = self.client_class()
        second.cookies.load({name: morsel.value for name, morsel in self.client.cookies.items()})
        for client in (self.client, second):
            self.assertRedirects(client.post(reverse("staff_login"), data), reverse("staff_mfa"))
        self.assertFalse(StaffLoginFailure.objects.exists())

    def test_abandoned_setup_shows_new_recovery_codes_and_keeps_the_key(self):
        user = self.make_staff()
        seen = []
        for _ in range(2):
            self.client = self.client_class()
            self.client.post(reverse("staff_login"), self.form_data())
            seen.append(self.client.get(reverse("staff_mfa")).context)
        self.assertEqual(seen[0]["secret"], seen[1]["secret"])
        self.assertEqual(len(seen[1]["recovery_codes"]), 10)
        self.assertEqual(user.staff_recovery_codes.count(), 10)

    def test_security_question_appears_after_three_failures_and_can_be_answered(self):
        self.make_staff()
        for _ in range(3):
            page = self.client.post(reverse("staff_login"), self.form_data(password="wrong-password"))
        self.assertContains(page, "What is")
        page = self.client.post(reverse("staff_login"), self.form_data(captcha_answer="0"))
        self.assertContains(page, "Answer the security question")
        self.assertEqual(StaffLoginFailure.objects.count(), 3)
        question = self.staff_session()["staff_captcha"]
        done = self.client.post(reverse("staff_login"), self.form_data(captcha_answer=str(question["a"] + question["b"])))
        self.assertRedirects(done, reverse("staff_mfa"))

    def test_demo_mode_can_skip_the_authenticator_code(self):
        user = self.make_staff(User.Role.ADMIN, "boss@gov.rw")
        User.objects.filter(pk=user.pk).update(is_superuser=True)
        demo = {"DEBUG": True, "AUTH_MODE": "demo", "SMS_BACKEND": "console", "STAFF_MFA_REQUIRED": False}
        panel = reverse("admin_home")
        with override_settings(**demo):
            self.client.post(reverse("staff_login"), self.form_data(user.email, "wrong-password"))
            self.assertEqual(self.client.get(panel).status_code, 302)
            page = self.client.post(reverse("staff_login"), self.form_data(user.email, next=panel), follow=True)
            self.assertEqual(page.redirect_chain[-1][0], panel)
            self.assertEqual(page.status_code, 200)
            session = self.staff_session()
            session["staff_mfa_verified_at"] = time.time() - 16 * 60
            session.save()
            self.assertEqual(self.client.get(panel).status_code, 200)
        # Codes switched back on: the session opened without one ends.
        with override_settings(**{**demo, "STAFF_MFA_REQUIRED": True}):
            self.assertRedirects(self.client.get(panel), reverse("staff_login"))

    def test_authenticator_code_stays_on_outside_demo_mode(self):
        user = self.make_staff()
        demo = {"DEBUG": True, "AUTH_MODE": "demo", "SMS_BACKEND": "console", "STAFF_MFA_REQUIRED": False}
        for unsafe in ({"DEBUG": False}, {"AUTH_MODE": "production"}, {"SMS_BACKEND": "africastalking"}):
            with self.subTest(unsafe), override_settings(**{**demo, **unsafe}):
                self.client = self.client_class()
                self.client.post(reverse("staff_login"), self.form_data(user.email))
                self.assertContains(self.client.get(reverse("staff_mfa")), "authenticator app")
                self.assertRedirects(self.client.get(reverse("dashboard")), reverse("staff_mfa"))

    def test_admin_url_is_not_default_admin_path(self):
        from django.urls import reverse
        self.assertNotEqual(reverse("admin:index"), "/admin/")
        response = self.client.get("/admin/")
        self.assertEqual(response.status_code, 404)

    def test_unknown_email_and_wrong_password_same_generic_response(self):
        self.make_staff()
        unknown = self.client.post(reverse("staff_login"), self.form_data("missing@gov.rw", "Wrong-Pass-89!"))
        wrong = self.client.post(reverse("staff_login"), self.form_data("staff@gov.rw", "Wrong-Pass-89!"))
        self.assertEqual(unknown.status_code, wrong.status_code)
        self.assertContains(unknown, "Invalid credentials or account unavailable")
        self.assertContains(wrong, "Invalid credentials or account unavailable")
        self.assertNotContains(unknown, "missing@gov.rw")
        self.assertNotContains(wrong, "staff@gov.rw")
        self.assertLessEqual(abs(len(unknown.content) - len(wrong.content)), 16)

    def test_citizen_cannot_sign_in_as_staff_or_staff_as_citizen(self):
        citizen = User.objects.create_user("Citizen", User.Role.CITIZEN, self.password, phone_number="+250788123456", email="citizen@gov.rw", is_verified=True, is_approved=True)
        staff = self.make_staff()
        staff_response = self.client.post(reverse("staff_login"), self.form_data(citizen.email))
        self.assertEqual(staff_response.status_code, 200)
        self.assertContains(staff_response, "Invalid credentials or account unavailable")
        citizen_response = self.client.post(reverse("login"), {"username": staff.email, "password": self.password})
        self.assertEqual(citizen_response.status_code, 200)
        self.assertContains(citizen_response, "Wrong phone number or password.")

    def test_staff_backend_has_no_phone_identifier_path(self):
        staff = self.make_staff()
        staff.phone_number = "+250788123456"
        staff.save(update_fields=["phone_number"])
        from accounts.backends import StaffEmailBackend
        self.assertIsNone(StaffEmailBackend().authenticate(None, username="0788123456", password=self.password))

    def test_lockout_after_five_failures_and_ip_rate_limit(self):
        user = self.make_staff()
        for email in (user.email, "missing@gov.rw"):
            StaffLoginFailure.objects.all().delete()
            self.client = self.client_class()
            for _ in range(5):
                page = self.client.post(reverse("staff_login"), self.form_data(email, "wrong-password"))
                question = self.staff_session().get("staff_captcha")
                if question:
                    page = self.client.post(reverse("staff_login"), self.form_data(
                        email, "wrong-password", captcha_answer=str(question["a"] + question["b"])))
            self.assertContains(page, "Too many failed attempts. Try again in 30 minutes.")
            locked = self.client.post(reverse("staff_login"), self.form_data(email))
            self.assertContains(locked, "Too many failed attempts")
            # Waiting attempts do not extend the lockout.
            self.assertEqual(StaffLoginFailure.objects.filter(identifier_hash=email_fingerprint(email), ip_address="127.0.0.1").count(), 5)
        StaffLoginFailure.objects.bulk_create([
            StaffLoginFailure(identifier_hash=f"rate-{n}", ip_address="127.0.0.1") for n in range(10)
        ])
        rate_limited = self.client.get(reverse("staff_login"))
        self.assertEqual(rate_limited.status_code, 429)

    def test_proxy_ip_is_ignored_unless_remote_is_trusted(self):
        request = self.client.get("/", HTTP_X_FORWARDED_FOR="203.0.113.99").wsgi_request
        self.assertEqual(client_ip(request), "127.0.0.1")
        with override_settings(TRUSTED_PROXY_CIDRS=["127.0.0.1/32"]):
            trusted_request = self.client.get("/", HTTP_X_FORWARDED_FOR="203.0.113.99").wsgi_request
            self.assertEqual(client_ip(trusted_request), "203.0.113.99")

    def test_mfa_gate_totp_replay_and_session_rotation(self):
        user = self.make_staff()
        secret = new_totp_secret()
        user.mfa_secret = encrypt_secret(secret)
        user.save(update_fields=["mfa_secret"])
        self.force_staff_login(user)
        before = self.staff_session().session_key
        gated = self.client.get(reverse("dashboard"))
        self.assertRedirects(gated, reverse("staff_mfa"), fetch_redirect_response=False)
        code = totp_code(secret, int(time.time() // 30))
        verified = self.client.post(reverse("staff_mfa"), {"code": code})
        self.assertEqual(verified.status_code, 302)
        after = self.staff_session().session_key
        self.assertNotEqual(before, after)
        self.assertTrue(StaffSession.objects.filter(user=user, session_key_hash=session_fingerprint(after)).exists())
        replay = self.client.post(reverse("staff_mfa"), {"code": code})
        self.assertEqual(replay.status_code, 200)
        self.assertContains(replay, "Invalid verification code")

    def test_mfa_locks_after_five_failures_per_user_and_ip(self):
        user = self.make_staff()
        user.mfa_secret = encrypt_secret(new_totp_secret())
        user.save(update_fields=["mfa_secret"])
        secret = decrypt_secret(user.mfa_secret)
        bad_code = "000000"
        while verify_totp(secret, bad_code) is not None:
            bad_code = f"{(int(bad_code) + 1) % 1_000_000:06d}"
        self.force_staff_login(user)
        for _ in range(5):
            response = self.client.post(reverse("staff_mfa"), {"code": bad_code})
            self.assertEqual(response.status_code, 200)
        locked = self.client.get(reverse("staff_mfa"))
        self.assertEqual(locked.status_code, 302)
        self.assertEqual(locked.url, reverse("staff_login"))

    def test_open_redirect_is_rejected_and_login_rotates_session(self):
        user = self.make_staff()
        self.client.post(reverse("staff_login"), self.form_data(password="wrong-password"))
        before = self.staff_session().session_key
        response = self.client.post(reverse("staff_login"), self.form_data(user.email, next="https://attacker.example/"))
        self.assertEqual(response.status_code, 302, f"{response.context.get('form').errors}; {response.context.get('form').cleaned_data}" if response.context else "redirect expected")
        self.assertEqual(response.url, reverse("staff_mfa"))
        self.assertNotEqual(before, self.staff_session().session_key)
        self.assertEqual(self.staff_session()["staff_pending_next"], "/dashboard/")
        self.assertIn(settings.STAFF_SESSION_COOKIE_NAME, response.cookies)
        enrollment = self.client.get(reverse("staff_mfa"))
        self.assertContains(enrollment, "authenticator app")
        self.assertContains(enrollment, "Save these one-time recovery codes now")
        user.refresh_from_db()
        secret = decrypt_secret(user.mfa_secret)
        before_mfa = self.staff_session().session_key
        verified = self.client.post(reverse("staff_mfa"), {"code": totp_code(secret, int(time.time() // 30))})
        self.assertRedirects(verified, reverse("dashboard"), fetch_redirect_response=False)
        self.assertNotEqual(before_mfa, self.staff_session().session_key)
        user.refresh_from_db()
        self.assertTrue(user.mfa_enabled)

    def test_idle_timeout_and_post_only_logout(self):
        user = self.make_staff()
        self.force_staff_login(user)
        session = self.staff_session()
        session["staff_mfa_verified_at"] = time.time()
        session["staff_session_started"] = time.time()
        session["staff_last_activity"] = time.time() - 16 * 60
        session["staff_ua_hash"] = __import__("hashlib").sha256(b"").hexdigest()
        session.save()
        self.client.cookies[settings.STAFF_SESSION_COOKIE_NAME] = session.session_key
        StaffSession.objects.create(user=user, session_key_hash=session_fingerprint(session.session_key))
        timed_out = self.client.get(reverse("dashboard"))
        self.assertEqual(timed_out.status_code, 302)
        self.assertEqual(timed_out.url, reverse("staff_login"))
        self.force_staff_login(user)
        self.assertEqual(self.client.get(reverse("staff_logout")).status_code, 405)
        self.assertEqual(self.client.post(reverse("staff_logout")).status_code, 302)

    def test_pac_cannot_write_admin_actions(self):
        pac = self.make_staff(User.Role.PAC, "member@parliament.gov.rw")
        self.force_staff_login(pac)
        session = self.staff_session()
        session["staff_mfa_verified_at"] = time.time()
        session["staff_session_started"] = time.time()
        session["staff_last_activity"] = time.time()
        session["staff_ua_hash"] = __import__("hashlib").sha256(b"").hexdigest()
        session.save()
        self.client.cookies[settings.STAFF_SESSION_COOKIE_NAME] = session.session_key
        StaffSession.objects.create(user=pac, session_key_hash=session_fingerprint(session.session_key))
        for path in ("/admin-panel/companies/1/approve/", "/reports/1/decision/", "/workorders/1/update/"):
            with self.subTest(path=path):
                response = self.client.post(path)
                self.assertEqual(response.status_code, 403)

    def test_staff_sign_out_everywhere_revokes_sessions(self):
        user = self.make_staff()
        self.force_staff_login(user)
        session = self.staff_session()
        session["staff_mfa_verified_at"] = time.time()
        session["staff_session_started"] = time.time()
        session["staff_last_activity"] = time.time()
        session["staff_ua_hash"] = __import__("hashlib").sha256(b"").hexdigest()
        session.save()
        self.client.cookies[settings.STAFF_SESSION_COOKIE_NAME] = session.session_key
        StaffSession.objects.create(user=user, session_key_hash=session_fingerprint(session.session_key))
        page = self.client.get(reverse("staff_sessions"))
        self.assertEqual(page.status_code, 200)
        response = self.client.post(reverse("staff_sessions"))
        self.assertRedirects(response, reverse("staff_login"), fetch_redirect_response=False)
        self.assertFalse(StaffSession.objects.filter(user=user).exists())

    def test_admin_issued_password_reset_is_single_use_and_forces_change(self):
        user = self.make_staff()
        token = "reset-code-that-is-never-logged"
        reset = StaffPasswordResetToken.objects.create(
            user=user, token_hash=__import__("hashlib").sha256(token.encode()).hexdigest(),
            expires_at=timezone.now() + timedelta(minutes=15),
        )
        payload = {"email": user.email, "reset_code": token,
                   "new_password": "Another-Very-Strong-Password-67",
                   "confirm_password": "Another-Very-Strong-Password-67"}
        response = self.client.post(reverse("staff_password_reset"), payload)
        self.assertRedirects(response, reverse("staff_login"), fetch_redirect_response=False)
        user.refresh_from_db()
        reset.refresh_from_db()
        self.assertTrue(user.check_password(payload["new_password"]))
        self.assertTrue(user.must_change_password)
        self.assertIsNotNone(reset.used_at)
        replay = self.client.post(reverse("staff_password_reset"), payload)
        self.assertEqual(replay.status_code, 400)
        self.assertContains(replay, "invalid or expired", status_code=400)

    def test_staff_logout_requires_csrf_token(self):
        from django.test import Client
        client = Client(enforce_csrf_checks=True)
        page = client.get(reverse("staff_login"))
        self.assertEqual(page.status_code, 200)
        rejected = client.post(reverse("staff_logout"))
        self.assertEqual(rejected.status_code, 403)

