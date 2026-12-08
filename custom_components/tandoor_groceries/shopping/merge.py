"""Tandoor's shopping entries plus the Pantry become lines: one per food, unit and state.

Pure: no Home Assistant imports and no I/O, so it can be tested on its own.

The rules (PLAN.md 3.4 and 3.7):

- Entries are grouped by food, unit and state: unticked entries make an open line, ticked
  entries a done line.
- An entry with no unit counts in the count unit ("piece"): a Pantry entry must have a unit, so
  "3 onions" on the list is "3 piece" in the Pantry.
- On an open line the Pantry is subtracted. What counts: Pantry entries for the same food, in the
  same unit, with an amount above 0, not expired (no date, or today or later), in the chosen
  household and places. ``have`` is their sum and ``buy = max(0, need - have)``.
- Units are never converted, not even g and kg. If the Pantry holds the food only in other units,
  the line is flagged ``check_units`` and nothing is subtracted.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable
from dataclasses import dataclass
from datetime import date

from ..const import COUNT_UNIT
from ..tandoor.models import Food, Meal, PantryEntry, ShoppingEntry, Unit

# Tandoor keeps 4 decimals for amounts; sums are rounded the same way.
_DECIMALS = 4


@dataclass(frozen=True, slots=True)
class ShoppingLine:
    """The entries for one food in one unit, all open or all ticked, with the Pantry taken off."""

    food: Food
    unit: str
    """The unit's name; the count unit for entries without one."""
    is_count_unit: bool
    checked: bool
    """True when all its entries are ticked (a done line)."""
    need: float
    have: float
    buy: float
    check_units: bool
    """The Pantry has this food, but only in other units, so nothing was subtracted."""
    entries: tuple[ShoppingEntry, ...]
    pantry: tuple[PantryEntry, ...] = ()
    """The Pantry entries counted in ``have``."""
    pantry_other_units: tuple[PantryEntry, ...] = ()
    """Pantry entries for this food in other units (only filled on open lines)."""

    @property
    def entry_ids(self) -> tuple[int, ...]:
        """The ids of the Tandoor entries on this line."""
        return tuple(entry.id for entry in self.entries)

    @property
    def meals(self) -> tuple[Meal, ...]:
        """The recipes the entries come from, each once, earliest meal first."""
        unique = {(m.name, m.when): m for e in self.entries if (m := e.meal) is not None}
        return tuple(
            sorted(
                unique.values(),
                key=lambda m: (m.when is None, m.when.timestamp() if m.when else 0.0, m.name),
            )
        )

    @property
    def recipe_names(self) -> tuple[str, ...]:
        """The recipe names, each once, earliest meal first."""
        return tuple(dict.fromkeys(meal.name for meal in self.meals))


def unit_key(unit: Unit | str | None, count_unit: str = COUNT_UNIT) -> str:
    """Return the name a unit is compared by; no unit is the count unit.

    Unit names are unique within a Tandoor space, so the name identifies the unit.
    """
    if unit is None:
        name = count_unit
    elif isinstance(unit, Unit):
        name = unit.name
    else:
        name = unit
    return name.strip().casefold()


def merge(
    entries: Iterable[ShoppingEntry],
    pantry: Iterable[PantryEntry] = (),
    *,
    today: date,
    count_unit: str = COUNT_UNIT,
    household_id: int | None = None,
    location_ids: Collection[int] | None = None,
) -> list[ShoppingLine]:
    """Return the shopping lines, sorted by food name, then open before done, then unit.

    ``household_id`` and ``location_ids`` choose which Pantry places count; None means all.
    """
    count_key = unit_key(None, count_unit)

    stock: dict[int, dict[str, list[PantryEntry]]] = {}
    for item in pantry:
        if item.food is None or item.amount <= 0:
            continue
        if item.expires is not None and item.expires < today:
            continue
        if household_id is not None and item.location.household_id != household_id:
            continue
        if location_ids is not None and item.location.id not in location_ids:
            continue
        key = unit_key(item.unit, count_unit)
        stock.setdefault(item.food.id, {}).setdefault(key, []).append(item)

    groups: dict[tuple[int, str, bool], list[ShoppingEntry]] = {}
    for entry in entries:
        key = (entry.food.id, unit_key(entry.unit, count_unit), entry.checked)
        groups.setdefault(key, []).append(entry)

    lines = []
    for (food_id, key, checked), group in groups.items():
        need = round(sum(entry.amount for entry in group), _DECIMALS)
        unit_name = next((e.unit.name for e in group if e.unit is not None), count_unit)
        line = ShoppingLine(
            food=group[0].food,
            unit=unit_name,
            is_count_unit=key == count_key,
            checked=checked,
            need=need,
            have=0.0,
            buy=0.0 if checked else need,
            check_units=False,
            entries=tuple(group),
        )
        if not checked:
            line = _take_off_pantry(line, key, stock.get(food_id, {}))
        lines.append(line)

    lines.sort(
        key=lambda line: (
            line.food.name.casefold(),
            line.food.id,
            line.checked,
            not line.is_count_unit,
            line.unit.casefold(),
        )
    )
    return lines


def _take_off_pantry(
    line: ShoppingLine, key: str, stock: dict[str, list[PantryEntry]]
) -> ShoppingLine:
    same = stock.get(key, [])
    others = [item for other, items in stock.items() if other != key for item in items]
    have = round(sum(item.amount for item in same), _DECIMALS)
    return ShoppingLine(
        food=line.food,
        unit=line.unit,
        is_count_unit=line.is_count_unit,
        checked=line.checked,
        need=line.need,
        have=have,
        buy=round(max(0.0, line.need - have), _DECIMALS),
        check_units=not same and bool(others),
        entries=line.entries,
        pantry=tuple(same),
        pantry_other_units=tuple(others),
    )


def by_food(lines: Iterable[ShoppingLine]) -> dict[tuple[int, bool], list[ShoppingLine]]:
    """Group lines per food and state: {(food id, checked): [its lines, one per unit]}.

    This is the shape of the to-do list: one open and one done item per food.
    """
    grouped: dict[tuple[int, bool], list[ShoppingLine]] = {}
    for line in lines:
        grouped.setdefault((line.food.id, line.checked), []).append(line)
    return grouped

