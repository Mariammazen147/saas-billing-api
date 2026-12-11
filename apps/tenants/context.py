"""Holds the tenant of the current request (or Celery job).

A ContextVar is used instead of a thread-local so the value is isolated per
request even under async servers, and can be set temporarily with
`tenant_context()` in background jobs.
"""

from contextlib import contextmanager
from contextvars import ContextVar, Token

_current_tenant: ContextVar = ContextVar("current_tenant", default=None)


class TenantNotSetError(RuntimeError):
    """Raised when tenant-scoped data is accessed with no active tenant."""


class CrossTenantWriteError(RuntimeError):
    """Raised when code tries to save a row that belongs to another tenant."""


def get_current_tenant():
    return _current_tenant.get()


def set_current_tenant(tenant) -> Token:
    return _current_tenant.set(tenant)


def reset_current_tenant(token: Token) -> None:
    _current_tenant.reset(token)


@contextmanager
def tenant_context(tenant):
    """Run a block of code as `tenant`, restoring the previous tenant afterwards."""
    token = set_current_tenant(tenant)
    try:
        yield tenant
    finally:
        reset_current_tenant(token)
