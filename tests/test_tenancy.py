"""Core multi-tenancy guarantees: scoping, fail-closed behaviour and tenant resolution."""

import pytest

from apps.tenants.context import CrossTenantWriteError, TenantNotSetError, tenant_context
from apps.tenants.models import Membership

from .factories import MembershipFactory, TenantFactory

pytestmark = pytest.mark.django_db


def test_scoped_manager_only_returns_current_tenant_rows(tenant, other_tenant):
    MembershipFactory(tenant=tenant)
    MembershipFactory(tenant=other_tenant)
    MembershipFactory(tenant=other_tenant)

    with tenant_context(tenant):
        assert Membership.objects.count() == 1
    with tenant_context(other_tenant):
        assert Membership.objects.count() == 2
    assert Membership.unscoped.count() == 3


def test_scoped_manager_fails_closed_without_tenant(tenant):
    MembershipFactory(tenant=tenant)
    with pytest.raises(TenantNotSetError):
        Membership.objects.count()


def test_save_fills_in_current_tenant(tenant, user_factory):
    with tenant_context(tenant):
        membership = Membership.objects.create(user=user_factory())
    assert membership.tenant == tenant


def test_save_without_tenant_is_rejected(user_factory):
    with pytest.raises(TenantNotSetError):
        Membership(user=user_factory()).save()


def test_cannot_save_row_of_another_tenant(tenant, other_tenant):
    membership = MembershipFactory(tenant=other_tenant)
    with tenant_context(tenant), pytest.raises(CrossTenantWriteError):
        membership.role = "viewer"
        membership.save()


def test_tenant_context_restores_previous_tenant(tenant, other_tenant):
    from apps.tenants.context import get_current_tenant

    with tenant_context(tenant):
        with tenant_context(other_tenant):
            assert get_current_tenant() == other_tenant
        assert get_current_tenant() == tenant
    assert get_current_tenant() is None


def test_unknown_tenant_header_returns_404(client):
    response = client.get("/api/members/", HTTP_X_TENANT="does-not-exist")
    assert response.status_code == 404


def test_inactive_tenant_returns_404(make_client, owner, tenant):
    tenant.is_active = False
    tenant.save()
    response = make_client(owner, tenant).get("/api/members/")
    assert response.status_code == 404


def test_missing_tenant_returns_400(make_client, owner):
    response = make_client(owner).get("/api/members/")
    assert response.status_code == 400
    assert response.json()["detail"].startswith("This endpoint is tenant-scoped")


def test_tenant_resolved_from_subdomain(make_client, owner, tenant):
    client = make_client(owner)
    response = client.get("/api/members/", HTTP_HOST="acme.billing.localhost")
    assert response.status_code == 200
    assert response.json()["count"] == 1


def test_header_wins_over_subdomain(make_client, owner, tenant, other_tenant):
    MembershipFactory(tenant=other_tenant)
    response = make_client(owner, tenant).get("/api/members/", HTTP_HOST="globex.billing.localhost")
    assert response.status_code == 200  # acme from header, where owner is a member


def test_user_cannot_use_tenant_they_do_not_belong_to(make_client, owner, other_tenant):
    response = make_client(owner, other_tenant).get("/api/members/")
    assert response.status_code == 403


def test_tenant_is_cleared_after_request(client):
    from apps.tenants.context import get_current_tenant

    client.get("/api/members/")
    assert get_current_tenant() is None


def test_unauthenticated_request_returns_401(api_client, tenant):
    response = api_client.get("/api/members/", HTTP_X_TENANT=tenant.slug)
    assert response.status_code == 401


def test_new_tenant_factory_slugs_are_unique():
    assert TenantFactory().slug != TenantFactory().slug
