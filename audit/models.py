from django.conf import settings
from django.db import models


class AppendOnlyQuerySet(models.QuerySet):
    """Bulk operations skip save() and delete(), so they are refused here."""
    def _refuse(self, *args, **kwargs):
        raise ValueError("Audit entries are append-only.")
    update = delete = bulk_update = _refuse
    delete.queryset_only = True


class AuditLog(models.Model):
    # PROTECT: an account with audit entries is deactivated, never deleted, so the log always shows who acted.
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.PROTECT)
    action = models.CharField(max_length=100)
    entity_type = models.CharField(max_length=50)
    entity_id = models.PositiveBigIntegerField(null=True)
    old_value = models.JSONField(default=dict, blank=True)
    new_value = models.JSONField(default=dict, blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    objects = AppendOnlyQuerySet.as_manager()
    class Meta: ordering = ["-created_at"]
    def save(self, *args, **kwargs):
        if self.pk and type(self).objects.filter(pk=self.pk).exists():
            raise ValueError("Audit entries are append-only.")
        super().save(*args, **kwargs)
    def delete(self, *args, **kwargs): raise ValueError("Audit entries are append-only.")
