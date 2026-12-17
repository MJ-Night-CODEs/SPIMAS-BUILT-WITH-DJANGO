from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import LoginView, LogoutView
from django.contrib.auth import logout as auth_logout
from django.views.decorators.http import require_POST
from django.db import transaction
from django.db.models import Count, Q
from django.http import HttpResponseForbidden
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from accounts.models import User, StaffPasswordResetToken, StaffMFAFailure
from audit.models import AuditLog
from core.forms import CitizenRegistrationForm, LoginForm, PhoneVerificationForm, ResendCodeForm, StaffLoginForm
from reports.forms import DecisionForm, ReportForm
from reports.models import Category, Report, ReportHistory
from workorders.forms import CompanyForm, WorkOrderUpdateForm
from workorders.models import Company, Evidence, WorkOrder
from geography.models import Sector
from accounts.phone import normalize_rwanda_phone
from accounts.services import CodeResult, issue_phone_verification_code, seconds_until_resend, usable_code, verify_phone_code
from accounts.sms import SMSDeliveryError, is_demo_mode
from django.core.exceptions import ValidationError
from django.contrib.auth.hashers import check_password, make_password
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import PermissionDenied
from django.http import HttpResponseNotAllowed
from django.utils.http import url_has_allowed_host_and_scheme
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.utils.crypto import get_random_string
from django.utils import timezone
from datetime import timedelta
import base64
import hashlib
import io
import time
import secrets
from accounts.models import StaffLoginFailure, StaffRecoveryCode, PasswordHistory, StaffSession
from accounts.staff_security import (audit_security, client_ip, decrypt_secret, email_fingerprint,
                                     encrypt_secret, email_domain_allowed, lockout_message,
                                     lockout_minutes, new_recovery_codes,
                                     new_totp_secret, notify_new_signin, session_fingerprint, staff_mfa_required,
                                     verify_totp)


def portal_marker(response, value):
    from django.conf import settings
    response.set_cookie("spimas_portal", value, max_age=settings.SESSION_COOKIE_AGE,
                        secure=settings.SESSION_COOKIE_SECURE or None, httponly=True,
                        samesite=settings.SESSION_COOKIE_SAMESITE, path="/")
    return response


def landing(request):
    stats = {"reports": Report.objects.count(), "resolved": Report.objects.filter(status="resolved").count(), "districts": 30}
    return render(request, "core/landing.html", {"stats": stats})


def sectors_for_district(request):
    """Return the public sector choices for one selected district."""
    district_id = request.GET.get("district")
    if not district_id or not district_id.isdigit():
        return JsonResponse({"sectors": []})
    sectors = Sector.objects.filter(district_id=int(district_id)).order_by("name").values("id", "name")
    return JsonResponse({"sectors": list(sectors)})


class SignInView(LoginView):
    template_name = "core/login.html"
    authentication_form = LoginForm
    redirect_authenticated_user = True

    def form_valid(self, form):
        response = super().form_valid(form)
        AuditLog.objects.create(actor=self.request.user, action="login", entity_type="user", entity_id=self.request.user.pk)
        return portal_marker(response, "citizen")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["resend_phone"] = self.request.POST.get("username", "")
        errors = context["form"].errors.as_data().get("__all__", [])
        context["phone_unverified"] = any(error.code == "phone_unverified" for error in errors)
        return context


