"""Sign in for a token. Every protection of the website sign-in pages applies here too."""
from datetime import timedelta

from django.conf import settings
from django.utils import timezone
from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import serializers
from rest_framework.exceptions import AuthenticationFailed, PermissionDenied, Throttled
from rest_framework_simplejwt.serializers import TokenRefreshSerializer
from rest_framework_simplejwt.tokens import RefreshToken
from rest_framework_simplejwt.utils import get_md5_hash_password
from rest_framework_simplejwt.views import TokenObtainPairView, TokenRefreshView

from accounts.backends import StaffEmailBackend
from accounts.models import StaffLoginFailure, StaffMFAFailure, User
from accounts.staff_security import (audit_security, check_citizen_password, client_ip, decrypt_secret, email_fingerprint, lockout_minutes, normalized_email,
                                     record_staff_login_failure, staff_mfa_required, too_many_codes, verify_totp)

from core.ratelimit import forget

from .authentication import STAFF_ROLES, VERSION_CLAIM, may_use_tokens, token_is_revoked
from .throttling import LoginThrottle

WRONG = "No active account found with the given credentials."
MAX_CODE_FAILURES = 5


def check_staff_code(request, user, otp):
    """Accept one authenticator code, once. Sign-in and step-up share the limits."""
    if not user.mfa_enabled:
        raise PermissionDenied("Set up your authenticator app on the website first.", "mfa_setup_required")
    ip = client_ip(request)
    failures = StaffMFAFailure.objects.filter(user=user, ip_address=ip)
    if failures.filter(created_at__gte=timezone.now() - timedelta(minutes=15)).count() >= MAX_CODE_FAILURES or (otp and too_many_codes(user)):
        raise Throttled(wait=15 * 60, detail="Too many wrong codes.")
    if not otp:
        raise AuthenticationFailed("Send your authenticator code as otp.", "otp_required")
    step = verify_totp(decrypt_secret(user.mfa_secret), otp, user.last_totp_step)
    # The conditional update lets only one of two simultaneous requests use the same code.
    if step is None or not User.objects.filter(pk=user.pk, last_totp_step__lt=step).update(last_totp_step=step, last_mfa_at=timezone.now()):
        StaffMFAFailure.objects.create(user=user, ip_address=ip)
        audit_security(request, "staff_mfa_failure", user)
        raise AuthenticationFailed("Invalid verification code.", "otp_invalid")
    failures.delete()
    forget("staff-mfa", user.pk)


class LoginSerializer(serializers.Serializer):
    username = serializers.CharField(write_only=True, help_text="Citizens: phone number. Staff: institutional email.")
    password = serializers.CharField(write_only=True, trim_whitespace=False, style={"input_type": "password"})
    otp = serializers.CharField(write_only=True, required=False, allow_blank=True, default="", help_text="Staff only: the 6-digit authenticator code.")

    def validate(self, attrs):
        request = self.context["request"]
        sign_in = self._staff if "@" in attrs["username"] else self._citizen
        user = sign_in(request, attrs["username"], attrs["password"], attrs["otp"].replace(" ", ""))
        audit_security(request, "api_token_issued", user)
        refresh = RefreshToken.for_user(user)
        refresh[VERSION_CLAIM] = user.token_version
        if user.role in STAFF_ROLES:
            refresh.set_exp(lifetime=settings.STAFF_REFRESH_TOKEN_LIFETIME)
        return {"access": str(refresh.access_token), "refresh": str(refresh)}

    def _citizen(self, request, phone, password, _otp):
        user, minutes = check_citizen_password(request, phone, password)
        if minutes:
            raise Throttled(wait=minutes * 60, detail="Too many failed attempts.")
        if user is None:
            raise AuthenticationFailed(WRONG, "no_active_account")
        if not user.is_verified:
            raise PermissionDenied("Your phone number is not verified yet. Verify it on the website first.", "phone_unverified")
        return user

    def _staff(self, request, email, password, otp):
        email = normalized_email(email)
        minutes = lockout_minutes(email, client_ip(request))
        if minutes:
            raise Throttled(wait=minutes * 60, detail="Too many failed attempts.")
        user = StaffEmailBackend().authenticate(request, username=email, password=password)
        if user is None or not user.is_approved or (user.role == User.Role.ADMIN and not user.is_superuser):
            record_staff_login_failure(request, email)
            raise AuthenticationFailed(WRONG, "no_active_account")
        if staff_mfa_required():
            check_staff_code(request, user, otp)
        StaffLoginFailure.objects.filter(identifier_hash=email_fingerprint(email), ip_address=client_ip(request)).delete()
        if not may_use_tokens(user):
            raise PermissionDenied("Change your temporary password on the website first.", "password_change_required")
        return user


class RefreshSerializer(TokenRefreshSerializer):
    def validate(self, attrs):
        token = self.token_class(attrs["refresh"])
        user = User.objects.filter(pk=token.get("user_id")).first()
        if user is None or token_is_revoked(token, user) or token.get("hash_password") != get_md5_hash_password(user.password):
            raise AuthenticationFailed(self.error_messages["no_active_account"], "no_active_account")
        return super().validate(attrs)


class TokenPairSerializer(serializers.Serializer):
    access = serializers.CharField(help_text="Send as: Authorization: Bearer <access>. Valid for 30 minutes.")
    refresh = serializers.CharField(help_text="Exchange at token/refresh/ for a new access token. Valid for 1 day (staff: 8 hours).")


class AccessSerializer(serializers.Serializer):
    access = serializers.CharField()


REFUSED = {401: OpenApiResponse(description="Wrong credentials, code or token"), 429: OpenApiResponse(description="Too many attempts")}


@extend_schema(tags=["token"], summary="Sign in and get tokens", request=LoginSerializer,
               responses={200: TokenPairSerializer, 403: OpenApiResponse(description="The account must first be completed on the website"), **REFUSED})
class TokenView(TokenObtainPairView):
    serializer_class = LoginSerializer
    throttle_classes = [LoginThrottle]


@extend_schema(tags=["token"], summary="Get a new access token", responses={200: AccessSerializer, **REFUSED})
class RefreshView(TokenRefreshView):
    serializer_class = RefreshSerializer
