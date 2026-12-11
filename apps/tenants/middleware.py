from django.conf import settings
from django.http import JsonResponse

from .context import reset_current_tenant, set_current_tenant
from .models import Tenant


class TenantMiddleware:
    """Resolves the tenant for each request and activates it for the ORM.

    Resolution order: the `X-Tenant` header, then the subdomain of
    `<slug>.<TENANT_BASE_DOMAIN>`. Requests without a tenant (login, docs,
    webhooks) get `request.tenant = None`; tenant-scoped views reject them in
    the permission layer.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        slug = self.tenant_slug_from_request(request)
        tenant = None
        if slug:
            tenant = Tenant.objects.filter(slug=slug, is_active=True).first()
            if tenant is None:
                return JsonResponse({"detail": f"Unknown tenant '{slug}'."}, status=404)

        request.tenant = tenant
        token = set_current_tenant(tenant)
        try:
            return self.get_response(request)
        finally:
            # Always clear it, so the next request on this worker starts clean.
            reset_current_tenant(token)

    @staticmethod
    def tenant_slug_from_request(request) -> str | None:
        header = request.META.get(settings.TENANT_HEADER, "").strip().lower()
        if header:
            return header
        host = request.get_host().split(":")[0].lower()
        suffix = "." + settings.TENANT_BASE_DOMAIN
        if host.endswith(suffix):
            subdomain = host[: -len(suffix)]
            if subdomain and "." not in subdomain:
                return subdomain
        return None
