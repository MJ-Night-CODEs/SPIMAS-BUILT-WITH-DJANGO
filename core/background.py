"""Send SMS and emails after the answer, so its timing does not tell whether a message was sent."""
import logging
import time
from concurrent.futures import ThreadPoolExecutor

from django.conf import settings
from django.core.mail import send_mail
from django.db import connections

logger = logging.getLogger("spimas.notifications")
_pool = ThreadPoolExecutor(4, thread_name_prefix="spimas-delivery")  # Finishes its work when the server stops.


def _run(task, args):
    time.sleep(0.5)  # The answer is written first, so this work cannot slow it down measurably.
    try:
        task(*args)
    except Exception:
        logger.exception("background_task_failed task=%s", task.__name__)
    finally:
        connections.close_all()


def run_later(task, *args):
    """In production: in another thread. In development and tests: at once. Call it after the transaction."""
    if settings.BACKGROUND_DELIVERY:
        _pool.submit(_run, task, args)
    else:
        task(*args)


def try_mail(subject: str, body: str, to: str) -> bool:
    """Send one email, with a second try when the server does not answer. Returns whether it was accepted."""
    from smtplib import SMTPException
    for attempt in (1, 2):
        try:
            return send_mail(subject, body, settings.DEFAULT_FROM_EMAIL, [to]) == 1
        except (OSError, SMTPException) as exc:  # SMTPException is an OSError, listed for clarity.
            logger.warning("email_delivery_failed attempt=%s error=%s", attempt, type(exc).__name__)
    return False


def mail_later(subject: str, body: str, to: str) -> None:
    run_later(try_mail, subject, body, to)
