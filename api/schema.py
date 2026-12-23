"""Extra details for the OpenAPI documentation. Loaded by api/apps.py."""
from drf_spectacular.contrib.rest_framework_simplejwt import SimpleJWTScheme

METHODS = {"get", "post", "put", "patch", "delete"}


class SpimasJWTScheme(SimpleJWTScheme):
    target_class = "api.authentication.SpimasJWTAuthentication"


def add_error_responses(result, generator, request, public):
    """List the error codes that follow from how the API is built, so each view does not repeat them."""
    for path, operations in result["paths"].items():
        for method, operation in operations.items():
            if method not in METHODS or "/token/" in path:
                continue
            if method != "get" and any(part in path for part in ("/decision/", "/workorders/", "/v1/tags/", "/v2/tags/", "/categories/")):
                operation.setdefault("parameters", []).append({
                    "in": "header", "name": "X-Step-Up", "schema": {"type": "string"},
                    "description": "Required with a staff token: the confirmation of this exact request from step-up/. Without it: 403 with code step_up_required."})
            errors = {"429": "Too many requests"}
            if {} not in operation.get("security", []):
                errors |= {"401": "No token, or a token that is not valid", "403": "Signed in, but not allowed to do this"}
            if "requestBody" in operation:
                errors["400"] = "The data is not valid. The answer lists the messages per field"
            if "{" in path:
                errors["404"] = "No such record, or not one you may see"
            for code, description in errors.items():
                operation["responses"].setdefault(code, {"description": description})
    return result
