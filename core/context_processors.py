from django.conf import settings

from accounts.sms import is_demo_mode


def environment(_request):
    """Expose the actual DEBUG setting and whether citizen verification is in demo mode."""
    return {"debug": settings.DEBUG, "demo_mode": is_demo_mode()}
