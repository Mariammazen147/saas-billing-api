from rest_framework import exceptions, permissions

from .models import ROLE_RANK, ApiKey, Membership, Role


class TenantRequired(exceptions.APIException):
    status_code = 400
    default_detail = "This endpoint is tenant-scoped: send the X-Tenant header or use a tenant subdomain."
    default_code = "tenant_required"


def get_tenant_role(request) -> str | None:
    """Return the caller's role in the request's tenant, or None if they have no access."""
    tenant = getattr(request, "tenant", None)
    if tenant is None:
        return None
    if isinstance(request.auth, ApiKey):
        return Role.ADMIN if request.auth.tenant_id == tenant.pk else None
    if request.user and request.user.is_authenticated:
        # Membership.objects is already filtered to the current tenant.
        return Membership.objects.filter(user=request.user).values_list("role", flat=True).first()
    return None


class HasTenantRole(permissions.BasePermission):
    """Default permission for every tenant-scoped endpoint.

    Reads need `view.read_role` (default viewer), writes need `view.write_role`
    (default admin). Role ranks: viewer < admin < owner.
    """

    def has_permission(self, request, view):
        is_api_key = isinstance(request.auth, ApiKey)
        if not (is_api_key or (request.user and request.user.is_authenticated)):
            return False  # DRF turns this into 401
        if getattr(request, "tenant", None) is None:
            raise TenantRequired()

        role = get_tenant_role(request)
        if role is None:
            self.message = "You do not have access to this tenant."
            return False

        if request.method in permissions.SAFE_METHODS:
            required = getattr(view, "read_role", Role.VIEWER)
        else:
            required = getattr(view, "write_role", Role.ADMIN)
        if ROLE_RANK[role] < ROLE_RANK[required]:
            self.message = f"This action requires the '{required}' role."
            return False

        request.tenant_role = role
        return True
