from datetime import date
from unittest import mock

import pytest
from freezegun import freeze_time

from apps.billing import tasks
from apps.billing.dunning import process_overdue_invoices
from apps.billing.models import Invoice, Subscription
from apps.billing.services import create_manual_invoice, create_subscription, finalize_invoice

pytestmark = pytest.mark.django_db


@pytest.fixture
def invoice(in_tenant, customer, plan):
    with freeze_time("2026-04-01"):
        subscription = create_subscription(customer=customer, plan=plan)
    invoice = Invoice.objects.get(subscription=subscription)
    assert (invoice.due_date, invoice.next_payment_attempt) == (date(2026, 4, 8), date(2026, 4, 9))
    return invoice


@pytest.fixture
def provider():
    with mock.patch("apps.billing.dunning.get_payment_provider") as get_provider:
        yield get_provider.return_value


def run(day, django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        process_overdue_invoices(today=date(2026, 4, day))


def test_full_dunning_timeline(invoice, provider, django_capture_on_commit_callbacks):
    subscription = invoice.subscription

    run(8, django_capture_on_commit_callbacks)  # due today: not overdue yet
    subscription.refresh_from_db()
    assert subscription.status == Subscription.Status.ACTIVE
    provider.request_payment.assert_not_called()

    expected = {
        9: (1, date(2026, 4, 11)),  # retry 1
        10: (1, date(2026, 4, 11)),  # nothing scheduled today
        11: (2, date(2026, 4, 13)),  # retry 2
        13: (3, date(2026, 4, 15)),  # retry 3, then give up on day 7
    }
    for day, (attempts, next_attempt) in expected.items():
        run(day, django_capture_on_commit_callbacks)
        invoice.refresh_from_db()
        subscription.refresh_from_db()
        assert subscription.status == Subscription.Status.PAST_DUE
        assert (invoice.payment_attempts, invoice.next_payment_attempt) == (attempts, next_attempt)
    assert provider.request_payment.call_count == 3

    run(15, django_capture_on_commit_callbacks)
    invoice.refresh_from_db()
    subscription.refresh_from_db()
    assert subscription.status == Subscription.Status.CANCELED
    assert invoice.status == Invoice.Status.OPEN  # still owed
    assert invoice.next_payment_attempt is None

    run(20, django_capture_on_commit_callbacks)  # nothing more happens
    assert provider.request_payment.call_count == 3


def test_paid_invoices_are_left_alone(invoice, provider, django_capture_on_commit_callbacks):
    invoice.status = Invoice.Status.PAID
    invoice.save()
    run(9, django_capture_on_commit_callbacks)
    provider.request_payment.assert_not_called()
    invoice.subscription.refresh_from_db()
    assert invoice.subscription.status == Subscription.Status.ACTIVE


def test_manual_invoice_without_subscription_is_retried(in_tenant, customer, provider, django_capture_on_commit_callbacks):
    with freeze_time("2026-04-01"):
        invoice = finalize_invoice(
            create_manual_invoice(customer=customer, currency="USD", lines=[{"description": "x", "unit_amount": 500}])
        )
    for day in (9, 11, 13, 15):
        run(day, django_capture_on_commit_callbacks)
    invoice.refresh_from_db()
    assert invoice.payment_attempts == 3
    assert invoice.next_payment_attempt is None


def test_provider_is_not_called_if_transaction_rolls_back(invoice, provider):
    # Without the on_commit callbacks running (as if the transaction failed), no charge is requested.
    process_overdue_invoices(today=date(2026, 4, 9))
    provider.request_payment.assert_not_called()


def test_simulated_provider_logs(invoice, caplog):
    from apps.payments.provider import get_payment_provider

    with caplog.at_level("INFO"):
        get_payment_provider().request_payment(invoice)
    assert invoice.number in caplog.text


def test_celery_task_runs_dunning(invoice):
    with freeze_time("2026-04-09"):
        assert tasks.process_overdue_invoices.apply().get() == 1
