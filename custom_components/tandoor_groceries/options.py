"""The Pantry options as the rest of the integration reads them (PLAN.md 3.2).

Pure: no Home Assistant imports. The options flow (config_flow.py) saves every key each time;
an entry saved before these options existed has none of them, so each has a default here:

- ``count_unit``: the Tandoor unit for counted things, "piece" unless chosen otherwise. A
  shopping line with no unit is compared with Pantry entries in this unit, and its amounts
  show without it ("Pantry has 2", not "2 piece");
- ``default_location``: the Pantry place ``book_in`` uses when given none, a place id or None;
- ``counted_locations``: the places whose entries are taken off the list, place ids; none
  chosen means every place of our household.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from .const import (
    CONF_COUNT_UNIT,
    CONF_COUNTED_LOCATIONS,
    CONF_DEFAULT_LOCATION,
    COUNT_UNIT,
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
