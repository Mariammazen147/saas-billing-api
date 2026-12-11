from datetime import date, datetime, timezone as dt_timezone
from unittest import mock

import pytest
from django.db import IntegrityError, transaction
from freezegun import freeze_time

from apps.billing import tasks
from apps.billing.models import Invoice, Subscription, UsageRecord
from apps.billing.services import (
    cancel_subscription,
    change_plan,
    create_period_invoice,
    create_subscription,
    generate_renewal_invoices,
)
from apps.tenants.context import tenant_context

from .factories import CustomerFactory, PlanFactory

pytestmark = pytest.mark.django_db


@pytest.fixture
def subscription(in_tenant, customer, plan):
    with freeze_time("2026-04-01"):
        return create_subscription(customer=customer, plan=plan)


def test_renewal_invoices_next_period(subscription):
    assert generate_renewal_invoices(today=date(2026, 4, 30)) == 0  # not due yet

    assert generate_renewal_invoices(today=date(2026, 5, 1)) == 1
    subscription.refresh_from_db()
    assert (subscription.current_period_start, subscription.current_period_end) == (date(2026, 5, 1), date(2026, 6, 1))
    renewal = Invoice.objects.get(billing_reason=Invoice.BillingReason.SUBSCRIPTION_CYCLE)
    assert (renewal.period_start, renewal.total, renewal.status) == (date(2026, 5, 1), 30000, "open")


def test_running_the_job_twice_does_not_double_invoice(subscription):
    assert generate_renewal_invoices(today=date(2026, 5, 1)) == 1
    assert generate_renewal_invoices(today=date(2026, 5, 1)) == 0
    assert Invoice.objects.filter(subscription=subscription).count() == 2  # first period + one renewal


def test_create_period_invoice_returns_existing_invoice(subscription):
    first = Invoice.objects.get(subscription=subscription)
    again = create_period_invoice(subscription, billing_reason=Invoice.BillingReason.SUBSCRIPTION_CYCLE)
    assert again.pk == first.pk


def test_database_rejects_second_invoice_for_same_period(subscription):
    # The last line of defence if two workers race past the application check.
    with pytest.raises(IntegrityError), transaction.atomic():
        Invoice.objects.create(
            customer=subscription.customer,
            subscription=subscription,
            billing_reason=Invoice.BillingReason.SUBSCRIPTION_CYCLE,
            currency="EGP",
            period_start=subscription.current_period_start,
        )


def test_job_catches_up_missed_periods(in_tenant, customer, plan):
    with freeze_time("2026-01-01"):
        subscription = create_subscription(customer=customer, plan=plan)
    assert generate_renewal_invoices(today=date(2026, 4, 15)) == 3
    subscription.refresh_from_db()
    assert subscription.current_period_start == date(2026, 4, 1)
    starts = list(Invoice.objects.order_by("period_start").values_list("period_start", flat=True))
    assert starts == [date(2026, 1, 1), date(2026, 2, 1), date(2026, 3, 1), date(2026, 4, 1)]


def test_month_end_anchor_survives_renewals(in_tenant, customer, plan):
    with freeze_time("2026-01-31"):
        subscription = create_subscription(customer=customer, plan=plan)
    assert subscription.current_period_end == date(2026, 2, 28)
    generate_renewal_invoices(today=date(2026, 2, 28))
    subscription.refresh_from_db()
    assert subscription.current_period_end == date(2026, 3, 31)


def test_trial_converts_to_active_and_bills(in_tenant, customer):
    plan = PlanFactory(tenant=in_tenant, trial_days=14, usage_unit_amount=10)
    with freeze_time("2026-04-01"):
        subscription = create_subscription(customer=customer, plan=plan)
        UsageRecord.objects.create(subscription=subscription, quantity=50, timestamp=datetime.now(dt_timezone.utc),
                                   idempotency_key="trial-usage")

    generate_renewal_invoices(today=date(2026, 4, 15))
    subscription.refresh_from_db()
    assert subscription.status == Subscription.Status.ACTIVE
    assert (subscription.current_period_start, subscription.current_period_end) == (date(2026, 4, 15), date(2026, 5, 15))
    invoice = Invoice.objects.get()
    assert [line.description for line in invoice.lines.all()] == [f"{plan.name} (15 Apr 2026 – 14 May 2026)"]


def test_cancel_at_period_end_stops_renewal(subscription):
    cancel_subscription(subscription, at_period_end=True)
    assert generate_renewal_invoices(today=date(2026, 5, 1)) == 0
    subscription.refresh_from_db()
    assert subscription.status == Subscription.Status.CANCELED
    assert subscription.canceled_at is not None


def test_downgrade_credit_is_applied_on_renewal(subscription, pro_plan, plan):
    with freeze_time("2026-04-11"):
        change_plan(subscription, pro_plan)  # upgrade: invoice 200
        change_plan(subscription, plan)  # downgrade back: credit 200
    subscription.refresh_from_db()
    assert subscription.credit_balance == 20000

    generate_renewal_invoices(today=date(2026, 5, 1))
    renewal = Invoice.objects.get(billing_reason=Invoice.BillingReason.SUBSCRIPTION_CYCLE)
    assert [line.amount for line in renewal.lines.all()] == [30000, -20000]
    assert renewal.total == 10000
    subscription.refresh_from_db()
    assert subscription.credit_balance == 0


def test_metered_usage_billed_in_arrears(in_tenant, customer):
    # 0.25 piastres per API call (fractional minor-unit price) on top of 100 EGP.
    plan = PlanFactory(tenant=in_tenant, amount=10000, usage_unit_amount="0.25")
    with freeze_time("2026-04-01"):
        subscription = create_subscription(customer=customer, plan=plan)
    for day, quantity in [(3, 1001), (20, 1000), (30, 1)]:
        UsageRecord.objects.create(
            subscription=subscription, quantity=quantity, idempotency_key=f"u-{day}",
            timestamp=datetime(2026, 4, day, 12, tzinfo=dt_timezone.utc),
        )
    UsageRecord.objects.create(  # belongs to the next period
        subscription=subscription, quantity=999, idempotency_key="u-next",
        timestamp=datetime(2026, 5, 1, 0, 30, tzinfo=dt_timezone.utc),
    )

    generate_renewal_invoices(today=date(2026, 5, 1))
    renewal = Invoice.objects.get(billing_reason=Invoice.BillingReason.SUBSCRIPTION_CYCLE)
    usage_line = renewal.lines.get(description__startswith="Usage")
    assert usage_line.quantity == 2002
    assert usage_line.amount == 501  # 2002 * 0.25 = 500.5 -> 501 (half-up)
    assert renewal.total == 10000 + 501


def test_one_broken_subscription_does_not_block_others(subscription, tenant, other_tenant):
    other_plan = PlanFactory(tenant=other_tenant)
    with tenant_context(other_tenant), freeze_time("2026-04-01"):
        other = create_subscription(customer=CustomerFactory(tenant=other_tenant), plan=other_plan)

    from apps.billing import services

    real = services.renew_subscription

    def flaky(subscription_id, today):
        if subscription_id == subscription.pk:
            raise RuntimeError("boom")
        return real(subscription_id, today)

    with mock.patch.object(services, "renew_subscription", side_effect=flaky):
        assert generate_renewal_invoices(today=date(2026, 5, 1)) == 1
    other.refresh_from_db()
    assert other.current_period_start == date(2026, 5, 1)


def test_celery_task_runs_the_job(subscription):
    with freeze_time("2026-05-01"):
        result = tasks.generate_renewal_invoices.apply()
    assert result.get() == 1
