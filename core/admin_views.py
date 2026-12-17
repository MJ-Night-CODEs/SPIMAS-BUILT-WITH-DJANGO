"""The administrator area at /admin-panel/. Every view needs a signed-in, MFA-verified administrator."""
import csv
from datetime import date, timedelta
from functools import wraps
from urllib.parse import urlencode

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.hashers import make_password
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, DecimalField, F, Q, Sum, Value
from django.db.models.functions import Coalesce, TruncMonth
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.views.decorators.http import require_POST

from accounts.models import PasswordHistory, StaffLoginFailure, StaffMFAFailure, StaffRecoveryCode, StaffSession, User
from accounts.staff_security import client_ip, email_fingerprint
from audit.models import AuditLog
from budgets.models import Budget
from core.admin_forms import BudgetForm, CategoryForm, ExpenditureForm, StaffEditForm, TemporaryPasswordForm
from core.forms import StaffAccountForm
from reports.models import Category, Report
from workorders.models import Company, WorkOrder

STAFF_ROLES = (User.Role.ENGINEER, User.Role.PAC, User.Role.MINISTER, User.Role.ADMIN)
CLOSED = (Report.Status.RESOLVED, Report.Status.REJECTED)


def admin_required(view):
    """Send visitors to the staff sign-in page and refuse everyone who is not an administrator."""
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect(f"{reverse('staff_login')}?{urlencode({'next': request.get_full_path()})}")
        if request.user.role != User.Role.ADMIN or not request.user.is_superuser:
            raise PermissionDenied
        response = view(request, *args, **kwargs)
        if request.COOKIES.get("spimas_portal") != "staff":
            # Shared pages such as /reports/ use this marker to pick the staff session.
            from core.views import portal_marker
            portal_marker(response, "staff")
        return response
    return wrapped


def record(request, action, entity_type, entity_id, old=None, new=None):
    AuditLog.objects.create(
        actor=request.user, action=action, entity_type=entity_type, entity_id=entity_id, old_value=old or {},
        new_value=new or {}, ip_address=client_ip(request), user_agent=request.META.get("HTTP_USER_AGENT", "")[:300],
    )


def _page(request, queryset, size):
    """One page of results plus the current filters, for the pagination links."""
    filters = request.GET.copy()
    filters.pop("page", None)
    return {"page": Paginator(queryset, size).get_page(request.GET.get("page")), "query": filters.urlencode()}


def admin_shortcut(request):
    """People type /admin while developing. In production the usual address stays a 404 for scanners."""
    if not settings.DEBUG:
        raise Http404
    return redirect("admin_home")


# Overview

def _monthly_reports(months=6):
    first = timezone.localdate().replace(day=1)
    starts = []
    for _ in range(months):
        starts.insert(0, first)
        first = (first - timedelta(days=1)).replace(day=1)
    rows = Report.objects.filter(created_at__date__gte=starts[0]).annotate(month=TruncMonth("created_at")).values("month").annotate(total=Count("id"))
    totals = {row["month"].date(): row["total"] for row in rows}
    highest, plot = max([*totals.values(), 1]), 120
    columns = []
    for start in starts:
        total = totals.get(start, 0)
        height = max(round(total / highest * plot), 2)
        columns.append({"month": start, "total": total, "y": plot - height, "height": height + 4})
    return columns


def _bars(rows):
    rows = list(rows)
    highest = max([total for _, total in rows] + [1])
    return [{"label": label, "total": total, "max": highest} for label, total in rows]


def _security_summary():
    now = timezone.now()
    failures = StaffLoginFailure.objects.filter(created_at__gte=now - timedelta(hours=24))
    logins = AuditLog.objects.filter(action="staff_login_success", created_at__gte=now - timedelta(hours=24))
    hours = [timezone.localtime(login.created_at).hour for login in logins]
    return {
        "failed": failures.count(),
        "locked": failures.filter(created_at__gte=now - timedelta(minutes=30)).values("identifier_hash", "ip_address").annotate(total=Count("id")).filter(total__gte=5).count(),
        "odd_hours": sum(1 for hour in hours if hour < 6 or hour >= 22),
        "new_devices": AuditLog.objects.filter(action="staff_new_device_login", created_at__gte=now - timedelta(hours=24)).count(),
        "top_ips": failures.values("ip_address").annotate(total=Count("id")).order_by("-total")[:5],
    }


