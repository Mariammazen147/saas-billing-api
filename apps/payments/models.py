from django.db import models


class WebhookEvent(models.Model):
    """Every provider event we have processed, so a re-delivered event is only applied once.

    Not tenant-owned: event ids are unique across the whole provider account.
    """

    event_id = models.CharField(max_length=255, unique=True)
    type = models.CharField(max_length=100)
    payload = models.JSONField()
    result = models.CharField(max_length=255, blank=True)
    tenant = models.ForeignKey("tenants.Tenant", null=True, blank=True, on_delete=models.SET_NULL)
    received_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.event_id} ({self.type})"
