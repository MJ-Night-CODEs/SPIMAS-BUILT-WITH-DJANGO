from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import LoginView, LogoutView
from django.contrib.auth import logout as auth_logout
from django.views.decorators.http import require_POST
from django.db import IntegrityError, transaction
from django.db.models import Count, Q
from django.http import HttpResponseForbidden
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from accounts.models import OTPCode, User, StaffPasswordResetToken, StaffMFAFailure
from audit.models import AuditLog
from core.background import mail_later, run_later, try_mail
from core.ratelimit import forget, limit_posts
from core.forms import CitizenRegistrationForm, LoginForm, PhoneVerificationForm, PasswordResetForm, ResendCodeForm, StaffLoginForm
from reports.forms import DecisionForm, ReportForm
from reports.models import Report
from reports.services import (InvalidDecision, ReportLocked, decide_report, edit_report, record_submission,
                              visible_reports, why_locked)
from workorders.forms import CompanyForm, WorkOrderUpdateForm
from workorders.models import Company, WorkOrder
from workorders.services import WorkOrderClosed, save_work_order, visible_work_orders, work_order_is_closed
from geography.models import Sector
from accounts.phone import normalize_rwanda_phone
from accounts.services import (CodeResult, citizen_for_reset, issue_password_reset_code, issue_phone_verification_code, reset_password_with_code,
                               seconds_until_resend, tell_password_changed, usable_code, verify_phone_code)
from accounts.sms import is_demo_mode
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
from accounts.staff_security import (alert_administrators, audit_security, client_ip, decrypt_secret, email_fingerprint,
                                     encrypt_secret, email_domain_allowed, end_access, lockout_message,
                                     lockout_minutes, new_recovery_codes,
                                     new_totp_secret, notify_new_signin, record_staff_login_failure, session_fingerprint, staff_mfa_required,
                                     too_many_codes, verify_totp)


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
            failures = record_staff_login_failure(self.request, email)
            self.request.session["staff_failures"] = self.request.session.get("staff_failures", 0) + 1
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
            alert_administrators("SPIMAS administrator sign-in", f"An administrator account signed in from new IP {client_ip(request)}.")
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
        if attempts >= 5 or too_many_codes(user):
            audit_security(request, "staff_mfa_lockout", user)
            request.session.flush()
            return redirect("staff_login")
        raw = request.POST.get("code", "").strip().replace(" ", "")
        step = verify_totp(secret, raw, user.last_totp_step)
        # The conditional updates let only one of two simultaneous requests use the same code.
        if step is not None and not User.objects.filter(pk=user.pk, last_totp_step__lt=step).update(last_totp_step=step):
            step = None
        recovery = None
        if step is None:
            for candidate in user.staff_recovery_codes.filter(used_at__isnull=True):
                if check_password(raw.upper(), candidate.code_hash):
                    if user.staff_recovery_codes.filter(pk=candidate.pk, used_at__isnull=True).update(used_at=timezone.now()):
                        recovery = candidate
                    break
        if step is not None or recovery:
            StaffMFAFailure.objects.filter(user=user, ip_address=client_ip(request)).delete()
            forget("staff-mfa", user.pk)
            if recovery:
                audit_security(request, "staff_recovery_code_used", user)
                mail_later("SPIMAS recovery code used", "A recovery code was used to access your staff account. Contact an administrator if this was not you.", user.email)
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
            alert_administrators("SPIMAS staff MFA locked", f"A staff MFA challenge reached its failure limit from IP {mfa_failure.ip_address}.")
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
        end_access(request.user)
        audit_security(request, "staff_password_changed", request.user)
        request.session.flush()
        return redirect("staff_login")
    return render(request, "core/staff_password_change.html")


ALREADY_REGISTERED = ("Someone tried to create a SPIMAS account with this number, but it already has one. Sign in, or choose Forgot your password. "
                      "If this was not you, you can ignore this message.")
CANNOT_REGISTER = "SPIMAS could not create an account with the details you entered. Please contact SPIMAS support."


def _send_phone_code(request, phone, user, notice=""):
    """Send a code to this citizen, or a notice to a number that cannot use one. The page is the same for both."""
    request.session["pending_phone"] = phone
    try:
        issue_phone_verification_code(phone, user, notice)
    except ValidationError as exc:
        messages.warning(request, exc.messages[0])
        return
    messages.info(request, "A verification code was generated." if is_demo_mode()
                  else "We sent an SMS to this number. Enter the code from it to activate your account.")