@admin_required
def admin_home(request):
    reports = Report.objects.all()
    by_status = dict(reports.order_by().values_list("status").annotate(total=Count("id")))
    total, resolved = sum(by_status.values()), by_status.get(Report.Status.RESOLVED, 0)
    open_reports = reports.exclude(status__in=CLOSED)
    critical = open_reports.filter(severity=Report.Severity.CRITICAL)
    awaiting_check = WorkOrder.objects.filter(status=WorkOrder.Status.COMPLETED).exclude(report__status__in=CLOSED).count()
    tasks = [
        (by_status.get(Report.Status.SUBMITTED, 0), "waiting for review", "New reports", f"{reverse('reports')}?status=submitted"),
        (by_status.get(Report.Status.UNDER_REVIEW, 0), "need a company", "Reviewed reports", f"{reverse('reports')}?status=under_review"),
        (awaiting_check, "finished, waiting to be verified", "Repairs", reverse("workorders")),
        (Company.objects.filter(approved=False).count(), "waiting for approval", "Companies", f"{reverse('admin_companies')}?status=pending"),
        (Budget.objects.filter(status=Budget.Status.PENDING).count(), "waiting for approval", "Budgets", f"{reverse('admin_budgets')}?status=pending"),
    ]
    return render(request, "core/admin/home.html", {
        "total": total, "open": open_reports.count(), "critical": critical.count(), "resolved": resolved,
        "resolved_percent": round(resolved / total * 100) if total else 0,
        "critical_reports": critical.select_related("category", "district").order_by("created_at")[:5],
        "tasks": [{"count": count, "state": state, "label": label, "url": url} for count, state, label, url in tasks if count],
        "months": _monthly_reports(),
        "status_bars": _bars((label, by_status.get(value, 0)) for value, label in Report.Status.choices),
        "district_bars": _bars(reports.order_by().values_list("district__name").annotate(total=Count("id")).order_by("-total", "district__name")[:8]),
        "category_bars": _bars(reports.order_by().values_list("category__name").annotate(total=Count("id")).order_by("-total", "category__name")),
        "security": _security_summary(),
        "activity": AuditLog.objects.select_related("actor")[:8],
    })


# Users

@admin_required
def users_list(request):
    users = User.objects.select_related("district").order_by("-created_at")
    query, role, status = request.GET.get("q", "").strip(), request.GET.get("role", ""), request.GET.get("status", "")
    if query:
        users = users.filter(Q(full_name__icontains=query) | Q(email__icontains=query) | Q(phone_number__icontains=query.lstrip("0") or query))
    if role in User.Role.values:
        users = users.filter(role=role)
    if status == "inactive":
        users = users.filter(is_active=False)
    elif status == "unverified":
        users = users.filter(is_verified=False, is_active=True)
    elif status == "active":
        users = users.filter(is_active=True, is_verified=True)
    return render(request, "core/admin/users.html", {
        **_page(request, users, 25), "roles": User.Role.choices, "q": query, "role": role, "status": status,
        "statuses": [("active", "Active"), ("unverified", "Not verified"), ("inactive", "Deactivated")],
    })


@admin_required
def staff_account_create(request):
    form = StaffAccountForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        user = form.save()
        record(request, "staff_account_created", "user", user.pk, new={"role": user.role})
        messages.success(request, f"Staff account created for {user.full_name}. Share the temporary password securely.")
        return redirect("admin_user", user_id=user.pk)
    return render(request, "core/staff_account_form.html", {"form": form})


def _locked_out(person):
    recent = timezone.now() - timedelta(minutes=30)
    return bool(person.email) and StaffLoginFailure.objects.filter(identifier_hash=email_fingerprint(person.email), created_at__gte=recent).count() >= 5


@admin_required
def user_detail(request, user_id):
    person = get_object_or_404(User.objects.select_related("district", "sector"), pk=user_id)
    is_staff = person.role in STAFF_ROLES
    is_self = person.pk == request.user.pk
    editable = is_staff and person.role != User.Role.ADMIN
    action = request.POST.get("action", "") if request.method == "POST" else ""
    edit_form = StaffEditForm(request.POST if action == "edit" else None, instance=person) if editable else None
    password_form = TemporaryPasswordForm(request.POST if action == "password" else None, user=person) if editable else None

    if action and _apply_user_action(request, person, action, edit_form, password_form, is_staff=is_staff, is_self=is_self):
        return redirect("admin_user", user_id=person.pk)
    if edit_form is not None and edit_form.errors:
        person = User.objects.select_related("district", "sector").get(pk=person.pk)  # show saved values, not rejected input
    return render(request, "core/admin/user_detail.html", {
        "person": person, "is_staff": is_staff, "is_self": is_self, "edit_form": edit_form, "password_form": password_form,
        "locked_out": is_staff and _locked_out(person), "sessions": person.staff_sessions.count(),
        "reports": person.reports.select_related("category", "district")[:5],
        "activity": AuditLog.objects.filter(Q(actor=person) | Q(entity_type="user", entity_id=person.pk)).select_related("actor")[:10],
        "email_reset_available": editable and not settings.EMAIL_BACKEND.endswith("console.EmailBackend"),
    })


