"""Who may hold an API token. The rules are the same as on the two website sign-in pages."""
from django.utils.translation import gettext_lazy as _
from rest_framework.exceptions import AuthenticationFailed
from rest_framework_simplejwt.authentication import JWTAuthentication

from accounts.models import User
from accounts.sms import is_demo_mode

STAFF_ROLES = (User.Role.ENGINEER, User.Role.PAC, User.Role.MINISTER, User.Role.ADMIN)


def may_use_tokens(user) -> bool:
    """Checked at sign-in, at every refresh and at every request, so a blocked account stops at once."""
    if user is None or not user.is_active or (user.is_demo and not is_demo_mode()):
        return False
    if user.role == User.Role.CITIZEN:
        return user.is_verified
    if user.role in STAFF_ROLES:
        return user.is_approved and not user.must_change_password and (user.role != User.Role.ADMIN or user.is_superuser)
    return False  # Company and NGO accounts cannot sign in to the website yet either.


VERSION_CLAIM = "ver"


def token_is_revoked(token, user) -> bool:
    """True after "End sessions", a password change or a deactivation. See end_access()."""
    return token.get(VERSION_CLAIM, 0) != user.token_version


class SpimasJWTAuthentication(JWTAuthentication):
    def authenticate(self, request):
        result = super().authenticate(request)
        if result:
            from .stepup import require_step_up
            require_step_up(request, result[0])
        return result

    def get_user(self, validated_token):
        user = super().get_user(validated_token)
        if not may_use_tokens(user):
            raise AuthenticationFailed(_("This account cannot use the API."), code="account_unavailable")
        if token_is_revoked(validated_token, user):
            raise AuthenticationFailed(_("This token was ended. Sign in again."), code="token_revoked")
        return user
