"""Shared settings for SPIMAS deployments."""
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
]
MIDDLEWARE = [
    "core.security_middleware.TrustedProxyHeaderMiddleware",
    "django.middleware.security.SecurityMiddleware", "core.security_middleware.PortalSessionMiddleware",
    "django.middleware.locale.LocaleMiddleware", "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware", "django.contrib.auth.middleware.AuthenticationMiddleware",
    "core.security_middleware.StaffPortalSecurityMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware", "django.middleware.clickjacking.XFrameOptionsMiddleware",
]
ROOT_URLCONF = "config.urls"
TEMPLATES = [{"BACKEND": "django.template.backends.django.DjangoTemplates", "DIRS": [BASE_DIR / "templates"], "APP_DIRS": True, "OPTIONS": {"builtins": ["core.templatetags.spimas"], "context_processors": ["core.context_processors.environment", "django.template.context_processors.request", "django.contrib.auth.context_processors.auth", "django.contrib.messages.context_processors.messages"]}}]
WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"
DATABASES = {"default": env.db("DATABASE_URL", default=f"sqlite:///{BASE_DIR / 'db.sqlite3'}")}
AUTH_USER_MODEL = "accounts.User"
AUTHENTICATION_BACKENDS = ["accounts.backends.CitizenPhoneBackend", "accounts.backends.StaffEmailBackend"]
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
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
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "static"]
MEDIA_URL = "media/"
MEDIA_ROOT = BASE_DIR / "media"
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
# Citizen verification: "demo" (local only, codes shown on screen) or "production" (real SMS).
# The default is the safe one, so demo mode is never on by accident. sms_checks.py validates this block.
AUTH_MODE = env("AUTH_MODE", default="production").strip().lower()
OTP_EXPIRY_MINUTES = env.int("OTP_EXPIRY_MINUTES", default=10)
OTP_DEMO_DISPLAY = env.bool("OTP_DEMO_DISPLAY", default=True)  # Demo only. False = terminal only.
# Staff authenticator codes. Only demo mode may switch them off; anywhere else the app refuses to start.
STAFF_MFA_REQUIRED = env.bool("STAFF_MFA_REQUIRED", default=True)
SMS_BACKEND = env("SMS_BACKEND", default="").strip().lower()
DEV_FIXED_OTP = env("DEV_FIXED_OTP", default="").strip()
AT_API_KEY = env("AT_API_KEY", default="")
AT_USERNAME = env("AT_USERNAME", default="sandbox")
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
DEFAULT_FROM_EMAIL = env("DEFAULT_FROM_EMAIL", default="no-reply@spimas.gov.rw")
PWA_APP_NAME = "SPIMAS Rwanda"
PWA_APP_DESCRIPTION = "Report public infrastructure issues and track repairs across Rwanda."
PWA_APP_THEME_COLOR = "#286a48"
PWA_APP_BACKGROUND_COLOR = "#f6fbf4"
PWA_APP_START_URL = "/"
PWA_APP_FETCH_URL = "/"
PWA_APP_ICONS = [{"src": "/static/core/icon.svg", "sizes": "any", "type": "image/svg+xml", "purpose": "any maskable"}]
PWA_SERVICE_WORKER_PATH = BASE_DIR / "static" / "core" / "serviceworker.js"
DATA_UPLOAD_MAX_MEMORY_SIZE = 5 * 1024 * 1024
FILE_UPLOAD_MAX_MEMORY_SIZE = 5 * 1024 * 1024
