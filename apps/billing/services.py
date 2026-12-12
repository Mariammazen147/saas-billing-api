"""Billing business logic. Views and Celery tasks call these functions;
they never change billing state directly.

Functions expect the tenant to be active (request or tenant_context()),
except the batch jobs at the bottom, which loop over all tenants.
"""

import logging

from datetime import date, timedelta
from decimal import Decimal

from dateutil.relativedelta import relativedelta
from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Sum
from django.utils import timezone

from apps.tenants.context import tenant_context
from apps.tenants.models import Tenant

from .exceptions import BillingError
from .models import Customer, Invoice, InvoiceLineItem, Plan, Subscription
from .money import round_to_minor
from .proration import calculate_proration

logger = logging.getLogger(__name__)


# --- Billing periods -----------------------------------------------------------------


def period_end_for(period_start: date, interval: str, anchor: date) -> date:
    """End (exclusive) of the period that starts on `period_start`.

    relativedelta(day=anchor.day) clamps to the month's last day, so an anchor
    of Jan 31 gives Feb 28, then Mar 31 (not Mar 28).
    """
    months = 12 if interval == Plan.Interval.YEAR else 1
    return period_start + relativedelta(months=months, day=anchor.day)


def _describe_period(start: date, end: date) -> str:
    return f"{start:%d %b %Y} – {end - timedelta(days=1):%d %b %Y}"


# --- Invoices --------------------------------------------------------------------------


def add_line(invoice: Invoice, description: str, amount: int, quantity: int = 1, unit_amount=None) -> InvoiceLineItem:
    if invoice.status != Invoice.Status.DRAFT:
        raise BillingError("Only draft invoices can be edited.")
    return InvoiceLineItem.objects.create(
        invoice=invoice,
        description=description,
        quantity=quantity,
        unit_amount=Decimal(amount) if unit_amount is None else unit_amount,
        amount=amount,
    )


def _apply_credit(invoice: Invoice, subscription: Subscription) -> None:
    """Use the subscription's credit balance to reduce the invoice, never below zero."""
    subtotal = sum(line.amount for line in invoice.lines.all())
    applied = min(subscription.credit_balance, max(subtotal, 0))
    if applied:
        add_line(invoice, "Credit from previous plan changes", -applied)
        subscription.credit_balance -= applied
        subscription.save(update_fields=["credit_balance"])


def _next_invoice_number(tenant: Tenant) -> str:
    # Lock the tenant row so two invoices finalized at the same time can't get the same number.
    locked = Tenant.objects.select_for_update().get(pk=tenant.pk)
    locked.last_invoice_number += 1
    locked.save(update_fields=["last_invoice_number"])
    return f"INV-{locked.last_invoice_number:06d}"


@transaction.atomic
def finalize_invoice(invoice: Invoice) -> Invoice:
    """draft -> open: totals are frozen, a number and due date are assigned."""
    if invoice.status != Invoice.Status.DRAFT:
        raise BillingError("Only draft invoices can be finalized.")
    total = sum(line.amount for line in invoice.lines.all())
    if total < 0:
        raise BillingError("Invoice total cannot be negative.")

    today = timezone.localdate()
    invoice.total = total
    invoice.number = _next_invoice_number(invoice.tenant)
    invoice.status = Invoice.Status.OPEN
    invoice.issued_at = timezone.now()
    invoice.due_date = today + timedelta(days=settings.INVOICE_DUE_DAYS)
    invoice.next_payment_attempt = invoice.due_date + timedelta(days=settings.DUNNING_RETRY_SCHEDULE_DAYS[0])
    if total == 0:  # e.g. fully covered by credit: nothing to collect
        invoice.status = Invoice.Status.PAID
        invoice.paid_at = invoice.issued_at
        invoice.next_payment_attempt = None
    invoice.save()
    return invoice


@transaction.atomic
def void_invoice(invoice: Invoice) -> Invoice:
    if invoice.status not in (Invoice.Status.DRAFT, Invoice.Status.OPEN):
        raise BillingError(f"A {invoice.status} invoice cannot be voided.")
    invoice.status = Invoice.Status.VOID
    invoice.voided_at = timezone.now()
    invoice.next_payment_attempt = None
    invoice.save(update_fields=["status", "voided_at", "next_payment_attempt"])
    return invoice


