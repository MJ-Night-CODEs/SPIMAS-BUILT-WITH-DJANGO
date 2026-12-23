"""Shared settings for SPIMAS deployments."""
import sys
from datetime import timedelta
from pathlib import Path
import environ

BASE_DIR = Path(__file__).resolve().parents[2]
env = environ.Env(DEBUG=(bool, False))
environ.Env.read_env(BASE_DIR / ".env")
SECRET_KEY = env("SECRET_KEY", default="unsafe-local-development-key-change-me")
DEBUG = env.bool("DEBUG", default=False)
ALLOWED_HOSTS = env.list("ALLOWED_HOSTS", default=[])
INSTALLED_APPS = [
    "django.contrib.admin", "django.contrib.auth", "django.contrib.contenttypes",
    "django.contrib.sessions", "django.contrib.messages", "django.contrib.staticfiles",
    "accounts", "geography", "core", "reports", "workorders", "audit", "budgets",
    "django.contrib.humanize", "pwa",
    "rest_framework", "drf_spectacular", "drf_spectacular_sidecar", "api",
]
MIDDLEWARE = [
    "core.security_middleware.TrustedProxyHeaderMiddleware",
    "django.middleware.security.SecurityMiddleware", "core.security_middleware.PortalSessionMiddleware",
    "django.middleware.locale.LocaleMiddleware", "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware", "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",  # before the staff checks, which add a message
    "core.security_middleware.StaffPortalSecurityMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]
ROOT_URLCONF = "config.urls"
TEMPLATES = [{"BACKEND": "django.template.backends.django.DjangoTemplates", "DIRS": [BASE_DIR / "templates"], "APP_DIRS": True, "OPTIONS": {"builtins": ["core.templatetags.spimas"], "context_processors": ["core.context_processors.environment", "django.template.context_processors.request", "django.contrib.auth.context_processors.auth", "django.contrib.messages.context_processors.messages"]}}]
WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"
TESTING = sys.argv[1:2] == ["test"]
DATABASES = {"default": env.db("DATABASE_URL", default=f"sqlite:///{BASE_DIR / 'db.sqlite3'}")}
if AUDIT_ARCHIVE_URL := env("AUDIT_ARCHIVE_URL", default=""):  # See audit/archive.py.
    if not TESTING:
        DATABASES["audit_archive"] = env.db("AUDIT_ARCHIVE_URL")
BACKGROUND_DELIVERY = False
# Rate limits are counted here. The default is separate in each server process: share one when you run several.
# Tests empty the cache, so they never use CACHE_URL.
CACHES = {"default": env.cache("TEST_CACHE_URL" if TESTING else "CACHE_URL", default="locmemcache://")}
if CACHES["default"]["BACKEND"].endswith("RedisCache"):
    CACHES["default"].update(KEY_PREFIX="spimas", OPTIONS={"socket_timeout": 2, "socket_connect_timeout": 2})
TEST_RUNNER = "core.test_runner.Runner"
AUTH_USER_MODEL = "accounts.User"
AUTHENTICATION_BACKENDS = ["accounts.backends.CitizenPhoneBackend", "accounts.backends.StaffEmailBackend"]
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator", "OPTIONS": {"user_attributes": ["full_name", "email", "phone_number"]}},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 12}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]
PASSWORD_HASHERS = ["django.contrib.auth.hashers.Argon2PasswordHasher", "django.contrib.auth.hashers.PBKDF2PasswordHasher"]
LANGUAGE_CODE = "en"
LANGUAGES = [("en", "English"), ("rw", "Kinyarwanda"), ("fr", "French")]
TIME_ZONE = "Africa/Kigali"
USE_I18N = True
USE_TZ = True
STATIC_URL = "static/"
STATIC_ROOT = env.path("STATIC_ROOT", default=str(BASE_DIR / "staticfiles"))()
STATICFILES_DIRS = [BASE_DIR / "static"]
MEDIA_URL = "media/"
MEDIA_ROOT = env.path("MEDIA_ROOT", default=str(BASE_DIR / "media"))()
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "/dashboard/"
LOGOUT_REDIRECT_URL = "/"
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
SESSION_COOKIE_NAME = "spimas_citizen_session"
STAFF_SESSION_COOKIE_NAME = env("STAFF_SESSION_COOKIE_NAME", default="spimas_staff_session")
SESSION_COOKIE_AGE = 28800
CSRF_COOKIE_SAMESITE = "Lax"
SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = "DENY"
SECURE_REFERRER_POLICY = "same-origin"
STAFF_EMAIL_DOMAINS = env.list("STAFF_EMAIL_DOMAINS", default=["parliament.gov.rw", "mininfra.gov.rw", "gov.rw"])
TRUSTED_PROXY_CIDRS = env.list("TRUSTED_PROXY_CIDRS", default=[])
STAFF_ADMIN_URL = env("STAFF_ADMIN_URL", default="staff-control/").strip("/") + "/"
STAFF_ADMIN_IP_ALLOWLIST = env.list("STAFF_ADMIN_IP_ALLOWLIST", default=[])
STAFF_PASSWORD_EXPIRY_DAYS = env.int("STAFF_PASSWORD_EXPIRY_DAYS", default=90)
ADMIN_ALERT_EMAILS = env.list("ADMIN_ALERT_EMAILS", default=[])
# Citizen verification: "demo" (local only, SMS printed in the terminal) or "production" (real SMS).
# The default is the safe one, so demo mode is never on by accident. sms_checks.py validates this block.
AUTH_MODE = env("AUTH_MODE", default="production").strip().lower()
OTP_EXPIRY_MINUTES = env.int("OTP_EXPIRY_MINUTES", default=10)
DEV_SMS_INBOX = env.bool("DEV_SMS_INBOX", default=False)  # Demo only: administrators can read the simulated SMS in the browser.
# Staff authenticator codes. Only demo mode may switch them off; anywhere else the app refuses to start.
STAFF_MFA_REQUIRED = env.bool("STAFF_MFA_REQUIRED", default=True)
SMS_BACKEND = env("SMS_BACKEND", default="").strip().lower()
AT_API_KEY = env("AT_API_KEY", default="")
AT_USERNAME = env("AT_USERNAME", default="sandbox")
AT_API_URL = env("AT_API_URL", default="https://api.africastalking.com/version1/messaging")  # Change it for tests only.
AT_SENDER_ID = env("AT_SENDER_ID", default="SPIMAS")
# Google Maps on the report form. The key is visible in the browser by design, so restrict it
# to this site's address and to the Maps JavaScript API in the Google Cloud console.
GOOGLE_MAPS_API_KEY = env("GOOGLE_MAPS_API_KEY", default="").strip()
GOOGLE_MAPS_MAP_ID = env("GOOGLE_MAPS_MAP_ID", default="DEMO_MAP_ID").strip()
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "loggers": {"spimas.security": {"handlers": ["console"], "level": "WARNING", "propagate": False}},
}
EMAIL_BACKEND = env("EMAIL_BACKEND", default="django.core.mail.backends.console.EmailBackend")
EMAIL_HOST = env("EMAIL_HOST", default="localhost")
EMAIL_PORT = env.int("EMAIL_PORT", default=587)
EMAIL_HOST_USER = env("EMAIL_HOST_USER", default="")
EMAIL_HOST_PASSWORD = env("EMAIL_HOST_PASSWORD", default="")
EMAIL_USE_TLS = env.bool("EMAIL_USE_TLS", default=True)  # Port 587. For port 465 set EMAIL_USE_SSL instead.
EMAIL_USE_SSL = env.bool("EMAIL_USE_SSL", default=False)
EMAIL_TIMEOUT = 10
DEFAULT_FROM_EMAIL = env("DEFAULT_FROM_EMAIL", default="no-reply@spimas.gov.rw")
PWA_APP_NAME = "SPIMAS Rwanda"
PWA_APP_DESCRIPTION = "Report public infrastructure issues and track repairs across Rwanda."
PWA_APP_THEME_COLOR = "#286a48"
PWA_APP_BACKGROUND_COLOR = "#f6fbf4"
PWA_APP_START_URL = "/"
PWA_APP_FETCH_URL = "/"
PWA_APP_ICONS = [{"src": "/static/core/icon.svg", "sizes": "any", "type": "image/svg+xml", "purpose": "any maskable"}]
PWA_SERVICE_WORKER_PATH = BASE_DIR / "static" / "core" / "serviceworker.js"
# REST API. Everything is closed unless a view opens it. See API.md.
REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": [
        "api.authentication.SpimasJWTAuthentication",  # apps
        "rest_framework.authentication.SessionAuthentication",  # this website's own pages, with CSRF
    ],
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.IsAuthenticated", "api.permissions.PacIsReadOnly"],
    "DEFAULT_VERSIONING_CLASS": "rest_framework.versioning.URLPathVersioning",
    "ALLOWED_VERSIONS": ["v1", "v2"],
    "DEFAULT_VERSION": "v1",
    "DEFAULT_PAGINATION_CLASS": "api.pagination.StandardPagination",
    "PAGE_SIZE": 10,
    "DEFAULT_FILTER_BACKENDS": ["rest_framework.filters.SearchFilter", "rest_framework.filters.OrderingFilter"],
    "DEFAULT_THROTTLE_CLASSES": ["api.throttling.AnonymousThrottle", "api.throttling.SignedInThrottle"],
    "DEFAULT_THROTTLE_RATES": {"anon": "60/minute", "user": "300/minute", "login": "10/minute"},
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
}
SIMPLE_JWT = {
    "ACCESS_TOKEN_LIFETIME": timedelta(minutes=30),
    "REFRESH_TOKEN_LIFETIME": timedelta(days=1),
    "USER_AUTHENTICATION_RULE": "api.authentication.may_use_tokens",
    "CHECK_REVOKE_TOKEN": True,  # A password change ends every token.
}
STAFF_REFRESH_TOKEN_LIFETIME = timedelta(hours=8)  # Like a staff website session: after that, a new authenticator code.
SPECTACULAR_SETTINGS = {
    "TITLE": "SPIMAS API",
    "DESCRIPTION": "Report public infrastructure problems in Rwanda and follow their repair. Sign in at token/, then press Authorize and paste the access token. Version 2 shows people as objects ({id, full_name}) instead of names.",
    "VERSION": "1.0.0",
    "SERVE_INCLUDE_SCHEMA": False,
    "COMPONENT_SPLIT_REQUEST": True,
    "POSTPROCESSING_HOOKS": ["drf_spectacular.hooks.postprocess_schema_enums", "api.schema.add_error_responses"],
    # Served from this site, because the security policy blocks other script sources.
    "SWAGGER_UI_DIST": "SIDECAR", "SWAGGER_UI_FAVICON_HREF": "SIDECAR",
    # JavaScript, not JSON: the layout with the version menu needs this preset.
    "SWAGGER_UI_SETTINGS": """{
        layout: "StandaloneLayout", deepLinking: true,
        presets: [SwaggerUIBundle.presets.apis, SwaggerUIStandalonePreset],
        urls: [{url: "/api/schema/", name: "Version 1"}, {url: "/api/schema/v2/", name: "Version 2"}],
    }""",
}
DATA_UPLOAD_MAX_MEMORY_SIZE = 5 * 1024 * 1024
FILE_UPLOAD_MAX_MEMORY_SIZE = 5 * 1024 * 1024
