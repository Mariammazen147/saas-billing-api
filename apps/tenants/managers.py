from django.db import models

from .context import TenantNotSetError, get_current_tenant


class TenantScopedManager(models.Manager):
    """Default manager for tenant-owned models.

    Every queryset it builds is filtered by the current tenant. If no tenant is
    active it raises instead of returning unfiltered rows: failing loudly is
    safer than silently leaking another tenant's data. Code that really needs
    to work across tenants (e.g. Celery beat jobs) must opt in explicitly with
    the `unscoped` manager.
    """

    def get_queryset(self):
        tenant = get_current_tenant()
        if tenant is None:
            raise TenantNotSetError(
                f"{self.model.__name__}.objects needs an active tenant. "
                f"Use tenant_context(tenant) or {self.model.__name__}.unscoped."
            )
        return super().get_queryset().filter(tenant=tenant)
