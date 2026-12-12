from django.db import models

from apps.tenants.models import TenantOwnedModel


class AuditLog(TenantOwnedModel):
    """Append-only record of who changed what, per tenant."""

    actor = models.CharField(max_length=150, help_text='e.g. "user:mariam", "api_key:1a2b3c4d", "system".')
    action = models.CharField(max_length=100)
    target_type = models.CharField(max_length=50)
    target_id = models.CharField(max_length=50)
    changes = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self):
        return f"{self.actor} {self.action} {self.target_type}:{self.target_id}"
