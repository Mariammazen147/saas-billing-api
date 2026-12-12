"""Tenant A must never be able to read or change tenant B's data.

`client` is the owner of tenant "acme" (A). Everything in `tenant_b_data`
belongs to tenant "globex" (B).
"""

import pytest

from apps.audit.models import AuditLog
from apps.billing.models import Customer, Invoice, Plan, Subscription, UsageRecord
from apps.billing.services import create_manual_invoice, create_subscription
from apps.tenants.context import tenant_context
from apps.tenants.models import ApiKey, Membership

from .factories import CustomerFactory, MembershipFactory, PlanFactory

pytestmark = pytest.mark.django_db


@pytest.fixture
def tenant_b_data(other_tenant):
    membership = MembershipFactory(tenant=other_tenant)
    plan = PlanFactory(tenant=other_tenant, code="b-plan", usage_unit_amount=5)
    plan_2 = PlanFactory(tenant=other_tenant, code="b-plan-2", amount=99999)
    customer = CustomerFactory(tenant=other_tenant)
    with tenant_context(other_tenant):
        subscription = create_subscription(customer=customer, plan=plan)
        invoice = Invoice.objects.get(subscription=subscription)
        draft = create_manual_invoice(customer=customer, currency="EGP", lines=[{"description": "x", "unit_amount": 1}])
        usage = UsageRecord.objects.create(
            subscription=subscription, quantity=5, timestamp=subscription.created_at, idempotency_key="b-1"
        )
        api_key, _ = ApiKey.generate(name="b key")
        AuditLog.objects.create(actor="system", action="test", target_type="x", target_id="1")
    return {
        "member": membership,
        "plan": plan,
        "plan_2": plan_2,
        "customer": customer,
        "subscription": subscription,
        "invoice": invoice,
        "draft": draft,
        "usage": usage,
        "api_key": api_key,
    }


@pytest.fixture
def tenant_a_data(tenant, customer, plan):
    with tenant_context(tenant):
        subscription = create_subscription(customer=customer, plan=plan)
    return {"subscription": subscription}


MODEL_BY_ENDPOINT = {
    "plans": Plan,
    "customers": Customer,
    "subscriptions": Subscription,
    "invoices": Invoice,
    "usage-records": UsageRecord,
    "members": Membership,
    "api-keys": ApiKey,
    "audit-logs": AuditLog,
}
LIST_ENDPOINTS = list(MODEL_BY_ENDPOINT)


@pytest.mark.parametrize("endpoint", LIST_ENDPOINTS)
def test_lists_never_include_other_tenant_rows(client, tenant_a_data, tenant_b_data, endpoint):
    response = client.get(f"/api/{endpoint}/")
    assert response.status_code == 200
    returned_ids = {row["id"] for row in response.json()["results"]}

    model = MODEL_BY_ENDPOINT[endpoint]
    b_ids = set(model.unscoped.filter(tenant__slug="globex").values_list("id", flat=True))
    assert b_ids, "the fixture should have created tenant B rows"
    assert returned_ids.isdisjoint(b_ids)


@pytest.mark.parametrize(
    "endpoint,key",
    [
        ("plans", "plan"),
        ("customers", "customer"),
        ("subscriptions", "subscription"),
        ("invoices", "invoice"),
        ("members", "member"),
    ],
)
def test_retrieving_other_tenant_object_by_id_returns_404(client, tenant_b_data, endpoint, key):
    response = client.get(f"/api/{endpoint}/{tenant_b_data[key].pk}/")
    assert response.status_code == 404


def test_cannot_update_other_tenant_objects(client, tenant_b_data):
    plan, customer = tenant_b_data["plan"], tenant_b_data["customer"]
    assert client.patch(f"/api/plans/{plan.pk}/", {"name": "hacked"}).status_code == 404
    assert client.patch(f"/api/customers/{customer.pk}/", {"name": "hacked"}).status_code == 404
    plan.refresh_from_db()
    customer.refresh_from_db()
    assert plan.name != "hacked" and customer.name != "hacked"


def test_cannot_act_on_other_tenant_invoices_or_subscriptions(client, tenant_b_data):
    invoice, draft, subscription = tenant_b_data["invoice"], tenant_b_data["draft"], tenant_b_data["subscription"]
    assert client.post(f"/api/invoices/{invoice.pk}/void/").status_code == 404
    assert client.post(f"/api/invoices/{draft.pk}/finalize/").status_code == 404
    assert client.get(f"/api/invoices/{invoice.pk}/pdf/").status_code == 404
    assert client.post(f"/api/subscriptions/{subscription.pk}/cancel/", {"at_period_end": False}).status_code == 404
    response = client.post(f"/api/subscriptions/{subscription.pk}/change-plan/", {"plan": tenant_b_data["plan_2"].pk})
    assert response.status_code == 404

    invoice.refresh_from_db()
    draft.refresh_from_db()
    subscription.refresh_from_db()
    assert (invoice.status, draft.status, subscription.status) == ("open", "draft", "active")
    assert subscription.plan_id == tenant_b_data["plan"].pk


def test_cannot_delete_other_tenant_members_or_keys(client, tenant_b_data):
    assert client.delete(f"/api/members/{tenant_b_data['member'].pk}/").status_code == 404
    assert client.delete(f"/api/api-keys/{tenant_b_data['api_key'].pk}/").status_code == 404
    tenant_b_data["api_key"].refresh_from_db()
    assert tenant_b_data["api_key"].revoked_at is None


def test_cannot_reference_other_tenant_objects_when_creating(client, customer, plan, tenant_b_data):
    # Subscribing my customer to B's plan, or B's customer to my plan.
    assert client.post("/api/subscriptions/", {"customer": customer.pk, "plan": tenant_b_data["plan"].pk}).status_code == 400
    assert client.post("/api/subscriptions/", {"customer": tenant_b_data["customer"].pk, "plan": plan.pk}).status_code == 400
    # Invoicing B's customer.
    payload = {"customer": tenant_b_data["customer"].pk, "currency": "EGP", "lines": [{"description": "x", "unit_amount": 1}]}
    assert client.post("/api/invoices/", payload, format="json").status_code == 400
    # Reporting usage on B's subscription.
    usage = {"subscription": tenant_b_data["subscription"].pk, "quantity": 1, "idempotency_key": "a-1"}
    assert client.post("/api/usage-records/", usage).status_code == 400


def test_cannot_switch_own_subscription_to_other_tenant_plan(client, tenant_a_data, tenant_b_data):
    subscription = tenant_a_data["subscription"]
    response = client.post(f"/api/subscriptions/{subscription.pk}/change-plan/", {"plan": tenant_b_data["plan_2"].pk})
    assert response.status_code == 400
    assert "does not exist" in str(response.json())


def test_usage_idempotency_keys_are_per_tenant(client, tenant, tenant_b_data):
    # Re-using B's idempotency key in A must not return B's record.
    metered = PlanFactory(tenant=tenant, code="metered", usage_unit_amount=5)
    with tenant_context(tenant):
        subscription = create_subscription(customer=CustomerFactory(tenant=tenant), plan=metered)
    response = client.post("/api/usage-records/", {"subscription": subscription.pk, "quantity": 2, "idempotency_key": "b-1"})
    assert response.status_code == 201
    assert response.json()["subscription"] == subscription.pk


def test_switching_tenant_header_does_not_grant_access(make_client, owner, tenant_b_data, other_tenant):
    client = make_client(owner, other_tenant)
    for endpoint in LIST_ENDPOINTS:
        assert client.get(f"/api/{endpoint}/").status_code == 403
