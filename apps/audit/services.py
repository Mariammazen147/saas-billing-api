from apps.tenants.models import ApiKey

from .models import AuditLog

SYSTEM = "system"


def actor_from_request(request) -> str:
    if isinstance(request.auth, ApiKey):
        return f"api_key:{request.auth.prefix}"
    if request.user and request.user.is_authenticated:
        return f"user:{request.user.username}"
    return "anonymous"


def record(action: str, target, *, actor: str = SYSTEM, changes: dict | None = None) -> AuditLog:
    """Write an audit entry for `target` in the current tenant."""
    return AuditLog.objects.create(
        actor=actor,
        action=action,
        target_type=type(target).__name__.lower(),
        target_id=str(target.pk),
        changes=changes or {},
    )
