"""Work order rules shared by the website and the API."""
from django.db import transaction
from django.utils import timezone

from accounts.models import User
from accounts.staff_security import client_ip, how_confirmed
from audit.models import AuditLog
from reports.models import Report, ReportHistory

from .models import Evidence, WorkOrder


def visible_work_orders(user):
    """The work orders this person may read."""
    orders = WorkOrder.objects.select_related("report__category", "report__district", "company").prefetch_related("evidence")
    if user.role == User.Role.COMPANY:
        return orders.filter(company__user=user)
    if user.role == User.Role.ENGINEER:
        return orders.filter(report__district=user.district)
    if user.role in (User.Role.ADMIN, User.Role.MINISTER, User.Role.PAC):
        return orders
    return orders.none()


def work_order_is_closed(order):
    return order.status == WorkOrder.Status.CANCELLED or order.report.status in Report.CLOSED_STATUSES


class WorkOrderClosed(Exception):
    """The order was cancelled, or its report is resolved, rejected or withdrawn."""


@transaction.atomic
def save_work_order(order, *, actor, evidence=None, request=None):
    """Save progress, keep the report's status in step, and store the photo and audit entry."""
    saved = WorkOrder.objects.select_for_update().select_related("report").get(pk=order.pk)
    if work_order_is_closed(saved):
        raise WorkOrderClosed("This work order is closed and cannot be changed.")
    old_status, order.report = saved.status, saved.report
    order.completed_at = (order.completed_at or timezone.now()) if order.status == WorkOrder.Status.COMPLETED else None
    order.save()
    if order.status != old_status:
        _sync_report_with_order(order, actor)
    if evidence:
        Evidence.objects.create(order=order, image=evidence)
    AuditLog.objects.create(actor=actor, action="work_order_updated", entity_type="work_order", entity_id=order.pk,
                            old_value={"status": old_status}, new_value={"status": order.status, "photo_added": bool(evidence), **how_confirmed(request)},
                            ip_address=client_ip(request) if request else None)
    return order


def _sync_report_with_order(order, actor):
    target = {
        WorkOrder.Status.STARTED: Report.Status.IN_PROGRESS, WorkOrder.Status.IN_PROGRESS: Report.Status.IN_PROGRESS,
        WorkOrder.Status.COMPLETED: Report.Status.IN_PROGRESS,  # stays open until the repair is verified
        WorkOrder.Status.CANCELLED: Report.Status.UNDER_REVIEW,  # can be assigned to another company
    }.get(order.status, Report.Status.ASSIGNED)
    report = order.report
    if report.status == target and order.status != WorkOrder.Status.COMPLETED:
        return
    old, report.status = report.status, target
    report.save(update_fields=["status", "updated_at"])
    ReportHistory.objects.create(report=report, actor=actor, from_status=old, to_status=target,
                                 note=f"Work order {order.get_status_display().lower()}")
