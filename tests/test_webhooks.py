import json
import time
from io import StringIO

import pytest
from django.core.management import call_command
from django.test import override_settings
from freezegun import freeze_time

from apps.billing.models import Invoice, Subscription
from apps.billing.services import create_subscription, void_invoice
from apps.payments.models import WebhookEvent
from apps.payments.signature import SignatureError, build_signature_header, verify_signature

pytestmark = pytest.mark.django_db

SECRET = "whsec_test"
URL = "/api/webhooks/payments/"


@pytest.fixture(autouse=True)
def webhook_secret(settings):
    settings.PAYMENT_WEBHOOK_SECRET = SECRET
    settings.PAYMENT_WEBHOOK_TOLERANCE_SECONDS = 300


@pytest.fixture
def invoice(in_tenant, customer, plan):
    subscription = create_subscription(customer=customer, plan=plan)
    return Invoice.objects.get(subscription=subscription)


def paid_event(invoice, event_id="evt_1", **overrides):
    obj = {"invoice_id": invoice.pk, "tenant": "acme", "amount_paid": invoice.total, "currency": invoice.currency}
    obj.update(overrides)
    return {"id": event_id, "type": "invoice.paid", "data": {"object": obj}}


def send(api_client, event, secret=SECRET, timestamp=None, header=None):
    body = json.dumps(event).encode()
    if header is None:
        header = build_signature_header(secret, body, timestamp)
    return api_client.post(URL, body, content_type="application/json", HTTP_X_PAYMENT_SIGNATURE=header)


def test_valid_event_marks_invoice_paid(api_client, invoice):
    response = send(api_client, paid_event(invoice))
    assert response.status_code == 200
    assert response.json() == {"received": True, "duplicate": False, "result": "invoice marked paid"}
    invoice.refresh_from_db()
    assert invoice.status == Invoice.Status.PAID
    assert invoice.paid_at is not None
    assert WebhookEvent.objects.get().tenant.slug == "acme"
    from apps.audit.models import AuditLog

    assert AuditLog.objects.get(action="invoice.paid").actor == "payment_webhook"


def test_bad_signature_is_rejected(api_client, invoice):
    response = send(api_client, paid_event(invoice), secret="wrong-secret")
    assert response.status_code == 400
    assert response.json()["detail"] == "Signature does not match."
    invoice.refresh_from_db()
    assert invoice.status == Invoice.Status.OPEN
    assert not WebhookEvent.objects.exists()


def test_tampered_body_is_rejected(api_client, invoice):
    original = json.dumps(paid_event(invoice)).encode()
    header = build_signature_header(SECRET, original)
    tampered = paid_event(invoice, amount_paid=1)
    response = send(api_client, tampered, header=header)
    assert response.status_code == 400


@pytest.mark.parametrize("header", ["", "garbage", "t=123", "v1=abc", "t=abc,v1=abc"])
def test_malformed_signature_header_is_rejected(api_client, invoice, header):
    response = send(api_client, paid_event(invoice), header=header)
    assert response.status_code == 400


def test_replayed_old_request_is_rejected(api_client, invoice):
    # A correctly signed request captured 10 minutes ago and re-sent now.
    response = send(api_client, paid_event(invoice), timestamp=int(time.time()) - 600)
    assert response.status_code == 400
    assert "tolerance" in response.json()["detail"]


def test_timestamp_from_the_future_is_rejected(api_client, invoice):
    response = send(api_client, paid_event(invoice), timestamp=int(time.time()) + 600)
    assert response.status_code == 400


def test_duplicate_event_is_processed_once(api_client, invoice, monkeypatch):
    assert send(api_client, paid_event(invoice)).json()["duplicate"] is False

    calls = []
    monkeypatch.setattr("apps.payments.services.mark_invoice_paid", lambda inv: calls.append(inv))
    response = send(api_client, paid_event(invoice))  # same event id, fresh valid signature
    assert response.status_code == 200
    assert response.json()["duplicate"] is True
    assert calls == []  # handler not run again
    assert WebhookEvent.objects.count() == 1


