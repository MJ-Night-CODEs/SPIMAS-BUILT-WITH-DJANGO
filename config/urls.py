from django.contrib import admin
from django.urls import include, path
from django.conf import settings
from django.views.generic import RedirectView
from drf_spectacular.views import SpectacularAPIView, SpectacularSwaggerSplitView
from core import error_views
from core import admin_views
from core.dev_views import dev_sms_inbox
from core.media_views import PhotoView
from core.views import (SignInView, StaffSignInView, staff_mfa, staff_password_change, staff_password_reset, staff_issue_password_reset, staff_sessions, logout_view, password_forgot, password_reset, resend_phone_code, verify_phone, sectors_for_district, company_apply,
                        dashboard, landing, profile, register, report_create, report_decision,
                        report_detail, report_edit, reports_list, workorder_update, workorders_list)

urlpatterns = [
    # The documentation comes first, or "schema" and "docs" would be read as versions.
    path("api/schema/", SpectacularAPIView.as_view(api_version="v1"), name="schema"),
    path("api/schema/v2/", SpectacularAPIView.as_view(api_version="v2"), name="schema_v2"),
    path("api/docs/", SpectacularSwaggerSplitView.as_view(url_name="schema", template_name="core/api_docs.html"), name="api_docs"),
    path("api/<str:version>/", include("api.urls")),
    path("i18n/", include("django.conf.urls.i18n")),
    path("", include("pwa.urls")),
    path("media/<path:path>", PhotoView.as_view(), name="photo"),
    # Django's own sign-in form has no lockout, so only the staff page is used.
    path(settings.STAFF_ADMIN_URL + "login/", RedirectView.as_view(pattern_name="staff_login")),
    path(settings.STAFF_ADMIN_URL, admin.site.urls), path("", landing, name="home"),
    path("accounts/login/", SignInView.as_view(), name="login"), path("accounts/logout/", logout_view, name="logout"),
    path("staff/logout/", logout_view, name="staff_logout"),
    path("accounts/verify-phone/", verify_phone, name="verify_phone"), path("accounts/resend-code/", resend_phone_code, name="resend_phone_code"),
    path("accounts/password/forgot/", password_forgot, name="password_forgot"), path("accounts/password/reset/", password_reset, name="password_reset"),
    path("staff/login/", StaffSignInView.as_view(), name="staff_login"),
    path("staff/mfa/", staff_mfa, name="staff_mfa"), path("staff/password/change/", staff_password_change, name="staff_password_change"),
    path("staff/sessions/", staff_sessions, name="staff_sessions"),
    path("admin-panel/users/<int:user_id>/reset-password/", staff_issue_password_reset, name="staff_issue_password_reset"),
    path("staff/password/reset/", staff_password_reset, name="staff_password_reset"),
    path("geography/sectors/", sectors_for_district, name="sectors_for_district"),
    path("accounts/register/", register, name="register"), path("companies/apply/", company_apply, name="company_apply"),
    path("dashboard/", dashboard, name="dashboard"), path("profile/", profile, name="profile"), path("reports/", reports_list, name="reports"),
    path("reports/new/", report_create, name="report_create"), path("reports/<int:pk>/", report_detail, name="report_detail"),
    path("reports/<int:pk>/edit/", report_edit, name="report_edit"),
    path("reports/<int:pk>/decision/", report_decision, name="report_decision"),
    path("workorders/", workorders_list, name="workorders"), path("workorders/<int:pk>/update/", workorder_update, name="workorder_update"),
    path("admin", admin_views.admin_shortcut), path("admin/", admin_views.admin_shortcut), path("admin-panel", admin_views.admin_shortcut),
    path("admin-panel/", admin_views.admin_home, name="admin_home"),
    path("admin-panel/users/", admin_views.users_list, name="admin_users"),
    path("admin-panel/users/new/", admin_views.staff_account_create, name="staff_account_create"),
    path("admin-panel/users/<int:user_id>/", admin_views.user_detail, name="admin_user"),
    path("admin-panel/companies/", admin_views.companies_list, name="admin_companies"),
    path("admin-panel/companies/<int:pk>/status/", admin_views.company_status, name="admin_company_status"),
    path("admin-panel/budgets/", admin_views.budgets_list, name="admin_budgets"),
    path("admin-panel/budgets/<int:pk>/", admin_views.budget_detail, name="admin_budget"),
    path("admin-panel/categories/", admin_views.categories, name="admin_categories"),
    path("admin-panel/audit/", admin_views.audit_log, name="admin_audit"),
    path("admin-panel/dev-sms/", dev_sms_inbox, name="dev_sms_inbox"),  # 404 unless DEBUG, demo mode and DEV_SMS_INBOX
    path("admin-panel/reports.csv", admin_views.reports_export, name="admin_reports_export"),
]

handler400 = error_views.bad_request
handler403 = error_views.permission_denied
handler404 = error_views.page_not_found
handler500 = error_views.server_error
