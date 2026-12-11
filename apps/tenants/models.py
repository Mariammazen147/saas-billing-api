import hashlib
import secrets

from django.conf import settings
from django.db import models

from .context import CrossTenantWriteError, TenantNotSetError, get_current_tenant
from .managers import TenantScopedManager


class Tenant(models.Model):
    """A company that uses the platform to bill its own customers."""

    name = models.CharField(max_length=200)
    slug = models.SlugField(max_length=63, unique=True)
    is_active = models.BooleanField(default=True)
    # Per-tenant invoice counter, incremented under a row lock (see billing.services).
    last_invoice_number = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.slug


class TenantOwnedModel(models.Model):
    """Base class for every model that belongs to a tenant.

    - `objects` only ever sees the current tenant's rows.
    - `unscoped` sees everything; use it only for cross-tenant system jobs.
    - `save()` fills in the current tenant and refuses to write into another one.
    """

    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="+", editable=False)

    objects = TenantScopedManager()
    unscoped = models.Manager()

    class Meta:
        abstract = True

    def save(self, *args, **kwargs):
        current = get_current_tenant()
        if self.tenant_id is None:
            if current is None:
                raise TenantNotSetError(f"Cannot save {type(self).__name__} without an active tenant.")
            self.tenant = current
        elif current is not None and self.tenant_id != current.pk:
            raise CrossTenantWriteError(
                f"{type(self).__name__} belongs to tenant {self.tenant_id}, not the active tenant {current.pk}."
            )
        super().save(*args, **kwargs)


class Role(models.TextChoices):
    OWNER = "owner", "Owner"
    ADMIN = "admin", "Admin"
    VIEWER = "viewer", "Viewer"


ROLE_RANK = {Role.VIEWER: 1, Role.ADMIN: 2, Role.OWNER: 3}


class Membership(TenantOwnedModel):
    """Links a user to a tenant with a role. One user can belong to many tenants."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="memberships")
    role = models.CharField(max_length=10, choices=Role.choices, default=Role.VIEWER)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["tenant", "user"], name="unique_membership")]

    def __str__(self):
        return f"{self.user} @ {self.tenant_id} ({self.role})"


def hash_api_key(raw_key: str) -> str:
    # API keys are long random strings, so a fast hash is enough (unlike passwords,
    # they cannot be brute-forced from a dictionary). Only the hash is stored.
    return hashlib.sha256(raw_key.encode()).hexdigest()


class ApiKey(TenantOwnedModel):
    """Secret key for machine-to-machine access. Acts with the admin role."""

    RAW_KEY_PREFIX = "sk_"

    name = models.CharField(max_length=100)
    prefix = models.CharField(max_length=8, unique=True)  # public part, shown in the UI and used for lookup
    hashed_key = models.CharField(max_length=64)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    created_at = models.DateTimeField(auto_now_add=True)
    last_used_at = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)

    def __str__(self):
        return f"{self.name} ({self.prefix}…)"

    @classmethod
    def generate(cls, *, name: str, created_by=None) -> tuple["ApiKey", str]:
        """Create a key and return it with the raw secret, which is never stored."""
        prefix = secrets.token_hex(4)
        raw_key = f"{cls.RAW_KEY_PREFIX}{prefix}.{secrets.token_urlsafe(32)}"
        api_key = cls.objects.create(
            name=name, prefix=prefix, hashed_key=hash_api_key(raw_key), created_by=created_by
        )
        return api_key, raw_key

    @staticmethod
    def parse_prefix(raw_key: str) -> str | None:
        if not raw_key.startswith(ApiKey.RAW_KEY_PREFIX) or "." not in raw_key:
            return None
        return raw_key[len(ApiKey.RAW_KEY_PREFIX) :].split(".", 1)[0]
