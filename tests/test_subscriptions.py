from datetime import date

import pytest
from freezegun import freeze_time

from apps.billing.exceptions import BillingError
from apps.billing.models import Invoice, Subscription
from apps.billing.services import cancel_subscription, change_plan, create_subscription, period_end_for

from .factories import PlanFactory

pytestmark = pytest.mark.django_db


@freeze_time("2026-04-01")
def test_subscribe_without_trial_invoices_first_period(client, customer, plan):
    response = client.post("/api/subscriptions/", {"customer": customer.pk, "plan": plan.pk})
    assert response.status_code == 201
    body = response.json()
    assert body["status"] == "active"
    assert (body["current_period_start"], body["current_period_end"]) == ("2026-04-01", "2026-05-01")

    invoices = client.get("/api/invoices/").json()["results"]
    assert len(invoices) == 1
    invoice = invoices[0]
    assert invoice["number"] == "INV-000001"
    assert invoice["status"] == "open"
    assert invoice["billing_reason"] == "subscription_create"
    assert invoice["total"] == 30000
    assert invoice["total_display"] == "EGP 300.00"
    assert invoice["due_date"] == "2026-04-08"
    assert invoice["lines"][0]["description"] == "Basic (01 Apr 2026 – 30 Apr 2026)"


@freeze_time("2026-04-01")
def test_subscribe_with_trial_bills_nothing_yet(client, tenant, customer):
    plan = PlanFactory(tenant=tenant, trial_days=14)
    body = client.post("/api/subscriptions/", {"customer": customer.pk, "plan": plan.pk}).json()
    assert body["status"] == "trialing"
    assert body["trial_end"] == "2026-04-15"
    assert client.get("/api/invoices/").json()["count"] == 0


def test_cannot_subscribe_to_inactive_plan(client, tenant, customer):
    plan = PlanFactory(tenant=tenant, is_active=False)
    response = client.post("/api/subscriptions/", {"customer": customer.pk, "plan": plan.pk})
    assert response.status_code == 400
    assert response.json()["detail"] == "This plan is no longer available."


def test_invoice_numbers_are_sequential_per_tenant(in_tenant, customer, plan):
    first = create_subscription(customer=customer, plan=plan)
    second = create_subscription(customer=customer, plan=plan)
    numbers = sorted(Invoice.objects.filter(subscription__in=[first, second]).values_list("number", flat=True))
    assert numbers == ["INV-000001", "INV-000002"]


def test_upgrade_creates_proration_invoice(client, in_tenant, customer, plan, pro_plan):
    with freeze_time("2026-04-01"):
        subscription = create_subscription(customer=customer, plan=plan)
    with freeze_time("2026-04-11"):  # 20 of 30 days left
        response = client.post(f"/api/subscriptions/{subscription.pk}/change-plan/", {"plan": pro_plan.pk})

    assert response.status_code == 200
    body = response.json()
    assert body["plan"] == pro_plan.pk
    proration = body["proration_invoice"]
    assert proration["billing_reason"] == "subscription_update"
    assert [line["amount"] for line in proration["lines"]] == [-20000, 40000]
    assert proration["total"] == 20000
    assert proration["status"] == "open"


def test_downgrade_adds_credit_used_by_next_invoice(in_tenant, customer, plan, pro_plan):
    with freeze_time("2026-04-01"):
        subscription = create_subscription(customer=customer, plan=pro_plan)
    with freeze_time("2026-04-11"):
        assert change_plan(subscription, plan) is None
    subscription.refresh_from_db()
    assert subscription.credit_balance == 20000

    # Upgrading again uses the credit first.
    with freeze_time("2026-04-21"):  # 10 days left: credit 100, charge 200, net +100
        invoice = change_plan(subscription, pro_plan)
    assert invoice.total == 0
    assert invoice.status == Invoice.Status.PAID  # nothing left to collect
    subscription.refresh_from_db()
    assert subscription.credit_balance == 10000


def test_change_plan_during_trial_has_no_proration(in_tenant, customer):
    trial = PlanFactory(trial_days=7, tenant=in_tenant)
    other = PlanFactory(tenant=in_tenant, amount=90000)
    subscription = create_subscription(customer=customer, plan=trial)
    assert change_plan(subscription, other) is None
    assert Invoice.objects.count() == 0


@pytest.mark.parametrize("field,value", [("currency", "USD"), ("interval", "year")])
def test_change_plan_requires_same_currency_and_interval(in_tenant, customer, plan, field, value):
    subscription = create_subscription(customer=customer, plan=plan)
    other = PlanFactory(tenant=in_tenant, **{field: value})
    with pytest.raises(BillingError, match="same currency"):
        change_plan(subscription, other)


def test_change_plan_rejects_same_or_inactive_plan(in_tenant, customer, plan):
    subscription = create_subscription(customer=customer, plan=plan)
    with pytest.raises(BillingError):
        change_plan(subscription, plan)
    with pytest.raises(BillingError):
        change_plan(subscription, PlanFactory(tenant=in_tenant, is_active=False))


def test_cancel_at_period_end_and_immediately(client, in_tenant, customer, plan):
    subscription = create_subscription(customer=customer, plan=plan)
    response = client.post(f"/api/subscriptions/{subscription.pk}/cancel/", {})
    assert response.json()["cancel_at_period_end"] is True
    assert response.json()["status"] == "active"

    response = client.post(f"/api/subscriptions/{subscription.pk}/cancel/", {"at_period_end": False})
    assert response.json()["status"] == "canceled"

    response = client.post(f"/api/subscriptions/{subscription.pk}/cancel/", {})
    assert response.status_code == 400


def test_canceled_subscription_cannot_change_plan(in_tenant, customer, plan, pro_plan):
    subscription = cancel_subscription(create_subscription(customer=customer, plan=plan), at_period_end=False)
    with pytest.raises(BillingError, match="canceled"):
        change_plan(subscription, pro_plan)


def test_filter_subscriptions_by_status(client, in_tenant, customer, plan):
    create_subscription(customer=customer, plan=plan)
    cancel_subscription(create_subscription(customer=customer, plan=plan), at_period_end=False)
    response = client.get("/api/subscriptions/?status=canceled")
    assert response.json()["count"] == 1
    assert Subscription.objects.count() == 2


def test_yearly_plan_period(in_tenant, customer):
    plan = PlanFactory(tenant=in_tenant, interval="year", currency="USD", amount=99900)
    with freeze_time("2026-04-01"):
        subscription = create_subscription(customer=customer, plan=plan)
    assert subscription.current_period_end == date(2027, 4, 1)

def test_monthly_periods_keep_month_end_anchor():
    anchor = date(2026, 1, 31)
    feb = period_end_for(anchor, "month", anchor)
    mar = period_end_for(feb, "month", anchor)
    assert (feb, mar) == (date(2026, 2, 28), date(2026, 3, 31))


def test_yearly_period():
    start = date(2028, 2, 29)
    assert period_end_for(start, "year", start) == date(2029, 2, 28)