class StaffSignInView(SignInView):
    template_name = "core/staff_login.html"
    authentication_form = StaffLoginForm

    def dispatch(self, request, *args, **kwargs):
        if request.method not in {"GET", "POST"}:
            return HttpResponseNotAllowed(["GET", "POST"])
        return super().dispatch(request, *args, **kwargs)

    def form_valid(self, form):
        from django.contrib.auth import login as auth_login
        user = form.get_user()
        email, ip = form.cleaned_data["username"], client_ip(self.request)
        fingerprint = email_fingerprint(email)
        if user.role == User.Role.ADMIN and not user.is_superuser:
            return self.form_invalid(form)
        StaffLoginFailure.objects.filter(identifier_hash=fingerprint, ip_address=ip).delete()
        self.request.session.pop("staff_failures", None)
        session_key_before = self.request.session.session_key
        auth_login(self.request, user, backend="accounts.backends.StaffEmailBackend")
        self.request.session["staff_mfa_pending"] = True
        self.request.session["staff_session_started"] = time.time()
        self.request.session["staff_last_activity"] = time.time()
        self.request.session["staff_pending_next"] = self.get_redirect_url()
        if staff_mfa_required() and not user.mfa_enabled:
            # Setup may have been abandoned before: keep the key, which may already be in
            # an authenticator app, and issue recovery codes the person can actually see.
            User.objects.filter(pk=user.pk, mfa_secret="").update(mfa_secret=encrypt_secret(new_totp_secret()))
            user.refresh_from_db(fields=["mfa_secret"])
            user.staff_recovery_codes.all().delete()
            recovery = new_recovery_codes(10)
            for code in recovery:
                StaffRecoveryCode.objects.create(user=user, code_hash=make_password(code))
            self.request.session["staff_recovery_codes_once"] = recovery
        audit_security(self.request, "staff_password_verified", user, new_value={"session_rotated": session_key_before != self.request.session.session_key})
        return portal_marker(redirect("staff_mfa"), "staff")

    def form_invalid(self, form):
        email = self.request.POST.get("username", "")
        ip = client_ip(self.request)
        codes = {error.code for error in form.errors.as_data().get("__all__", [])}
        if codes & {"locked", "security_question"}:
            # The password was not tested, so this is not another failed password.
            user = User.objects.filter(email__iexact=email.strip()).first()
            locked = "locked" in codes
            audit_security(self.request, "staff_login_locked" if locked else "staff_login_failed", user,
                           new_value={"reason": "lockout" if locked else "security_question"})
            form.refresh_challenge()
            return super().form_invalid(form)
        if not form.non_field_errors():
            form.add_error(None, "Invalid credentials or account unavailable")
        if email:
            fingerprint = email_fingerprint(email)
            StaffLoginFailure.objects.create(identifier_hash=fingerprint, ip_address=ip)
            self.request.session["staff_failures"] = self.request.session.get("staff_failures", 0) + 1
            failures = StaffLoginFailure.objects.filter(identifier_hash=fingerprint, ip_address=ip, created_at__gte=timezone.now() - timedelta(minutes=30)).count()
            user = User.objects.filter(email__iexact=email.strip().lower()).first()
            audit_security(self.request, "staff_login_failed", user)
            if failures in (5, 20):
                action = "staff_login_locked" if failures == 5 else "staff_ip_failure_alert"
                audit_security(self.request, action, user, new_value={"failure_count": failures})
                if failures == 5:
                    from django.conf import settings
                    from django.core.mail import send_mail
                    for address in settings.ADMIN_ALERT_EMAILS:
                        send_mail("SPIMAS staff account locked", f"A staff login identifier reached the lockout threshold from IP {ip}.", settings.DEFAULT_FROM_EMAIL, [address], fail_silently=True)
            ip_failures = StaffLoginFailure.objects.filter(ip_address=ip, created_at__gte=timezone.now() - timedelta(minutes=10)).count()
            if ip_failures == 20:
                from django.conf import settings
                from django.core.mail import send_mail
                for address in settings.ADMIN_ALERT_EMAILS:
                    send_mail("SPIMAS staff login alert", f"At least 20 failed staff sign-in attempts came from {ip} in 10 minutes.", settings.DEFAULT_FROM_EMAIL, [address], fail_silently=True)
            form.errors.clear()
            minutes = lockout_minutes(email, ip)
            form.add_error(None, lockout_message(minutes) if minutes else "Invalid credentials or account unavailable")
            form.refresh_challenge()
            time.sleep(min(0.15 * min(failures, 5), 0.75))
        return super().form_invalid(form)

    def get_redirect_url(self):
        candidate = self.request.POST.get("next") or self.request.GET.get("next") or "/dashboard/"
        allowed = url_has_allowed_host_and_scheme(candidate, allowed_hosts={self.request.get_host()}, require_https=False)
        path = candidate.split("?", 1)[0]
        staff_paths = path.startswith(("/dashboard/", "/reports/", "/workorders/", "/admin-panel/", "/budgets/"))
        return candidate if allowed and staff_paths else "/dashboard/"


