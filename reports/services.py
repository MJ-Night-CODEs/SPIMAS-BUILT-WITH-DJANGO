"""Report rules shared by the website and the API, so both always behave the same."""
from django.db import transaction
from django.utils import timezone

from accounts.models import User
from accounts.staff_security import client_ip, how_confirmed
from audit.models import AuditLog
from workorders.models import WorkOrder

from .models import Report, ReportHistory

DECISION_ROLES = (User.Role.ENGINEER, User.Role.ADMIN, User.Role.MINISTER)


class InvalidDecision(Exception):
    """The action does not fit the report's current status."""


class ReportLocked(Exception):
    """This person may not edit or withdraw the report, or not any more."""


def visible_reports(user):
    """The reports this person may read."""
    reports = Report.objects.select_related("category", "district", "submitted_by")
    if user.role == User.Role.CITIZEN:
        return reports.filter(submitted_by=user)
    if user.role == User.Role.ENGINEER:
        return reports.filter(district=user.district)
    if user.role == User.Role.COMPANY:
        return reports.filter(work_orders__company__user=user).distinct()
    if user.role in (User.Role.PAC, User.Role.MINISTER, User.Role.ADMIN):
        return reports
    return reports.none()


def record_submission(report, actor):
    """Start the history and audit trail of a new report. Call inside a transaction."""
    ReportHistory.objects.create(report=report, actor=actor, to_status=report.status, note="Report submitted")
    AuditLog.objects.create(actor=actor, action="report_submitted", entity_type="report", entity_id=report.pk,
                            new_value={"status": report.status, "severity": report.severity})


# The citizen's own changes. Policy: only the reporter, and only while the report waits for review.

def why_locked(report, user) -> str:
    """The reason this person cannot edit or withdraw the report, or an empty string when they can."""
    if report.submitted_by_id != user.pk:
        return "Only the person who submitted this report can change it."
    if report.status == Report.Status.WITHDRAWN:
        return "This report was withdrawn, so it can no longer be changed."
    if report.status != Report.Status.SUBMITTED:
        return "This report is already being handled, so it can no longer be changed."
    return ""


def _lock_for_reporter(report, user):
    """The saved row, locked. An engineer may have started the review since the page was opened."""
    current = Report.objects.select_for_update().get(pk=report.pk)
    reason = why_locked(current, user)
    if reason:
        raise ReportLocked(reason)
    return current


def _snapshot(pk):
    """The saved values a citizen can change, in a form the audit log can store."""
    report = Report.objects.select_related("category", "district", "sector").get(pk=pk)
    return {
        "category": report.category.name, "district": report.district.name, "sector": report.sector.name if report.sector else None,
        "latitude": None if report.latitude is None else str(report.latitude),
        "longitude": None if report.longitude is None else str(report.longitude),
        "severity": report.severity, "description": report.description, "photo": report.photo.name or "",
        "tags": sorted(report.tags.values_list("name", flat=True)),
    }


def _audit_change(request, action, report, old, new):
    AuditLog.objects.create(actor=request.user, action=action, entity_type="report", entity_id=report.pk, old_value=old, new_value=new,
                            ip_address=client_ip(request), user_agent=request.META.get("HTTP_USER_AGENT", "")[:300])


@transaction.atomic
def edit_report(report, request, save):
    """Run save() if the policy allows it, and record the old and new value of every changed field."""
    _lock_for_reporter(report, request.user)
    before = _snapshot(report.pk)
    result = save()
    after = _snapshot(report.pk)
    changed = [name for name in before if before[name] != after[name]]
    if changed:
        _audit_change(request, "report_edited", report, {name: before[name] for name in changed}, {name: after[name] for name in changed})
    return result


@transaction.atomic
def withdraw_report(report, request):
    """Close the report at the citizen's request. The record, its photo and its history stay."""
    report = _lock_for_reporter(report, request.user)
    old, report.status = report.status, Report.Status.WITHDRAWN
    report.save(update_fields=["status", "updated_at"])
    ReportHistory.objects.create(report=report, actor=request.user, from_status=old, to_status=report.status, note="Withdrawn by the reporter")
    _audit_change(request, "report_withdrawn", report, {"status": old}, {"status": report.status})
    return report


@transaction.atomic
def decide_report(report, *, actor, action, note="", company=None, request=None):
    """Move a report to its next status. The row is locked, so two people cannot decide at once."""
    report = Report.objects.select_for_update().get(pk=report.pk)
    old = report.status
    if action == "review" and old == Report.Status.SUBMITTED:
        report.status = Report.Status.UNDER_REVIEW
    elif action == "reject" and old in (Report.Status.SUBMITTED, Report.Status.UNDER_REVIEW) and note:
        report.status, report.rejection_reason = Report.Status.REJECTED, note
    elif action == "assign" and old == Report.Status.UNDER_REVIEW and company is not None and company.approved:
        WorkOrder.objects.create(report=report, company=company, assigned_by=actor)
        report.status = Report.Status.ASSIGNED
    elif action == "resolve" and old == Report.Status.IN_PROGRESS:
        report.status = Report.Status.RESOLVED
        report.work_orders.filter(status=WorkOrder.Status.COMPLETED).update(verified_at=timezone.now())
    else:
        raise InvalidDecision("That action is not valid for this report's current status.")
    report.validated_by = actor
    report.save()
    ReportHistory.objects.create(report=report, actor=actor, from_status=old, to_status=report.status, note=note)
    details = {"status": report.status, "decision": action, **({"note": note} if note else {}), **({"company": company.name} if action == "assign" else {})}
    AuditLog.objects.create(actor=actor, action="report_status_changed", entity_type="report", entity_id=report.pk,
                            old_value={"status": old}, new_value={**details, **how_confirmed(request)}, ip_address=client_ip(request) if request else None)
    return report
