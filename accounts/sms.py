"""The only place in SPIMAS that sends SMS messages. Always call send_sms()."""
import json
import logging
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

logger = logging.getLogger("spimas.notifications")


class SMSDeliveryError(RuntimeError):
    """The SMS could not be sent."""


def is_demo_mode() -> bool:
    """True only for a local demo. All three settings must agree, so one mistake cannot expose codes."""
    return bool(settings.DEBUG) and settings.AUTH_MODE == "demo" and settings.SMS_BACKEND == "console"


def send_sms(phone_number: str, message: str) -> None:
    """Send one SMS using the method chosen by the SMS_BACKEND setting."""
    if settings.SMS_BACKEND == "africastalking":
        _send_with_africastalking(phone_number, message)
    elif is_demo_mode():
        _print_in_terminal(phone_number, message)
    else:
        # Second safety net: the settings files already refuse to start like this.
        raise ImproperlyConfigured("The console SMS backend only works with AUTH_MODE=demo and DEBUG=True.")


def _print_in_terminal(phone_number: str, message: str) -> None:
    line = "=" * 64
    print(f"\n{line}\nDEVELOPMENT MODE SMS (not really sent)\nTo:      {phone_number}\nMessage: {message}\n{line}\n", flush=True)


def _send_with_africastalking(phone_number: str, message: str) -> None:
    """Real SMS gateway.

    TODO before production (put the values in .env, never in this file):
      1. AT_API_KEY   = the API key from your Africa's Talking account.
      2. AT_USERNAME  = your live app username. "sandbox" does not work with the address below.
      3. AT_SENDER_ID = your approved sender name, or empty to use their default.
      4. Send one SMS to your own phone. This code has not been tested with a real account.
    """
    if not settings.AT_API_KEY or not settings.AT_USERNAME:
        logger.error("sms_delivery_failed provider=africastalking status=missing_credentials")
        raise SMSDeliveryError("Africa's Talking credentials are not configured.")
    payload = {"username": settings.AT_USERNAME, "to": phone_number, "message": message}
    if settings.AT_SENDER_ID:
        payload["from"] = settings.AT_SENDER_ID
    request = Request(
        "https://api.africastalking.com/version1/messaging",
        data=urlencode(payload).encode(),
        headers={"apiKey": settings.AT_API_KEY, "Accept": "application/json",
                 "Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    try:
        with urlopen(request, timeout=10) as response:  # nosec B310 - fixed HTTPS provider URL
            provider_response = json.loads(response.read(4096))
    except (HTTPError, URLError, TimeoutError, ValueError) as exc:
        status = getattr(exc, "code", "invalid_response" if isinstance(exc, ValueError) else "network_error")
        logger.warning("sms_delivery_failed provider=africastalking status=%s", status)
        raise SMSDeliveryError("SMS delivery failed.") from None
    recipients = provider_response.get("SMSMessageData", {}).get("Recipients", [])
    if not recipients or str(recipients[0].get("statusCode", "")) not in {"100", "101", "102"}:
        logger.warning("sms_delivery_failed provider=africastalking status=provider_rejected")
        raise SMSDeliveryError("SMS delivery failed.")
