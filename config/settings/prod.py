"""Hardened production settings; all secrets and hostnames come from environment."""
from urllib.parse import urlsplit

from .base import *  # noqa: F403
from .sms_checks import check_auth_settings

DEBUG = False
if len(SECRET_KEY) < 50 or SECRET_KEY.startswith(("unsafe-", "replace-")):
    raise RuntimeError("Set SECRET_KEY to a random value of at least 50 characters in production.")
if not any(ALLOWED_HOSTS) or "*" in ALLOWED_HOSTS:
    raise RuntimeError("Set ALLOWED_HOSTS to your exact host names in the production environment.")
if len(STAFF_ADMIN_URL.strip("/")) < 24:
    raise RuntimeError("Set STAFF_ADMIN_URL to a non-guessable path of at least 24 characters in production.")
if not env("STAFF_EMAIL_DOMAINS", default="").strip():  # noqa: F405
    raise RuntimeError("Set STAFF_EMAIL_DOMAINS explicitly in production.")
SMS_BACKEND = check_auth_settings(  # noqa: F405
    debug=DEBUG, mode=AUTH_MODE, backend=SMS_BACKEND, inbox=DEV_SMS_INBOX,  # noqa: F405
    expiry_minutes=OTP_EXPIRY_MINUTES, at_api_key=AT_API_KEY, at_username=AT_USERNAME,  # noqa: F405
    staff_mfa_required=STAFF_MFA_REQUIRED,  # noqa: F405
)
if DATABASES["default"]["ENGINE"] != "django.db.backends.postgresql":  # noqa: F405
    raise RuntimeError("Production needs PostgreSQL. SQLite ignores the row locks that protect the report workflow. Set DATABASE_URL.")
DATABASES["default"].update(CONN_MAX_AGE=60, CONN_HEALTH_CHECKS=True)  # noqa: F405
if not TESTING and not CACHES["default"]["BACKEND"].endswith("RedisCache"):  # noqa: F405
    raise RuntimeError("Production needs Redis, or each server process counts its own rate limits. Set CACHE_URL=redis://...")
if EMAIL_BACKEND != "django.core.mail.backends.smtp.EmailBackend":  # noqa: F405
    raise RuntimeError("Set EMAIL_BACKEND to the SMTP backend in production. The console backend writes reset codes to the log.")
LOOPBACK = {"localhost", "127.0.0.1", "::1"}
if not (EMAIL_USE_TLS or EMAIL_USE_SSL or EMAIL_HOST in LOOPBACK):  # noqa: F405
    raise RuntimeError("Set EMAIL_USE_TLS or EMAIL_USE_SSL: emails carry reset codes.")
if urlsplit(AT_API_URL).scheme != "https" and urlsplit(AT_API_URL).hostname not in LOOPBACK:  # noqa: F405
    raise RuntimeError("AT_API_URL must use https.")
BACKGROUND_DELIVERY = True  # Answers never wait for the SMS or mail provider.
FILE_UPLOAD_PERMISSIONS, FILE_UPLOAD_DIRECTORY_PERMISSIONS = 0o640, 0o750  # Photos are private.
CSRF_TRUSTED_ORIGINS = env.list("CSRF_TRUSTED_ORIGINS", default=[])  # noqa: F405
REST_FRAMEWORK["DEFAULT_RENDERER_CLASSES"] = ["rest_framework.renderers.JSONRenderer"]  # noqa: F405  No browsable pages.
SECURE_SSL_REDIRECT = True
SECURE_HSTS_SECONDS = env.int("SECURE_HSTS_SECONDS", default=31_536_000)  # noqa: F405  Start low on a new domain: browsers remember it.
SECURE_HSTS_INCLUDE_SUBDOMAINS = True
SECURE_HSTS_PRELOAD = True
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True
SESSION_COOKIE_AGE = 1800
SESSION_COOKIE_SAMESITE = "Strict"
CSRF_COOKIE_SAMESITE = "Strict"
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
