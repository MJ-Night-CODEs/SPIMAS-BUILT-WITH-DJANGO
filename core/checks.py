"""Extra warnings for `manage.py check --deploy`."""
from django.conf import settings
from django.core.checks import Tags, Warning, register


@register(Tags.security, deploy=True)
def deployment_settings(app_configs, **kwargs):
    found = []
    for alias, variable in (("default", "DATABASE_URL"), ("audit_archive", "AUDIT_ARCHIVE_URL")):
        database = settings.DATABASES.get(alias, {})
        if database.get("HOST", "") not in ("", "localhost", "127.0.0.1", "::1") and database.get("OPTIONS", {}).get("sslmode") not in ("require", "verify-ca", "verify-full"):
            found.append(Warning(f"The {alias} database is on another server without required TLS. Add ?sslmode=verify-full to {variable}.", id="spimas.W001"))
    if not settings.TRUSTED_PROXY_CIDRS:
        found.append(Warning("TRUSTED_PROXY_CIDRS is empty. Behind a proxy, HTTPS redirects will loop and every visitor shares one address.", id="spimas.W002"))
    if "audit_archive" not in settings.DATABASES:
        found.append(Warning("Audit entries are kept in one place only. Set AUDIT_ARCHIVE_URL to an archive the site cannot change.", id="spimas.W003"))
    return found