@transaction.atomic
def mark_invoice_paid(invoice: Invoice) -> Invoice:
    """open -> paid. Paying an already paid invoice is a no-op.

    A past_due subscription becomes active again once nothing is overdue.
    """
    if invoice.status == Invoice.Status.PAID:
        return invoice
    if invoice.status != Invoice.Status.OPEN:
        raise BillingError(f"A {invoice.status} invoice cannot be paid.")
    invoice.status = Invoice.Status.PAID
    invoice.paid_at = timezone.now()
    invoice.next_payment_attempt = None
    invoice.save(update_fields=["status", "paid_at", "next_payment_attempt"])

    subscription = invoice.subscription
    if subscription and subscription.status == Subscription.Status.PAST_DUE:
        still_overdue = subscription.invoices.filter(
            status=Invoice.Status.OPEN, due_date__lt=timezone.localdate()
        ).exists()
        if not still_overdue:
            subscription.status = Subscription.Status.ACTIVE
            subscription.save(update_fields=["status"])
    return invoice


@transaction.atomic
def create_manual_invoice(*, customer: Customer, currency: str, lines: list[dict]) -> Invoice:
    """A one-off draft invoice; it is sent (finalized) separately."""
    invoice = Invoice.objects.create(
        customer=customer, currency=currency, billing_reason=Invoice.BillingReason.MANUAL
    )
    for line in lines:
        quantity = line.get("quantity", 1)
        add_line(
            invoice,
            line["description"],
            amount=quantity * line["unit_amount"],
            quantity=quantity,
            unit_amount=Decimal(line["unit_amount"]),
        )
    invoice.total = sum(line.amount for line in invoice.lines.all())
    invoice.save(update_fields=["total"])
    return invoice


def create_period_invoice(subscription: Subscription, *, billing_reason: str, usage_period=None) -> Invoice:
    """Invoice the subscription's current period (billed in advance).

    If `usage_period` (start, end) is given and the plan is metered, usage from
    that period is added too (billed in arrears).

    Idempotent: if this period was already invoiced the existing invoice is
    returned. The unique constraint on (subscription, period_start) backs this
    up if two workers get here at the same moment.
    """
    period_start, period_end = subscription.current_period_start, subscription.current_period_end
    existing = Invoice.objects.filter(
        subscription=subscription, period_start=period_start, billing_reason__in=Invoice.PERIOD_REASONS
    ).first()
    if existing:
        return existing

    plan = subscription.plan
    try:
        with transaction.atomic():
            invoice = Invoice.objects.create(
                customer=subscription.customer,
                subscription=subscription,
                billing_reason=billing_reason,
                currency=plan.currency,
                period_start=period_start,
                period_end=period_end,
            )
            add_line(invoice, f"{plan.name} ({_describe_period(period_start, period_end)})", plan.amount)
            if usage_period and plan.is_metered:
                _add_usage_line(invoice, subscription, *usage_period)
            _apply_credit(invoice, subscription)
            finalize_invoice(invoice)
    except IntegrityError:
        subscription.refresh_from_db()
        return Invoice.objects.get(
            subscription=subscription, period_start=period_start, billing_reason__in=Invoice.PERIOD_REASONS
        )
    return invoice


def _add_usage_line(invoice: Invoice, subscription: Subscription, start: date, end: date) -> None:
    quantity = (
        subscription.usage_records.filter(timestamp__date__gte=start, timestamp__date__lt=end).aggregate(
            total=Sum("quantity")
        )["total"]
        or 0
    )
    unit_amount = subscription.plan.usage_unit_amount
    add_line(
        invoice,
        f"Usage ({_describe_period(start, end)})",
        amount=round_to_minor(quantity * unit_amount),
        quantity=quantity,
        unit_amount=unit_amount,
    )


# --- Subscriptions ---------------------------------------------------------------------


@transaction.atomic
def create_subscription(*, customer: Customer, plan: Plan, start_date: date | None = None) -> Subscription:
    """Start a subscription. With a trial nothing is billed until the trial ends;
    otherwise the first period is invoiced right away."""
    if not plan.is_active:
        raise BillingError("This plan is no longer available.")
    start = start_date or timezone.localdate()

    if plan.trial_days:
        trial_end = start + timedelta(days=plan.trial_days)
        return Subscription.objects.create(
            customer=customer,
            plan=plan,
            status=Subscription.Status.TRIALING,
            current_period_start=start,
            current_period_end=trial_end,
            trial_end=trial_end,
            billing_anchor=trial_end,
        )

    subscription = Subscription.objects.create(
        customer=customer,
        plan=plan,
        status=Subscription.Status.ACTIVE,
        current_period_start=start,
        current_period_end=period_end_for(start, plan.interval, anchor=start),
        billing_anchor=start,
    )
    create_period_invoice(subscription, billing_reason=Invoice.BillingReason.SUBSCRIPTION_CREATE)
    return subscription


