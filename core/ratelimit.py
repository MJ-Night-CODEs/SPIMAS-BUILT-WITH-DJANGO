"""Rate limits counted in the shared cache (CACHE_URL), so every server process sees the same number."""
import hashlib
import logging
from functools import wraps

from django.core.cache import cache
from django.shortcuts import render

from accounts.staff_security import client_ip

logger = logging.getLogger("spimas.security")


def _key(scope, who):
    return f"rate:{scope}:{hashlib.sha256(str(who).encode()).hexdigest()}"


def count_attempt(scope: str, who, seconds: int) -> int | None:
    """Raise the counter in one atomic step and return it, or None when the cache is down.

    Reading first and writing later would let simultaneous requests pass together.
    """
    key = _key(scope, who)
    try:
        for _ in range(2):
            cache.add(key, 0, timeout=seconds)
            try:
                count = cache.incr(key)
            except ValueError:  # It expired between the two calls.
                continue
            if count == 1:
                cache.touch(key, seconds)  # So the counter always ends, even if it was just created again.
            return count
    except Exception:
        logger.exception("rate_limit_unavailable scope=%s", scope)
    return None


def over_limit(scope: str, who, limit: int, seconds: int, *, strict: bool = True) -> bool:
    """Count one attempt and tell whether it is over the limit. If the cache is down, strict limits refuse and others allow."""
    count = count_attempt(scope, who, seconds)
    return strict if count is None else count > limit


def forget(scope: str, who) -> None:
    """Start again from zero, after a correct password or code."""
    try:
        cache.delete(_key(scope, who))
    except Exception:
        logger.exception("rate_limit_unavailable scope=%s", scope)


def limit_posts(scope: str, limit: int, seconds: int):
    """Limit the POST requests that one address sends to a page. Many phones share one address, so keep it generous."""
    def decorator(view):
        @wraps(view)
        def wrapped(request, *args, **kwargs):
            if request.method == "POST" and over_limit(scope, client_ip(request), limit, seconds):
                return render(request, "core/errors/429.html", status=429)
            return view(request, *args, **kwargs)
        return wrapped
    return decorator
