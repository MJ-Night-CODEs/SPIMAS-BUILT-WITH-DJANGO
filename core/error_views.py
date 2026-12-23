"""Non-disclosing public error handlers. API clients get JSON, people get a page."""
from django.http import JsonResponse
from django.shortcuts import render

API_MESSAGES = {400: "Bad request.", 403: "You do not have permission to perform this action.", 404: "Not found.", 500: "Server error."}


def _error(request, status):
    if request.path_info.startswith("/api/"):
        return JsonResponse({"detail": API_MESSAGES[status]}, status=status)
    return render(request, f"core/errors/{status}.html", status=status)


def bad_request(request, exception=None):
    return _error(request, 400)


def permission_denied(request, exception=None):
    return _error(request, 403)


def page_not_found(request, exception=None):
    return _error(request, 404)


def server_error(request):
    return _error(request, 500)