@transaction.atomic
def change_plan(subscription: Subscription, new_plan: Plan, change_date: date | None = None) -> Invoice | None:
    """Switch plans now, prorating the rest of the current period (see proration.py).

    Returns the proration invoice for an upgrade, otherwise None.
    """
    subscription = Subscription.objects.select_for_update(of=("self",)).select_related("plan", "customer").get(pk=subscription.pk)
    old_plan = subscription.plan
    if subscription.status == Subscription.Status.CANCELED:
        raise BillingError("A canceled subscription cannot change plans.")
    if not new_plan.is_active:
        raise BillingError("This plan is no longer available.")
    if new_plan.pk == old_plan.pk:
        raise BillingError("The subscription is already on this plan.")
    if (new_plan.currency, new_plan.interval) != (old_plan.currency, old_plan.interval):
        raise BillingError("Plan changes must keep the same currency and billing interval.")

    subscription.plan = new_plan
    subscription.save(update_fields=["plan"])
    if subscription.status == Subscription.Status.TRIALING:
        return None  # nothing has been billed yet, so nothing to prorate

    change_date = change_date or timezone.localdate()
    proration = calculate_proration(
        old_amount=old_plan.amount,
        new_amount=new_plan.amount,
        period_start=subscription.current_period_start,
        period_end=subscription.current_period_end,
        change_date=change_date,
    )
    if proration.net < 0:
        subscription.credit_balance += -proration.net
        subscription.save(update_fields=["credit_balance"])
        return None
    if proration.net == 0:
        return None

    period = _describe_period(change_date, subscription.current_period_end)
    invoice = Invoice.objects.create(
        customer=subscription.customer,
        subscription=subscription,
        billing_reason=Invoice.BillingReason.SUBSCRIPTION_UPDATE,
        currency=new_plan.currency,
        period_start=change_date,
        period_end=subscription.current_period_end,
    )
    add_line(invoice, f"Unused time on {old_plan.name} ({period})", -proration.credit)
    add_line(invoice, f"Remaining time on {new_plan.name} ({period})", proration.charge)
    _apply_credit(invoice, subscription)
    return finalize_invoice(invoice)


@transaction.atomic
def cancel_subscription(subscription: Subscription, *, at_period_end: bool = True) -> Subscription:
    """Cancel now, or at the end of the paid period. No refunds are issued."""
    if subscription.status == Subscription.Status.CANCELED:
        raise BillingError("The subscription is already canceled.")
    if at_period_end:
        subscription.cancel_at_period_end = True
    else:
        subscription.status = Subscription.Status.CANCELED
        subscription.canceled_at = timezone.now()
    subscription.save()
    return subscription


# --- Renewals (run by Celery beat) -------------------------------------------------------


def renew_subscription(subscription_id: int, today: date) -> list[Invoice]:
    """Advance a subscription over every period that has ended by `today`,
    invoicing each new period. Catches up if the job didn't run for a while.

    Safe to run twice: the row lock makes concurrent runs wait, and once a
    period has been advanced, `current_period_end > today` so nothing happens.
    """
    invoices = []
    with transaction.atomic():
        subscription = (
            Subscription.objects.select_for_update(of=("self",)).select_related("plan", "customer").get(pk=subscription_id)
        )
        while subscription.status != Subscription.Status.CANCELED and subscription.current_period_end <= today:
            if subscription.cancel_at_period_end:
                subscription.status = Subscription.Status.CANCELED
                subscription.canceled_at = timezone.now()
                subscription.save(update_fields=["status", "canceled_at"])
                break

            was_trialing = subscription.status == Subscription.Status.TRIALING
            previous_period = (subscription.current_period_start, subscription.current_period_end)
            if was_trialing:
                subscription.status = Subscription.Status.ACTIVE
            subscription.current_period_start = previous_period[1]
            subscription.current_period_end = period_end_for(
                previous_period[1], subscription.plan.interval, subscription.billing_anchor
            )
            subscription.save()
            invoices.append(
                create_period_invoice(
                    subscription,
                    billing_reason=Invoice.BillingReason.SUBSCRIPTION_CYCLE,
                    usage_period=None if was_trialing else previous_period,  # trial usage is free
                )
            )
    return invoices


def generate_renewal_invoices(today: date | None = None) -> int:
    """Renew every subscription whose period has ended, across all tenants.

    Returns the number of periods invoiced. One failing subscription is logged
    and skipped so it can't block everyone else's billing.
    """
    today = today or timezone.localdate()
    due = Subscription.unscoped.filter(
        status__in=[Subscription.Status.TRIALING, Subscription.Status.ACTIVE, Subscription.Status.PAST_DUE],
        current_period_end__lte=today,
    ).select_related("tenant")

    created = 0
    for subscription in due.iterator():
        with tenant_context(subscription.tenant):
            try:
                created += len(renew_subscription(subscription.pk, today))
            except Exception:
                logger.exception("Renewal failed for subscription %s", subscription.pk)
    return created
