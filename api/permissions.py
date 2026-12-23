"""What a signed-in person may do. Which records they can see is decided by each view's queryset."""
from rest_framework.permissions import SAFE_METHODS, BasePermission

from accounts.models import User
from reports.services import DECISION_ROLES, why_locked


def is_system_admin(user) -> bool:
    """The same test as the /admin-panel/ pages. DRF's IsAdminUser only checks is_staff."""
    return bool(user and user.is_authenticated and user.role == User.Role.ADMIN and user.is_superuser)


class PacIsReadOnly(BasePermission):
    """PAC members monitor the work. They never change anything, on the website or here."""
    message = "PAC members have read-only access."

    def has_permission(self, request, view):
        return request.method in SAFE_METHODS or getattr(request.user, "role", None) != User.Role.PAC


class IsSystemAdmin(BasePermission):
    def has_permission(self, request, view):
        return is_system_admin(request.user)


class IsProfileOwnerOrAdmin(BasePermission):
    def has_object_permission(self, request, view, obj):
        return obj.user_id == request.user.pk or is_system_admin(request.user)


class ReportPermission(BasePermission):
    """Citizens submit reports. Only the reporter may edit or withdraw one, and only before the review starts."""
    def has_permission(self, request, view):
        if view.action == "create" and request.user.role != User.Role.CITIZEN:
            self.message = "Only citizens can submit reports."
            return False
        return True

    def has_object_permission(self, request, view, obj):
        if request.method in SAFE_METHODS:
            return True
        self.message = why_locked(obj, request.user)
        return not self.message


class CanDecideReports(BasePermission):
    def has_permission(self, request, view):
        return request.user.role in DECISION_ROLES


class CanReadCompanies(CanDecideReports):
    """The people who assign repairs need the list of companies."""


class WorkOrderPermission(BasePermission):
    """Administrators and the assigned company record progress. Other staff only read."""
    def has_permission(self, request, view):
        if request.user.role in (User.Role.CITIZEN, User.Role.NGO):
            return False
        return request.method in SAFE_METHODS or request.user.role in (User.Role.ADMIN, User.Role.COMPANY)

    def has_object_permission(self, request, view, obj):
        return request.method in SAFE_METHODS or is_system_admin(request.user) or obj.company.user_id == request.user.pk
