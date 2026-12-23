"""The only place in SPIMAS that sends SMS messages. Always call send_sms().

To add a provider such as MTN or Airtel:
  1. Write a function like _send_with_africastalking(phone_number, message) that raises SMSDeliveryError when it fails.
  2. Add it to BACKENDS below, and its name and required settings to config/settings/sms_checks.py.
  3. Set SMS_BACKEND to that name. Registration, sign-in and the code rules (accounts/services.py) stay as they are.
"""
import json
import logging
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import ImproperlyConfigured
from django.utils import timezone

logger = logging.getLogger("spimas.notifications")


class SMSDeliveryError(RuntimeError):
    """The SMS could not be sent."""


def is_demo_mode() -> bool:
    """True only for a local demo. All three settings must agree, so one mistake cannot expose codes."""
    return bool(settings.DEBUG) and settings.AUTH_MODE == "demo" and settings.SMS_BACKEND == "console"


def send_sms(phone_number: str, message: str) -> None:
    """Send one SMS using the method chosen by the SMS_BACKEND setting."""
    if settings.SMS_BACKEND not in BACKENDS:
        raise ImproperlyConfigured(f"Unknown SMS_BACKEND: '{settings.SMS_BACKEND}'.")
    BACKENDS[settings.SMS_BACKEND](phone_number, message)


INBOX_KEY, INBOX_SIZE, INBOX_SECONDS = "dev-sms-inbox", 50, 3600


def dev_inbox_enabled() -> bool:
    return bool(settings.DEV_SMS_INBOX) and is_demo_mode()


def dev_inbox() -> list[dict]:
    """The simulated messages of the last hour, newest first. Only for the page in core/dev_views.py."""
    return cache.get(INBOX_KEY, []) if dev_inbox_enabled() else []


def _print_in_terminal(phone_number: str, message: str) -> None:
    """The development backend: nothing is sent."""
    if not is_demo_mode():
        # Second safety net: the settings files already refuse to start like this.
        raise ImproperlyConfigured("The console SMS backend only works with AUTH_MODE=demo and DEBUG=True.")
    if dev_inbox_enabled():  # In memory only, so codes never reach the database.
        cache.set(INBOX_KEY, [{"to": phone_number, "text": message, "at": timezone.now()}, *dev_inbox()][:INBOX_SIZE], INBOX_SECONDS)
    line = "=" * 64
    print(f"\n{line}\nDEVELOPMENT MODE SMS (not really sent)\nTo:      {phone_number}\nMessage: {message}\n{line}\n", flush=True)


def _post_twice(request) -> dict:
    """Try again once when the provider was not reached or answered with a server error.

    Not after a timeout while waiting for the answer: the message may be on its way, and a second one costs money.
    """
    for attempt in (1, 2):
        try:
            with urlopen(request, timeout=8) as response:  # nosec B310 - prod.py allows only https, or this computer
                return json.loads(response.read(4096))
        except (HTTPError, URLError) as exc:
            temporary = exc.code >= 500 if isinstance(exc, HTTPError) else not isinstance(exc.reason, TimeoutError)
            if attempt == 2 or not temporary:
                raise
            time.sleep(1)


def _send_with_africastalking(phone_number: str, message: str) -> None:
    """Real SMS gateway.

    TODO before production (put the values in .env, never in this file):
      1. AT_API_KEY   = the API key from your Africa's Talking account.
      2. AT_USERNAME  = your live app username. "sandbox" does not work with the address below.
      3. AT_SENDER_ID = your approved sender name, or empty to use their default.
      4. Send one SMS to your own phone. Use: manage.py test_delivery --sms PHONE. This code has not been tested with a real account.
    """
    if not settings.AT_API_KEY or not settings.AT_USERNAME:
        logger.error("sms_delivery_failed provider=africastalking status=missing_credentials")
        raise SMSDeliveryError("Africa's Talking credentials are not configured.")
    payload = {"username": settings.AT_USERNAME, "to": phone_number, "message": message}
    if settings.AT_SENDER_ID:
        payload["from"] = settings.AT_SENDER_ID
    request = Request(
        settings.AT_API_URL,
        data=urlencode(payload).encode(),
        headers={"apiKey": settings.AT_API_KEY, "Accept": "application/json",
                 "Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    try:
        provider_response = _post_twice(request)
    except (HTTPError, URLError, TimeoutError, ValueError) as exc:
        status = getattr(exc, "code", "invalid_response" if isinstance(exc, ValueError) else "network_error")
        logger.warning("sms_delivery_failed provider=africastalking status=%s", status)
        raise SMSDeliveryError("SMS delivery failed.") from None
    recipients = provider_response.get("SMSMessageData", {}).get("Recipients", [])
    if not recipients or str(recipients[0].get("statusCode", "")) not in {"100", "101", "102"}:
        logger.warning("sms_delivery_failed provider=africastalking status=provider_rejected")
        raise SMSDeliveryError("SMS delivery failed.")


BACKENDS = {"console": _print_in_terminal, "africastalking": _send_with_africastalking}
