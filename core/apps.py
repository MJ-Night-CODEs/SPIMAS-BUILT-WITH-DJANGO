from django.apps import AppConfig, apps
from django.db.models.signals import post_migrate

PRODUCTION_MARK = "production_database"


def mark_production_database(using, **kwargs):
    """`migrate` with production settings leaves a permanent mark, so demo commands refuse this database
    later, even when somebody runs them with local settings."""
    from django.conf import settings
    from django.db import connections

    from audit.models import AuditLog
    if settings.DEBUG or settings.AUTH_MODE != "production" or AuditLog._meta.db_table not in connections[using].introspection.table_names():
        return
    if not AuditLog.objects.using(using).filter(action=PRODUCTION_MARK).exists():
        AuditLog.objects.using(using).create(action=PRODUCTION_MARK, entity_type="system")


class CoreConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "core"

    def ready(self):
        from . import checks  # noqa: F401  Registers the deployment warnings.
        # Not sender=self: Django sends this signal only for apps with models, and core has none.
        post_migrate.connect(mark_production_database, sender=apps.get_app_config("audit"))
