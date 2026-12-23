"""Staff portal security primitives (TOTP, trusted client IP, and audit)."""
from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import logging
import math
import secrets
import struct
import time
from datetime import timedelta

from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.db.models import F
from django.utils import timezone


def normalized_email(value: str) -> str:
    return (value or "").strip().lower()


def email_domain_allowed(value: str) -> bool:
    email = normalized_email(value)
    domain = email.rpartition("@")[2]
    allowed = {item.strip().lower().lstrip("@") for item in getattr(settings, "STAFF_EMAIL_DOMAINS", [])}
    return bool(domain and domain in allowed)


def client_ip(request) -> str:
    """Honor X-Forwarded-For only when REMOTE_ADDR is a configured proxy."""
    remote = request.META.get("REMOTE_ADDR", "127.0.0.1")
    try:
        remote_ip = ipaddress.ip_address(remote)
    except ValueError:
        return "127.0.0.1"
    trusted = []
    for cidr in getattr(settings, "TRUSTED_PROXY_CIDRS", []):
        try:
            trusted.append(ipaddress.ip_network(cidr, strict=False))
        except ValueError:
            continue
    if not any(remote_ip in network for network in trusted):
        return str(remote_ip)
    chain = request.META.get("HTTP_X_FORWARDED_FOR", "").split(",")
    candidates = []
    for item in chain:
        try:
            candidates.append(ipaddress.ip_address(item.strip()))
        except ValueError:
            continue
    candidates.append(remote_ip)
    while len(candidates) > 1 and any(candidates[-1] in net for net in trusted):
        candidates.pop()
    return str(candidates[-1])


def staff_mfa_required() -> bool:
    """Staff need an authenticator code, except in demo mode with STAFF_MFA_REQUIRED=False."""
    from accounts.sms import is_demo_mode
    return settings.STAFF_MFA_REQUIRED or not is_demo_mode()


def email_fingerprint(email: str) -> str:
    return hashlib.sha256(normalized_email(email).encode()).hexdigest()


def session_fingerprint(session_key: str) -> str:
    return hashlib.sha256((session_key or "").encode()).hexdigest()


def _fernet():
    from cryptography.fernet import Fernet
    key = hashlib.sha256(settings.SECRET_KEY.encode()).digest()
    return Fernet(base64.urlsafe_b64encode(key))


def encrypt_secret(secret: str) -> str:
    return _fernet().encrypt(secret.encode()).decode()


def decrypt_secret(secret: str) -> str:
    return _fernet().decrypt(secret.encode()).decode()


