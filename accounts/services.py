"""Create and check the SMS codes (OTP) for phone verification and password recovery. Sending is done by accounts/sms.py."""
import math
import secrets
from datetime import timedelta
from enum import Enum

from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.db import connection, transaction
from django.utils import timezone

from core.background import run_later

from .models import CitizenLoginFailure, OTPCode, User
from .sms import SMSDeliveryError, is_demo_mode, send_sms
from .staff_security import email_fingerprint, end_access

MAX_WRONG_ATTEMPTS = 5
RESEND_WAIT_SECONDS = 60
MAX_CODES_PER_HOUR = 5


class CodeResult(Enum):
    OK = "ok"
    WRONG = "wrong"
    EXPIRED = "expired"
    BLOCKED = "blocked"


def _new_code() -> str:
    return f"{secrets.randbelow(1_000_000):06d}"


def latest_code(phone: str, purpose=OTPCode.Purpose.VERIFY_PHONE):
    """Only the newest code counts. Once it is used, older codes must not become valid again."""
    otp = OTPCode.objects.filter(phone_number=phone, purpose=purpose).order_by("-created_at", "-pk").first()
    return otp if otp and otp.used_at is None else None


def usable_code(phone: str, purpose=OTPCode.Purpose.VERIFY_PHONE):
    """The newest code if it can still be entered, or None."""
    otp = latest_code(phone, purpose)
    return otp if otp and not otp.is_expired and otp.attempts < MAX_WRONG_ATTEMPTS else None


def seconds_until_resend(phone: str) -> int:
    """How long the citizen must wait before asking for another code."""
    newest = OTPCode.objects.filter(phone_number=phone, purpose=OTPCode.Purpose.VERIFY_PHONE).order_by("-created_at").first()
    if not newest:
        return 0
    age = (timezone.now() - newest.created_at).total_seconds()
    return max(0, math.ceil(RESEND_WAIT_SECONDS - age))


def _lock_phone(phone: str) -> None:
    """One request at a time for this number, until the transaction ends. There may be no row to lock."""
    if connection.vendor == "postgresql":  # SQLite has one writer at a time anyway.
        with connection.cursor() as cursor:
            cursor.execute("select pg_advisory_xact_lock(hashtextextended(%s, 0))", [phone])


def _issue_code(phone: str, purpose, user, message: str) -> tuple[OTPCode, str]:
    """Create a code and send the message. Without a user it is a decoy, and the message, if any, holds no code.

    The rules and the work are the same for both. Raises ValidationError if codes are requested too often.
    """
    with transaction.atomic():
        _lock_phone(phone)
        now = timezone.now()
        sent = OTPCode.objects.filter(phone_number=phone, purpose=purpose)
        if sent.filter(created_at__gte=now - timedelta(seconds=RESEND_WAIT_SECONDS)).exists():
            raise ValidationError("A code was sent less than a minute ago. Please wait before requesting another.")
        if sent.filter(created_at__gte=now - timedelta(hours=1)).count() >= MAX_CODES_PER_HOUR:
            raise ValidationError("Too many codes were requested. Please try again in one hour.")
        code = _new_code()
        otp = OTPCode.objects.create(phone_number=phone, user=user, purpose=purpose, code_hash=make_password(code), expires_at=now + timedelta(minutes=settings.OTP_EXPIRY_MINUTES))
    if message:
        run_later(_deliver, otp.pk, phone, message.format(code=code, minutes=settings.OTP_EXPIRY_MINUTES) if user else message)
    return otp, code


def _deliver(otp_id: int, phone: str, text: str) -> None:
    """Send it. The visitor has already left, and is told to ask again when no SMS arrives."""
    try:
        send_sms(phone, text)
    except SMSDeliveryError:  # send_sms() has logged it.
        OTPCode.objects.filter(pk=otp_id).update(used_at=timezone.now())


def issue_phone_verification_code(phone: str, user, notice: str = "") -> tuple[OTPCode, str]:
    """Without a user, the notice is sent instead of a code."""
    return _issue_code(phone, OTPCode.Purpose.VERIFY_PHONE, user, "Your SPIMAS phone verification code is {code}. It expires in {minutes} minutes." if user else notice)


def issue_password_reset_code(phone: str, user) -> tuple[OTPCode, str]:
    return _issue_code(phone, OTPCode.Purpose.RESET_PASSWORD, user, "Your SPIMAS password reset code is {code}. It expires in {minutes} minutes. Never share it. If you did not ask for it, ignore this message." if user else "")


def _use_code(phone: str, purpose, code: str) -> tuple[CodeResult, User | None]:
    """Test a code and mark it used. Call it inside a transaction."""
    _lock_phone(phone)
    otp = latest_code(phone, purpose)
    if not otp or otp.is_expired:
        return CodeResult.EXPIRED, None
    if otp.attempts >= MAX_WRONG_ATTEMPTS:
        return CodeResult.BLOCKED, None
    if check_password(code, otp.code_hash) and otp.user:
        otp.used_at = timezone.now()
        otp.save(update_fields=["used_at"])
        return CodeResult.OK, User.objects.select_for_update().get(pk=otp.user_id)
    otp.attempts += 1
    otp.save(update_fields=["attempts"])
    return CodeResult.BLOCKED if otp.attempts >= MAX_WRONG_ATTEMPTS else CodeResult.WRONG, None


@transaction.atomic
def verify_phone_code(phone: str, code: str) -> tuple[CodeResult, User | None]:
    result, user = _use_code(phone, OTPCode.Purpose.VERIFY_PHONE, code)
    if user:
        user.is_verified = True
        user.save(update_fields=["is_verified"])
    return result, user


def citizen_for_reset(phone: str):
    """The citizen who may reset the password of this number, or None. An SMS code also proves an unverified phone."""
    user = User.objects.filter(phone_number=phone, role=User.Role.CITIZEN, is_active=True).first()
    return user if user and (not user.is_demo or is_demo_mode()) else None


@transaction.atomic
def reset_password_with_code(phone: str, code: str, password: str) -> tuple[CodeResult, User | None]:
    """Set a new password and end every session and API token.

    Raises ValidationError when the password is too similar to the person's details. The code then stays valid.
    """
    result, user = _use_code(phone, OTPCode.Purpose.RESET_PASSWORD, code)
    if user is None:
        return result, None
    if user != citizen_for_reset(phone):  # deactivated since the code was sent
        return CodeResult.EXPIRED, None
    validate_password(password, user)
    user.set_password(password)  # Also ends every website session.
    user.is_verified, user.password_changed_at = True, timezone.now()
    user.save(update_fields=["password", "is_verified", "password_changed_at"])
    end_access(user)
    CitizenLoginFailure.objects.filter(identifier_hash=email_fingerprint(phone)).delete()
    return result, user


def tell_password_changed(user: User) -> None:
    """Warn the owner of the phone. The password is already changed, so a failed SMS changes nothing."""
    try:
        send_sms(user.phone_number, "Your SPIMAS password was changed. If this was not you, reset it now and contact support.")
    except SMSDeliveryError:
        pass  # send_sms() has logged it.
