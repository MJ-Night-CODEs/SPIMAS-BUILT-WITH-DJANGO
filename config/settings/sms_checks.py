"""Safety check for the sign-in and verification settings. Called at the end of dev.py and prod.py."""
from django.core.exceptions import ImproperlyConfigured


REAL_BACKENDS = {"africastalking"}  # Names from BACKENDS in accounts/sms.py that send real messages.


def check_auth_settings(*, debug: bool, mode: str, backend: str, expiry_minutes: int, at_api_key: str, at_username: str,
                        staff_mfa_required: bool = True, inbox: bool = False) -> str:
    """Return the SMS backend to use, or stop the app if the settings are unsafe or incomplete."""
    if not 1 <= expiry_minutes <= 60:
        raise ImproperlyConfigured("OTP_EXPIRY_MINUTES must be between 1 and 60.")

    if mode == "demo":
        if not debug:
            raise ImproperlyConfigured(
                "AUTH_MODE=demo is for local development only. Set AUTH_MODE=production when DEBUG=False."
            )
        if backend not in {"", "console"}:
            raise ImproperlyConfigured(
                f"AUTH_MODE=demo never sends real SMS, but SMS_BACKEND is '{backend}'. "
                "Set SMS_BACKEND=console, or set AUTH_MODE=production."
            )
        return "console"

    if mode != "production":
        raise ImproperlyConfigured(f"AUTH_MODE must be 'demo' or 'production' (current value: '{mode}').")
    if not staff_mfa_required:
        raise ImproperlyConfigured("STAFF_MFA_REQUIRED=False only works with AUTH_MODE=demo. Remove it (or set it to True).")
    if inbox:
        raise ImproperlyConfigured("DEV_SMS_INBOX only works with AUTH_MODE=demo. Remove it (or set it to False).")
    if backend not in REAL_BACKENDS:
        raise ImproperlyConfigured(
            f"AUTH_MODE=production needs a real SMS provider: set SMS_BACKEND=africastalking (current value: '{backend}'). "
            "To run locally without SMS, set AUTH_MODE=demo in your .env file (see .env.example)."
        )
    if backend == "africastalking" and (not at_api_key or at_username in {"", "sandbox"}):
        raise ImproperlyConfigured(
            "SMS_BACKEND=africastalking needs AT_API_KEY and AT_USERNAME (your live username, not 'sandbox')."
        )
    return backend
