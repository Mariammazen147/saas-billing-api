"""Applies verified payment provider events to our billing data."""

import logging

from django.db import transaction

from apps.audit.services import record
from apps.billing.exceptions import BillingError
from apps.billing.models import Invoice
from apps.billing.services import mark_invoice_paid
from apps.tenants.context import tenant_context
from apps.tenants.models import Tenant

from .models import WebhookEvent

logger = logging.getLogger(__name__)


def _find_invoice(obj: dict):
    tenant = Tenant.objects.filter(slug=obj.get("tenant")).first()
    if tenant is None:
        return None, None
    with tenant_context(tenant):
        invoice = Invoice.objects.select_for_update().filter(pk=obj.get("invoice_id")).first()
    return tenant, invoice


def handle_invoice_paid(event: WebhookEvent, obj: dict) -> str:
    tenant, invoice = _find_invoice(obj)
    if invoice is None:
        return "ignored: unknown invoice"
    event.tenant = tenant
    if obj.get("amount_paid") != invoice.total or str(obj.get("currency", "")).upper() != invoice.currency:
        return "ignored: amount or currency mismatch"
    with tenant_context(tenant):
        try:
            mark_invoice_paid(invoice)
        except BillingError as exc:  # e.g. the invoice was voided; needs a manual refund
            return f"ignored: {exc}"
        record("invoice.paid", invoice, actor="payment_webhook", changes={"event": event.event_id})
    return "invoice marked paid"


def handle_invoice_payment_failed(event: WebhookEvent, obj: dict) -> str:
    # Nothing to change: the dunning job decides when to retry or give up.
    tenant, invoice = _find_invoice(obj)
    event.tenant = tenant
    return "payment failure noted" if invoice else "ignored: unknown invoice"


HANDLERS = {
    "invoice.paid": handle_invoice_paid,
    "invoice.payment_failed": handle_invoice_payment_failed,
}


def process_event(event: dict) -> tuple[WebhookEvent, bool]:
    """Apply an event exactly once. Returns (stored event, was_new).

    Storing the event id and applying its effect happen in one transaction:
    if processing fails, the id is not stored either, so the provider's retry
    will be processed. The unique event_id makes a concurrent duplicate wait
    and then see the stored row.
    """
    with transaction.atomic():
        record, created = WebhookEvent.objects.get_or_create(
            event_id=event["id"], defaults={"type": event["type"], "payload": event}
        )
        if not created:
            return record, False

        handler = HANDLERS.get(event["type"])
        record.result = handler(record, event["data"]["object"]) if handler else "ignored: unhandled event type"
        record.save(update_fields=["result", "tenant"])
    logger.info("Webhook %s (%s): %s", record.event_id, record.type, record.result)
    return record, True