def complete_staff_sign_in(request, user, *, with_code):
    """Open the staff session once the password, and the code when required, are accepted."""
    StaffSession.objects.filter(user=user, session_key_hash=session_fingerprint(request.session.session_key)).delete()
    request.session.cycle_key()
    request.session.pop("staff_mfa_pending", None)
    request.session["staff_mfa_verified_at"] = time.time()
    request.session["staff_mfa_skipped"] = not with_code
    request.session["staff_last_activity"] = time.time()
    request.session["staff_ua_hash"] = hashlib.sha256(request.META.get("HTTP_USER_AGENT", "").encode()).hexdigest()
    current_session_hash = session_fingerprint(request.session.session_key)
    existing = list(StaffSession.objects.filter(user=user).order_by("-last_seen_at"))
    for old_session in existing[1:]:
        old_session.delete()
        audit_security(request, "staff_session_killed", user, new_value={"reason": "concurrent_session_limit"})
    StaffSession.objects.update_or_create(user=user, session_key_hash=current_session_hash)
    if with_code:
        audit_security(request, "staff_mfa_success", user)
    from audit.models import AuditLog
    previous = AuditLog.objects.filter(actor=user, action="staff_login_success").order_by("-created_at").first()
    new_device = not previous or previous.ip_address != client_ip(request) or previous.user_agent != request.META.get("HTTP_USER_AGENT", "")[:300]
    if new_device:
        notify_new_signin(user, request)
        audit_security(request, "staff_new_device_login", user)
        if user.role == User.Role.ADMIN:
            from django.conf import settings
            from django.core.mail import send_mail
            for address in settings.ADMIN_ALERT_EMAILS:
                send_mail("SPIMAS administrator sign-in", f"An administrator account signed in from new IP {client_ip(request)}.", settings.DEFAULT_FROM_EMAIL, [address], fail_silently=True)
    audit_security(request, "staff_login_success", user, new_value={} if with_code else {"authenticator": "off in demo mode"})
    target = request.session.pop("staff_pending_next", "/dashboard/")
    if user.must_change_password:
        return portal_marker(redirect("staff_password_change"), "staff")
    return portal_marker(redirect(target), "staff")


