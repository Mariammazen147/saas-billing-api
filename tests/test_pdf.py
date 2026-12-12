import pytest
from freezegun import freeze_time

from apps.billing.models import Invoice
from apps.billing.services import create_manual_invoice, create_subscription

pytestmark = pytest.mark.django_db


@freeze_time("2026-04-01")
def test_invoice_pdf_download(client, in_tenant, customer, plan):
    subscription = create_subscription(customer=customer, plan=plan)
    invoice = Invoice.objects.get(subscription=subscription)

    response = client.get(f"/api/invoices/{invoice.pk}/pdf/")
    assert response.status_code == 200
    assert response["Content-Type"] == "application/pdf"
    assert response["Content-Disposition"] == 'attachment; filename="INV-000001.pdf"'
    assert response.content.startswith(b"%PDF")
    assert len(response.content) > 1000


def test_draft_invoice_pdf_has_draft_filename(client, in_tenant, customer):
    invoice = create_manual_invoice(
        customer=customer, currency="USD", lines=[{"description": "Consulting", "quantity": 2, "unit_amount": 12345}]
    )
    response = client.get(f"/api/invoices/{invoice.pk}/pdf/")
    assert response.status_code == 200
    assert f"draft-{invoice.pk}.pdf" in response["Content-Disposition"]


def test_viewer_can_download_pdf(make_client, viewer, tenant, in_tenant, customer):
    invoice = create_manual_invoice(customer=customer, currency="EGP", lines=[{"description": "x", "unit_amount": 1}])
    assert make_client(viewer, tenant).get(f"/api/invoices/{invoice.pk}/pdf/").status_code == 200


@pytest.mark.parametrize(
    "unit_amount,expected", [("10000", "100.00"), ("2550", "25.50"), ("0.25", "0.0025"), ("123456789", "1,234,567.89")]
)
def test_format_unit_price(unit_amount, expected):
    from decimal import Decimal

    from apps.billing.pdf import format_unit_price

    assert format_unit_price(Decimal(unit_amount), "EGP") == expected
