from django.db import transaction
from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework import generics, mixins, permissions, status, viewsets
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response

from apps.audit.services import actor_from_request, record

from .context import tenant_context
from .models import ApiKey, Membership, Role, Tenant
from .serializers import (
    ApiKeyCreatedSerializer,
    ApiKeySerializer,
    MembershipSerializer,
    RegisterSerializer,
    TenantSerializer,
)


class TenantScopedViewSetMixin:
    """Base for tenant-scoped viewsets: the queryset comes from the scoped manager."""

    model = None

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):  # schema generation has no tenant
            return self.model.unscoped.none()
        return self.model.objects.all()


class RegisterView(generics.CreateAPIView):
    serializer_class = RegisterSerializer
    permission_classes = [permissions.AllowAny]
    authentication_classes = []


class TenantViewSet(mixins.ListModelMixin, mixins.CreateModelMixin, viewsets.GenericViewSet):
    """Tenants the logged-in user belongs to. Creating one makes the caller its owner."""

    serializer_class = TenantSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        memberships = Membership.unscoped.filter(user=self.request.user).select_related("tenant")
        tenants = []
        for membership in memberships.order_by("tenant__slug"):
            membership.tenant.role = membership.role
            tenants.append(membership.tenant)
        return tenants

    @transaction.atomic
    def perform_create(self, serializer):
        tenant = serializer.save()
        with tenant_context(tenant):
            Membership.objects.create(user=self.request.user, role=Role.OWNER)
        tenant.role = Role.OWNER


class MembershipViewSet(TenantScopedViewSetMixin, viewsets.ModelViewSet):
    """Members of the current tenant. Owner only."""

    model = Membership
    serializer_class = MembershipSerializer
    read_role = Role.OWNER
    write_role = Role.OWNER
    http_method_names = ["get", "post", "patch", "delete"]

    def get_queryset(self):
        return super().get_queryset().select_related("user").order_by("id")

    def perform_create(self, serializer):
        membership = serializer.save()
        record("member.added", membership, actor=actor_from_request(self.request), changes=serializer.data)

    def perform_update(self, serializer):
        old_role = serializer.instance.role
        membership = serializer.save()
        changes = {"username": membership.user.username, "role": [old_role, membership.role]}
        record("member.updated", membership, actor=actor_from_request(self.request), changes=changes)

    def perform_destroy(self, instance):
        if instance.role == Role.OWNER and not Membership.objects.filter(role=Role.OWNER).exclude(pk=instance.pk).exists():
            raise ValidationError("A tenant must keep at least one owner.")
        record("member.removed", instance, actor=actor_from_request(self.request), changes={"username": instance.user.username})
        instance.delete()


class ApiKeyViewSet(
    TenantScopedViewSetMixin,
    mixins.ListModelMixin,
    mixins.CreateModelMixin,
    mixins.DestroyModelMixin,
    viewsets.GenericViewSet,
):
    """API keys of the current tenant. Owner only. DELETE revokes a key."""

    model = ApiKey
    serializer_class = ApiKeySerializer
    read_role = Role.OWNER
    write_role = Role.OWNER

    def get_queryset(self):
        return super().get_queryset().order_by("-created_at")

    @extend_schema(responses={201: ApiKeyCreatedSerializer})
    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        created_by = request.user if request.user.is_authenticated else None
        api_key, raw_key = ApiKey.generate(name=serializer.validated_data["name"], created_by=created_by)
        api_key.key = raw_key
        record("api_key.created", api_key, actor=actor_from_request(request), changes={"prefix": api_key.prefix})
        return Response(ApiKeyCreatedSerializer(api_key).data, status=status.HTTP_201_CREATED)

    def perform_destroy(self, instance):
        instance.revoked_at = timezone.now()
        instance.save(update_fields=["revoked_at"])
        record("api_key.revoked", instance, actor=actor_from_request(self.request), changes={"prefix": instance.prefix})
