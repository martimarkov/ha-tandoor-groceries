"""The options as the rest of the integration reads them (PLAN.md 3.2, 5.5).

Pure: no Home Assistant imports. The options flow (config_flow.py) saves every key each time;
an entry saved before these options existed has none of them, so each has a default here:

- ``count_unit``: the Tandoor unit for counted things, "piece" unless chosen otherwise. A
  shopping line with no unit is compared with Pantry entries in this unit, and its amounts
  show without it ("Pantry has 2", not "2 piece");
- ``default_location``: the Pantry place ``book_in`` uses when given none, a place id or None;
- ``counted_locations``: the places whose entries are taken off the list, place ids; none
  chosen means every place of our household.

The basket's options, shown only when a gateway is set (``GroceriesOptions``):

- ``mode``: "dry" (Dry run, the default), "trolley" (Fill trolley) or "live" (Book slot). The
  gateway's own cap lowers it further (``effective_mode``);
- ``retailer``: the shop a basket is built for until the retailer select is changed, by the
  gateway's id; "fake" (the gateway's pretend shop) by default, so nothing reaches a real
  supermarket until a shop is chosen;
- ``pack_choice``: "cheapest" (the default) or "least_left_over" (answer 35). A food's own
  choice, saved with ``tandoor_groceries.set_pack_choice``, wins over it.

And the approval's (PLAN.md 5.6):

- ``limit``: what goods plus the delivery charge may come to, in pounds; £120 by default;
- ``low_basket_threshold`` and ``low_basket_charge``: the basket total, in pounds, under which
  delivery costs the low-basket charge (also in pounds) instead of the slot's listed price, which
  holds from the threshold up; £50 and £7.50 by default (Sainsbury's; ``basket/delivery.py``);
- ``approvers``: the Home Assistant users who may approve or cancel a basket, each ``{user_id,
  notify}`` with the name of their phone's notify service (``mobile_app_...``, without the
  ``notify.``) or None; nobody by default, so nobody can approve until the options name them;
- ``approval_expiry``: how many minutes an approval stays valid after the Approve tap; 30.

And one for what is never shopping (PLAN.md 4.22):

- ``skip_foods``: patterns, matched against a food's name and plural (basket/skip.py), for foods
  that are left out of the basket as "skipped" without being searched or priced. ``water``,
  ``water for *`` and ``reserved *water`` by default; an empty list switches skipping off. The
  options form takes one pattern per line (``parse_skip_foods``); the options hold a list.

And two for the AI check of the matches (basket/ai_check.py), made through Home Assistant's AI Task:

- ``ai_entity``: an ``ai_task`` entity, such as ``ai_task.some_model``; None (the default) means
  the check is off. An entity that doesn't exist is kept: the check then says it is unavailable;
- ``ai_timeout``: seconds one check may take, from 10 to 300; 60 by default.

A value that isn't one of these (an older or hand-edited entry) reads as the default.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

from .basket.delivery import DeliveryRule
from .basket.matching import PackChoice
from .const import (
    AI_TASK_DOMAIN,
    CONF_AI_ENTITY,
    CONF_AI_TIMEOUT,
    CONF_APPROVAL_EXPIRY,
    CONF_APPROVERS,
    CONF_COUNT_UNIT,
    CONF_COUNTED_LOCATIONS,
    CONF_DEFAULT_LOCATION,
    CONF_LIMIT,
    CONF_LOW_BASKET_CHARGE,
    CONF_LOW_BASKET_THRESHOLD,
    CONF_MODE,
    CONF_NOTIFY,
    CONF_PACK_CHOICE,
    CONF_RETAILER,
    CONF_SKIP_FOODS,
    CONF_USER,
    COUNT_UNIT,
    DEFAULT_AI_TIMEOUT,
    DEFAULT_APPROVAL_EXPIRY,
    DEFAULT_LIMIT,
    DEFAULT_LOW_BASKET_CHARGE,
    DEFAULT_LOW_BASKET_THRESHOLD,
    DEFAULT_SKIP_FOODS,
    FAKE_RETAILER,
    GATEWAY_MODES,
    MAX_AI_TIMEOUT,
    MAX_APPROVAL_EXPIRY,
    MAX_APPROVERS,
    MAX_LIMIT,
    MAX_LOW_BASKET_CHARGE,
    MAX_LOW_BASKET_THRESHOLD,
    MAX_SKIP_FOODS,
    MAX_SKIP_LENGTH,
    MIN_AI_TIMEOUT,
    MIN_APPROVAL_EXPIRY,
    MIN_LIMIT,
    MIN_LOW_BASKET_CHARGE,
    MIN_LOW_BASKET_THRESHOLD,
    MODES,
)


@dataclass(frozen=True, slots=True)
class PantryOptions:
    """The Pantry options of one config entry, with their defaults filled in."""

    count_unit: str = COUNT_UNIT
    default_location: int | None = None
    counted_locations: frozenset[int] = frozenset()

    @property
    def location_ids(self) -> frozenset[int] | None:
        """The places that count, for ``merge``; None means all of them."""
        return self.counted_locations or None

    @classmethod
    def from_options(cls, options: Mapping[str, Any]) -> PantryOptions:
        """Read a config entry's options."""
        count_unit = " ".join(str(options.get(CONF_COUNT_UNIT) or "").split()) or COUNT_UNIT
        default = options.get(CONF_DEFAULT_LOCATION)
        counted = options.get(CONF_COUNTED_LOCATIONS) or ()
        return cls(
            count_unit=count_unit,
            default_location=int(default) if default not in (None, "") else None,
            counted_locations=frozenset(int(place) for place in counted),
        )


