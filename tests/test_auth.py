"""Registration, JWT login, tenant onboarding, roles and API keys."""

import pytest
from django.utils import timezone

from apps.tenants.context import tenant_context
from apps.tenants.models import ApiKey, Membership, Role

from .factories import PASSWORD, MembershipFactory

pytestmark = pytest.mark.django_db


def test_register_login_and_create_tenant(api_client):
    response = api_client.post(
        "/api/auth/register/", {"username": "mariam", "email": "m@example.com", "password": PASSWORD}
    )
    assert response.status_code == 201
    assert "password" not in response.json()

    response = api_client.post("/api/auth/token/", {"username": "mariam", "password": PASSWORD})
    assert response.status_code == 200
    access = response.json()["access"]

    api_client.credentials(HTTP_AUTHORIZATION=f"Bearer {access}")
    response = api_client.post("/api/tenants/", {"name": "Nile Apps", "slug": "nile"})
    assert response.status_code == 201
    assert response.json()["role"] == "owner"

    response = api_client.get("/api/tenants/")
    assert [t["slug"] for t in response.json()["results"]] == ["nile"]


def test_register_rejects_weak_password(api_client):
    response = api_client.post("/api/auth/register/", {"username": "x", "password": "123"})
    assert response.status_code == 400


def test_jwt_bearer_token_grants_tenant_access(make_client, owner, tenant):
    assert make_client(owner, tenant, jwt=True).get("/api/members/").status_code == 200


def test_invalid_jwt_is_rejected(api_client, tenant):
    api_client.credentials(HTTP_AUTHORIZATION="Bearer not-a-token")
    assert api_client.get("/api/members/", HTTP_X_TENANT=tenant.slug).status_code == 401


def test_tenant_list_only_shows_my_tenants(make_client, owner, other_tenant):
    MembershipFactory(tenant=other_tenant)
    response = make_client(owner, jwt=True).get("/api/tenants/")
    assert [t["slug"] for t in response.json()["results"]] == ["acme"]


def test_viewer_can_read_but_not_write(make_client, viewer, tenant):
    client = make_client(viewer, tenant)
    assert client.get("/api/tenants/").status_code == 200
    # Members and API keys are owner-only, even for reading.
    assert client.get("/api/members/").status_code == 403
    assert client.post("/api/api-keys/", {"name": "ci"}).status_code == 403


def test_admin_cannot_manage_members(make_client, admin_user, tenant):
    response = make_client(admin_user, tenant).get("/api/members/")
    assert response.status_code == 403
    assert "owner" in response.json()["detail"]


def test_owner_adds_member_and_changes_role(client, user_factory):
    user = user_factory()
    response = client.post("/api/members/", {"username": user.username, "role": "viewer"})
    assert response.status_code == 201

    response = client.patch(f"/api/members/{response.json()['id']}/", {"role": "admin"})
    assert response.status_code == 200
    assert response.json()["role"] == "admin"


def test_cannot_add_same_member_twice(client, owner):
    response = client.post("/api/members/", {"username": owner.username, "role": "viewer"})
    assert response.status_code == 400


def test_cannot_change_user_of_membership(client, tenant, user_factory):
    membership = MembershipFactory(tenant=tenant, role=Role.VIEWER)
    response = client.patch(f"/api/members/{membership.pk}/", {"username": user_factory().username})
    assert response.status_code == 400


def test_last_owner_cannot_be_demoted_or_removed(client, owner, tenant):
    with tenant_context(tenant):
        membership = Membership.objects.get(user=owner)
    assert client.patch(f"/api/members/{membership.pk}/", {"role": "viewer"}).status_code == 400
    assert client.delete(f"/api/members/{membership.pk}/").status_code == 400

    MembershipFactory(tenant=tenant, role=Role.OWNER)
    assert client.delete(f"/api/members/{membership.pk}/").status_code == 204


def test_api_key_lifecycle(client, make_client, tenant):
    response = client.post("/api/api-keys/", {"name": "backend"})
    assert response.status_code == 201
    raw_key = response.json()["key"]
    prefix = response.json()["prefix"]
    assert raw_key.startswith(f"sk_{prefix}.")

    # Only the hash is stored.
    stored = ApiKey.unscoped.get(prefix=prefix)
    assert raw_key not in stored.hashed_key

    # The key alone is not shown again.
    listed = client.get("/api/api-keys/").json()["results"][0]
    assert "key" not in listed

    machine = make_client(api_key=raw_key, tenant=tenant)
    assert machine.get("/api/members/").status_code == 403  # keys act as admin, not owner
    assert machine.get("/api/tenants/").status_code == 403  # user-only endpoint
    stored.refresh_from_db()
    assert stored.last_used_at is not None

    assert client.delete(f"/api/api-keys/{stored.pk}/").status_code == 204
    assert make_client(api_key=raw_key, tenant=tenant).get("/api/members/").status_code == 401


def test_invalid_api_keys_are_rejected(make_client, tenant):
    for bad in ["nonsense", "sk_deadbeef.wrong-secret"]:
        assert make_client(api_key=bad, tenant=tenant).get("/api/members/").status_code == 401


def test_api_key_cannot_access_another_tenant(make_client, tenant, other_tenant):
    with tenant_context(tenant):
        _, raw_key = ApiKey.generate(name="acme key")
    response = make_client(api_key=raw_key, tenant=other_tenant).get("/api/members/")
    assert response.status_code == 403


def test_revoked_at_is_set_on_delete(client, tenant):
    with tenant_context(tenant):
        key, _ = ApiKey.generate(name="old")
    client.delete(f"/api/api-keys/{key.pk}/")
    key.refresh_from_db()
    assert key.revoked_at is not None and key.revoked_at <= timezone.now()
