"""Merged lines become to-do items: one per food and state (PLAN.md 3.4).

Pure: no Home Assistant imports. ``merge`` gives one line per food, unit and state; here a food's
lines in one state become one item, its units joined in the summary ("Flour — 500 g + 1 cup").

Item ids are stable and depend only on the food and the state:

- ``food-<food id>``: the food's unticked entries (an open item);
- ``food-<food id>-done``: its ticked entries (a completed item).

So a food can have both at once, the ids never collide, and they survive a rename of the food in
Tandoor, new entries, or a change of unit. Ticking all of a food's entries moves it from the
first id to the second.

Each item keeps the entries it shows, with their ``updated_at`` (the snapshot): writing back
(milestone A3) acts on exactly those entries and no others.

``current_items`` builds the items from what the coordinators last read and the entry's Pantry
options (options.py). The to-do list shows them, and the writer and the actions act on them, so
both always see the same items.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, tzinfo
from typing import TYPE_CHECKING, Any

from ..const import COUNT_UNIT
from ..options import PantryOptions
from ..tandoor.models import Food, ShoppingEntry
from .format import format_description, format_summary
from .merge import ShoppingLine, by_food, merge

if TYPE_CHECKING:
    from ..coordinator import TandoorData


def item_uid(food_id: int, checked: bool) -> str:
    """Return the to-do item id for a food's open (``checked`` False) or ticked entries."""
    return f"food-{food_id}-done" if checked else f"food-{food_id}"


@dataclass(frozen=True, slots=True)
class FoodItem:
    """One to-do item: one food's entries in one state, in one or more units."""

    uid: str
    food: Food
    checked: bool
    summary: str
    description: str | None
    lines: tuple[ShoppingLine, ...]
    """The merged lines, one per unit."""

    @property
    def entries(self) -> tuple[ShoppingEntry, ...]:
        """The Tandoor entries this item shows."""
        return tuple(entry for line in self.lines for entry in line.entries)

    @property
    def snapshot(self) -> tuple[tuple[int, datetime | None], ...]:
        """(entry id, updated_at) for each entry shown, by id: what a write may act on."""
        return tuple(sorted((entry.id, entry.updated_at) for entry in self.entries))

    @property
    def completed(self) -> datetime | None:
        """When the last of a ticked item's entries was ticked; None for an open item."""
        if not self.checked:
            return None
        times = [entry.completed_at for entry in self.entries if entry.completed_at]
        return max(times, default=None)


def food_items(
    lines: Iterable[ShoppingLine], *, tz: tzinfo | None = None, count_unit: str = COUNT_UNIT
) -> list[FoodItem]:
    """Return one item per food and state, in ``merge``'s order (by food name, open first).

    ``tz`` is the time zone for the meal days in descriptions; ``count_unit`` is the unit whose
    amounts show as bare numbers.
    """
    items = []
    for (food_id, checked), food_lines in by_food(lines).items():
        items.append(
            FoodItem(
                uid=item_uid(food_id, checked),
                food=food_lines[0].food,
                checked=checked,
                summary=format_summary(food_lines),
                description=format_description(food_lines, tz=tz, count_unit=count_unit),
                lines=tuple(food_lines),
            )
        )
    return items


def current_items(
    data: TandoorData, options: Mapping[str, Any], *, today: date, tz: tzinfo | None = None
) -> list[FoodItem]:
    """The items as the to-do list shows them now: the last reads, merged under the options.

    The Pantry counts with the options' count unit and only in the places chosen there (all of
    our household's when none are). ``today`` decides which Pantry entries have expired.
    """
    settings = PantryOptions.from_options(options)
    shopping = data.shopping.data
    pantry = data.pantry.data
    lines = merge(
        shopping.entries if shopping else (),
        pantry.entries if pantry else (),
        today=today,
        count_unit=settings.count_unit,
        household_id=pantry.household_id if pantry else None,
        location_ids=settings.location_ids,
    )
    return food_items(lines, tz=tz, count_unit=settings.count_unit)
