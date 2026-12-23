"""Local development settings."""
from .base import *  # noqa: F403
from .sms_checks import check_auth_settings

DEBUG = env.bool("DEBUG", default=True)  # noqa: F405
AUTH_MODE = env("AUTH_MODE", default="demo" if DEBUG else "production").strip().lower()  # noqa: F405
SMS_BACKEND = SMS_BACKEND or ("console" if AUTH_MODE == "demo" else "")  # noqa: F405  Development never sends a real SMS by default.
ALLOWED_HOSTS = env.list("ALLOWED_HOSTS", default=["localhost", "127.0.0.1"])  # noqa: F405
SMS_BACKEND = check_auth_settings(  # noqa: F405
    debug=DEBUG, mode=AUTH_MODE, backend=SMS_BACKEND, inbox=DEV_SMS_INBOX,  # noqa: F405
    expiry_minutes=OTP_EXPIRY_MINUTES, at_api_key=AT_API_KEY, at_username=AT_USERNAME,  # noqa: F405
    staff_mfa_required=STAFF_MFA_REQUIRED,  # noqa: F405
)
