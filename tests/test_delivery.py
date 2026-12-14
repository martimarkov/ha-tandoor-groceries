"""The delivery charge that counts against the spending limit (PLAN.md 4.20)."""

from __future__ import annotations

from decimal import Decimal

import pytest

from custom_components.tandoor_groceries.basket.delivery import (
    LOW_BASKET,
    DeliveryCharge,
    DeliveryRule,
    delivery_charge,
)

RULE = DeliveryRule(Decimal(50), Decimal("7.50"))


def money(text: str | None) -> Decimal | None:
    return Decimal(text) if text is not None else None


def test_the_default_rule_is_fifty_pounds_and_seven_fifty() -> None:
    assert DeliveryRule() == RULE


@pytest.mark.parametrize(
    ("goods", "listed", "counted", "note"),
    [
        # Under the threshold, the low-basket charge replaces a cheaper slot.
        ("49.99", "4.00", "7.50", LOW_BASKET),
        ("0.00", "6.00", "7.50", LOW_BASKET),
        ("34.00", "4.00", "7.50", LOW_BASKET),
        # At and over the threshold, the slot's own price.
        ("50.00", "4.00", "4.00", None),
        ("50.01", "6.00", "6.00", None),
        ("120.00", "4.00", "4.00", None),
        # A listed price above the low-basket charge is kept, never reduced.
        ("20.00", "9.00", "9.00", None),
        # A listed price equal to the charge is not a low-basket case: nothing to say.
        ("20.00", "7.50", "7.50", None),
    ],
)
def test_sainsburys_counts_the_low_basket_charge_under_the_threshold(
    goods: str, listed: str, counted: str, note: str | None
) -> None:
    charge = delivery_charge(RULE, "sainsburys", Decimal(goods), Decimal(listed))

    assert charge == DeliveryCharge(Decimal(counted), Decimal(listed), note)


@pytest.mark.parametrize("retailer", ["fake", "tesco", "ocado", ""])
def test_other_shops_count_the_slots_listed_price(retailer: str) -> None:
    charge = delivery_charge(RULE, retailer, Decimal("10"), Decimal("1.50"))

    assert charge == DeliveryCharge(Decimal("1.50"), Decimal("1.50"), None)


def test_no_slot_and_no_price_have_no_charge() -> None:
    assert delivery_charge(RULE, "sainsburys", Decimal(10), None) == DeliveryCharge(None, None)


def test_without_a_rule_the_listed_price_counts() -> None:
    charge = delivery_charge(None, "sainsburys", Decimal(10), Decimal(4))

    assert charge == DeliveryCharge(Decimal(4), Decimal(4), None)


def test_the_rule_follows_its_numbers() -> None:
    rule = DeliveryRule(Decimal(30), Decimal("5.95"))

    under = delivery_charge(rule, "sainsburys", Decimal("29.99"), Decimal(4))
    at = delivery_charge(rule, "sainsburys", Decimal(30), Decimal(4))

    assert (under.counted, at.counted) == (Decimal("5.95"), Decimal(4))


@pytest.mark.parametrize(
    "rule", [DeliveryRule(Decimal(0), Decimal(5)), DeliveryRule(Decimal(50), Decimal(0))]
)
def test_a_zero_threshold_or_a_zero_charge_switches_the_rule_off(rule: DeliveryRule) -> None:
    charge = delivery_charge(rule, "sainsburys", Decimal(1), Decimal(4))

    assert charge == DeliveryCharge(Decimal(4), Decimal(4), None)
