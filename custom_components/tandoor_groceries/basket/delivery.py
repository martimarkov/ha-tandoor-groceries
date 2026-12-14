"""The delivery charge that counts against the spending limit (PLAN.md 4.20).

Pure: no Home Assistant imports. ``delivery_charge`` is the one place the charge is worked out;
the basket (builder.py), Approve and the dry run (runner.py), the notification and the card's
event all take it from there.

A supermarket's slot list shows a price for each slot, and for some shops that price holds only
for a basket over a threshold: Sainsbury's lists £4 to £6 a slot, for a basket of £50 or more
(after promotions), and charges £7.50 for any slot below that. The rule, for the shops in
``LOW_BASKET_RETAILERS`` only:

- goods at or over the threshold: the slot's listed price;
- goods under it: the low-basket charge, or the listed price when that is higher (never less
  than the listed price).

Every other shop, and the gateway's fake shop, counts the slot's listed price as it is. A basket
with no slot has no delivery charge (None); a slot with no price has none known (None), which
refuses Approve.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Final, Literal

from ..const import (
    DEFAULT_LOW_BASKET_CHARGE,
    DEFAULT_LOW_BASKET_THRESHOLD,
    LOW_BASKET_RETAILERS,
)

LOW_BASKET: Final = "low_basket"
"""The note on a charge that is the low-basket charge, not the slot's listed price."""


@dataclass(frozen=True, slots=True)
class DeliveryRule:
    """The low-basket threshold and charge, in pounds (the options ``low_basket_threshold`` and
    ``low_basket_charge``)."""

    threshold: Decimal = Decimal(DEFAULT_LOW_BASKET_THRESHOLD)
    low_charge: Decimal = Decimal(str(DEFAULT_LOW_BASKET_CHARGE)).quantize(Decimal("0.01"))


@dataclass(frozen=True, slots=True)
class DeliveryCharge:
    """What delivery counts as for a basket, and why."""

    counted: Decimal | None
    """The charge held against the spending limit; None for no slot, or a slot with no price."""
    listed: Decimal | None
    """The slot's own price in the slot list."""
    note: Literal["low_basket"] | None = None
    """``low_basket`` when ``counted`` is the low-basket charge, above ``listed``; else None."""


def delivery_charge(
    rule: DeliveryRule | None, retailer: str, goods: Decimal, listed: Decimal | None
) -> DeliveryCharge:
    """The delivery charge for ``goods`` at ``retailer`` in a slot listed at ``listed``.

    ``rule`` None counts the listed price as it is, as before the rule existed.
    """
    if (
        rule is None
        or listed is None
        or retailer not in LOW_BASKET_RETAILERS
        or goods >= rule.threshold
        or rule.low_charge <= listed
    ):
        return DeliveryCharge(listed, listed)
    return DeliveryCharge(rule.low_charge, listed, LOW_BASKET)
