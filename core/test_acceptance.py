"""Step-up for staff API changes, account enumeration, the audit archive, monitoring and delivery."""
import hashlib
import json
import re
import time
from io import BytesIO, StringIO
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError, URLError

from django.core import mail
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import CommandError, call_command
from django.db import connection
from django.test import Client, SimpleTestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken

from accounts.models import CitizenLoginFailure, OTPCode, StaffLoginFailure, StepUpGrant, User
from accounts.sms import SMSDeliveryError, send_sms
from accounts.staff_security import encrypt_secret, new_totp_secret, totp_code
from api.tests.base import PASSWORD, ApiTestBase
from api.tests.test_endpoints import picture
from audit import archive
from audit.models import AuditLog
from core.test_admin import AdminAreaTests as StaffPages
from reports.models import Report, Tag
from workorders.models import Company, WorkOrder

sign_in_staff = StaffPages.sign_in
del StaffPages


class StepUpTests(ApiTestBase):
    client_class = APIClient  # nothing is confirmed automatically here

    def setUp(self):
        super().setUp()
        self.secret, self.step = new_totp_secret(), int(time.time() // 30) - 1
        User.objects.filter(pk__in=[self.engineer.pk, self.admin.pk, self.minister.pk]).update(mfa_secret=encrypt_secret(self.secret), mfa_enabled=True)
        self.path = f"/api/v1/reports/{self.report.pk}/decision/"
        self.sign_in(self.engineer)

    def sign_in(self, user):
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {RefreshToken.for_user(user).access_token}")

    def code(self):
        """A new code each time: rewinding the last used step stands for waiting 30 seconds."""
        User.objects.update(last_totp_step=-1)
        return totp_code(self.secret, int(time.time() // 30))

    def confirm(self, path=None, data=None, method="POST", code=None, version="v1"):
        return self.client.post(f"/api/{version}/step-up/", {"otp": code or self.code(), "method": method, "path": path or self.path, "data": data or {"action": "review"}}, format="json")

    def token(self, *args, **kwargs):
        return self.confirm(*args, **kwargs).data["step_up"]

    def decide(self, token=None, path=None, data=None):
        return self.client.post(path or self.path, data or {"action": "review"}, format="json", **({"HTTP_X_STEP_UP": token} if token else {}))

    def status(self):
        return Report.objects.get(pk=self.report.pk).status

    def assert_refused(self, response):
        self.assertEqual((response.status_code, response.data["code"]), (403, "step_up_required"))
        self.assertEqual(self.status(), "submitted")

    def test_a_token_alone_changes_nothing(self):
        order = WorkOrder.objects.create(report=self.new_report(self.bosco, status="assigned"), company=self.company, assigned_by=self.engineer)
        for user in (self.engineer, self.minister, self.admin):
            self.sign_in(user)
            for version in ("v1", "v2"):
                self.assert_refused(self.decide(path=self.path.replace("v1", version)))
                self.assert_refused(self.decide(path=self.path.replace("v1", version), token="made-up"))
        for version in ("v1", "v2"):
            for method, path in (("patch", f"workorders/{order.pk}/"), ("put", f"workorders/{order.pk}/"), ("post", "tags/"), ("patch", f"tags/{self.flooding.pk}/"),
                                 ("delete", f"tags/{self.flooding.pk}/"), ("post", "categories/"), ("delete", f"categories/{self.bridge.pk}/")):
                with self.subTest(f"{version} {method} {path}"):
                    self.assert_refused(getattr(self.client, method)(f"/api/{version}/{path}", {"status": "completed", "name": "X"}, format="json"))
        self.assertEqual((WorkOrder.objects.get().status, Tag.objects.count()), ("assigned", 2))

    def test_confirmed_decision_works_and_is_recorded(self):
        for version, report in (("v1", self.report), ("v2", self.new_report(self.bosco))):
            path, data = f"/api/{version}/reports/{report.pk}/decision/", {"action": "reject", "note": "Duplicate"}
            done = self.decide(self.token(path, data, version=version), path, data)
            self.assertEqual((done.status_code, done.data["status"]), (200, "rejected"))
        grant = StepUpGrant.objects.latest("pk")
        self.assertEqual(list(AuditLog.objects.filter(actor=self.engineer, action__startswith="api_step_up").order_by("pk").values_list("action", flat=True)), ["api_step_up_confirmed", "api_step_up_used"] * 2)
        entry = AuditLog.objects.filter(action="report_status_changed").latest("pk")
        self.assertEqual((entry.new_value["decision"], entry.new_value["note"], entry.new_value["channel"], entry.ip_address), ("reject", "Duplicate", "api", "127.0.0.1"))
        self.assertIn(f"confirmation {grant.pk}", entry.new_value["confirmed"])

    def test_confirmation_is_for_one_exact_request(self):
        other = self.new_report(self.bosco)
        for change in ({"path": self.path.replace("v1", "v2")}, {"path": f"/api/v1/reports/{other.pk}/decision/"}, {"data": {"action": "reject", "note": "No"}}, {"data": {"action": "review", "company": 1}}):
            with self.subTest(change):
                token = self.token()
                self.assert_refused(self.decide(token, **change))
                self.assert_refused(self.decide(token))  # trying it elsewhere used it up
        self.assert_refused(self.client.delete(f"/api/v1/tags/{self.flooding.pk}/", HTTP_X_STEP_UP=self.token()))
        self.assertEqual(Report.objects.filter(status="submitted").count(), 2)

    def test_works_once_for_two_minutes_and_one_person(self):
        token = self.token()
        self.sign_in(self.admin)
        self.assert_refused(self.decide(token))
        self.sign_in(self.engineer)
        StepUpGrant.objects.update(expires_at=timezone.now())
        self.assert_refused(self.decide(token))
        token = self.token()
        self.assertEqual(self.decide(token).status_code, 200)
        Report.objects.update(status="submitted")
        self.assert_refused(self.decide(token))
        self.assertTrue(110 < self.confirm().data["expires_in"] <= 120)

    def test_codes(self):
        code = self.code()
        self.assertEqual(self.confirm(code=code).status_code, 200)
        self.assertEqual(self.confirm(code=code).status_code, 401)  # the same code again
        self.assertEqual([self.confirm(code="000000").status_code for _ in range(5)], [401] * 4 + [429])
        self.assertEqual(self.confirm().status_code, 429)  # also a right one, now

    def test_who_and_what_can_be_confirmed(self):
        for data in ({"path": "/api/v1/reports/1/decision/?x=1"}, {"path": "https://evil.example/api/v1/tags/"}, {"path": "/admin-panel/"}, {"method": "GET"}, {"data": "text"}):
            self.assertEqual(self.client.post("/api/v1/step-up/", {"otp": self.code(), "method": "POST", "path": self.path, **data}, format="json").status_code, 400, data)
        self.sign_in(self.aline)
        self.assertEqual(self.confirm().status_code, 403)
        self.client.credentials()
        self.assertEqual(self.confirm().status_code, 401)

    def test_ending_access_ends_confirmations(self):
        from accounts.staff_security import end_access
        token = self.token()
        end_access(self.engineer)
        self.assertEqual(self.decide(token).status_code, 401)
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {self.fresh_token()}")
        self.assert_refused(self.decide(token))

    def fresh_token(self):
        refresh = RefreshToken.for_user(self.engineer)
        refresh["ver"] = User.objects.get(pk=self.engineer.pk).token_version
        return refresh.access_token

    def test_a_right_confirmation_does_not_give_more_rights(self):
        self.sign_in(self.engineer)
        self.assertEqual(self.client.post("/api/v1/tags/", {"name": "X"}, format="json", HTTP_X_STEP_UP=self.token("/api/v1/tags/", {"name": "X"})).status_code, 403)
        User.objects.filter(pk=self.engineer.pk).update(district=self.huye)
        self.assertEqual(self.decide(self.token()).status_code, 404)

    def test_photo_is_part_of_the_confirmation(self):
        self.sign_in(self.admin)
        order = WorkOrder.objects.create(report=self.new_report(self.bosco, status="assigned"), company=self.company, assigned_by=self.engineer)
        path, photo = f"/api/v1/workorders/{order.pk}/", picture().read()
        data = {"status": "completed", "evidence_photo": f"sha256:{hashlib.sha256(photo).hexdigest()}"}
        for content, code in ((photo + b"x", 403), (photo, 200)):
            sent = self.client.patch(path, {"status": "completed", "evidence_photo": SimpleUploadedFile("a.png", content)}, format="multipart", HTTP_X_STEP_UP=self.token(path, data, "PATCH"))
            self.assertEqual(sent.status_code, code)

    def test_citizens_and_profiles_need_no_code(self):
        self.assertIn(self.client.put(f"/api/v1/profiles/{self.profile(self.engineer)}/", {"bio": "Hi"}, format="json").status_code, (200, 201))
        self.sign_in(self.aline)
        self.assertEqual(self.client.patch(f"/api/v1/reports/{self.report.pk}/", {"description": "New"}, format="json").status_code, 200)

    @staticmethod
    def profile(user):
        from accounts.models import Profile
        return Profile.objects.get_or_create(user=user)[0].pk

    @override_settings(ADMIN_ALERT_EMAILS=["alerts@gov.rw"])
    def test_repeated_attempts_alert_the_administrators(self):
        for _ in range(4):
            self.decide()
        self.assertEqual([m.subject for m in mail.outbox], ["SPIMAS security alert"])
        self.assertIn("a token may be stolen", mail.outbox[0].body)
        self.assertEqual(AuditLog.objects.filter(action="security_alert").count(), 1)

    def test_website_asks_for_a_recent_code_everywhere(self):
        order = WorkOrder.objects.create(report=self.new_report(self.bosco, status="assigned"), company=self.company, assigned_by=self.engineer)
        self.client = Client()
        sign_in_staff(self, self.admin)
        from django.conf import settings
        from django.contrib.sessions.backends.db import SessionStore
        session = SessionStore(self.client.cookies[settings.STAFF_SESSION_COOKIE_NAME].value)
        session["staff_mfa_verified_at"] = time.time() - 16 * 60
        session.save()
        for url, data in ((reverse("report_decision", args=[self.report.pk]), {"action": "review"}), (reverse("workorder_update", args=[order.pk]), {"status": "completed"}),
                          (reverse("admin_categories"), {"name": "X"}), (f"/{settings.STAFF_ADMIN_URL}reports/tag/add/", {"name": "X"})):
            self.assertRedirects(self.client.post(url, data), reverse("staff_mfa"), fetch_redirect_response=False)
        self.assertEqual((self.status(), WorkOrder.objects.get().status), ("submitted", "assigned"))


@override_settings(DEBUG=False, AUTH_MODE="production", SMS_BACKEND="africastalking")
class EnumerationTests(ApiTestBase):
    """The same request for a known and an unknown person must give the same answer."""
    NEW = "0788777001"

    def setUp(self):
        super().setUp()
        self.sent = []
        patcher = patch("accounts.services.send_sms", side_effect=lambda phone, text: self.sent.append(text))
        patcher.start()
        self.addCleanup(patcher.stop)
        User.objects.filter(pk=self.bosco.pk).update(national_id="1199080012345678")
        User.objects.create_user("Una Verified", "citizen", PASSWORD, phone_number="0788777002")
        User.objects.filter(pk=self.citizen("Dea Ctivated", "0788777003").pk).update(is_active=False)

    def answers(self, *requests):
        """Every status, address, page text and cookie name that a new browser gets."""
        browser, seen = Client(), []
        for url, data in requests:
            page = browser.post(url, data, follow=True)
            text = re.sub(r"\+?2?5?0?788\d{6}|\d{16}|value=\"\w{64}\"|nonce=\"[^\"]+\"|data-(expires|resend)-in=\"\d+\"", "", page.content.decode())
            seen.append((page.redirect_chain, page.status_code, text, sorted(browser.cookies)))
        return seen

    def registration(self, phone, **extra):
        return reverse("register"), {"full_name": "Some Body", "phone_number": phone, "password": "Quite-Another-Secret-73", "district": self.gasabo.pk, "sector": self.remera.pk, **extra}

    def test_registration(self):
        code = (reverse("verify_phone"), {"code": "000000"})
        expected = self.answers(self.registration(self.NEW), code, code, self.registration(self.NEW))
        before = User.objects.count()
        for phone in ("0788000001", "0788777002", "0788777003"):  # verified, unverified, deactivated
            self.assertEqual(self.answers(self.registration(phone), code, code, self.registration(phone)), expected, phone)
        used_id = self.answers(self.registration("0788777009", national_id="1199080012345678"), code, code, self.registration("0788777009", national_id="1199080012345678"))
        self.assertEqual(used_id, expected)
        self.assertEqual(User.objects.count(), before)
        self.assertEqual(["code is" in text for text in self.sent], [True, False, False, False, False])
        self.assertTrue(User.objects.get(pk=self.aline.pk).check_password(PASSWORD))

    def test_a_decoy_code_never_works(self):
        browser = Client()
        with patch("accounts.services._new_code", return_value="123456"):
            browser.post(*self.registration("0788000001"))
        self.assertContains(browser.post(reverse("verify_phone"), {"code": "123456"}), "That code is wrong")
        self.assertNotIn("_auth_user_id", browser.session)

    def test_resend_and_recovery(self):
        for url in (reverse("resend_phone_code"), reverse("password_forgot")):
            expected = self.answers((url, {"phone_number": "0788999999"}), (url, {"phone_number": "0788999999"}))
            for phone in ("0788000001", "0788777002", "0788777003"):
                self.assertEqual(self.answers((url, {"phone_number": phone}), (url, {"phone_number": phone})), expected, (url, phone))
        reset = (reverse("password_reset"), {"code": "000000", "new_password": "Quite-Another-Secret-73", "confirm_password": "Quite-Another-Secret-73"})
        self.assertEqual(*(self.answers((reverse("password_forgot"), {"phone_number": phone}), *[reset] * 6) for phone in ("0788000002", "0788999998")))

    def test_sign_in(self):
        for url in (reverse("login"), "/api/v1/token/", "/api/v2/token/"):
            tries = []
            for phone in ("0788000001", "0788777002", "0788777003", "0788999997"):
                cache.clear()  # Each account gets a new address and no earlier failures.
                CitizenLoginFailure.objects.all().delete()
                tries.append([self.answers((url, {"username": phone, "password": "wrong"}))[0] for _ in range(6)])
            self.assertEqual(tries[0][-1][1], 200 if url == reverse("login") else 429)
            for number, group in enumerate(zip(*tries), 1):
                for answer in group:
                    self.assertEqual(answer, group[-1], (url, number))

    @override_settings(STAFF_EMAIL_DOMAINS=["gov.rw"])
    def test_staff_sign_in_and_reset(self):
        reset = {"reset_code": "made-up", "new_password": "Quite-Another-Secret-73", "confirm_password": "Quite-Another-Secret-73"}
        for url, data in ((reverse("staff_login"), {"password": "wrong"}), (reverse("staff_password_reset"), reset), ("/api/v1/token/", {"password": "wrong"})):
            tries = []
            for email in (self.engineer.email, "nobody@gov.rw"):
                cache.clear()
                StaffLoginFailure.objects.all().delete()
                tries.append(self.answers(*[(url, {"username": email, "email": email, **data})] * 7))
            known, unknown = (re.sub(r"is \d+ [+-] \d+\?", "is SUM?", json.dumps(answers)).replace(email, "EMAIL") for answers, email in zip(tries, (self.engineer.email, "nobody@gov.rw")))
            self.assertEqual(known, unknown, url)

    def test_company_application(self):
        def apply(email, phone, number):
            return self.answers((reverse("company_apply"), {"name": "New Co", "registration_number": number, "contact_person": "N", "phone": phone, "district": self.gasabo.pk, "email": email, "password": "Quite-Another-Secret-73"}))
        expected = apply("new@build.rw", "0788111222", "R2")
        for data in (("OWNER@build.rw", "0788111223", "R3"), ("a@build.rw", "+250788000001", "R4"), ("b@build.rw", "0788111224", "R1")):
            self.assertEqual(apply(*data), expected)
        self.assertEqual(Company.objects.count(), 2)
        self.assertEqual([m.to for m in mail.outbox], [["owner@build.rw"], ["a@build.rw"], ["b@build.rw"]])

    def test_same_password_work_for_everybody(self):
        """Password hashing takes nearly all of the time, so the number of hashes must not depend on the account."""
        import django.contrib.auth.hashers as hashers
        hasher = type(hashers.get_hasher())
        def hashes(url, data):
            with patch.object(hasher, "encode", autospec=True, side_effect=hasher.encode) as encode, patch.object(hasher, "verify", autospec=True, side_effect=hasher.verify) as verify:
                Client().post(url, data)
            CitizenLoginFailure.objects.all().delete()
            return encode.call_count + verify.call_count
        for make in (self.registration, lambda phone: (reverse("password_forgot"), {"phone_number": phone}), lambda phone: (reverse("resend_phone_code"), {"phone_number": phone}),
                     lambda phone: (reverse("login"), {"username": phone, "password": "wrong"})):
            OTPCode.objects.all().delete()
            counts = {hashes(*make(phone)) for phone in ("0788000001", "0788777002", "0788777003", "0788666001")}
            self.assertEqual(len(counts), 1, (make(1)[0], counts))
            User.objects.filter(phone_number="+250788666001").delete()

    def test_phone_numbers_cannot_be_changed_by_citizens(self):
        """There is no such page. If one is added, it must verify the new number and ask for the password."""
        self.as_user(self.aline)
        for version in ("v1", "v2"):
            for path in ("me/", f"users/{self.aline.pk}/", f"profiles/{StepUpTests.profile(self.aline)}/"):
                for method in ("put", "patch"):
                    getattr(self.client, method)(f"/api/{version}/{path}", {"phone_number": "0788999999", "user": {"phone_number": "0788999999"}}, format="json")
        sign_in_staff(self, self.admin)
        self.client.post(reverse("admin_user", args=[self.aline.pk]), {"action": "edit", "full_name": "X", "phone_number": "0788999999", "email": "x@gov.rw", "role": "pac"})
        self.assertEqual(User.objects.get(pk=self.aline.pk).phone_number, "+250788000001")


class ArchiveTests(ApiTestBase):
    """The archive is a table in the test database here. DEPLOYMENT.md tells how to check the rights on the separate one."""
    def setUp(self):
        super().setUp()
        with connection.cursor() as cursor:
            cursor.execute("create table spimas_audit_archive (position bigint primary key, source_id bigint unique, record text, hash char(64))")
        patcher = patch.object(archive, "ALIAS", "default")
        patcher.start()
        self.addCleanup(patcher.stop)
        for number in range(4):
            AuditLog.objects.create(actor=self.aline, action=f"event_{number}", entity_type="user", new_value={"é": number, "b": 1.5})

    def sql(self, text, *values):
        with connection.cursor() as cursor:
            cursor.execute(text, values)

    def test_ships_each_entry_once(self):
        self.assertEqual((archive.ship(), archive.ship()), (4, 0))
        AuditLog.objects.create(action="later", entity_type="user")
        self.assertEqual(archive.ship(), 1)
        self.assertEqual(archive.verify()[0], [])

    def test_finds_changes_in_the_site_database(self):
        archive.ship()
        first, second = AuditLog.objects.order_by("pk")[:2]
        self.sql("update audit_auditlog set action = 'harmless' where id = %s", first.pk)
        self.sql("delete from audit_auditlog where id = %s", second.pk)
        self.assertEqual(archive.verify()[0], [f"entry {first.pk} (harmless) was altered in the site's database", f"entry {second.pk} was deleted from the site's database"])

    def test_finds_entries_that_were_never_archived(self):
        self.sql("update audit_auditlog set created_at = %s", timezone.now() - timezone.timedelta(hours=1))
        self.assertEqual(len(archive.verify()[0]), 4)

    def test_finds_changes_in_the_archive(self):
        archive.ship()
        head = archive.verify()[1]
        self.assertEqual(archive.verify(head)[0], [])
        self.sql("update spimas_audit_archive set record = 'x' where position = 2")
        self.assertIn("position 2", " ".join(archive.verify()[0]))
        self.sql("delete from spimas_audit_archive where position >= 2")
        archive.ship()  # somebody cut the archive and let it fill again
        self.assertEqual(archive.verify()[0], [])
        with patch.object(archive, "as_text", side_effect=lambda entry: json.dumps(entry.pk)):
            self.sql("delete from spimas_audit_archive")
            archive.ship()
            self.assertIn("was cut or rewritten", " ".join(archive.verify(head)[0]))

    @override_settings(ADMIN_ALERT_EMAILS=["alerts@gov.rw"])
    def test_commands(self):
        out = StringIO()
        call_command("audit_ship", stdout=out)
        call_command("audit_verify", stdout=out)
        self.assertIn("No missing or altered entries. Head: 4:", out.getvalue())
        self.sql("delete from audit_auditlog where action = 'event_1'")
        with self.assertRaisesMessage(CommandError, "1 problems"):
            call_command("audit_verify")
        self.assertEqual(mail.outbox[-1].subject, "SPIMAS audit log problem")

    def test_reading_the_log_is_recorded(self):
        sign_in_staff(self, self.admin)
        self.client.get(reverse("admin_audit"), {"q": "login"})
        entry = AuditLog.objects.get(action="audit_log_viewed")
        self.assertEqual((entry.actor, entry.new_value["filters"]), (self.admin, {"q": "login"}))


@override_settings(DEBUG=False, AUTH_MODE="production", SMS_BACKEND="africastalking", AT_API_KEY="k", AT_USERNAME="live")
class DeliveryTests(SimpleTestCase):
    GOOD = b'{"SMSMessageData": {"Recipients": [{"statusCode": 101}]}}'

    def send(self, *results):
        answers = [r if isinstance(r, Exception) else MagicMock(__enter__=lambda s, r=r: BytesIO(r), __exit__=lambda *a: False) for r in results]
        with patch("accounts.sms.urlopen", side_effect=answers) as urlopen, patch("accounts.sms.time.sleep"):
            try:
                send_sms("+250788000001", "x")
                return "sent", urlopen.call_count
            except SMSDeliveryError:
                return "failed", urlopen.call_count

    def error(self, code):
        return HTTPError("https://x", code, "", {}, None)

    def test_sms_is_tried_again_only_when_that_is_safe(self):
        self.assertEqual(self.send(self.GOOD), ("sent", 1))
        self.assertEqual(self.send(URLError(ConnectionRefusedError()), self.GOOD), ("sent", 2))
        self.assertEqual(self.send(self.error(503), self.GOOD), ("sent", 2))
        self.assertEqual(self.send(self.error(503), self.error(503)), ("failed", 2))
        self.assertEqual(self.send(self.error(401)), ("failed", 1))
        self.assertEqual(self.send(TimeoutError()), ("failed", 1))  # it may have been sent
        self.assertEqual(self.send(b"not json"), ("failed", 1))

    def test_command(self):
        out = StringIO()
        with patch("accounts.management.commands.test_delivery.send_sms") as sms:
            call_command("test_delivery", sms="0788000001", email="me@gov.rw", stdout=out)
        self.assertEqual((sms.call_args[0][0], mail.outbox[-1].to), ("+250788000001", ["me@gov.rw"]))
        with patch("core.background.send_mail", side_effect=ConnectionRefusedError()) as send, self.assertRaises(CommandError):
            call_command("test_delivery", email="me@gov.rw")
        self.assertEqual(send.call_count, 2)
