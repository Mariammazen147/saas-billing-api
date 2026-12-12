"""Dunning: chasing unpaid invoices.

Timeline for an open invoice, counted from its due date (see settings):

    due date passes  -> subscription becomes past_due
    day 1, 3, 5      -> ask the payment provider to retry the charge
    day 7            -> give up: cancel the subscription (the invoice stays open, it is still owed)

A successful payment webhook at any point marks the invoice paid and the
subscription active again (see apps/payments/services.py).
"""

import logging
from datetime import date, timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from apps.audit.services import record
from apps.payments.provider import get_payment_provider
from apps.tenants.context import tenant_context

from .models import Invoice, Subscription

logger = logging.getLogger(__name__)


def collect_overdue_invoice(invoice_id: int, today: date) -> None:
    with transaction.atomic():
        # of=("self",): lock only the invoice row (PostgreSQL cannot lock the nullable side of a join).
        invoice = Invoice.objects.select_for_update(of=("self",)).select_related("subscription").get(pk=invoice_id)
        if invoice.status != Invoice.Status.OPEN or invoice.due_date >= today:
            return

        subscription = invoice.subscription
        if subscription and subscription.status == Subscription.Status.ACTIVE:
            subscription.status = Subscription.Status.PAST_DUE
            subscription.save(update_fields=["status"])

        if invoice.next_payment_attempt is None or invoice.next_payment_attempt > today:
            return

        schedule = settings.DUNNING_RETRY_SCHEDULE_DAYS
        if invoice.payment_attempts < len(schedule):
            invoice.payment_attempts += 1
            if invoice.payment_attempts < len(schedule):
                next_offset = schedule[invoice.payment_attempts]
            else:
                next_offset = settings.DUNNING_GIVE_UP_DAYS
            invoice.next_payment_attempt = invoice.due_date + timedelta(days=next_offset)
            # Call the provider only after our state change is committed.
            transaction.on_commit(lambda: get_payment_provider().request_payment(invoice))
        else:
            invoice.next_payment_attempt = None
            if subscription and subscription.status != Subscription.Status.CANCELED:
                subscription.status = Subscription.Status.CANCELED
                subscription.canceled_at = timezone.now()
                subscription.save(update_fields=["status", "canceled_at"])
                record("subscription.canceled_for_nonpayment", subscription, changes={"invoice": invoice.number})
                logger.info("Canceled subscription %s after failed payment retries", subscription.pk)
        invoice.save(update_fields=["payment_attempts", "next_payment_attempt"])


def process_overdue_invoices(today: date | None = None) -> int:
    """Run dunning for every overdue open invoice, across all tenants. Returns how many were checked."""
    today = today or timezone.localdate()
    overdue = Invoice.unscoped.filter(status=Invoice.Status.OPEN, due_date__lt=today).select_related("tenant")
    checked = 0
    for invoice in overdue.iterator():
        with tenant_context(invoice.tenant):
            try:
                collect_overdue_invoice(invoice.pk, today)
                checked += 1
            except Exception:
                logger.exception("Dunning failed for invoice %s", invoice.pk)
    return checked
