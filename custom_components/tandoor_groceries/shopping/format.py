"""Text for the shopping list's to-do items: summary, description, and reading typed items.

Adapted from ``shopping_format.py`` in FragForward's ha-tandoor
(https://github.com/FragForward/ha-tandoor), used under the MIT License:

    Copyright (c) 2026 Alexander Melhorn (FragForward)

The full notice is in this repository's LICENSES/FragForward-ha-tandoor.txt. Changed here: the
summary format is ours (food first, then the amount still to buy), descriptions come from merged
lines, and typed items only recognise units that exist in Tandoor.

Pure functions without Home Assistant imports. One to-do item shows one food (PLAN.md 3.4):

    Onion — 3                    the Pantry has none
    Onion — buy 2 of 3           the Pantry covers part
    Onion — have enough          the Pantry covers all
    Flour — check units          the Pantry has it only in other units
    Flour — 500 g + 1 cup        several units
    Salt                         no amount

    For: Chilli con carne (Mon), Dal (Wed) · Pantry: 1 in Larder, use by 12 Dec
    Need 200 g · Pantry has 1 pack
    Need 200 g · Pantry has 2        Pantry amounts in the count unit show as a bare number
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from datetime import tzinfo

from ..const import COUNT_UNIT
from ..tandoor.models import Meal, PantryEntry
from .merge import ShoppingLine, unit_key

SEPARATOR = " — "
DESCRIPTION_SEPARATOR = " · "

_DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")

_NUMBER = r"\d+(?:[.,]\d+)?"
# "2 milk", "500 g flour", "500g flour"
_AMOUNT_FIRST_RE = re.compile(rf"^({_NUMBER})(\s*)(.*)$")
# "Flour — 2 kg", "Onion – 3" (an em or en dash; a hyphen belongs to names like "self-raising")
_AMOUNT_LAST_RE = re.compile(rf"^(.+?)\s*[—–]\s*({_NUMBER})\s*(.*)$")


def _number(text: str) -> float:
    return float(text.replace(",", "."))


def format_number(amount: float) -> str:
    """Return an amount with at most 2 decimals and no trailing zeros: '2', '1.5', '1.33'."""
    return f"{amount:.2f}".rstrip("0").rstrip(".")


def format_amount_unit(amount: float, unit: str | None) -> str | None:
    """Return 'amount unit' ('2 kg', '3'), or None when both are empty."""
    parts: list[str] = []
    if amount:
        parts.append(format_number(amount))
    if unit:
        parts.append(unit)
    return " ".join(parts) or None


def _shown_unit(line: ShoppingLine) -> str | None:
    """The count unit isn't shown: '3', not '3 piece'."""
    return None if line.is_count_unit else line.unit


def _line_amount(line: ShoppingLine, *, alone: bool) -> str | None:
    """The summary part for one unit of a food; ``alone`` when the food has only this unit."""
    if not line.need:
        return None  # typed with no amount: the food name alone
    unit = _shown_unit(line)
    need = format_amount_unit(line.need, unit)
    if line.checked or (not line.check_units and line.have <= 0):
        return need
    if line.check_units:
        return "check units" if alone else f"{need} (check units)"
    if line.buy <= 0:
        return "have enough" if alone else f"{need} (have enough)"
    return f"buy {format_amount_unit(line.buy, unit)} of {need}"


def format_summary(lines: Sequence[ShoppingLine]) -> str:
    """Return the to-do summary for one food's lines (one per unit, all open or all done)."""
    if not lines:
        raise ValueError("format_summary needs at least one line")
    alone = len(lines) == 1
    parts = [part for line in lines if (part := _line_amount(line, alone=alone))]
    name = lines[0].food.name
    return f"{name}{SEPARATOR}{' + '.join(parts)}" if parts else name


def _day(meal: Meal, tz: tzinfo | None) -> str | None:
    if meal.when is None:
        return None
    when = meal.when.astimezone(tz) if tz is not None else meal.when
    return _DAYS[when.weekday()]


