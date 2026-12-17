from io import StringIO

from django.core.management import CommandError, call_command
from django.db.models import Sum
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from audit.models import AuditLog
from budgets.models import Budget, Expenditure
from core.management.commands.demo_data import PASSWORD, PLACES, REPORTS
from geography.models import District, Sector
from reports.models import Category, Report, ReportHistory
from workorders.models import Company, WorkOrder

TABLES = (User, Report, ReportHistory, Company, WorkOrder, Budget, Expenditure)


@override_settings(DEBUG=True, AUTH_MODE="demo", SMS_BACKEND="console")
class DemoDataTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        for name, (district, *_) in PLACES.items():
            Sector.objects.create(name=name, district=District.objects.get_or_create(name=district, defaults={"province": "Kigali City"})[0])
        for name in {row[2] for row in REPORTS}:
            Category.objects.get_or_create(name=name)
        cls.admin = User.objects.create_superuser("Real Admin", "Very-Strong-Staff-Password-89", email="real@gov.rw")
        cls.citizen = User.objects.create_user("Real Citizen", "citizen", "A-really-strong-pass-42", phone_number="0788123456", is_verified=True, is_approved=True)
        cls.report = Report.objects.create(submitted_by=cls.citizen, category=Category.objects.get(name="Road"), district=District.objects.get(name="Gasabo"), severity="minor", description="Real report")

    def run_command(self, action):
        out = StringIO()
        call_command("demo_data", action, stdout=out)
        return out.getvalue()

    def counts(self):
        return {model.__name__: model.objects.count() for model in TABLES}

    def test_add_then_remove_leaves_real_data_unchanged(self):
        before = self.counts()
        self.run_command("add")
        self.assertEqual(Report.objects.count(), before["Report"] + len(REPORTS))
        with self.assertRaisesMessage(CommandError, "already there"):
            self.run_command("add")
        self.run_command("remove")
        self.assertEqual(self.counts(), before)
        with self.assertRaisesMessage(CommandError, "no sample data"):
            self.run_command("remove")
        self.run_command("add")  # It can be added again later.

    def test_sample_records_are_consistent(self):
        self.run_command("add")
        now = timezone.now()
        self.assertFalse(Report.objects.filter(created_at__gt=now).exists())
        self.assertFalse(ReportHistory.objects.filter(created_at__gt=now).exists())
        for report in Report.objects.exclude(pk=self.report.pk).prefetch_related("history"):
            with self.subTest(report=report.description):
                history = list(report.history.order_by("pk"))
                self.assertEqual(history[-1].to_status, report.status)
                times = [entry.created_at for entry in history]
                self.assertEqual(times, sorted(times))
                self.assertEqual(report.status == "rejected", bool(report.rejection_reason))
        for budget in Budget.objects.annotate(spent=Sum("expenditures__spent_amount")):
            self.assertLessEqual(budget.spent or 0, budget.allocated_amount)

    def test_remove_keeps_real_records_that_sample_accounts_touched(self):
        self.run_command("add")
        engineer, company = User.objects.get(email="demo.gasabo@gov.rw"), Company.objects.filter(approved=True).first()
        WorkOrder.objects.create(report=self.report, company=company, assigned_by=engineer)
        Report.objects.filter(pk=self.report.pk).update(status="assigned", validated_by=engineer)
        self.run_command("remove")
        self.report.refresh_from_db()
        self.assertEqual((self.report.status, self.report.validated_by), ("under_review", None))
        self.assertFalse(WorkOrder.objects.exists() or Company.objects.exists())

    def test_sample_accounts_can_sign_in(self):
        self.run_command("add")
        done = self.client.post(reverse("login"), {"username": "0780000101", "password": PASSWORD})
        self.assertRedirects(done, reverse("dashboard"))
        with override_settings(STAFF_MFA_REQUIRED=False):
            for email in ("demo.gasabo@gov.rw", "demo.pac@parliament.gov.rw", "demo.minister@mininfra.gov.rw"):
                with self.subTest(email):
                    self.client = self.client_class()
                    page = self.client.post(reverse("staff_login"), {"username": email, "password": PASSWORD}, follow=True)
                    self.assertEqual((page.redirect_chain[-1][0], page.status_code), (reverse("dashboard"), 200))
                    for name in ("reports", "workorders"):
                        self.assertEqual(self.client.get(reverse(name)).status_code, 200)

    def test_only_demo_mode_can_add_sample_data(self):
        for unsafe in ({"DEBUG": False}, {"AUTH_MODE": "production"}):
            with self.subTest(unsafe), override_settings(**unsafe), self.assertRaisesMessage(CommandError, "demo mode"):
                self.run_command("add")
        self.assertFalse(AuditLog.objects.filter(action="demo_data_added").exists())
