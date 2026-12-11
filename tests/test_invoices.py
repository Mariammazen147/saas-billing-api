import pytest
from freezegun import freeze_time

from apps.billing.exceptions import BillingError
from apps.billing.models import Invoice
from apps.billing.services import add_line, create_manual_invoice, finalize_invoice

pytestmark = pytest.mark.django_db


def manual_payload(customer):
    return {
        "customer": customer.pk,
        "currency": "USD",
        "lines": [
            {"description": "Setup fee", "unit_amount": 10000},
            {"description": "Training hours", "quantity": 3, "unit_amount": 2550},
        ],
    }


@freeze_time("2026-04-01")
def test_manual_invoice_draft_then_finalize(client, customer):
    response = client.post("/api/invoices/", manual_payload(customer), format="json")
    assert response.status_code == 201
    draft = response.json()
    assert draft["status"] == "draft"
    assert draft["number"] == ""
    assert draft["total"] == 17650
    assert draft["total_display"] == "USD 176.50"

    response = client.post(f"/api/invoices/{draft['id']}/finalize/")
    assert response.status_code == 200
    invoice = response.json()
    assert invoice["status"] == "open"
    assert invoice["number"] == "INV-000001"
    assert invoice["due_date"] == "2026-04-08"
    assert invoice["next_payment_attempt"] == "2026-04-09"

    # Finalizing twice is an error, not a second number.
    assert client.post(f"/api/invoices/{draft['id']}/finalize/").status_code == 400


def test_manual_invoice_needs_lines(client, customer):
    payload = {"customer": customer.pk, "currency": "USD", "lines": []}
    assert client.post("/api/invoices/", payload, format="json").status_code == 400


def test_void_open_invoice_but_not_paid_one(client, in_tenant, customer):
    invoice = finalize_invoice(create_manual_invoice(customer=customer, currency="EGP", lines=[
        {"description": "Consulting", "unit_amount": 5000}
    ]))
    response = client.post(f"/api/invoices/{invoice.pk}/void/")
    assert response.json()["status"] == "void"

    invoice.status = Invoice.Status.PAID
    invoice.save()
    response = client.post(f"/api/invoices/{invoice.pk}/void/")
    assert response.status_code == 400
    assert "paid" in response.json()["detail"]


def test_cannot_edit_finalized_invoice(in_tenant, customer):
    invoice = finalize_invoice(
        create_manual_invoice(customer=customer, currency="EGP", lines=[{"description": "x", "unit_amount": 1}])
    )
    with pytest.raises(BillingError):
        add_line(invoice, "late addition", 100)


def test_negative_invoice_cannot_be_finalized(in_tenant, customer):
    invoice = create_manual_invoice(customer=customer, currency="EGP", lines=[{"description": "x", "unit_amount": 1}])
    add_line(invoice, "too much credit", -500)
    with pytest.raises(BillingError, match="negative"):
        finalize_invoice(invoice)


def test_filter_invoices_by_status(client, in_tenant, customer):
    create_manual_invoice(customer=customer, currency="EGP", lines=[{"description": "a", "unit_amount": 1}])
    finalize_invoice(
        create_manual_invoice(customer=customer, currency="EGP", lines=[{"description": "b", "unit_amount": 1}])
    )
    assert client.get("/api/invoices/?status=draft").json()["count"] == 1
    assert client.get("/api/invoices/?status=open").json()["count"] == 1


def test_viewer_cannot_void(make_client, viewer, tenant, in_tenant, customer):
    invoice = create_manual_invoice(customer=customer, currency="EGP", lines=[{"description": "a", "unit_amount": 1}])
    response = make_client(viewer, tenant).post(f"/api/invoices/{invoice.pk}/void/")
    assert response.status_code == 403