def test_secret_rotation_accepts_any_valid_v1(api_client, invoice):
    body = json.dumps(paid_event(invoice)).encode()
    ts = int(time.time())
    old = build_signature_header("old-secret", body, ts).split(",")[1]
    new = build_signature_header(SECRET, body, ts).split(",")[1]
    response = send(api_client, paid_event(invoice), header=f"t={ts},{old},{new}")
    assert response.status_code == 200


def test_amount_mismatch_does_not_mark_paid(api_client, invoice):
    response = send(api_client, paid_event(invoice, amount_paid=1))
    assert response.json()["result"] == "ignored: amount or currency mismatch"
    invoice.refresh_from_db()
    assert invoice.status == Invoice.Status.OPEN


@pytest.mark.parametrize("overrides", [{"tenant": "globex"}, {"tenant": "nope"}, {"invoice_id": 999999}])
def test_unknown_or_other_tenant_invoice_is_ignored(api_client, invoice, other_tenant, overrides):
    # The invoice id exists only in acme, so looking it up as globex finds nothing.
    response = send(api_client, paid_event(invoice, **overrides))
    assert response.json()["result"] == "ignored: unknown invoice"
    invoice.refresh_from_db()
    assert invoice.status == Invoice.Status.OPEN


def test_paying_void_invoice_is_ignored(api_client, invoice):
    void_invoice(invoice)
    response = send(api_client, paid_event(invoice))
    assert response.json()["result"] == "ignored: A void invoice cannot be paid."


def test_unhandled_event_type_is_stored_and_ignored(api_client, invoice):
    event = {"id": "evt_x", "type": "customer.created", "data": {"object": {}}}
    response = send(api_client, event)
    assert response.json()["result"] == "ignored: unhandled event type"


def test_payment_failed_event_is_recorded(api_client, invoice):
    event = paid_event(invoice, event_id="evt_fail")
    event["type"] = "invoice.payment_failed"
    assert send(api_client, event).json()["result"] == "payment failure noted"
    invoice.refresh_from_db()
    assert invoice.status == Invoice.Status.OPEN


@pytest.mark.parametrize("body", [b"not json", b"[]", b'{"id": "evt"}', b'{"id": 1, "type": "x", "data": {"object": {}}}'])
def test_malformed_event_body_is_rejected(api_client, body):
    header = build_signature_header(SECRET, body)
    response = api_client.post(URL, body, content_type="application/json", HTTP_X_PAYMENT_SIGNATURE=header)
    assert response.status_code == 400


def test_payment_reactivates_past_due_subscription(api_client, in_tenant, customer, plan):
    with freeze_time("2026-04-01"):
        subscription = create_subscription(customer=customer, plan=plan)
    invoice = Invoice.objects.get(subscription=subscription)
    subscription.status = Subscription.Status.PAST_DUE
    subscription.save()

    with freeze_time("2026-04-10"):
        send(api_client, paid_event(invoice))
    subscription.refresh_from_db()
    assert subscription.status == Subscription.Status.ACTIVE


def test_verify_signature_unit():
    header = build_signature_header("s", b"{}", timestamp=1000)
    assert verify_signature(header=header, payload=b"{}", secret="s", tolerance_seconds=300, now=1100) == 1000
    with pytest.raises(SignatureError):
        verify_signature(header=header, payload=b"{}", secret="s", tolerance_seconds=300, now=1301)


@override_settings(PAYMENT_WEBHOOK_SECRET=SECRET)
def test_sign_webhook_command(api_client, invoice):
    body = json.dumps(paid_event(invoice))
    out = StringIO()
    call_command("sign_webhook", body, stdout=out)
    response = api_client.post(
        URL, body, content_type="application/json", HTTP_X_PAYMENT_SIGNATURE=out.getvalue().strip()
    )
    assert response.json()["result"] == "invoice marked paid"
