"""Client for the payment provider.

In production this would call e.g. Stripe's "pay invoice" API, which charges
the customer's saved card. The result is not returned here: the provider
reports it later by calling our webhook (apps/payments/views.py). This
project has no real provider, so the client only logs the request. Swapping
in a real one only means implementing `request_payment`.
"""

import logging

logger = logging.getLogger(__name__)


class SimulatedPaymentProvider:
    def request_payment(self, invoice) -> None:
        logger.info(
            "Payment requested for invoice %s (%s %s, attempt %s)",
            invoice.number,
            invoice.total,
            invoice.currency,
            invoice.payment_attempts,
        )


def get_payment_provider() -> SimulatedPaymentProvider:
    return SimulatedPaymentProvider()
