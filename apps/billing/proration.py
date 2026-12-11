"""Proration: what a customer owes when they switch plans mid-period.

Formula (day-based, the same idea Stripe uses):

    remaining_days = period_end - change_date
    period_days    = period_end - period_start

    credit = old_price * remaining_days / period_days   (unused time on the old plan)
    charge = new_price * remaining_days / period_days   (remaining time on the new plan)
    net    = charge - credit

Each part is calculated with Decimal and rounded half-up to minor units.
net > 0 (upgrade): the customer is invoiced `net` immediately.
net < 0 (downgrade): `-net` is kept as credit on the subscription and used up
by the next invoices. No money is refunded.

Example: 30-day period, change after 10 days, 300 EGP -> 600 EGP plan:
credit = 300 * 20/30 = 200, charge = 600 * 20/30 = 400, net = +200 EGP.
"""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from .money import round_to_minor


@dataclass(frozen=True)
class Proration:
    credit: int  # minor units, positive number
    charge: int  # minor units
    remaining_days: int
    period_days: int

    @property
    def net(self) -> int:
        return self.charge - self.credit


def calculate_proration(
    *, old_amount: int, new_amount: int, period_start: date, period_end: date, change_date: date
) -> Proration:
    if not period_start <= change_date < period_end:
        raise ValueError("change_date must be inside the current period.")

    period_days = (period_end - period_start).days
    remaining_days = (period_end - change_date).days
    credit = round_to_minor(Decimal(old_amount * remaining_days) / period_days)
    charge = round_to_minor(Decimal(new_amount * remaining_days) / period_days)
    return Proration(credit=credit, charge=charge, remaining_days=remaining_days, period_days=period_days)
