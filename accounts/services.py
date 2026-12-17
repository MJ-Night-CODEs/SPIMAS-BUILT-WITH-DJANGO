"""Create and check the phone verification codes (OTP). Sending is done by accounts/sms.py."""
import math
import secrets
from datetime import timedelta
from enum import Enum

from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from .models import OTPCode, User
from .sms import is_demo_mode, send_sms

MAX_WRONG_ATTEMPTS = 5
RESEND_WAIT_SECONDS = 60
MAX_CODES_PER_HOUR = 5


class CodeResult(Enum):
    OK = "ok"
    WRONG = "wrong"
    EXPIRED = "expired"
    BLOCKED = "blocked"


def _new_code() -> str:
    # The fixed code works only in demo mode.
    if is_demo_mode() and settings.DEV_FIXED_OTP:
        return settings.DEV_FIXED_OTP
    return f"{secrets.randbelow(1_000_000):06d}"


def latest_code(user: User):
    """Only the newest code counts. Once it is used, older codes must not become valid again."""
    otp = OTPCode.objects.filter(
        user=user, purpose=OTPCode.Purpose.VERIFY_PHONE,
    ).order_by("-created_at", "-pk").first()
    return otp if otp and otp.used_at is None else None


def usable_code(user: User):
    """The newest code if it can still be entered, or None."""
    otp = latest_code(user)
    return otp if otp and not otp.is_expired and otp.attempts < MAX_WRONG_ATTEMPTS else None


def seconds_until_resend(user: User) -> int:
    """How long the citizen must wait before asking for another code."""
    newest = OTPCode.objects.filter(user=user, purpose=OTPCode.Purpose.VERIFY_PHONE).order_by("-created_at").first()
    if not newest:
        return 0
    age = (timezone.now() - newest.created_at).total_seconds()
    return max(0, math.ceil(RESEND_WAIT_SECONDS - age))


@transaction.atomic
def issue_phone_verification_code(user: User) -> tuple[OTPCode, str]:
    """Create and send a code. Raises ValidationError if codes are requested too often."""
    User.objects.select_for_update().get(pk=user.pk)
    now = timezone.now()
    sent = OTPCode.objects.filter(user=user, purpose=OTPCode.Purpose.VERIFY_PHONE)
    if sent.filter(created_at__gte=now - timedelta(seconds=RESEND_WAIT_SECONDS)).exists():
        raise ValidationError("A code was sent less than a minute ago. Please wait before requesting another.")
    if sent.filter(created_at__gte=now - timedelta(hours=1)).count() >= MAX_CODES_PER_HOUR:
        raise ValidationError("Too many codes were requested. Please try again in one hour.")
    code = _new_code()
    otp = OTPCode.objects.create(
        user=user, purpose=OTPCode.Purpose.VERIFY_PHONE, code_hash=make_password(code),
        expires_at=now + timedelta(minutes=settings.OTP_EXPIRY_MINUTES),
    )
    # If sending fails, the new code is cancelled too, so the citizen can try again at once.
    send_sms(user.phone_number, f"Your SPIMAS phone verification code is {code}. It expires in {settings.OTP_EXPIRY_MINUTES} minutes.")
    return otp, code


@transaction.atomic
def verify_phone_code(user: User, code: str) -> CodeResult:
    User.objects.select_for_update().get(pk=user.pk)
    otp = latest_code(user)
    if not otp or otp.is_expired:
        return CodeResult.EXPIRED
    if otp.attempts >= MAX_WRONG_ATTEMPTS:
        return CodeResult.BLOCKED
    if check_password(code, otp.code_hash):
        otp.used_at = timezone.now()
        otp.save(update_fields=["used_at"])
        user.is_verified = True
        user.save(update_fields=["is_verified"])
        return CodeResult.OK
    otp.attempts += 1
    otp.save(update_fields=["attempts"])
    return CodeResult.BLOCKED if otp.attempts >= MAX_WRONG_ATTEMPTS else CodeResult.WRONG