def effective_mode(mode: str, mode_cap: str | None) -> str:
    """The lower of the options' mode and the gateway's cap (an unknown cap counts as dry)."""
    cap = mode_cap if mode_cap in GATEWAY_MODES else "dry"
    return mode if GATEWAY_MODES.index(mode) <= GATEWAY_MODES.index(cap) else cap


@dataclass(frozen=True, slots=True)
class Approver:
    """A Home Assistant user who may approve the basket, and their phone's notify service."""

    user_id: str
    notify: str | None = None
    """The notify service's name without ``notify.``; None for an approver with no phone."""

    def as_dict(self) -> dict[str, str | None]:
        """As the options save it."""
        return {CONF_USER: self.user_id, CONF_NOTIFY: self.notify}


def notify_name(value: Any) -> str | None:
    """A notify service's name without the ``notify.`` in front; None for nothing."""
    text = " ".join(str(value or "").split())
    return text.removeprefix("notify.") or None


def _approvers(value: Any) -> tuple[Approver, ...]:
    """The saved approvers; anything that doesn't fit, or a user named twice, is left out."""
    found: dict[str, Approver] = {}
    for item in value if isinstance(value, list | tuple) else ():
        if not isinstance(item, Mapping):
            continue
        user_id = item.get(CONF_USER)
        if isinstance(user_id, str) and user_id and user_id not in found:
            found[user_id] = Approver(user_id, notify_name(item.get(CONF_NOTIFY)))
    return tuple(found.values())[:MAX_APPROVERS]


def _amount(value: Any, default: Decimal, low: Decimal, high: Decimal) -> Decimal:
    """Pounds to the penny, from ``low`` to ``high``; anything else reads as ``default``."""
    try:
        amount = Decimal(str(value)).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        return default
    return amount if amount.is_finite() and low <= amount <= high else default


def _limit(value: Any) -> Decimal:
    return _amount(value, Decimal(DEFAULT_LIMIT), Decimal(MIN_LIMIT), Decimal(MAX_LIMIT))


def _low_basket_threshold(value: Any) -> Decimal:
    return _amount(
        value,
        Decimal(DEFAULT_LOW_BASKET_THRESHOLD),
        Decimal(MIN_LOW_BASKET_THRESHOLD),
        Decimal(MAX_LOW_BASKET_THRESHOLD),
    )


def _low_basket_charge(value: Any) -> Decimal:
    return _amount(
        value,
        Decimal(str(DEFAULT_LOW_BASKET_CHARGE)),
        Decimal(MIN_LOW_BASKET_CHARGE),
        Decimal(MAX_LOW_BASKET_CHARGE),
    )