def _apply_user_action(request, person, action, edit_form, password_form, *, is_staff, is_self):
    """Run one button of the user page. Returns False when a form has errors to show."""
    if action == "edit" and edit_form is not None:
        before = User.objects.get(pk=person.pk)
        if not edit_form.is_valid():
            return False
        edit_form.save()
        if before.role != person.role or before.email != person.email:
            StaffSession.objects.filter(user=person).delete()
        record(request, "staff_account_updated", "user", person.pk, old={"role": before.role}, new={"role": person.role})
        messages.success(request, "Account updated.")
    elif action == "password" and password_form is not None:
        if not password_form.is_valid():
            return False
        with transaction.atomic():
            PasswordHistory.objects.create(user=person, password_hash=person.password)
            person.password = make_password(password_form.cleaned_data["temporary_password"])
            person.must_change_password = True
            person.password_changed_at = timezone.now()
            person.save(update_fields=["password", "must_change_password", "password_changed_at"])
            StaffSession.objects.filter(user=person).delete()
            record(request, "staff_temporary_password_set", "user", person.pk)
        messages.success(request, "Temporary password set. Share it securely.")
    elif action in {"activate", "deactivate"}:
        if is_self:
            messages.error(request, "You cannot deactivate your own account.")
            return True
        person.is_active = action == "activate"
        person.save(update_fields=["is_active"])
        if not person.is_active:
            StaffSession.objects.filter(user=person).delete()
        record(request, f"account_{action}d", "user", person.pk)
        messages.success(request, f"Account {action}d.")
    elif action == "reset_mfa" and is_staff and not is_self:
        StaffRecoveryCode.objects.filter(user=person).delete()
        StaffSession.objects.filter(user=person).delete()
        person.mfa_secret, person.mfa_enabled, person.last_totp_step = "", False, -1
        person.save(update_fields=["mfa_secret", "mfa_enabled", "last_totp_step"])
        record(request, "staff_mfa_reset_by_admin", "user", person.pk)
        messages.success(request, "Authenticator reset. They set it up again at the next sign-in.")
    elif action == "unlock" and is_staff:
        StaffLoginFailure.objects.filter(identifier_hash=email_fingerprint(person.email)).delete()
        StaffMFAFailure.objects.filter(user=person).delete()
        record(request, "staff_account_unlocked", "user", person.pk)
        messages.success(request, "Sign-in unlocked.")
    elif action == "end_sessions" and is_staff and not is_self:
        StaffSession.objects.filter(user=person).delete()
        record(request, "staff_sessions_revoked", "user", person.pk)
        messages.success(request, "All of their sessions were ended.")
    else:
        messages.error(request, "That action is not available for this account.")
    return True


# Companies

@admin_required
def companies_list(request):
    companies = Company.objects.select_related("district", "user").annotate(
        orders=Count("work_orders"), finished=Count("work_orders", filter=Q(work_orders__status=WorkOrder.Status.COMPLETED)),
    ).order_by("approved", "name")
    status = request.GET.get("status", "")
    if status in {"pending", "approved"}:
        companies = companies.filter(approved=status == "approved")
    return render(request, "core/admin/companies.html", {**_page(request, companies, 20), "status": status})


@admin_required
@require_POST
def company_status(request, pk):
    company = get_object_or_404(Company.objects.select_related("user"), pk=pk)
    approve = request.POST.get("action") != "suspend"
    with transaction.atomic():
        company.approved = approve
        company.save(update_fields=["approved"])
        company.user.is_approved = approve
        company.user.save(update_fields=["is_approved"])
        record(request, "company_approved" if approve else "company_suspended", "company", company.pk)
    messages.success(request, f"{company.name} was {'approved' if approve else 'suspended'}.")
    return redirect("admin_companies")


# Budgets

def _budgets():
    zero = Value(0, output_field=DecimalField(max_digits=14, decimal_places=2))
    return Budget.objects.select_related("district", "category", "approved_by").annotate(
        spent=Coalesce(Sum("expenditures__spent_amount"), zero), remaining=F("allocated_amount") - Coalesce(Sum("expenditures__spent_amount"), zero),
    )


@admin_required
def budgets_list(request):
    form = BudgetForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        budget = form.save()
        record(request, "budget_created", "budget", budget.pk, new={"allocated": str(budget.allocated_amount)})
        messages.success(request, "Budget created. It needs approval before spending can be recorded.")
        return redirect("admin_budget", pk=budget.pk)
    status = request.GET.get("status", "")
    budgets = _budgets().order_by("-fiscal_year", "district__name", "category__name")
    if status in Budget.Status.values:
        budgets = budgets.filter(status=status)
    approved = Budget.objects.filter(status=Budget.Status.APPROVED)
    return render(request, "core/admin/budgets.html", {
        **_page(request, budgets, 20), "form": form, "status": status, "statuses": Budget.Status.choices,
        "allocated": approved.aggregate(total=Sum("allocated_amount"))["total"] or 0,
        "spent": approved.aggregate(total=Sum("expenditures__spent_amount"))["total"] or 0,
    })


