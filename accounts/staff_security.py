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
from django.core.mail import send_mail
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


def notify_new_signin(user, request):
    ip = client_ip(request)
    send_mail(
        "SPIMAS staff sign-in alert",
        f"A sign-in to your SPIMAS staff account completed from IP {ip}. If this was not you, contact your system administrator.",
        settings.DEFAULT_FROM_EMAIL,
        [user.email],
        fail_silently=True,
    )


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