def _unverified_citizen(phone):
    return User.objects.filter(phone_number=phone, role=User.Role.CITIZEN, is_verified=False, is_active=True).first()


def _pending_registration(data):
    """Find an unfinished registration for this phone, so registering again resumes it.

    The password must match: otherwise anyone could change another person's pending account.
    """
    try:
        user = _unverified_citizen(normalize_rwanda_phone(data.get("phone_number", "")))
    except ValueError:
        user = None
    password = data.get("password", "")
    if user is None:
        make_password(password)  # Takes as long as testing it.
        return None
    return user if user.check_password(password) else None


@limit_posts("register", 60, 3600)
def register(request):
    """The answer is the same for new and existing numbers. Only the SMS, which the owner of the phone reads, differs."""
    pending = _pending_registration(request.POST) if request.method == "POST" else None
    form = CitizenRegistrationForm(request.POST or None, instance=pending)
    if request.method == "POST" and form.is_valid():
        user, used = None, form.already_used
        if used:
            make_password(form.cleaned_data["password"])  # Takes as long as creating the account.
        else:
            try:
                with transaction.atomic():
                    user = form.save()
            except IntegrityError:  # The same number was registered in this moment.
                used = {"phone_number"}
        phone = form.cleaned_data["phone_number"]
        if used:
            audit_security(request, "registration_refused", new_value={"already_used": sorted(used)})
        else:
            audit_security(request, "registration_started", entity_id=user.pk)
        _send_phone_code(request, phone, user, ALREADY_REGISTERED if "phone_number" in used else CANNOT_REGISTER)
        return redirect("verify_phone")
    return render(request, "core/register.html", {"form": form})


@never_cache
def verify_phone(request):
    phone = request.session.get("pending_phone")
    if not phone:
        # Reached by refresh or the Back button after the work is already done.
        return redirect("dashboard" if request.user.is_authenticated else "register")
    form = PhoneVerificationForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        result, user = verify_phone_code(phone, form.cleaned_data["code"])
        if result == CodeResult.OK:
            request.session.pop("pending_phone", None)
            login(request, user, backend="accounts.backends.CitizenPhoneBackend")
            AuditLog.objects.create(actor=user, action="phone_verified", entity_type="user", entity_id=user.pk)
            messages.success(request, "Your phone is verified. Your account is ready.")
            return portal_marker(redirect("dashboard"), "citizen")
        form.add_error("code", {
            CodeResult.WRONG: "That code is wrong. Check it and try again.",
            CodeResult.EXPIRED: "That code has expired. Press Resend code to get a new one.",
            CodeResult.BLOCKED: "Too many wrong codes. Press Resend code to get a new one.",
        }[result])
    otp = usable_code(phone)
    return render(request, "core/verify_phone.html", {
        "form": form, "phone_number": phone, "code_active": bool(otp),
        "expires_in": int((otp.expires_at - timezone.now()).total_seconds()) if otp else 0,
        "resend_in": seconds_until_resend(phone),
    })


@limit_posts("sms", 60, 3600)
def resend_phone_code(request):
    form = ResendCodeForm(request.POST or None, initial={"phone_number": request.GET.get("phone", "")})
    if request.method == "POST" and form.is_valid():
        phone = form.cleaned_data["phone_number"]
        _send_phone_code(request, phone, _unverified_citizen(phone))
        return redirect("verify_phone")
    return render(request, "core/resend_code.html", {"form": form})


@never_cache
@limit_posts("sms", 60, 3600)
def password_forgot(request):
    """Send a reset code. The answer is the same for every number, so it does not tell who has an account."""
    form = ResendCodeForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        phone = form.cleaned_data["phone_number"]
        request.session["reset_phone"] = phone
        user, result = citizen_for_reset(phone), "sent"
        try:
            issue_password_reset_code(phone, user)
        except ValidationError:
            result = "too_often"  # The earlier code still works.
        audit_security(request, "citizen_password_reset_requested", entity_id=user.pk if user else None, new_value={"result": result if user else "no account"})
        return redirect("password_reset")
    return render(request, "core/password_forgot.html", {"form": form})


