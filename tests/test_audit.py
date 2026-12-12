from datetime import date
from unittest import mock

import pytest
from freezegun import freeze_time

from apps.audit.models import AuditLog
from apps.billing.dunning import process_overdue_invoices
from apps.billing.services import create_subscription
from apps.tenants.context import tenant_context
from apps.tenants.models import ApiKey

pytestmark = pytest.mark.django_db


def actions():
    return list(AuditLog.objects.order_by("id").values_list("action", flat=True))


def test_billing_actions_are_audited_with_actor(client, owner, in_tenant, customer, plan, pro_plan):
    sub = client.post("/api/subscriptions/", {"customer": customer.pk, "plan": plan.pk}).json()
    client.post(f"/api/subscriptions/{sub['id']}/change-plan/", {"plan": pro_plan.pk})
    client.post(f"/api/subscriptions/{sub['id']}/cancel/", {})
    client.patch(f"/api/plans/{plan.pk}/", {"name": "Basic v2"}, format="json")

    assert actions() == ["subscription.created", "subscription.plan_changed", "subscription.canceled", "plan.updated"]
    change = AuditLog.objects.get(action="subscription.plan_changed")
    assert change.actor == f"user:{owner.username}"
    assert change.changes["plan"] == [plan.pk, pro_plan.pk]
    assert change.target_type == "subscription"


def test_invoice_and_plan_creation_audited(client, in_tenant, customer):
    client.post("/api/plans/", {"code": "x", "name": "X", "amount": 1, "currency": "USD", "interval": "month"})
    payload = {"customer": customer.pk, "currency": "USD", "lines": [{"description": "x", "unit_amount": 100}]}
    invoice = client.post("/api/invoices/", payload, format="json").json()
    client.post(f"/api/invoices/{invoice['id']}/finalize/")
    client.post(f"/api/invoices/{invoice['id']}/void/")
    assert actions() == ["plan.created", "invoice.created", "invoice.finalized", "invoice.voided"]


def test_member_and_api_key_changes_audited(client, in_tenant, user_factory):
    member = client.post("/api/members/", {"username": user_factory().username, "role": "viewer"}).json()
    client.patch(f"/api/members/{member['id']}/", {"role": "admin"})
    client.delete(f"/api/members/{member['id']}/")
    key = client.post("/api/api-keys/", {"name": "ci"}).json()
    client.delete(f"/api/api-keys/{key['id']}/")
    assert actions() == ["member.added", "member.updated", "member.removed", "api_key.created", "api_key.revoked"]
    assert AuditLog.objects.get(action="member.updated").changes["role"] == ["viewer", "admin"]


def test_api_key_actor(make_client, tenant, in_tenant, customer):
    api_key, raw = ApiKey.generate(name="backend")
    payload = {"customer": customer.pk, "currency": "EGP", "lines": [{"description": "x", "unit_amount": 1}]}
    make_client(api_key=raw, tenant=tenant).post("/api/invoices/", payload, format="json")
    assert AuditLog.objects.get().actor == f"api_key:{api_key.prefix}"


def test_system_cancellation_audited(in_tenant, customer, plan):
    with freeze_time("2026-04-01"):
        create_subscription(customer=customer, plan=plan)
    with mock.patch("apps.billing.dunning.get_payment_provider"):
        for day in (9, 11, 13, 15):
            process_overdue_invoices(today=date(2026, 4, day))
    entry = AuditLog.objects.get(action="subscription.canceled_for_nonpayment")
    assert entry.actor == "system"


def test_audit_log_endpoint_requires_admin_and_filters(client, make_client, viewer, tenant, in_tenant, customer, plan):
    create_subscription(customer=customer, plan=plan)
    AuditLog.objects.create(actor="system", action="a.one", target_type="x", target_id="1")
    AuditLog.objects.create(actor="system", action="a.two", target_type="x", target_id="2")
    assert make_client(viewer, tenant).get("/api/audit-logs/").status_code == 403
    response = client.get("/api/audit-logs/?action=a.two")
    assert [row["action"] for row in response.json()["results"]] == ["a.two"]
    assert client.get("/api/audit-logs/").json()["results"][0]["action"] == "a.two"  # newest first


def test_audit_entries_belong_to_their_tenant(tenant, other_tenant):
    with tenant_context(other_tenant):
        AuditLog.objects.create(actor="system", action="b", target_type="x", target_id="1")
    with tenant_context(tenant):
        assert AuditLog.objects.count() == 0
