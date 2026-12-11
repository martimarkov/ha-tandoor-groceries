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

A value that isn't one of these (an older or hand-edited entry) reads as the default.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from .basket.matching import PackChoice
from .const import (
    CONF_COUNT_UNIT,
    CONF_COUNTED_LOCATIONS,
    CONF_DEFAULT_LOCATION,
    CONF_MODE,
    CONF_PACK_CHOICE,
    CONF_RETAILER,
    COUNT_UNIT,
    FAKE_RETAILER,
    GATEWAY_MODES,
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
class GroceriesOptions:
    """The basket options of one config entry, with their defaults filled in."""

    mode: str = "dry"
    retailer: str = FAKE_RETAILER
    pack_choice: PackChoice = PackChoice.CHEAPEST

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
        )

    def as_options(self) -> dict[str, str]:
        """The options' keys and values, as the options flow saves them."""
        return {
            CONF_MODE: self.mode,
            CONF_RETAILER: self.retailer,
            CONF_PACK_CHOICE: self.pack_choice.value,
        }
