"""Local development settings."""
from .base import *  # noqa: F403
from .sms_checks import check_auth_settings

DEBUG = env.bool("DEBUG", default=True)  # noqa: F405
ALLOWED_HOSTS = env.list("ALLOWED_HOSTS", default=["localhost", "127.0.0.1"])  # noqa: F405
SMS_BACKEND = check_auth_settings(  # noqa: F405
    debug=DEBUG, mode=AUTH_MODE, backend=SMS_BACKEND, fixed_otp=DEV_FIXED_OTP,  # noqa: F405
    expiry_minutes=OTP_EXPIRY_MINUTES, at_api_key=AT_API_KEY, at_username=AT_USERNAME,  # noqa: F405
    staff_mfa_required=STAFF_MFA_REQUIRED,  # noqa: F405
)