@never_cache
def staff_mfa(request):
    user = request.user
    if request.method not in {"GET", "POST"}:
        return HttpResponseNotAllowed(["GET", "POST"])
    if not user.is_authenticated or user.role not in {User.Role.ENGINEER, User.Role.PAC, User.Role.MINISTER, User.Role.ADMIN}:
        return redirect("staff_login")
    if not staff_mfa_required():
        if request.session.get("staff_mfa_verified_at"):
            return redirect("dashboard")
        return complete_staff_sign_in(request, user, with_code=False)
    try:
        secret = decrypt_secret(user.mfa_secret)
    except Exception:
        request.session.flush()
        return redirect("staff_login")
    recovery_codes = request.session.pop("staff_recovery_codes_once", [])
    error = ""
    if request.method == "POST":
        attempts = request.session.get("staff_mfa_attempts", 0)
        if attempts >= 5:
            audit_security(request, "staff_mfa_lockout", user)
            request.session.flush()
            return redirect("staff_login")
        raw = request.POST.get("code", "").strip().replace(" ", "")
        step = verify_totp(secret, raw, user.last_totp_step)
        recovery = None
        if step is None:
            for candidate in user.staff_recovery_codes.filter(used_at__isnull=True):
                if check_password(raw.upper(), candidate.code_hash):
                    recovery = candidate
                    break
        if step is not None or recovery:
            StaffMFAFailure.objects.filter(user=user, ip_address=client_ip(request)).delete()
            if recovery:
                recovery.used_at = timezone.now()
                recovery.save(update_fields=["used_at"])
                audit_security(request, "staff_recovery_code_used", user)
                from django.core.mail import send_mail
                from django.conf import settings
                send_mail("SPIMAS recovery code used", "A recovery code was used to access your staff account. Contact an administrator if this was not you.", settings.DEFAULT_FROM_EMAIL, [user.email], fail_silently=True)
            else:
                user.last_totp_step = step
            user.mfa_enabled = True
            user.last_mfa_at = timezone.now()
            user.save(update_fields=["last_totp_step", "mfa_enabled", "last_mfa_at"])
            return complete_staff_sign_in(request, user, with_code=True)
        request.session["staff_mfa_attempts"] = attempts + 1
        mfa_failure = StaffMFAFailure.objects.create(user=user, ip_address=client_ip(request))
        audit_security(request, "staff_mfa_failure", user, new_value={"attempt": attempts + 1})
        if StaffMFAFailure.objects.filter(user=user, ip_address=mfa_failure.ip_address, created_at__gte=timezone.now() - timedelta(minutes=15)).count() == 5:
            audit_security(request, "staff_mfa_lockout", user)
            from django.conf import settings
            from django.core.mail import send_mail
            for address in settings.ADMIN_ALERT_EMAILS:
                send_mail("SPIMAS staff MFA locked", f"A staff MFA challenge reached its failure limit from IP {mfa_failure.ip_address}.", settings.DEFAULT_FROM_EMAIL, [address], fail_silently=True)
        error = "Invalid verification code. Try again."
    uri = f"otpauth://totp/SPIMAS:{user.email}?secret={secret}&issuer=SPIMAS&period=30&digits=6"
    try:
        import qrcode
        image = qrcode.make(uri)
        output = io.BytesIO()
        image.save(output, format="PNG")
        qr_data = "data:image/png;base64," + base64.b64encode(output.getvalue()).decode()
    except Exception:
        qr_data = ""
    return render(request, "core/staff_mfa.html", {"qr_data": qr_data, "secret": secret, "error": error, "recovery_codes": recovery_codes, "enrolling": not user.mfa_enabled})


@never_cache
def staff_password_change(request):
    if not request.user.is_authenticated or request.user.role not in {User.Role.ENGINEER, User.Role.PAC, User.Role.MINISTER, User.Role.ADMIN}:
        return redirect("staff_login")
    if request.method == "POST":
        current = request.POST.get("current_password", "")
        new = request.POST.get("new_password", "")
        if not request.user.check_password(current):
            return render(request, "core/staff_password_change.html", {"error": "Password change could not be completed."})
        from django.contrib.auth.password_validation import validate_password
        try:
            validate_password(new, request.user)
            history = list(request.user.password_history.order_by("-created_at")[:5])
            if any(check_password(new, entry.password_hash) for entry in history):
                raise ValidationError("Password recently used.")
        except ValidationError:
            return render(request, "core/staff_password_change.html", {"error": "Choose a new password that meets the security requirements."})
        PasswordHistory.objects.create(user=request.user, password_hash=request.user.password)
        request.user.set_password(new)
        request.user.must_change_password = False
        request.user.password_changed_at = timezone.now()
        request.user.save(update_fields=["password", "must_change_password", "password_changed_at"])
        StaffSession.objects.filter(user=request.user).delete()
        audit_security(request, "staff_password_changed", request.user)
        request.session.flush()
        return redirect("staff_login")
    return render(request, "core/staff_password_change.html")


def _send_phone_code(request, user):
    """Send a code to this citizen, remember who is verifying, and show a clear message."""
    request.session["pending_phone_user_id"] = user.pk
    try:
        otp, code = issue_phone_verification_code(user)
    except ValidationError as exc:
        messages.warning(request, exc.messages[0])
        return
    except SMSDeliveryError:
        messages.error(request, "We could not send the SMS. Press Resend code to try again.")
        return
    if not is_demo_mode():
        messages.info(request, "Enter the SMS code sent to your phone to activate your account.")
    elif settings.OTP_DEMO_DISPLAY:
        # Local demo only: lets the verification page show the code.
        request.session["dev_otp"] = {"id": otp.pk, "code": code}
        messages.info(request, "A verification code was generated. Enter it to activate your account.")
    else:
        messages.info(request, "A verification code was generated. Find it in the server terminal.")