def _expiry(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return DEFAULT_APPROVAL_EXPIRY
    minutes = int(value)
    return minutes if MIN_APPROVAL_EXPIRY <= minutes <= MAX_APPROVAL_EXPIRY else (
        DEFAULT_APPROVAL_EXPIRY
    )


_AI_ENTITY = re.compile(rf"{AI_TASK_DOMAIN}\.[a-z0-9_]+")


def _ai_entity(value: Any) -> str | None:
    """The saved AI Task entity id; None (the check is off) for none, or anything that isn't one."""
    if isinstance(value, str):
        text = value.strip().lower()
        if _AI_ENTITY.fullmatch(text):
            return text
    return None


def _ai_timeout(value: Any) -> int:
    """Seconds one AI check may take, from ``MIN_AI_TIMEOUT`` to ``MAX_AI_TIMEOUT``."""
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        return DEFAULT_AI_TIMEOUT
    seconds = int(value)
    return seconds if MIN_AI_TIMEOUT <= seconds <= MAX_AI_TIMEOUT else DEFAULT_AI_TIMEOUT


SKIP_TOO_MANY = "skip_foods_too_many"
SKIP_TOO_LONG = "skip_foods_too_long"
SKIP_NO_TEXT = "skip_foods_no_text"
SKIP_ERRORS = (SKIP_TOO_MANY, SKIP_TOO_LONG, SKIP_NO_TEXT)
"""The keys of the options form's errors for the skip list (strings.json "options" "error")."""


class SkipFoodsError(ValueError):
    """The skip list typed in the options doesn't fit; ``key`` is the form's error."""

    def __init__(self, key: str) -> None:
        super().__init__(key)
        self.key = key


def parse_skip_foods(text: Any) -> list[str]:
    """The patterns typed in the options form, one per line.

    Each is trimmed, with runs of spaces made one; blank lines are ignored, and a pattern
    written twice (in any case) is kept once. An empty text is an empty list: skipping is off.
    Raises ``SkipFoodsError`` for more than ``MAX_SKIP_FOODS`` patterns, one longer than
    ``MAX_SKIP_LENGTH`` characters, or one with no letter or digit in it (``*`` alone would skip
    every food).
    """
    found: dict[str, str] = {}
    for raw in str(text or "").splitlines():
        pattern = " ".join(raw.split())
        if not pattern:
            continue
        if len(pattern) > MAX_SKIP_LENGTH:
            raise SkipFoodsError(SKIP_TOO_LONG)
        if not any(char.isalnum() for char in pattern):
            raise SkipFoodsError(SKIP_NO_TEXT)
        found.setdefault(pattern.casefold(), pattern)
    if len(found) > MAX_SKIP_FOODS:
        raise SkipFoodsError(SKIP_TOO_MANY)
    return list(found.values())


def _skip_foods(value: Any) -> tuple[str, ...]:
    """The saved patterns: a list, read as the form would; anything else is the default."""
    if not isinstance(value, list | tuple):
        return DEFAULT_SKIP_FOODS
    found: dict[str, str] = {}
    for item in value:
        if not isinstance(item, str):
            continue
        pattern = " ".join(item.split())
        if pattern and len(pattern) <= MAX_SKIP_LENGTH and any(c.isalnum() for c in pattern):
            found.setdefault(pattern.casefold(), pattern)
    return tuple(found.values())[:MAX_SKIP_FOODS]


@dataclass(frozen=True, slots=True)
class GroceriesOptions:
    """The basket options of one config entry, with their defaults filled in."""

    mode: str = "dry"
    retailer: str = FAKE_RETAILER
    pack_choice: PackChoice = PackChoice.CHEAPEST
    limit: Decimal = Decimal(DEFAULT_LIMIT)
    approvers: tuple[Approver, ...] = ()
    approval_expiry: int = DEFAULT_APPROVAL_EXPIRY
    """Minutes an approval stays valid, from the Approve tap."""
    low_basket_threshold: Decimal = Decimal(DEFAULT_LOW_BASKET_THRESHOLD)
    """Pounds: a basket under this pays the low-basket charge for delivery (Sainsbury's)."""
    low_basket_charge: Decimal = Decimal(str(DEFAULT_LOW_BASKET_CHARGE))
    """Pounds: delivery for a basket under the threshold, when the slot's price is lower."""
    skip_foods: tuple[str, ...] = DEFAULT_SKIP_FOODS
    """Patterns for the foods that are never shopping (basket/skip.py); empty: skip nothing."""
    ai_entity: str | None = None
    """The ``ai_task`` entity that checks the matches (basket/ai_check.py); None: no check."""
    ai_timeout: int = DEFAULT_AI_TIMEOUT
    """Seconds one AI check may take before it is given up."""

    @property
    def delivery_rule(self) -> DeliveryRule:
        """The two low-basket numbers, as the delivery charge is worked out with them."""
        return DeliveryRule(self.low_basket_threshold, self.low_basket_charge)

    @classmethod
    def from_options(cls, options: Mapping[str, Any]) -> GroceriesOptions:
        """Read a config entry's options."""
        mode = options.get(CONF_MODE)
        retailer = options.get(CONF_RETAILER)
        try:
            pack_choice = PackChoice(options.get(CONF_PACK_CHOICE))
        except ValueError:
            pack_choice = PackChoice.CHEAPEST
        return cls(
            mode=mode if mode in MODES else "dry",
            retailer=retailer if isinstance(retailer, str) and retailer else FAKE_RETAILER,
            pack_choice=pack_choice,
            limit=_limit(options.get(CONF_LIMIT, DEFAULT_LIMIT)),
            approvers=_approvers(options.get(CONF_APPROVERS)),
            approval_expiry=_expiry(options.get(CONF_APPROVAL_EXPIRY)),
            low_basket_threshold=_low_basket_threshold(options.get(CONF_LOW_BASKET_THRESHOLD)),
            low_basket_charge=_low_basket_charge(options.get(CONF_LOW_BASKET_CHARGE)),
            skip_foods=_skip_foods(options.get(CONF_SKIP_FOODS, DEFAULT_SKIP_FOODS)),
            ai_entity=_ai_entity(options.get(CONF_AI_ENTITY)),
            ai_timeout=_ai_timeout(options.get(CONF_AI_TIMEOUT)),
        )

    def as_options(self) -> dict[str, Any]:
        """The options' keys and values, as the options flow saves them."""
        return {
            CONF_MODE: self.mode,
            CONF_RETAILER: self.retailer,
            CONF_PACK_CHOICE: self.pack_choice.value,
            CONF_LIMIT: float(self.limit),
            CONF_APPROVERS: [approver.as_dict() for approver in self.approvers],
            CONF_APPROVAL_EXPIRY: self.approval_expiry,
            CONF_LOW_BASKET_THRESHOLD: float(self.low_basket_threshold),
            CONF_LOW_BASKET_CHARGE: float(self.low_basket_charge),
            CONF_SKIP_FOODS: list(self.skip_foods),
            CONF_AI_ENTITY: self.ai_entity,
            CONF_AI_TIMEOUT: self.ai_timeout,
        }
