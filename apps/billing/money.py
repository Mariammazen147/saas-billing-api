"""Money helpers.

Amounts are stored as integers in *minor units* (piastres for EGP, cents for
USD), so 150.00 EGP is stored as 15000. Integers can't have floating point
rounding errors. When a calculation produces fractions (proration, metered
prices) it is done with Decimal and rounded once, half-up, back to minor units.
"""

from decimal import ROUND_HALF_UP, Decimal

from django.db import models


class Currency(models.TextChoices):
    EGP = "EGP", "Egyptian Pound"
    USD = "USD", "US Dollar"


# Number of decimal places of each currency's minor unit.
MINOR_UNIT_EXPONENT = {Currency.EGP: 2, Currency.USD: 2}


def round_to_minor(value: Decimal) -> int:
    """Round a Decimal amount (already in minor units) to a whole number, half-up."""
    return int(value.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def to_major(amount_minor: int, currency: str) -> Decimal:
    """15000 EGP minor units -> Decimal('150.00')."""
    exponent = MINOR_UNIT_EXPONENT[currency]
    return (Decimal(amount_minor) / (10**exponent)).quantize(Decimal(1).scaleb(-exponent))


def format_money(amount_minor: int, currency: str) -> str:
    """15000, 'EGP' -> 'EGP 150.00'."""
    return f"{currency} {to_major(amount_minor, currency):,}"
