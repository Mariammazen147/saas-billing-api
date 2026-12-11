import pytest
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken

from apps.tenants.models import Role

from .factories import MembershipFactory, TenantFactory, UserFactory


@pytest.fixture
def api_client():
    return APIClient()


@pytest.fixture
def make_client():
    """Return an APIClient for `user` (or `api_key`) pointed at `tenant`.

    Users are authenticated with force_authenticate so tests can freeze time
    freely; pass jwt=True to send a real Bearer token instead.
    """

    def _make(user=None, tenant=None, api_key=None, jwt=False):
        client = APIClient()
        if user is not None and jwt:
            token = RefreshToken.for_user(user).access_token
            client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
        elif user is not None:
            client.force_authenticate(user)
        if api_key is not None:
            client.credentials(HTTP_AUTHORIZATION=f"Api-Key {api_key}")
        if tenant is not None:
            client.defaults["HTTP_X_TENANT"] = tenant.slug
        return client

    return _make


@pytest.fixture
def tenant(db):
    return TenantFactory(slug="acme", name="Acme Inc")


@pytest.fixture
def other_tenant(db):
    return TenantFactory(slug="globex", name="Globex Corp")


@pytest.fixture
def owner(tenant):
    return MembershipFactory(tenant=tenant, role=Role.OWNER).user


@pytest.fixture
def admin_user(tenant):
    return MembershipFactory(tenant=tenant, role=Role.ADMIN).user


@pytest.fixture
def viewer(tenant):
    return MembershipFactory(tenant=tenant, role=Role.VIEWER).user


@pytest.fixture
def client(make_client, owner, tenant):
    """Owner of `tenant`, the default client for most API tests."""
    return make_client(owner, tenant)


@pytest.fixture
def user_factory(db):
    return UserFactory


@pytest.fixture
def plan(tenant):
    from .factories import PlanFactory

    return PlanFactory(tenant=tenant, code="basic", name="Basic", amount=30000)


@pytest.fixture
def pro_plan(tenant):
    from .factories import PlanFactory

    return PlanFactory(tenant=tenant, code="pro", name="Pro", amount=60000)


@pytest.fixture
def customer(tenant):
    from .factories import CustomerFactory

    return CustomerFactory(tenant=tenant, name="Cairo Bakery")


@pytest.fixture
def in_tenant(tenant):
    """Activate `tenant` for direct service/ORM calls inside a test."""
    from apps.tenants.context import tenant_context

    with tenant_context(tenant):
        yield tenant
