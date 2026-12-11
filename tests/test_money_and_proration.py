from datetime import date
from decimal import Decimal

import pytest

from apps.billing.money import format_money, round_to_minor, to_major
from apps.billing.proration import calculate_proration


def test_to_major_and_format():
    assert to_major(15000, "EGP") == Decimal("150.00")
    assert to_major(5, "USD") == Decimal("0.05")
    assert format_money(123456789, "USD") == "USD 1,234,567.89"


def test_round_half_up():
    assert round_to_minor(Decimal("2.5")) == 3  # not banker's rounding (which gives 2)
    assert round_to_minor(Decimal("2.4999")) == 2
    assert round_to_minor(Decimal("-2.5")) == -3


def test_upgrade_proration_example_from_docs():
    p = calculate_proration(
        old_amount=30000,
        new_amount=60000,
        period_start=date(2026, 4, 1),
        period_end=date(2026, 5, 1),  # 30 days
        change_date=date(2026, 4, 11),  # 20 days left
    )
    assert (p.credit, p.charge, p.net) == (20000, 40000, 20000)
    assert (p.remaining_days, p.period_days) == (20, 30)


def test_downgrade_proration_is_negative():
    p = calculate_proration(
        old_amount=60000,
        new_amount=30000,
        period_start=date(2026, 4, 1),
        period_end=date(2026, 5, 1),
        change_date=date(2026, 4, 11),
    )
    assert p.net == -20000


def test_proration_rounds_each_part_half_up():
    # 1000 * 1/3 = 333.33 -> 333 ; 2000 * 1/3 = 666.67 -> 667
    p = calculate_proration(
        old_amount=1000, new_amount=2000, period_start=date(2026, 1, 1), period_end=date(2026, 1, 4),
        change_date=date(2026, 1, 3),
    )
    assert (p.credit, p.charge, p.net) == (333, 667, 334)


def test_change_on_first_day_prorates_full_period():
    p = calculate_proration(
        old_amount=30000, new_amount=60000, period_start=date(2026, 4, 1), period_end=date(2026, 5, 1),
        change_date=date(2026, 4, 1),
    )
    assert p.net == 30000


@pytest.mark.parametrize("change_date", [date(2026, 3, 31), date(2026, 5, 1)])
def test_change_date_must_be_inside_period(change_date):
    with pytest.raises(ValueError):
        calculate_proration(
            old_amount=1, new_amount=2, period_start=date(2026, 4, 1), period_end=date(2026, 5, 1),
            change_date=change_date,
        )