def _pantry_unit(item: PantryEntry, count_unit_key: str) -> str | None:
    """The unit shown for a Pantry amount: none for the count unit ("2", not "2 piece")."""
    if item.unit is None or unit_key(item.unit) == count_unit_key:
        return None
    return item.unit.name


def _pantry_entry(item: PantryEntry, count_unit_key: str) -> str:
    unit = _pantry_unit(item, count_unit_key)
    text = f"{format_amount_unit(item.amount, unit) or '0'} in {item.location.name}"
    if item.expires is not None:
        text += f", use by {item.expires.day} {_MONTHS[item.expires.month - 1]}"
    return text


def _pantry_totals(items: Iterable[PantryEntry], count_unit_key: str) -> str:
    """'1 jar', '1 kg + 400 ml', '2': the Pantry's amounts added up per unit."""
    totals: dict[str | None, float] = {}
    for item in items:
        name = _pantry_unit(item, count_unit_key)
        totals[name] = totals.get(name, 0.0) + item.amount
    return " + ".join(format_amount_unit(amount, unit) or "0" for unit, amount in totals.items())


def format_description(
    lines: Sequence[ShoppingLine], *, tz: tzinfo | None = None, count_unit: str = COUNT_UNIT
) -> str | None:
    """Return the to-do description for one food's lines, or None when there's nothing to say.

    ``tz`` is the time zone for meal days; without it the meal's own (Tandoor's UTC) is used.
    ``count_unit`` is the unit whose Pantry amounts show as bare numbers.
    """
    count_key = unit_key(count_unit)
    parts: list[str] = []

    meals: dict[tuple[str, object], Meal] = {}
    for line in lines:
        for meal in line.meals:
            meals.setdefault((meal.name, meal.when), meal)
    if meals:
        ordered = sorted(
            meals.values(), key=lambda m: (m.when is None, m.when.timestamp() if m.when else 0.0)
        )
        recipes = [f"{m.name} ({day})" if (day := _day(m, tz)) else m.name for m in ordered]
        parts.append("For: " + ", ".join(recipes))

    for line in lines:
        if line.checked:
            continue
        if line.check_units:
            need = format_amount_unit(line.need, _shown_unit(line))
            has = f"Pantry has {_pantry_totals(line.pantry_other_units, count_key)}"
            parts.append(f"Need {need}{DESCRIPTION_SEPARATOR}{has}" if need else has)
        elif line.pantry:
            parts.append(
                "Pantry: " + "; ".join(_pantry_entry(p, count_key) for p in line.pantry)
            )

    return DESCRIPTION_SEPARATOR.join(parts) or None


def parse_item(text: str | None, units: Iterable[str] = ()) -> tuple[str, float, str | None]:
    """Read a typed item into (food, amount, unit); amount 0 when none is given.

    '2 milk' → ('milk', 2, None); '500 g flour' → ('flour', 500, 'g'); 'Flour — 2 kg' →
    ('Flour', 2, 'kg'); 'milk' → ('milk', 0, None). A unit is only recognised if it is in
    ``units`` (Tandoor's unit names); otherwise all the text after the amount is the food.
    """
    text = " ".join((text or "").split())
    known = {name.casefold(): name for name in units}

    if match := _AMOUNT_LAST_RE.match(text):
        food, amount, rest = match.group(1), _number(match.group(2)), match.group(3)
        if not rest:
            return food, amount, None
        if unit := known.get(rest.casefold()):
            return food, amount, unit

    if (match := _AMOUNT_FIRST_RE.match(text)) and match.group(3):
        amount, space, rest = _number(match.group(1)), match.group(2), match.group(3)
        first, _, remainder = rest.partition(" ")
        if remainder and (unit := known.get(first.casefold())):
            return remainder, amount, unit
        if space:
            return rest, amount, None

    return text, 0.0, None
