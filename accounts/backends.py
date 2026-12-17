"""Separate phone authentication for citizens from email authentication for staff."""
from django.contrib.auth.backends import ModelBackend
from django.contrib.auth.hashers import check_password, make_password
from django.db.models import Q

from .phone import normalize_rwanda_phone
from .staff_security import email_domain_allowed, normalized_email


_DUMMY_PASSWORD_HASH = make_password("spimas-dummy-password-never-valid")


def _dummy_check(password):
    check_password(password or "", _DUMMY_PASSWORD_HASH)


class CitizenPhoneBackend(ModelBackend):
    """Authenticate verified citizens by canonical Rwanda phone number only."""
    def authenticate(self, request, username=None, password=None, **kwargs):
        if not username or not password:
            return None
        try:
            phone = normalize_rwanda_phone(username)
        except ValueError:
            _dummy_check(password)
            return None
        from .models import User
        user = User.objects.filter(phone_number=phone).first()
        if user is None:
            _dummy_check(password)
            return None
        password_valid = user.check_password(password)
        if user.role != User.Role.CITIZEN or not password_valid or not self.user_can_authenticate(user):
            return None
        return user


class StaffEmailBackend(ModelBackend):
    """Authenticate staff by normalized institutional email; this backend has no phone lookup."""
    STAFF_ROLES = {"engineer", "pac", "minister", "admin"}

    def authenticate(self, request, username=None, password=None, **kwargs):
        email = normalized_email(username or kwargs.get("email"))
        if not email or not password:
            return None
        from .models import User
        user = User.objects.filter(Q(email__iexact=email)).first()
        if user is None:
            _dummy_check(password)
            return None
        password_valid = user.check_password(password)
        if (user.role not in self.STAFF_ROLES or not email_domain_allowed(email)
                or not password_valid or not self.user_can_authenticate(user)):
            return None
        return user