@never_cache
@limit_posts("citizen-reset", 60, 900)
def password_reset(request):
    phone = request.session.get("reset_phone")
    if not phone:
        return redirect("password_forgot")
    form = PasswordResetForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        try:
            result, user = reset_password_with_code(phone, form.cleaned_data["code"], form.cleaned_data["new_password"])
        except ValidationError as exc:
            form.add_error("new_password", exc)
        else:
            if result == CodeResult.OK:
                auth_logout(request)  # Also forgets the phone number and the demo code.
                audit_security(request, "citizen_password_reset_completed", user)
                run_later(tell_password_changed, user)
                messages.success(request, "Your password was changed. Sign in with the new one.")
                return redirect("login")
            audit_security(request, "citizen_password_reset_failed", new_value={"result": result.value})
            form.add_error("code", "This code is wrong or no longer valid. Check it, or ask for a new code.")
    return render(request, "core/password_reset.html", {
        "form": form, "phone_number": phone, "minutes": settings.OTP_EXPIRY_MINUTES,
    })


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
        end_access(request.user)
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
    end_access(target)
    reset_url = request.build_absolute_uri(reverse("staff_password_reset"))
    sent = try_mail("SPIMAS staff password reset", f"An administrator issued a one-time password reset. Open {reset_url} and enter this one-time code within 15 minutes:\n\n{token}", target.email)
    audit_security(request, "staff_password_reset_issued", target, new_value={"admin_id": request.user.pk, "email_sent": sent})
    if sent:
        messages.success(request, "A single-use password reset link was sent to the staff member.")
    else:
        StaffPasswordResetToken.objects.filter(user=target, used_at__isnull=True).update(used_at=timezone.now())
        messages.error(request, "The email could not be sent, so the reset was cancelled. Try again later, or set a temporary password.")
    return redirect("dashboard")


@never_cache
@limit_posts("staff-reset", 20, 900)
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
                end_access(user)
                audit_security(request, "staff_password_reset_completed", user)
            messages.success(request, "Your password was reset. Sign in and complete the required password change.")
            return redirect("staff_login")
    return render(request, "core/staff_password_reset.html", {"error": error})


@limit_posts("company", 30, 3600)
def company_apply(request):
    form = CompanyForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        refused = form.already_used
        if refused:
            make_password(form.cleaned_data["password"])  # Takes as long as creating the account.
        else:
            try:
                form.save()
            except IntegrityError:
                refused = True
        if refused:
            mail_later("SPIMAS company application", "Someone applied for a SPIMAS company account with this email address. The email, phone or registration number is already in use, so no new application was created. If this was you, contact SPIMAS support.", form.cleaned_data["email"])
        audit_security(request, "company_application_refused" if refused else "company_application_received", new_value={"registration_number": form.cleaned_data["registration_number"]})
        messages.info(request, "Company application received. An administrator must approve it before access is granted.")
        return redirect("home")
    return render(request, "core/company_apply.html", {"form": form})


@login_required
def dashboard(request):
    role = request.user.role
    if role == User.Role.ADMIN:
        return redirect("admin_home")
    if role in (User.Role.PAC, User.Role.MINISTER, User.Role.NGO):
        reports = Report.objects.all()
        context = {"total": reports.count(), "resolved": reports.filter(status="resolved").count(),
                   "critical": reports.filter(severity="critical").exclude(status__in=Report.CLOSED_STATUSES).count(),
                   "reports": visible_reports(request.user)[:8],
                   "districts": reports.values("district__name").annotate(total=Count("id")).order_by("-total")[:8]}
    else:
        reports = visible_reports(request.user)
        context = {"total": reports.count(), "resolved": reports.filter(status="resolved").count(),
                   "pending": reports.exclude(status__in=Report.CLOSED_STATUSES).count(),
                   "reports": reports[:8], "orders": WorkOrder.objects.filter(company__user=request.user)[:8] if role == User.Role.COMPANY else None}
    return render(request, "core/dashboard.html", context)


@login_required
def reports_list(request):
    # The page filters its own rows; ?status= only chooses the starting filter.
    return render(request, "core/reports.html", {
        "reports": visible_reports(request.user), "statuses": Report.Status.choices, "status": request.GET.get("status", ""),
    })