def _demo_code_to_show(request, otp):
    """Return the code for the yellow DEVELOPMENT MODE box, or an empty string."""
    if not (is_demo_mode() and settings.OTP_DEMO_DISPLAY and otp):
        return ""
    saved = request.session.get("dev_otp") or {}
    return saved["code"] if saved.get("id") == otp.pk else ""


def _pending_registration(data):
    """Find an unfinished registration for this phone, so registering again resumes it.

    The password must match: otherwise anyone could change another person's pending account.
    """
    try:
        phone = normalize_rwanda_phone(data.get("phone_number", ""))
    except ValueError:
        return None
    user = User.objects.filter(phone_number=phone, role=User.Role.CITIZEN, is_verified=False, is_active=True).first()
    return user if user and user.check_password(data.get("password", "")) else None


def register(request):
    pending = _pending_registration(request.POST) if request.method == "POST" else None
    form = CitizenRegistrationForm(request.POST or None, instance=pending)
    if request.method == "POST" and form.is_valid():
        user = form.save()
        _send_phone_code(request, user)
        return redirect("verify_phone")
    return render(request, "core/register.html", {"form": form})


@never_cache
def verify_phone(request):
    user_id = request.session.get("pending_phone_user_id")
    user = User.objects.filter(pk=user_id, role=User.Role.CITIZEN).first()
    if not user or user.is_verified:
        # Reached by refresh or the Back button after the work is already done.
        if request.user.is_authenticated:
            return redirect("dashboard")
        return redirect("login" if user else "register")
    form = PhoneVerificationForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        result = verify_phone_code(user, form.cleaned_data["code"])
        if result == CodeResult.OK:
            request.session.pop("pending_phone_user_id", None)
            request.session.pop("dev_otp", None)
            login(request, user, backend="accounts.backends.CitizenPhoneBackend")
            AuditLog.objects.create(actor=user, action="phone_verified", entity_type="user", entity_id=user.pk)
            messages.success(request, "Your phone is verified. Your account is ready.")
            return portal_marker(redirect("dashboard"), "citizen")
        form.add_error("code", {
            CodeResult.WRONG: "That code is wrong. Check it and try again.",
            CodeResult.EXPIRED: "That code has expired. Press Resend code to get a new one.",
            CodeResult.BLOCKED: "Too many wrong codes. Press Resend code to get a new one.",
        }[result])
    otp = usable_code(user)
    return render(request, "core/verify_phone.html", {
        "form": form, "phone_number": user.phone_number, "code_active": bool(otp),
        "expires_in": int((otp.expires_at - timezone.now()).total_seconds()) if otp else 0,
        "resend_in": seconds_until_resend(user), "demo_code": _demo_code_to_show(request, otp),
    })


def resend_phone_code(request):
    form = ResendCodeForm(request.POST or None, initial={"phone_number": request.GET.get("phone", "")})
    if request.method == "POST" and form.is_valid():
        user = User.objects.filter(phone_number=form.cleaned_data["phone_number"], role=User.Role.CITIZEN, is_verified=False).first()
        if user:
            _send_phone_code(request, user)
            return redirect("verify_phone")
        messages.info(request, "If this number has an unverified citizen account, a new code was sent.")
        return redirect("login")
    return render(request, "core/resend_code.html", {"form": form})


@require_POST
def logout_view(request):
    user = request.user if request.user.is_authenticated else None
    if user:
        StaffSession.objects.filter(user=user, session_key_hash=session_fingerprint(request.session.session_key)).delete()
        AuditLog.objects.create(actor=user, action="logout", entity_type="user", entity_id=user.pk)
    auth_logout(request)
    messages.info(request, "You have been signed out.")
    response = redirect("home")
    response.delete_cookie("spimas_portal", path="/")
    return response


