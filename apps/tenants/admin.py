from django.contrib import admin

from .models import ApiKey, Membership, Tenant


class UnscopedAdmin(admin.ModelAdmin):
    """Read-only, cross-tenant view for superusers. Changes go through the API."""

    def get_queryset(self, request):
        return self.model.unscoped.all()

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(Tenant)
class TenantAdmin(admin.ModelAdmin):
    list_display = ("slug", "name", "is_active", "created_at")
    search_fields = ("slug", "name")


@admin.register(Membership)
class MembershipAdmin(UnscopedAdmin):
    list_display = ("user", "tenant", "role")
    list_filter = ("role",)


@admin.register(ApiKey)
class ApiKeyAdmin(UnscopedAdmin):
    list_display = ("name", "prefix", "tenant", "created_at", "revoked_at")
    readonly_fields = ("prefix", "hashed_key")
