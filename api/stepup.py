"""Confirm one staff change with a fresh authenticator code. An access token alone never changes anything for staff.

1. POST step-up/ with the code and the exact request that follows: method, path and data.
2. Send that request with the returned token in the X-Step-Up header.

The token works once, for two minutes, for this person and for exactly that request.
The website asks for a code in the last 15 minutes instead (core/security_middleware.py).
"""
import hashlib
import json
import re
import secrets
from datetime import timedelta

from django.core.files.base import File
from django.http import QueryDict
from django.utils import timezone
from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import serializers
from rest_framework.exceptions import APIException, ValidationError
from rest_framework.permissions import SAFE_METHODS
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import StepUpGrant, User
from accounts.staff_security import audit_security, client_ip, staff_mfa_required

HEADER, LIFETIME = "X-Step-Up", timedelta(minutes=2)
STAFF_ROLES = (User.Role.ENGINEER, User.Role.PAC, User.Role.MINISTER, User.Role.ADMIN)
# The step-up address itself, and personal profiles, which the website does not protect with a code either.
EXEMPT = re.compile(r"/api/v\d+/(step-up|profiles)/")
API_PATH = re.compile(r"/api/v\d+/[\w/-]+/")


class StepUpRequired(APIException):
    status_code = 403
    default_detail = {"detail": "Confirm this change with a new authenticator code: see step-up/ in the documentation.", "code": "step_up_required"}


def _text(value) -> str:
    if isinstance(value, File):
        digest = hashlib.sha256()
        for chunk in value.chunks():
            digest.update(chunk)
        value.seek(0)
        return f"sha256:{digest.hexdigest()}"
    return value if isinstance(value, str) else json.dumps(value, sort_keys=True)


def plain_data(data) -> dict:
    """The same result for JSON and form data. A file counts as sha256:<hex digest of its content>."""
    if not isinstance(data, dict):
        raise ValidationError({"data": ["Send an object."]})
    items = data.lists() if isinstance(data, QueryDict) else data.items()
    return {key: [_text(item) for item in (value if isinstance(value, (list, tuple)) else [value])] for key, value in items}


def fingerprint(method: str, path: str, data: dict) -> str:
    return hashlib.sha256(json.dumps([method, path, data], sort_keys=True).encode()).hexdigest()


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def issue(user, method: str, path: str, data: dict, ip: str) -> tuple[StepUpGrant, str]:
    token = secrets.token_urlsafe(32)
    grant = StepUpGrant.objects.create(user=user, token_hash=_hash(token), operation_hash=fingerprint(method, path, data), method=method, path=path,
                                       ip_address=ip, expires_at=timezone.now() + LIFETIME)
    return grant, token


def require_step_up(request, user) -> None:
    """Called for every request with an access token, so new endpoints are protected without extra code."""
    if request.method in SAFE_METHODS or user.role not in STAFF_ROLES or not staff_mfa_required() or EXEMPT.match(request.path_info):
        return
    token, reason = request.headers.get(HEADER, ""), "missing"
    if token:
        # Used up in one step, also when it belongs to another request: then somebody is trying things out.
        mine = StepUpGrant.objects.filter(user=user, token_hash=_hash(token))
        fresh = mine.filter(used_at__isnull=True, expires_at__gt=timezone.now()).update(used_at=timezone.now())
        grant = mine.first()
        data = plain_data(request.data)
        if fresh and grant.operation_hash == fingerprint(request.method, request.path_info, data):
            request.step_up = grant
            audit_security(request, "api_step_up_used", user, new_value={"confirmation": grant.pk, "method": grant.method, "path": grant.path, "data": data})
            return
        reason = "other_request" if fresh else "used_or_expired" if grant else "unknown"
    audit_security(request, "api_step_up_refused", user, new_value={"reason": reason, "method": request.method, "path": request.path_info})
    raise StepUpRequired()


class StepUpSerializer(serializers.Serializer):
    otp = serializers.CharField(write_only=True, help_text="The current 6-digit authenticator code. Each code works once.")
    method = serializers.ChoiceField(choices=["POST", "PUT", "PATCH", "DELETE"], write_only=True)
    path = serializers.RegexField(API_PATH, write_only=True, help_text="For example /api/v1/reports/12/decision/")
    data = serializers.DictField(write_only=True, required=False, default=dict, help_text="The same fields as the request that follows. For a file: sha256:<hex digest>.")

    def validate_path(self, path):
        if not API_PATH.fullmatch(path):
            raise serializers.ValidationError("Send the complete address, starting with /api/ and without a query.")
        return path


class StepUpAnswerSerializer(serializers.Serializer):
    step_up = serializers.CharField(help_text="Send it in the X-Step-Up header. Works once.")
    expires_in = serializers.IntegerField(help_text="Seconds")


class StepUpView(APIView):
    """Staff: confirm one change with an authenticator code."""

    @extend_schema(tags=["token"], summary="Confirm a staff change", request=StepUpSerializer,
                   responses={200: StepUpAnswerSerializer, 401: OpenApiResponse(description="Wrong or used code"), 429: OpenApiResponse(description="Too many codes")})
    def post(self, request, **kwargs):
        from .tokens import check_staff_code
        if request.user.role not in STAFF_ROLES:
            self.permission_denied(request, message="Only staff changes need a confirmation.")
        form = StepUpSerializer(data=request.data)
        form.is_valid(raise_exception=True)
        wanted = form.validated_data
        if staff_mfa_required():
            check_staff_code(request, request.user, wanted["otp"].replace(" ", ""))
        grant, token = issue(request.user, wanted["method"], wanted["path"], plain_data(wanted["data"]), client_ip(request))
        audit_security(request, "api_step_up_confirmed", request.user, new_value={"confirmation": grant.pk, "method": grant.method, "path": grant.path})
        return Response({"step_up": token, "expires_in": int(LIFETIME.total_seconds())})