@login_required
def profile(request):
    """The page is empty: static/core/api.js loads and saves the profile through /api/v1/."""
    return render(request, "core/profile.html")


@login_required
def report_create(request):
    if request.user.role != User.Role.CITIZEN: return HttpResponseForbidden()
    form = ReportForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        report = form.save(commit=False)
        report.submitted_by = request.user
        with transaction.atomic():
            report.save()
            form.save_m2m()  # commit=False leaves the tags out until the report has an id
            record_submission(report, request.user)
        messages.success(request, "Your report has been submitted.")
        return redirect("report_detail", pk=report.pk)
    return _report_form_page(request, form)


@login_required
def report_edit(request, pk):
    report = get_object_or_404(visible_reports(request.user), pk=pk)
    if report.submitted_by_id != request.user.pk: return HttpResponseForbidden()
    reason = why_locked(report, request.user)
    form = ReportForm(request.POST or None, request.FILES or None, instance=report)
    if not reason and request.method == "POST" and form.is_valid():
        try:
            edit_report(report, request, form.save)
        except ReportLocked as exc:
            reason = str(exc)
        else:
            messages.success(request, "Your changes were saved.")
            return redirect("report_detail", pk=pk)
    if reason:
        messages.error(request, reason)
        return redirect("report_detail", pk=pk)
    return _report_form_page(request, form, editing=pk)


def _report_form_page(request, form, editing=None):
    # Without a key Google only offers a watermarked preview, which is acceptable in development.
    load_google_maps = bool(settings.GOOGLE_MAPS_API_KEY) or settings.DEBUG
    request.uses_google_maps = load_google_maps
    return render(request, "core/report_form.html", {
        "form": form, "editing": editing, "load_google_maps": load_google_maps,
        "google_maps_api_key": settings.GOOGLE_MAPS_API_KEY, "google_maps_map_id": settings.GOOGLE_MAPS_MAP_ID,
    })


@login_required
def report_detail(request, pk):
    report = get_object_or_404(visible_reports(request.user), pk=pk)
    return render(request, "core/report_detail.html", {"report": report, "tags": report.tags.all(), "can_edit": not why_locked(report, request.user), "decision_form": DecisionForm(status=report.status), "approved_companies": Company.objects.filter(approved=True)})


@login_required
def report_decision(request, pk):
    report = get_object_or_404(visible_reports(request.user), pk=pk)
    if request.user.role not in [User.Role.ENGINEER, User.Role.ADMIN, User.Role.MINISTER]: return HttpResponseForbidden()
    if request.method != "POST": return redirect("report_detail", pk=pk)
    form = DecisionForm(request.POST, status=report.status)
    if not form.is_valid():
        messages.error(request, next(iter(form.errors.values()))[0])
        return redirect("report_detail", pk=pk)
    data = form.cleaned_data
    company = get_object_or_404(Company, pk=data["company"], approved=True) if data["action"] == "assign" else None
    try:
        decide_report(report, actor=request.user, request=request, action=data["action"], note=data["note"], company=company)
    except InvalidDecision as exc:
        messages.error(request, str(exc))
    return redirect("report_detail", pk=pk)


@login_required
def workorders_list(request):
    if request.user.role in [User.Role.CITIZEN, User.Role.NGO]: return HttpResponseForbidden()
    return render(request, "core/workorders.html", {"orders": visible_work_orders(request.user)})


@login_required
def workorder_update(request, pk):
    orders = WorkOrder.objects.select_related("report__category", "report__district", "company")
    if request.user.role != User.Role.ADMIN:
        orders = orders.filter(company__user=request.user)
    order = get_object_or_404(orders, pk=pk)
    if work_order_is_closed(order):
        messages.error(request, "This work order is closed and cannot be changed.")
        return redirect("workorders")
    form = WorkOrderUpdateForm(request.POST or None, request.FILES or None, instance=order)
    if request.method == "POST" and form.is_valid():
        try:
            save_work_order(form.save(commit=False), actor=request.user, evidence=form.cleaned_data["evidence"], request=request)
            messages.success(request, "Work order updated.")
        except WorkOrderClosed as exc:
            messages.error(request, str(exc))
        return redirect("workorders")
    return render(request, "core/workorder_update.html", {"form": form, "order": order})
