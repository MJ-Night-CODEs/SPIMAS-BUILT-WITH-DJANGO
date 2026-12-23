"""The development SMS inbox, for tests and classroom demonstrations. Nothing here works in production."""
from django.http import Http404
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from accounts.sms import dev_inbox, dev_inbox_enabled
from core.admin_views import admin_required


@require_GET
@never_cache
def dev_sms_inbox(request):
    """Administrators only: whoever reads the codes could take over any citizen account."""
    if not dev_inbox_enabled():
        raise Http404
    return _show(request)


@admin_required
def _show(request):
    return render(request, "core/admin/dev_sms.html", {"messages_sent": dev_inbox()})
