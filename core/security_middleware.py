"""Request protections for the staff portal and security headers."""
import secrets
import time
import ipaddress
from datetime import timedelta

from django.conf import settings
from django.contrib.sessions.middleware import SessionMiddleware
from django.contrib.sessions.backends.base import UpdateError
from django.contrib.sessions.exceptions import SessionInterrupted
from django.http import HttpResponse, JsonResponse
from django.shortcuts import redirect
from django.utils import timezone
from django.utils.cache import patch_vary_headers
from django.utils.http import http_date

from accounts.models import StaffLoginFailure, StaffMFAFailure, StaffSession, User
from accounts.staff_security import client_ip, session_fingerprint, staff_mfa_required


# Extra sources for pages that show Google Maps. Other pages keep the strict policy.
GOOGLE_MAPS_CSP = {
    "script": " https://maps.googleapis.com https://maps.gstatic.com",
    "style": " https://fonts.googleapis.com",
    "img": " https://*.googleapis.com https://*.gstatic.com https://*.google.com https://*.googleusercontent.com",
    "font": " https://fonts.gstatic.com",
    "connect": " https://*.googleapis.com https://*.gstatic.com https://*.google.com data: blob:",
}


class PortalSessionMiddleware(SessionMiddleware):
    """Use distinct cookie names for citizen and staff sessions."""
    def process_request(self, request):
        path = request.path_info
        staff_path = path.startswith(("/staff/", "/admin", "/" + settings.STAFF_ADMIN_URL))
        citizen_path = path.startswith(("/accounts/login/", "/accounts/register/", "/accounts/verify-phone/", "/accounts/resend-code/", "/accounts/password/", "/accounts/logout/"))
        portal = request.COOKIES.get("spimas_portal")
        if staff_path:
            cookie_name = settings.STAFF_SESSION_COOKIE_NAME
        elif citizen_path:
            cookie_name = settings.SESSION_COOKIE_NAME
        elif portal == "staff":
            cookie_name = settings.STAFF_SESSION_COOKIE_NAME
        elif portal == "citizen":
            cookie_name = settings.SESSION_COOKIE_NAME
        elif settings.STAFF_SESSION_COOKIE_NAME in request.COOKIES:
            cookie_name = settings.STAFF_SESSION_COOKIE_NAME
        else:
            cookie_name = settings.SESSION_COOKIE_NAME
        request._portal_session_cookie_name = cookie_name
        request.session = self.SessionStore(request.COOKIES.get(cookie_name))

    def process_response(self, request, response):
        try:
            accessed, modified, empty = request.session.accessed, request.session.modified, request.session.is_empty()
            cookie_name = request._portal_session_cookie_name
        except AttributeError:
            return response
        if cookie_name in request.COOKIES and empty:
            response.delete_cookie(cookie_name, path=settings.SESSION_COOKIE_PATH,
                                   domain=settings.SESSION_COOKIE_DOMAIN, samesite=settings.SESSION_COOKIE_SAMESITE)
            need_vary = True
        else:
            need_vary = accessed
            if (modified or settings.SESSION_SAVE_EVERY_REQUEST) and not empty:
                max_age = None if request.session.get_expire_at_browser_close() else request.session.get_expiry_age()
                expires = None if max_age is None else http_date(time.time() + max_age)
                if response.status_code < 500:
                    try:
                        request.session.save()
                    except UpdateError as exc:
                        raise SessionInterrupted("The session was removed during the request.") from exc
                    response.set_cookie(cookie_name, request.session.session_key, max_age=max_age, expires=expires,
                                        domain=settings.SESSION_COOKIE_DOMAIN, path=settings.SESSION_COOKIE_PATH,
                                        secure=settings.SESSION_COOKIE_SECURE or None,
                                        httponly=settings.SESSION_COOKIE_HTTPONLY or None,
                                        samesite=settings.SESSION_COOKIE_SAMESITE)
                    need_vary = True
        if need_vary:
            patch_vary_headers(response, ("Cookie",))
        return response


