from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import mixins, viewsets

from apps.tenants.models import Role
from apps.tenants.views import TenantScopedViewSetMixin

from .models import AuditLog
from .serializers import AuditLogSerializer


@extend_schema(parameters=[OpenApiParameter("action"), OpenApiParameter("target_type")])
class AuditLogViewSet(TenantScopedViewSetMixin, mixins.ListModelMixin, viewsets.GenericViewSet):
    """Read-only audit trail of the current tenant. Admin or owner."""

    model = AuditLog
    serializer_class = AuditLogSerializer
    read_role = Role.ADMIN

    def get_queryset(self):
        queryset = super().get_queryset()
        for field in ("action", "target_type"):
            if value := self.request.query_params.get(field):
                queryset = queryset.filter(**{field: value})
        return queryset