@login_required
def staff_sessions(request):
    if request.user.role not in {User.Role.ENGINEER, User.Role.PAC, User.Role.MINISTER, User.Role.ADMIN}:
        raise PermissionDenied
    if request.method == "POST":
        StaffSession.objects.filter(user=request.user).delete()
        audit_security(request, "staff_sessions_revoked", request.user)
        request.session.flush()
        messages.info(request, "All staff sessions have been signed out. Sign in again to continue.")
        return redirect("staff_login")
    active_sessions = request.user.staff_sessions.order_by("-last_seen_at")
    return render(request, "core/staff_sessions.html", {"active_sessions": active_sessions})


@login_required
@require_POST
def staff_issue_password_reset(request, user_id):
    if request.user.role != User.Role.ADMIN or not request.user.is_superuser:
        raise PermissionDenied
    from django.conf import settings
    if settings.DEBUG and settings.EMAIL_BACKEND.endswith("console.EmailBackend"):
        messages.error(request, "Password reset email is disabled with the development console backend. Configure an email backend first.")
        return redirect("dashboard")
    target = get_object_or_404(User, pk=user_id, role__in=[User.Role.ENGINEER, User.Role.PAC, User.Role.MINISTER, User.Role.ADMIN])
    token = secrets.token_urlsafe(32)
    StaffPasswordResetToken.objects.filter(user=target, used_at__isnull=True).update(used_at=timezone.now())
    StaffPasswordResetToken.objects.create(
        user=target, token_hash=hashlib.sha256(token.encode()).hexdigest(),
        expires_at=timezone.now() + timedelta(minutes=15),
    )
    StaffSession.objects.filter(user=target).delete()
    reset_url = request.build_absolute_uri(reverse("staff_password_reset"))
    from django.core.mail import send_mail
    send_mail("SPIMAS staff password reset", f"An administrator issued a one-time password reset. Open {reset_url} and enter this one-time code within 15 minutes:\n\n{token}", settings.DEFAULT_FROM_EMAIL, [target.email], fail_silently=True)
    audit_security(request, "staff_password_reset_issued", target, new_value={"admin_id": request.user.pk})
    messages.success(request, "A single-use password reset link was sent to the staff member.")
    return redirect("dashboard")


@never_cache
def staff_password_reset(request):
    if request.method not in {"GET", "POST"}:
        return HttpResponseNotAllowed(["GET", "POST"])
    if request.method == "GET":
        return render(request, "core/staff_password_reset.html", {"error": ""})
    email = (request.POST.get("email", "") or "").strip().lower()
    token = request.POST.get("reset_code", "")
    user = User.objects.filter(email__iexact=email, role__in=[User.Role.ENGINEER, User.Role.PAC, User.Role.MINISTER, User.Role.ADMIN]).first() if email else None
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    reset = StaffPasswordResetToken.objects.filter(user=user, token_hash=token_hash, used_at__isnull=True, expires_at__gt=timezone.now()).first() if user and token else None
    generic_error = "This reset link is invalid or expired. Ask your administrator for a new one."
    if not reset:
        return render(request, "core/staff_password_reset.html", {"error": generic_error}, status=400)
    error = ""
    if request.method == "POST":
        password, confirmation = request.POST.get("new_password", ""), request.POST.get("confirm_password", "")
        try:
            if password != confirmation:
                raise ValidationError("Password confirmation does not match.")
            validate_password(password, user)
        except ValidationError:
            error = "Choose a password that meets the requirements and confirm it."
        if not error:
            with transaction.atomic():
                locked = StaffPasswordResetToken.objects.select_for_update().filter(pk=reset.pk, used_at__isnull=True, expires_at__gt=timezone.now()).first()
                if not locked:
                    return render(request, "core/staff_password_reset.html", {"error": generic_error}, status=400)
                locked.used_at = timezone.now()
                locked.save(update_fields=["used_at"])
                PasswordHistory.objects.create(user=user, password_hash=user.password)
                user.set_password(password)
                user.must_change_password = True
                user.password_changed_at = timezone.now()
                user.save(update_fields=["password", "must_change_password", "password_changed_at"])
                StaffSession.objects.filter(user=user).delete()
                audit_security(request, "staff_password_reset_completed", user)
            messages.success(request, "Your password was reset. Sign in and complete the required password change.")
            return redirect("staff_login")
    return render(request, "core/staff_password_reset.html", {"error": error})