@admin_required
def budget_detail(request, pk):
    budget = get_object_or_404(_budgets(), pk=pk)
    action = request.POST.get("action", "") if request.method == "POST" else ""
    can_spend = budget.status == Budget.Status.APPROVED
    form = ExpenditureForm(request.POST if action == "spend" else None, budget=budget) if can_spend else None
    if action in {"approve", "revision"}:
        old = budget.status
        budget.status = Budget.Status.APPROVED if action == "approve" else Budget.Status.REVISION
        budget.approved_by = request.user if action == "approve" else None
        budget.released_at = timezone.localdate() if action == "approve" else None
        budget.save(update_fields=["status", "approved_by", "released_at"])
        record(request, "budget_status_changed", "budget", budget.pk, old={"status": old}, new={"status": budget.status})
        messages.success(request, "Budget approved." if action == "approve" else "Budget sent back for revision.")
        return redirect("admin_budget", pk=pk)
    if action == "spend" and form is not None and form.is_valid():
        expenditure = form.save(commit=False)
        expenditure.budget = budget
        expenditure.save()
        record(request, "expenditure_recorded", "budget", budget.pk, new={"amount": str(expenditure.spent_amount)})
        messages.success(request, "Spending recorded.")
        return redirect("admin_budget", pk=pk)
    return render(request, "core/admin/budget_detail.html", {
        "budget": budget, "form": form,
        "expenditures": budget.expenditures.select_related("work_order__company").order_by("-recorded_at", "-pk"),
    })


# Categories, audit log and export

@admin_required
def categories(request):
    form = CategoryForm(request.POST if request.POST.get("action") == "add" else None)
    if request.method == "POST" and request.POST.get("action") == "delete":
        category = get_object_or_404(Category, pk=request.POST.get("category") or None)
        if category.report_set.exists() or category.budget_set.exists():
            messages.error(request, f"{category.name} is used by reports or budgets, so it cannot be removed.")
        else:
            record(request, "category_deleted", "category", category.pk, old={"name": category.name})
            category.delete()
            messages.success(request, f"{category.name} was removed.")
        return redirect("admin_categories")
    if form.is_valid():
        category = form.save()
        record(request, "category_created", "category", category.pk, new={"name": category.name})
        messages.success(request, f"{category.name} was added.")
        return redirect("admin_categories")
    rows = Category.objects.annotate(reports=Count("report", distinct=True), budgets=Count("budget", distinct=True)).order_by("name")
    return render(request, "core/admin/categories.html", {"form": form, "categories": rows})


@admin_required
def audit_log(request):
    logs = AuditLog.objects.select_related("actor")
    query = request.GET.get("q", "").strip()
    start, end = _date(request.GET.get("from")), _date(request.GET.get("to"))
    if query:
        logs = logs.filter(Q(action__icontains=query.replace(" ", "_")) | Q(actor__full_name__icontains=query) | Q(ip_address__startswith=query))
    if start:
        logs = logs.filter(created_at__date__gte=start)
    if end:
        logs = logs.filter(created_at__date__lte=end)
    return render(request, "core/admin/audit.html", {**_page(request, logs, 50), "q": query, "start": start, "end": end})


def _date(value) -> date | None:
    try:
        return parse_date(value or "")
    except ValueError:
        return None


def _safe_cell(value):
    """Stop spreadsheet programs from running text that citizens typed as a formula."""
    text = str(value)
    return f"'{text}" if text.startswith(("=", "+", "-", "@", "\t", "\r")) else text


@admin_required
def reports_export(request):
    response = HttpResponse(content_type="text/csv; charset=utf-8", headers={"Content-Disposition": 'attachment; filename="spimas-reports.csv"'})
    response.write("﻿")  # Excel needs this to read accents.
    writer = csv.writer(response)
    writer.writerow(["Report", "Submitted", "Category", "District", "Sector", "Severity", "Status", "Latitude", "Longitude", "Description"])
    for report in Report.objects.select_related("category", "district", "sector").iterator():
        writer.writerow([
            report.pk, timezone.localtime(report.created_at).strftime("%Y-%m-%d %H:%M"), _safe_cell(report.category), report.district.name,
            report.sector.name if report.sector else "", report.get_severity_display(), report.get_status_display(),
            "" if report.latitude is None else report.latitude, "" if report.longitude is None else report.longitude, _safe_cell(report.description),
        ])
    record(request, "reports_exported", "report", None)
    return response
