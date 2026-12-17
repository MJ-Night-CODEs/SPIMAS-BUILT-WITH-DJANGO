"""Hardened production settings; all secrets and hostnames come from environment."""
from .base import *  # noqa: F403
from .sms_checks import check_auth_settings

DEBUG = False
if not SECRET_KEY or SECRET_KEY.startswith("unsafe-"):
    raise RuntimeError("Set a secure SECRET_KEY in the production environment.")
if not ALLOWED_HOSTS:
    raise RuntimeError("Set ALLOWED_HOSTS in the production environment.")
if len(STAFF_ADMIN_URL.strip("/")) < 24:
    raise RuntimeError("Set STAFF_ADMIN_URL to a non-guessable path of at least 24 characters in production.")
if not env("STAFF_EMAIL_DOMAINS", default="").strip():  # noqa: F405
    raise RuntimeError("Set STAFF_EMAIL_DOMAINS explicitly in production.")
SMS_BACKEND = check_auth_settings(  # noqa: F405
    debug=DEBUG, mode=AUTH_MODE, backend=SMS_BACKEND, fixed_otp=DEV_FIXED_OTP,  # noqa: F405
    expiry_minutes=OTP_EXPIRY_MINUTES, at_api_key=AT_API_KEY, at_username=AT_USERNAME,  # noqa: F405
    staff_mfa_required=STAFF_MFA_REQUIRED,  # noqa: F405
)
CSRF_TRUSTED_ORIGINS = env.list("CSRF_TRUSTED_ORIGINS", default=[])  # noqa: F405
SECURE_SSL_REDIRECT = True
SECURE_HSTS_SECONDS = 31_536_000
SECURE_HSTS_INCLUDE_SUBDOMAINS = True
SECURE_HSTS_PRELOAD = True
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True
SESSION_COOKIE_AGE = 1800
SESSION_COOKIE_SAMESITE = "Strict"
CSRF_COOKIE_SAMESITE = "Strict"
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
