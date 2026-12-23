"""Rate limits. Addresses come from client_ip(), which ignores forged X-Forwarded-For headers."""
from rest_framework.throttling import AnonRateThrottle, UserRateThrottle

from accounts.staff_security import client_ip
from core.ratelimit import over_limit


class SharedCounterMixin:
    """DRF reads its counter and writes it back later, so simultaneous requests can pass together. This one is atomic."""
    strict = False

    def get_ident(self, request):
        return client_ip(request)

    def allow_request(self, request, view):
        key = self.get_cache_key(request, view)
        return key is None or not over_limit("api", key, self.num_requests, self.duration, strict=self.strict)

    def wait(self):
        return self.duration


class AnonymousThrottle(SharedCounterMixin, AnonRateThrottle):
    pass


class SignedInThrottle(SharedCounterMixin, UserRateThrottle):
    pass


class LoginThrottle(SharedCounterMixin, AnonRateThrottle):
    """Stricter than the general limit, because this endpoint tests passwords."""
    scope = "login"
    strict = True