def company_apply(request):
    form = CompanyForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.info(request, "Company application received. An administrator must approve it before access is granted.")
        return redirect("home")
    return render(request, "core/company_apply.html", {"form": form})


def _visible_reports(user):
    qs = Report.objects.select_related("category", "district", "submitted_by")
    if user.role == User.Role.CITIZEN: return qs.filter(submitted_by=user)
    if user.role == User.Role.ENGINEER: return qs.filter(district=user.district)
    if user.role == User.Role.COMPANY: return qs.filter(work_orders__company__user=user).distinct()
    if user.role in (User.Role.PAC, User.Role.MINISTER, User.Role.ADMIN): return qs
    return qs.none()


@login_required
def dashboard(request):
    role = request.user.role
    if role == User.Role.ADMIN:
        return redirect("admin_home")
    if role in (User.Role.PAC, User.Role.MINISTER, User.Role.NGO):
        reports = Report.objects.all()
        context = {"total": reports.count(), "resolved": reports.filter(status="resolved").count(),
                   "critical": reports.filter(severity="critical").exclude(status__in=["resolved", "rejected"]).count(),
                   "reports": _visible_reports(request.user)[:8],
                   "districts": reports.values("district__name").annotate(total=Count("id")).order_by("-total")[:8]}
    else:
        reports = _visible_reports(request.user)
        context = {"total": reports.count(), "resolved": reports.filter(status="resolved").count(),
                   "pending": reports.exclude(status__in=["resolved", "rejected"]).count(),
                   "reports": reports[:8], "orders": WorkOrder.objects.filter(company__user=request.user)[:8] if role == User.Role.COMPANY else None}
    return render(request, "core/dashboard.html", context)


@login_required
def reports_list(request):
    # The page filters its own rows; ?status= only chooses the starting filter.
    return render(request, "core/reports.html", {
        "reports": _visible_reports(request.user), "statuses": Report.Status.choices, "status": request.GET.get("status", ""),
    })


@login_required
def report_create(request):
    if request.user.role != User.Role.CITIZEN: return HttpResponseForbidden()
    form = ReportForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        report = form.save(commit=False)
        report.submitted_by = request.user
        with transaction.atomic():
            report.save()
            ReportHistory.objects.create(report=report, actor=request.user, to_status=report.status, note="Report submitted")
            AuditLog.objects.create(actor=request.user, action="report_submitted", entity_type="report", entity_id=report.pk, new_value={"status": report.status, "severity": report.severity})
        messages.success(request, "Your report has been submitted.")
        return redirect("report_detail", pk=report.pk)
    # Without a key Google only offers a watermarked preview, which is acceptable in development.
    load_google_maps = bool(settings.GOOGLE_MAPS_API_KEY) or settings.DEBUG
    request.uses_google_maps = load_google_maps
    return render(request, "core/report_form.html", {
        "form": form, "load_google_maps": load_google_maps,
        "google_maps_api_key": settings.GOOGLE_MAPS_API_KEY, "google_maps_map_id": settings.GOOGLE_MAPS_MAP_ID,
    })


@login_required
def report_detail(request, pk):
    report = get_object_or_404(_visible_reports(request.user), pk=pk)
    return render(request, "core/report_detail.html", {"report": report, "decision_form": DecisionForm(status=report.status), "approved_companies": Company.objects.filter(approved=True)})