def new_totp_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def totp_step(secret: str, at: int | None = None) -> int:
    return int((at if at is not None else time.time()) // 30)


def totp_code(secret: str, step: int) -> str:
    key = base64.b32decode(secret + "=" * (-len(secret) % 8))
    digest = hmac.new(key, struct.pack(">Q", step), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    value = struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF
    return f"{value % 1_000_000:06d}"


def verify_totp(secret: str, value: str, last_step: int = -1) -> int | None:
    current = totp_step(secret)
    for step in (current - 1, current, current + 1):
        if step > last_step and hmac.compare_digest(totp_code(secret, step), value or ""):
            return step
    return None


def new_recovery_codes(count: int = 10) -> list[str]:
    return [secrets.token_hex(5).upper() for _ in range(count)]


def audit_security(request, action: str, user=None, *, entity_id=None, new_value=None):
    from audit.models import AuditLog
    AuditLog.objects.create(
        actor=user if getattr(user, "is_authenticated", False) else None,
        action=action,
        entity_type="user",
        entity_id=entity_id or getattr(user, "pk", None),
        new_value=new_value or {},
        ip_address=client_ip(request),
        user_agent=request.META.get("HTTP_USER_AGENT", "")[:300],
    )
    logging.getLogger("spimas.security").warning(
        "security_event action=%s actor_id=%s ip=%s",
        action,
        getattr(user, "pk", None),
        client_ip(request),
    )
    from accounts.monitoring import watch
    watch(action, user_id=getattr(user, "pk", None), ip=client_ip(request))


def how_confirmed(request) -> dict:
    """For the audit log of a staff decision: where it was made and how the person proved who they are."""
    if request is None:
        return {}
    if grant := getattr(request, "step_up", None):
        return {"channel": "api", "confirmed": f"authenticator code for this request (confirmation {grant.pk})"}
    channel = "api" if request.path_info.startswith("/api/") else "website"
    verified_at = getattr(request, "session", {}).get("staff_mfa_verified_at")
    if verified_at and staff_mfa_required():
        return {"channel": channel, "confirmed": f"authenticator code {int(time.time() - verified_at)} seconds earlier"}
    return {"channel": channel, "confirmed": "no authenticator code"}


def notify_new_signin(user, request):
    ip = client_ip(request)
    from core.background import mail_later
    mail_later("SPIMAS staff sign-in alert", f"A sign-in to your SPIMAS staff account completed from IP {ip}. If this was not you, contact your system administrator.", user.email)


LOCKOUT_FAILURES = 5
LOCKOUT_WINDOW = timedelta(minutes=30)


def failure_window():
    return timezone.now() - LOCKOUT_WINDOW


def lockout_minutes(email: str, ip: str) -> int:
    """Whole minutes until this email may be tried again from this address, or 0.

    Unknown emails lock in the same way, so this does not reveal which accounts exist.
    """
    from accounts.models import StaffLoginFailure
    recent = list(StaffLoginFailure.objects.filter(
        identifier_hash=email_fingerprint(email), ip_address=ip, created_at__gte=failure_window(),
    ).order_by("-created_at").values_list("created_at", flat=True)[:LOCKOUT_FAILURES])
    if len(recent) < LOCKOUT_FAILURES:
        return 0
    return max(1, math.ceil((recent[-1] + LOCKOUT_WINDOW - timezone.now()).total_seconds() / 60))


def lockout_message(minutes: int) -> str:
    return f"Too many failed attempts. Try again in {minutes} minute{'' if minutes == 1 else 's'}."


def record_staff_login_failure(request, email: str) -> int:
    """Store one wrong password, warn administrators at the limits, and return the recent count.

    Used by the staff sign-in page and by the API token endpoint, so both share one lockout.
    """
    from accounts.models import StaffLoginFailure, User
    fingerprint, ip = email_fingerprint(email), client_ip(request)
    StaffLoginFailure.objects.create(identifier_hash=fingerprint, ip_address=ip)
    failures = StaffLoginFailure.objects.filter(identifier_hash=fingerprint, ip_address=ip, created_at__gte=failure_window()).count()
    user = User.objects.filter(email__iexact=normalized_email(email)).first()
    audit_security(request, "staff_login_failed", user)
    if failures in (5, 20):
        audit_security(request, "staff_login_locked" if failures == 5 else "staff_ip_failure_alert", user, new_value={"failure_count": failures})
        if failures == 5:
            alert_administrators("SPIMAS staff account locked", f"A staff login identifier reached the lockout threshold from IP {ip}.")
    if StaffLoginFailure.objects.filter(ip_address=ip, created_at__gte=timezone.now() - timedelta(minutes=10)).count() == 20:
        alert_administrators("SPIMAS staff login alert", f"At least 20 failed staff sign-in attempts came from {ip} in 10 minutes.")
    return failures


def alert_administrators(subject: str, body: str) -> None:
    from core.background import mail_later
    for address in settings.ADMIN_ALERT_EMAILS:
        mail_later(subject, body, address)


def too_many_codes(user) -> bool:
    """At most 20 authenticator codes in 15 minutes for one person, from all addresses together, website and API."""
    from core.ratelimit import over_limit
    return over_limit("staff-mfa", user.pk, 20, 15 * 60)


def end_access(user) -> None:
    """End every staff session, API token and unused confirmation of this account."""
    from accounts.models import StaffSession, StepUpGrant, User
    StaffSession.objects.filter(user=user).delete()
    StepUpGrant.objects.filter(user=user, used_at__isnull=True).update(used_at=timezone.now())
    User.objects.filter(pk=user.pk).update(token_version=F("token_version") + 1)


CITIZEN_FAILURES, CITIZEN_ADDRESS_FAILURES = 5, 50  # The second one is high, because many phones share one address.
CITIZEN_WINDOW = timedelta(minutes=15)


def citizen_lockout_minutes(phone: str, ip: str) -> int:
    """Whole minutes until this phone may be tried again from this address, or 0. Shared by the website and the API."""
    from accounts.models import CitizenLoginFailure
    recent = CitizenLoginFailure.objects.filter(ip_address=ip, created_at__gte=timezone.now() - CITIZEN_WINDOW).order_by("-created_at")
    for failures, limit in ((recent.filter(identifier_hash=email_fingerprint(phone)), CITIZEN_FAILURES), (recent, CITIZEN_ADDRESS_FAILURES)):
        times = list(failures.values_list("created_at", flat=True)[:limit])
        if len(times) == limit:
            return max(1, math.ceil((times[-1] + CITIZEN_WINDOW - timezone.now()).total_seconds() / 60))
    return 0


def check_citizen_password(request, username: str, password: str):
    """Return (user, minutes locked). The lock is checked first, so a locked answer says nothing about the password."""
    from accounts.backends import CitizenPhoneBackend
    from accounts.models import CitizenLoginFailure
    from accounts.phone import normalize_rwanda_phone
    from core.ratelimit import forget, over_limit
    try:
        phone = normalize_rwanda_phone(username)
    except ValueError:
        phone = username
    ip = client_ip(request)
    if minutes := citizen_lockout_minutes(phone, ip):
        return None, minutes
    # Simultaneous requests would all read the failure count before the first failure is stored.
    if over_limit("citizen-password", f"{phone}|{ip}", 10, 60):
        return None, 1
    user = CitizenPhoneBackend().authenticate(request, username=username, password=password)
    if user is None:
        CitizenLoginFailure.objects.create(identifier_hash=email_fingerprint(phone), ip_address=ip)
        if citizen_lockout_minutes(phone, ip):
            audit_security(request, "citizen_login_locked")
    else:
        forget("citizen-password", f"{phone}|{ip}")
        CitizenLoginFailure.objects.filter(identifier_hash=email_fingerprint(phone), ip_address=ip).delete()
    return user, 0