class TrustedProxyHeaderMiddleware:
    """Strip forwarded proto unless the immediate peer is explicitly trusted."""
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        remote = request.META.get("REMOTE_ADDR", "")
        try:
            address = ipaddress.ip_address(remote)
            trusted = any(address in ipaddress.ip_network(cidr, strict=False) for cidr in settings.TRUSTED_PROXY_CIDRS)
        except ValueError:
            trusted = False
        if not trusted:
            request.META.pop("HTTP_X_FORWARDED_PROTO", None)
            request.META.pop("HTTP_X_FORWARDED_FOR", None)
        return self.get_response(request)


class StaffPortalSecurityMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def secure_response(self, request, response):
        nonce = getattr(request, "csp_nonce", "") or secrets.token_urlsafe(18)
        response["X-Content-Type-Options"] = "nosniff"
        response["X-Frame-Options"] = "DENY"
        # Google checks the page address against the key's allowed sites, so it needs the origin.
        maps = getattr(request, "uses_google_maps", False)
        response["Referrer-Policy"] = "strict-origin-when-cross-origin" if maps else "same-origin"
        response["Permissions-Policy"] = "camera=(self), geolocation=(self), microphone=()"
        response["Cross-Origin-Opener-Policy"] = "same-origin"
        response["Content-Security-Policy"] = (
            f"default-src 'self'; script-src 'self' 'nonce-{nonce}'{GOOGLE_MAPS_CSP['script'] if maps else ''}; "
            f"style-src 'self' 'nonce-{nonce}'{GOOGLE_MAPS_CSP['style'] if maps else ''}; "
            f"img-src 'self' data: blob:{GOOGLE_MAPS_CSP['img'] if maps else ''}; "
            f"font-src 'self' data:{GOOGLE_MAPS_CSP['font'] if maps else ''}; "
            f"connect-src 'self'{GOOGLE_MAPS_CSP['connect'] if maps else ''}; "
            + ("worker-src blob:; " if maps else "") +
            "object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'none'"
            + ("; upgrade-insecure-requests" if not settings.DEBUG else "")
        )
        return response

    def send_to(self, request, page):
        """Redirect people to a staff page. The API answers 403 instead, because scripts cannot use a page."""
        if request.path_info.startswith("/api/"):
            return self.secure_response(request, JsonResponse(
                {"detail": "Your staff session needs attention. Open the staff portal to continue.", "code": page}, status=403))
        return self.secure_response(request, redirect(page))

    def __call__(self, request):
        path = request.path_info
        request.csp_nonce = secrets.token_urlsafe(18)
        admin_prefix = "/" + settings.STAFF_ADMIN_URL
        if path.startswith(admin_prefix) and settings.STAFF_ADMIN_IP_ALLOWLIST:
            address = ipaddress.ip_address(client_ip(request))
            allowed = any(address in ipaddress.ip_network(cidr, strict=False) for cidr in settings.STAFF_ADMIN_IP_ALLOWLIST)
            if not allowed:
                return self.secure_response(request, HttpResponse(status=404))
        if path == "/staff/login/":
            if request.method not in {"GET", "POST"}:
                return self.secure_response(request, HttpResponse(status=405))
            recent_ip_failures = StaffLoginFailure.objects.filter(
                ip_address=client_ip(request), created_at__gte=timezone.now() - timedelta(minutes=1)
            ).count()
            if recent_ip_failures >= 10:
                from django.shortcuts import render
                return self.secure_response(request, render(request, "core/errors/429.html", status=429))

        user = getattr(request, "user", None)
        if user and user.is_authenticated and user.role in {
            User.Role.ENGINEER, User.Role.PAC, User.Role.MINISTER, User.Role.ADMIN,
        }:
            pac_security_paths = ("/staff/mfa/", "/staff/logout/", "/accounts/logout/", "/staff/password/change/", "/staff/sessions/")
            if user.role == User.Role.PAC and request.method not in {"GET", "HEAD", "OPTIONS"} and not path.startswith(pac_security_paths):
                from accounts.staff_security import audit_security
                audit_security(request, "permission_denied", user, new_value={"reason": "pac_read_only"})
                if path.startswith("/api/"):
                    return self.secure_response(request, JsonResponse({"detail": "PAC members have read-only access."}, status=403))
                return self.secure_response(request, HttpResponse(status=403))
            if path.startswith("/staff/mfa/") and StaffMFAFailure.objects.filter(
                user=user, ip_address=client_ip(request), created_at__gte=timezone.now() - timedelta(minutes=15)
            ).count() >= 5:
                request.session.flush()
                return self.send_to(request, "staff_login")
            if path.startswith(admin_prefix) and not user.is_superuser:
                return self.secure_response(request, HttpResponse(status=404))
            allowed = path.startswith(("/staff/mfa/", "/staff/logout/", "/accounts/logout/", "/static/"))
            mfa_required = staff_mfa_required()
            if mfa_required and request.session.get("staff_mfa_skipped"):
                # Signed in while demo mode had codes switched off: start again with a code.
                request.session.flush()
                return self.send_to(request, "staff_login")
            verified_at = request.session.get("staff_mfa_verified_at")
            if not verified_at and not allowed and path != "/staff/login/":
                return self.send_to(request, "staff_mfa")
            if verified_at:
                if user.must_change_password and path not in ("/staff/password/change/", "/staff/mfa/") and not path.startswith(("/accounts/logout/", "/static/")):
                    return self.send_to(request, "staff_password_change")
                if user.role in (User.Role.PAC, User.Role.ADMIN):
                    changed = user.password_changed_at or user.created_at
                    expires_in = settings.STAFF_PASSWORD_EXPIRY_DAYS - (timezone.now() - changed).days
                    if 0 < expires_in <= 14 and not request.session.get("password_expiry_notice_shown"):
                        from django.contrib import messages
                        messages.warning(request, f"Your staff password expires in {expires_in} days. Change it soon.")
                        request.session["password_expiry_notice_shown"] = True
                now = time.time()
                started = request.session.get("staff_session_started", now)
                seen = request.session.get("staff_last_activity", now)
                ua = request.META.get("HTTP_USER_AGENT", "")
                import hashlib
                ua_hash = hashlib.sha256(ua.encode()).hexdigest()
                if now - started > 8 * 60 * 60 or now - seen > 15 * 60 or request.session.get("staff_ua_hash") != ua_hash:
                    reason = "user_agent_changed" if request.session.get("staff_ua_hash") != ua_hash else "idle_or_absolute_timeout"
                    from accounts.staff_security import audit_security
                    audit_security(request, "staff_session_killed", user, new_value={"reason": reason})
                    request.session.flush()
                    return self.send_to(request, "staff_login")
                if not StaffSession.objects.filter(user=user, session_key_hash=session_fingerprint(request.session.session_key)).exists():
                    from accounts.staff_security import audit_security
                    audit_security(request, "staff_session_killed", user, new_value={"reason": "session_revoked"})
                    request.session.flush()
                    return self.send_to(request, "staff_login")
                sensitive = (path.startswith(("/admin-panel/", "/budgets/", admin_prefix)) or (path.startswith("/reports/") and path.endswith("/decision/"))
                             or (path.startswith("/workorders/") and path.endswith("/update/")))
                if path.startswith("/api/") and "/profiles/" not in path and request.method not in {"GET", "HEAD", "OPTIONS"}:
                    sensitive = True
                last_mfa = request.session.get("staff_mfa_verified_at")
                if mfa_required and sensitive and now - last_mfa > 15 * 60 and path != "/staff/mfa/":
                    # A form cannot be replayed after the code, so start again from the dashboard.
                    request.session["staff_pending_next"] = request.get_full_path() if request.method == "GET" else "/dashboard/"
                    return self.send_to(request, "staff_mfa")
                request.session["staff_last_activity"] = now
                StaffSession.objects.filter(user=user, session_key_hash=session_fingerprint(request.session.session_key)).update(last_seen_at=timezone.now())

        response = self.get_response(request)
        if response.status_code == 403:
            from accounts.staff_security import audit_security
            actor = request.user if getattr(request, "user", None) and request.user.is_authenticated else None
            audit_security(request, "permission_denied", actor)
        response = self.secure_response(request, response)
        if path in {"/staff/login/", "/staff/mfa/", "/staff/password/change/", "/staff/password/reset/"}:
            response["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
            response["Pragma"] = "no-cache"
        elif path.startswith("/api/v"):
            response["Cache-Control"] = "no-store"  # tokens and personal data
        return response
