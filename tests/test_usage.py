import pytest

from apps.billing.services import cancel_subscription, create_subscription

from .factories import PlanFactory

pytestmark = pytest.mark.django_db


@pytest.fixture
def metered_subscription(in_tenant, customer):
    plan = PlanFactory(tenant=in_tenant, code="api", usage_unit_amount="0.5")
    return create_subscription(customer=customer, plan=plan)


def test_record_usage_is_idempotent(client, metered_subscription):
    payload = {"subscription": metered_subscription.pk, "quantity": 120, "idempotency_key": "req-1"}
    first = client.post("/api/usage-records/", payload)
    assert first.status_code == 201

    retry = client.post("/api/usage-records/", payload)
    assert retry.status_code == 200
    assert retry.json()["id"] == first.json()["id"]
    assert client.get("/api/usage-records/").json()["count"] == 1


def test_usage_requires_metered_active_subscription(client, in_tenant, customer, plan, metered_subscription):
    flat = create_subscription(customer=customer, plan=plan)
    response = client.post("/api/usage-records/", {"subscription": flat.pk, "quantity": 1, "idempotency_key": "a"})
    assert response.status_code == 400

    response = client.post(
        "/api/usage-records/", {"subscription": metered_subscription.pk, "quantity": 0, "idempotency_key": "b"}
    )
    assert response.status_code == 400

    cancel_subscription(metered_subscription, at_period_end=False)
    response = client.post(
        "/api/usage-records/", {"subscription": metered_subscription.pk, "quantity": 1, "idempotency_key": "c"}
    )
    assert response.status_code == 400