@login_required
def report_decision(request, pk):
    report = get_object_or_404(_visible_reports(request.user), pk=pk)
    if request.user.role not in [User.Role.ENGINEER, User.Role.ADMIN, User.Role.MINISTER]: return HttpResponseForbidden()
    if request.method != "POST": return redirect("report_detail", pk=pk)
    form = DecisionForm(request.POST, status=report.status)
    if not form.is_valid():
        messages.error(request, next(iter(form.errors.values()))[0])
        return redirect("report_detail", pk=pk)
    action, note = form.cleaned_data["action"], form.cleaned_data["note"]
    old = report.status
    with transaction.atomic():
        report = Report.objects.select_for_update().get(pk=report.pk)
        if action == "review" and old == Report.Status.SUBMITTED:
            report.status = Report.Status.UNDER_REVIEW
        elif action == "reject" and old in [Report.Status.SUBMITTED, Report.Status.UNDER_REVIEW] and note:
            report.status, report.rejection_reason = Report.Status.REJECTED, note
        elif action == "assign" and old == Report.Status.UNDER_REVIEW:
            company = get_object_or_404(Company, pk=form.cleaned_data["company"], approved=True)
            WorkOrder.objects.create(report=report, company=company, assigned_by=request.user)
            report.status = Report.Status.ASSIGNED
        elif action == "resolve" and old == Report.Status.IN_PROGRESS:
            report.status = Report.Status.RESOLVED
            report.work_orders.filter(status=WorkOrder.Status.COMPLETED).update(verified_at=timezone.now())
        else:
            messages.error(request, "That action is not valid for this report's current status.")
            return redirect("report_detail", pk=pk)
        report.validated_by = request.user
        report.save()
        ReportHistory.objects.create(report=report, actor=request.user, from_status=old, to_status=report.status, note=note)
        AuditLog.objects.create(actor=request.user, action="report_status_changed", entity_type="report", entity_id=report.pk, old_value={"status": old}, new_value={"status": report.status})
    return redirect("report_detail", pk=pk)


@login_required
def workorders_list(request):
    if request.user.role == User.Role.COMPANY: orders = WorkOrder.objects.filter(company__user=request.user)
    elif request.user.role == User.Role.ENGINEER: orders = WorkOrder.objects.filter(report__district=request.user.district)
    elif request.user.role in [User.Role.ADMIN, User.Role.MINISTER, User.Role.PAC]: orders = WorkOrder.objects.all()
    else: return HttpResponseForbidden()
    return render(request, "core/workorders.html", {"orders": orders.select_related("report__category", "report__district", "company").prefetch_related("evidence")})


def _sync_report_with_order(order, actor):
    """Keep the report's status in step with its work order."""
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
    ReportHistory.objects.create(report=report, actor=actor, from_status=old, to_status=target, note=f"Work order {order.get_status_display().lower()}")


@login_required
def workorder_update(request, pk):
    orders = WorkOrder.objects.select_related("report__category", "report__district", "company")
    if request.user.role != User.Role.ADMIN:
        orders = orders.filter(company__user=request.user)
    order = get_object_or_404(orders, pk=pk)
    if order.status == WorkOrder.Status.CANCELLED or order.report.status in (Report.Status.RESOLVED, Report.Status.REJECTED):
        messages.error(request, "This work order is closed and cannot be changed.")
        return redirect("workorders")
    old_status = order.status
    form = WorkOrderUpdateForm(request.POST or None, request.FILES or None, instance=order)
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            order = form.save(commit=False)
            order.completed_at = (order.completed_at or timezone.now()) if order.status == WorkOrder.Status.COMPLETED else None
            order.save()
            if order.status != old_status:
                _sync_report_with_order(order, request.user)
            if form.cleaned_data["evidence"]:
                Evidence.objects.create(order=order, image=form.cleaned_data["evidence"])
            AuditLog.objects.create(actor=request.user, action="work_order_updated", entity_type="work_order", entity_id=order.pk, old_value={"status": old_status}, new_value={"status": order.status})
        messages.success(request, "Work order updated.")
        return redirect("workorders")
    return render(request, "core/workorder_update.html", {"form": form, "order": order})
