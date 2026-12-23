"""Tests for the administrator area and the report workflow it drives."""
import hashlib
import time

from django.conf import settings
from django.contrib.sessions.backends.db import SessionStore
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import StaffLoginFailure, StaffSession, User
from accounts.staff_security import email_fingerprint, session_fingerprint
from audit.models import AuditLog
from budgets.models import Budget
from geography.models import District
from reports.models import Category, Report
from workorders.models import Company, WorkOrder

PASSWORD = "Very-Strong-Staff-Password-89"
NEW_PASSWORD = "Another-Very-Strong-Password-67"


@override_settings(STAFF_EMAIL_DOMAINS=["gov.rw"])
class AdminAreaTests(TestCase):
    def setUp(self):
        self.district = District.objects.create(name="Gasabo", province="Kigali City")
        self.category = Category.objects.create(name="Road")
        self.admin = User.objects.create_superuser("Admin Person", PASSWORD, email="admin@gov.rw")
        self.citizen = User.objects.create_user("Aline Uwase", User.Role.CITIZEN, PASSWORD, phone_number="+250788123456", is_verified=True, is_approved=True)
        self.engineer = User.objects.create_user("Eric Mugabo", User.Role.ENGINEER, PASSWORD, email="eric@gov.rw", is_verified=True, is_approved=True, district=self.district)
        owner = User.objects.create_user("Owner", User.Role.COMPANY, PASSWORD, email="owner@build.rw", is_verified=True)
        self.company = Company.objects.create(user=owner, name="Build Ltd", registration_number="R1", contact_person="Owner", phone="0788000000", district=self.district)
        self.report = Report.objects.create(submitted_by=self.citizen, category=self.category, district=self.district, severity="critical", description="=HYPERLINK(1) pothole")
        self.sign_in(self.admin)

    def sign_in(self, user):
        """A staff session that has passed the authenticator step."""
        self.client = self.client_class()
        self.client.force_login(user, backend="accounts.backends.StaffEmailBackend")
        session = SessionStore(self.client.cookies[settings.SESSION_COOKIE_NAME].value)
        now = time.time()
        session.update({"staff_mfa_verified_at": now, "staff_session_started": now, "staff_last_activity": now, "staff_ua_hash": hashlib.sha256(b"").hexdigest()})
        session.save()
        self.client.cookies.clear()
        self.client.cookies[settings.STAFF_SESSION_COOKIE_NAME] = session.session_key
        self.client.cookies["spimas_portal"] = "staff"
        StaffSession.objects.create(user=user, session_key_hash=session_fingerprint(session.session_key))

    def act(self, person, action, **data):
        return self.client.post(reverse("admin_user", args=[person.pk]), {"action": action, **data}, follow=True)

    def pages(self):
        budget = Budget.objects.create(district=self.district, category=self.category, fiscal_year=2026, allocated_amount=1000)
        return [reverse(name) for name in ("admin_home", "admin_users", "staff_account_create", "admin_companies", "admin_budgets", "admin_categories", "admin_audit", "admin_reports_export", "reports", "workorders", "staff_sessions")] + [
            reverse("admin_budget", args=[budget.pk]), reverse("report_detail", args=[self.report.pk]),
            *[reverse("admin_user", args=[user.pk]) for user in User.objects.all()],
        ]

    def test_every_admin_page_opens(self):
        for path in self.pages():
            with self.subTest(path):
                self.assertEqual(self.client.get(path).status_code, 200)

    def test_admin_pages_refuse_everyone_else(self):
        paths = [path for path in self.pages() if path.startswith("/admin-panel/")]
        self.sign_in(self.engineer)
        for path in paths:
            with self.subTest(engineer=path):
                self.assertEqual(self.client.get(path).status_code, 403)
                self.assertEqual(self.client.post(path).status_code, 403)
        self.client = self.client_class()
        for path in paths:
            with self.subTest(anonymous=path):
                self.assertTrue(self.client.get(path).url.startswith(reverse("staff_login")))

    def test_recovery_code_completes_first_sign_in(self):
        self.client = self.client_class()
        login = reverse("staff_login")
        self.client.get(login)
        target = reverse("admin_users")
        self.client.post(login, {"username": "admin@gov.rw", "password": PASSWORD, "next": target})
        code = self.client.get(reverse("staff_mfa")).context["recovery_codes"][0]
        self.assertRedirects(self.client.post(reverse("staff_mfa"), {"code": code}), target)

    def test_dashboard_and_admin_shortcut_lead_to_the_panel(self):
        self.assertRedirects(self.client.get(reverse("dashboard")), reverse("admin_home"))
        self.assertEqual(self.client.get("/admin").status_code, 404)
        with override_settings(DEBUG=True):
            for path in ("/admin", "/admin/"):
                self.assertRedirects(self.client.get(path), reverse("admin_home"))

    def test_overview_shows_waiting_work(self):
        page = self.client.get(reverse("admin_home"))
        self.assertContains(page, "Critical: Road in Gasabo")
        self.assertEqual(page.context["months"][-1]["total"], 1)
        self.assertEqual({task["label"] for task in page.context["tasks"]}, {"New reports", "Companies"})

    def test_user_search_and_filters(self):
        for query, expected in (("?q=aline", {"Aline Uwase"}), ("?q=0788123456", {"Aline Uwase"}), ("?role=engineer", {"Eric Mugabo"}), ("?status=inactive", set())):
            with self.subTest(query):
                page = self.client.get(reverse("admin_users") + query)
                self.assertEqual({user.full_name for user in page.context["page"]}, expected)

    def test_deactivated_citizen_cannot_sign_in_until_activated(self):
        self.act(self.citizen, "deactivate")
        credentials = {"username": "0788123456", "password": PASSWORD}
        self.assertEqual(self.client_class().post(reverse("login"), credentials).status_code, 200)
        self.act(self.citizen, "activate")
        self.assertRedirects(self.client_class().post(reverse("login"), credentials), reverse("dashboard"), fetch_redirect_response=False)
        self.assertTrue(AuditLog.objects.filter(action="account_deactivated", entity_id=self.citizen.pk, actor=self.admin).exists())

    def test_admin_cannot_lock_themselves_out(self):
        for action in ("deactivate", "reset_mfa", "edit", "password"):
            self.act(self.admin, action, temporary_password=NEW_PASSWORD)
        self.admin.refresh_from_db()
        self.assertTrue(self.admin.is_active and self.admin.check_password(PASSWORD))

    def test_staff_edit_password_and_unlock(self):
        data = {"full_name": "Eric M", "email": "eric@gov.rw", "phone_number": "", "role": "pac", "district": ""}
        self.act(self.engineer, "edit", **data)
        self.engineer.refresh_from_db()
        self.assertEqual((self.engineer.role, self.engineer.full_name), ("pac", "Eric M"))
        self.assertContains(self.act(self.engineer, "edit", **{**data, "email": "x@evil.com"}), "approved institutional email")
        self.assertContains(self.act(self.engineer, "edit", **{**data, "role": "admin"}), "not one of the available choices")
        self.assertContains(self.act(self.engineer, "password", temporary_password="password1234"), "too common")
        self.act(self.engineer, "password", temporary_password=NEW_PASSWORD)
        self.engineer.refresh_from_db()
        self.assertTrue(self.engineer.check_password(NEW_PASSWORD) and self.engineer.must_change_password)
        for _ in range(5):
            StaffLoginFailure.objects.create(identifier_hash=email_fingerprint("eric@gov.rw"), ip_address="127.0.0.1")
        self.assertContains(self.client.get(reverse("admin_user", args=[self.engineer.pk])), "Unlock now")
        self.assertNotContains(self.act(self.engineer, "unlock"), "Unlock now")

    def test_citizen_accounts_do_not_get_staff_actions(self):
        self.act(self.citizen, "password", temporary_password=NEW_PASSWORD)
        self.citizen.refresh_from_db()
        self.assertTrue(self.citizen.check_password(PASSWORD))

    def decide(self, **data):
        return self.client.post(reverse("report_decision", args=[self.report.pk]), data, follow=True)

    def test_report_from_submission_to_verified_repair(self):
        self.client.post(reverse("admin_company_status", args=[self.company.pk]), {"action": "approve"})
        self.assertContains(self.decide(action="resolve"), "not valid for this report")
        self.decide(action="review")
        self.assertContains(self.decide(action="assign"), "Choose a company")  # used to be a 404
        self.decide(action="assign", company=self.company.pk)
        order = WorkOrder.objects.get()
        update = reverse("workorder_update", args=[order.pk])
        self.client.post(update, {"status": "cancelled", "progress_notes": ""})
        self.report.refresh_from_db()
        self.assertEqual(self.report.status, "under_review")
        self.assertRedirects(self.client.get(update), reverse("workorders"))
        self.decide(action="assign", company=self.company.pk)
        order = WorkOrder.objects.exclude(status="cancelled").get()
        self.client.post(reverse("workorder_update", args=[order.pk]), {"status": "completed", "progress_notes": "Done"})
        self.report.refresh_from_db()
        self.assertEqual(self.report.status, "in_progress")
        self.assertContains(self.client.get(reverse("admin_home")), "waiting to be verified")
        self.decide(action="resolve")
        self.report.refresh_from_db()
        order.refresh_from_db()
        self.assertEqual(self.report.status, "resolved")
        self.assertTrue(order.completed_at and order.verified_at)

    def test_rejecting_needs_a_reason(self):
        self.assertContains(self.decide(action="reject"), "explains why")
        self.decide(action="reject", note="Duplicate")
        self.report.refresh_from_db()
        self.assertEqual((self.report.status, self.report.rejection_reason), ("rejected", "Duplicate"))

    def test_budget_is_approved_before_spending(self):
        data = {"district": self.district.pk, "category": self.category.pk, "fiscal_year": 2026, "allocated_amount": "1000"}
        self.client.post(reverse("admin_budgets"), data)
        self.assertContains(self.client.post(reverse("admin_budgets"), data), "already exists")
        budget = Budget.objects.get()
        url = reverse("admin_budget", args=[budget.pk])
        self.client.post(url, {"action": "spend", "spent_amount": "10"})
        self.assertFalse(budget.expenditures.exists())
        self.client.post(url, {"action": "approve"})
        self.client.post(url, {"action": "spend", "spent_amount": "-5"})
        self.assertFalse(budget.expenditures.exists())
        self.client.post(url, {"action": "spend", "spent_amount": "1200"})
        self.assertContains(self.client.get(url), "RWF over budget")

    def test_categories_in_use_are_kept(self):
        url = reverse("admin_categories")
        self.client.post(url, {"action": "add", "name": "Street light"})
        self.assertContains(self.client.post(url, {"action": "add", "name": "street LIGHT"}), "already exists")
        self.client.post(url, {"action": "delete", "category": self.category.pk})
        self.client.post(url, {"action": "delete", "category": Category.objects.get(name="Street light").pk})
        self.assertEqual([category.name for category in Category.objects.all()], ["Road"])

    def test_audit_filters_and_bad_dates(self):
        AuditLog.objects.create(actor=self.admin, action="budget_created", entity_type="budget", entity_id=1)
        url, today = reverse("admin_audit"), timezone.localdate().isoformat()
        self.assertEqual(len(self.client.get(f"{url}?q=budget created&from={today}").context["page"].object_list), 1)
        for query in ("?from=2026-99-99&to=x", "?page=abc"):
            self.assertEqual(self.client.get(url + query).status_code, 200)

    def test_export_neutralises_spreadsheet_formulas(self):
        body = self.client.get(reverse("admin_reports_export")).content.decode("utf-8-sig")
        self.assertIn("'=HYPERLINK(1) pothole", body)

    def test_company_application_rejects_a_used_email(self):
        data = {"name": "New Co", "registration_number": "R2", "contact_person": "N", "phone": "0788111222", "district": self.district.pk, "email": "OWNER@build.rw", "password": PASSWORD}
        self.assertRedirects(self.client_class().post(reverse("company_apply"), data), reverse("home"))  # the email tells, not the page
        self.assertFalse(Company.objects.filter(name="New Co").exists())

    def test_work_photo_must_be_an_image(self):
        order = WorkOrder.objects.create(report=self.report, company=self.company, assigned_by=self.admin)
        fake = SimpleUploadedFile("x.jpg", b"<script>", content_type="image/jpeg")
        page = self.client.post(reverse("workorder_update", args=[order.pk]), {"status": "started", "progress_notes": "", "evidence": fake})
        self.assertContains(page, "valid image")
