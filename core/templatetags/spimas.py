"""Template helpers: Material icons and the role-based navigation."""
from django import template
from django.templatetags.static import static
from django.urls import reverse
from django.utils.html import format_html

from accounts.models import User

register = template.Library()

CATEGORY_ICONS = {
    "road": "road", "bridge": "bridge", "water system": "water_drop", "school": "school",
    "hospital": "local_hospital", "public building": "account_balance",
}

# (url name, icon, label, css class). "optional" items are hidden on phones when space is short.
HOME = ("home", "home", "Home", "")
DASHBOARD = ("dashboard", "dashboard", "Dashboard", "")
REPORTS = ("reports", "list_alt", "Reports", "")
WORK_ORDERS = ("workorders", "engineering", "Work orders", "")
SESSIONS = ("staff_sessions", "devices", "Sessions", "optional")
STAFF = [DASHBOARD, REPORTS, WORK_ORDERS, SESSIONS]
ANONYMOUS = [HOME, ("login", "login", "Sign in", ""), ("register", "person_add", "Register", ""), ("staff_login", "badge", "Staff", "")]
NAVIGATION = {
    User.Role.CITIZEN: [HOME, DASHBOARD, ("report_create", "add_location_alt", "Report", "only-phone"), REPORTS],
    User.Role.COMPANY: [HOME, DASHBOARD, REPORTS, WORK_ORDERS],
    User.Role.NGO: [HOME, DASHBOARD, REPORTS],
    User.Role.ENGINEER: STAFF, User.Role.PAC: STAFF, User.Role.MINISTER: STAFF,
    User.Role.ADMIN: [
        ("admin_home", "monitoring", "Overview", ""), REPORTS, WORK_ORDERS, ("admin_users", "group", "Users", ""),
        ("admin_companies", "domain", "Companies", "optional"), ("admin_budgets", "payments", "Budgets", "optional"),
        ("admin_audit", "history", "Audit log", "optional"),
    ],
}


@register.simple_tag
def icon(name):
    return format_html('<svg class="icon" aria-hidden="true"><use href="{}#{}"></use></svg>', static("core/icons.svg"), name)


@register.filter
def category_icon(category):
    return CATEGORY_ICONS.get(str(category).lower(), "construction")


@register.filter
def audit_label(action):
    """staff_mfa_success -> Staff MFA success"""
    return action.replace("_", " ").capitalize().replace("mfa", "MFA")


# Detail pages highlight their section in the navigation.
SECTIONS = {"admin_user": "admin_users", "staff_account_create": "admin_users", "admin_budget": "admin_budgets",
            "report_detail": "reports", "report_edit": "reports", "workorder_update": "workorders"}


@register.simple_tag(takes_context=True)
def navigation(context):
    request = context.get("request")
    user = getattr(request, "user", None)
    current = request.resolver_match.url_name if request and request.resolver_match else ""
    current = SECTIONS.get(current, current)
    items = NAVIGATION.get(user.role, [HOME]) if user and user.is_authenticated else ANONYMOUS
    return [{"url": reverse(name), "icon": icon_name, "label": label, "css": css, "current": name == current}
            for name, icon_name, label, css in items]
