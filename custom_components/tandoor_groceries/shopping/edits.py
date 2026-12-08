"""What a change on the to-do list sends to Tandoor (PLAN.md 3.5). Planning only: no I/O.

Pure: no Home Assistant imports and no HTTP. Each function turns a to-do item (``FoodItem``) and
the change asked for into a list of operations; writer.py sends them and handles conflicts.

- **Add** ("2 milk", "500 g flour", "Flour — 2 kg", "milk"): one ``Create``. A unit counts only if
  Tandoor already has it; otherwise all the text is the food name (``parse_item``).
- **Tick** an open item: one ``Bulk`` that ticks the entries it shows. **Untick** a done item:
  one ``Bulk`` that unticks its entries.
- **Rename** (the name before " — " changed): a ``Patch`` moving each entry shown to the food
  with the new name, which Tandoor finds or creates. Recipes keep the old food. Only open items;
  a change of letter case only (or to the food's plural) is no change.
- **Change the amount** (the part after " — " changed; the number is the new total need): only
  open items in a single unit. An increase goes on the newest typed-in ("manual") entry, which is
  created if there is none. A decrease comes off manual entries first (newest first), then recipe
  entries, latest meal first (meal date descending, then id descending; a recipe entry with no
  meal date counts as the latest). An entry that reaches 0 is deleted, the others are patched.
- **Delete** (and "Clear completed"): a ``Delete`` for every entry each item shows.

Reading a changed summary: it is split at the first " — " (or " – "). The name part is compared
with the food's name, the amount part with the item's current amount text. Text such as
"buy 2 of 3" or "have enough" left as it was means no amount change, and removing the amount
part altogether means a rename only. Only one thing may change at a time: name and amount
together, or the status together with the text, are refused.

Every ``Patch`` carries the entry's current ``checked``, and no operation ever names a food by id.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from enum import StrEnum

from ..tandoor.models import ShoppingEntry
from .format import SEPARATOR, parse_item
from .items import FoodItem
from .merge import ShoppingLine, unit_key

# Tandoor shows amounts with 4 decimals; anything smaller is rounding noise.
_DECIMALS = 4
_EPSILON = 0.5 * 10**-_DECIMALS

# "Onion — 3", "Onion – 3", "Onion—3": the name, then the amount part (a hyphen belongs to names
# such as "self-raising flour", so only an em or en dash splits).
_SPLIT_RE = re.compile(r"^(.*?)\s*[—–]\s*(.*)$")
# The amount part of a summary: a number and an optional unit, "3", "500 g", "1,5 kg".
_AMOUNT_RE = re.compile(r"^(\d+(?:[.,]\d+)?)\s*(.*)$")

# Why an edit was refused: the translation keys of the errors Home Assistant shows.
ONE_CHANGE_AT_A_TIME = "one_change_at_a_time"
MIXED_UNITS = "mixed_units"
UNTICK_FIRST = "untick_first"
EMPTY_ITEM = "empty_item"
BAD_AMOUNT = "bad_amount"


class EditRefused(Exception):
    """The change can't be made from Home Assistant; ``key`` is the error's translation key."""

    def __init__(self, key: str) -> None:
        """Remember the translation key."""
        super().__init__(key)
        self.key = key


# -- operations ---------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Create:
    """Add an unticked entry; Tandoor finds the food and unit by name (or creates the food)."""

    food_name: str
    amount: float
    unit_name: str | None


@dataclass(frozen=True, slots=True)
class Patch:
    """Change one entry's amount, or move it to the food with ``food_name``.

    ``checked`` is the entry's current value, sent with every PATCH.
    """

    entry_id: int
    checked: bool
    amount: float | None = None
    food_name: str | None = None


@dataclass(frozen=True, slots=True)
class Bulk:
    """Tick (``checked`` True) or untick these entries in one request."""

    entry_ids: tuple[int, ...]
    checked: bool


@dataclass(frozen=True, slots=True)
class Delete:
    """Delete one entry."""

    entry_id: int


type Operation = Create | Patch | Bulk | Delete


class Change(StrEnum):
    """What kind of edit a plan makes."""

    NONE = "none"
    ADD = "add"
    TICK = "tick"
    UNTICK = "untick"
    RENAME = "rename"
    AMOUNT = "amount"
    DELETE = "delete"


@dataclass(frozen=True, slots=True)
class EditPlan:
    """The operations for one edit, in the order they are sent."""

    change: Change
    operations: tuple[Operation, ...] = ()

    @property
    def rereads(self) -> bool:
        """Whether the item's entries must be read again first (PLAN.md 3.5, rule 3).

        Renames and amount changes build on the amounts and foods shown, so a change made in
        Tandoor meanwhile must stop them. Ticks, unticks and deletes don't: doing them twice
        changes nothing.
        """
        return self.change in (Change.RENAME, Change.AMOUNT)


NO_CHANGE = EditPlan(Change.NONE)


# -- add ----------------------------------------------------------------------------------------


def plan_add(text: str, units: Iterable[str] = ()) -> EditPlan:
    """Plan adding a typed item; ``units`` are the names of Tandoor's units."""
    food, amount, unit = parse_item(text, units)
    food = _clean(food)
    if not food:
        raise EditRefused(EMPTY_ITEM)
    return EditPlan(Change.ADD, (Create(food, round(amount, _DECIMALS), unit),))


# -- update: tick, untick, rename, amount -------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _NewAmount:
    number: float
    unit: str | None


def plan_update(item: FoodItem, summary: str | None, completed: bool) -> EditPlan:
    """Plan the change from ``item`` as shown to ``summary`` and status ``completed``."""
    new_name, new_amount = _read_summary(item, summary)
    status_changed = completed != item.checked

    if sum((status_changed, new_name is not None, new_amount is not None)) > 1:
        raise EditRefused(ONE_CHANGE_AT_A_TIME)

    if status_changed:
        ids = tuple(entry_id for entry_id, _ in item.snapshot)
        return EditPlan(Change.TICK if completed else Change.UNTICK, (Bulk(ids, completed),))

    if new_name is not None:
        if item.checked:
            raise EditRefused(UNTICK_FIRST)
        return EditPlan(
            Change.RENAME,
            tuple(
                Patch(entry.id, checked=entry.checked, food_name=new_name)
                for entry in _by_id(item.entries)
            ),
        )

    if new_amount is not None:
        if item.checked:
            raise EditRefused(UNTICK_FIRST)
        return _plan_amount(item, new_amount)

    return NO_CHANGE


def _read_summary(item: FoodItem, summary: str | None) -> tuple[str | None, _NewAmount | None]:
    """Return (new food name or None, new amount or None); None means unchanged."""
    if summary is None:
        return None, None
    text = _clean(summary)
    if text.casefold() == _clean(item.summary).casefold():
        return None, None

    name = item.food.name
    current_amount = _current_amount_text(item)
    # The name kept as it was (it may itself contain a dash): the rest is the amount part.
    if text.casefold().startswith(_clean(name).casefold()):
        rest = text[len(_clean(name)) :]
        if not rest:
            name_part, amount_part = name, None
        elif match := re.match(r"^\s*[—–]\s*(.*)$", rest):
            name_part, amount_part = name, match.group(1)
        else:
            name_part, amount_part = _split(text)
    else:
        name_part, amount_part = _split(text)

    if not name_part:
        raise EditRefused(EMPTY_ITEM)
    new_name = None if _same_name(name_part, item) else name_part

    if amount_part is None or (
        current_amount is not None and amount_part.casefold() == current_amount.casefold()
    ):
        return new_name, None
    match = _AMOUNT_RE.match(amount_part)
    if not match:
        raise EditRefused(BAD_AMOUNT)
    number = float(match.group(1).replace(",", "."))
    return new_name, _NewAmount(number, match.group(2) or None)


def _plan_amount(item: FoodItem, new: _NewAmount) -> EditPlan:
    if len(item.lines) != 1:
        raise EditRefused(MIXED_UNITS)
    line = item.lines[0]
    if new.unit is not None and not _same_unit(new.unit, line):
        raise EditRefused(MIXED_UNITS)

    new_total = round(new.number, _DECIMALS)
    diff = round(new_total - line.need, _DECIMALS)
    if abs(diff) < _EPSILON:
        return NO_CHANGE

    manual = sorted((e for e in line.entries if e.is_manual), key=lambda e: e.id, reverse=True)
    if diff > 0:
        if manual:
            newest = manual[0]
            amount = round(newest.amount + diff, _DECIMALS)
            return EditPlan(Change.AMOUNT, (Patch(newest.id, checked=newest.checked, amount=amount),))
        unit = next((entry.unit.name for entry in line.entries if entry.unit), None)
        return EditPlan(Change.AMOUNT, (Create(item.food.name, diff, unit),))

    recipe = sorted(
        (e for e in line.entries if not e.is_manual), key=_latest_meal_first, reverse=True
    )
    take = -diff
    operations: list[Operation] = []
    for entry in (*manual, *recipe):
        if entry.amount < _EPSILON:
            # Typed with no amount: there is nothing to take off. Gone only when all of it goes.
            if new_total < _EPSILON:
                operations.append(Delete(entry.id))
            continue
        if take < _EPSILON:
            break
        if entry.amount <= take + _EPSILON:
            operations.append(Delete(entry.id))
            take = round(take - entry.amount, _DECIMALS)
        else:
            amount = round(entry.amount - take, _DECIMALS)
            operations.append(Patch(entry.id, checked=entry.checked, amount=amount))
            take = 0.0
    return EditPlan(Change.AMOUNT, tuple(operations))


def _latest_meal_first(entry: ShoppingEntry) -> tuple[float, int]:
    """Sort key, used descending: the latest meal first; a recipe with no date counts as latest."""
    when = entry.meal.when if entry.meal else None
    return (when.timestamp() if when else math.inf, entry.id)


# -- delete -------------------------------------------------------------------------------------


def plan_delete(items: Sequence[FoodItem]) -> EditPlan:
    """Plan deleting every entry the items show."""
    ids = sorted({entry_id for item in items for entry_id, _ in item.snapshot})
    return EditPlan(Change.DELETE, tuple(Delete(entry_id) for entry_id in ids))


# -- helpers ------------------------------------------------------------------------------------


def _clean(text: str) -> str:
    return " ".join(text.split())


def _split(text: str) -> tuple[str, str | None]:
    if match := _SPLIT_RE.match(text):
        return match.group(1).strip(), match.group(2).strip()
    return text, None


def _current_amount_text(item: FoodItem) -> str | None:
    """The part of the summary after the food name and " — ", or None when there is none."""
    prefix = item.food.name + SEPARATOR
    if item.summary.startswith(prefix):
        return _clean(item.summary[len(prefix) :])
    return None


def _same_name(name: str, item: FoodItem) -> bool:
    """Letter case alone, or the food's own plural, is the same food in Tandoor."""
    wanted = name.casefold()
    names = {_clean(item.food.name).casefold()}
    if item.food.plural_name:
        names.add(_clean(item.food.plural_name).casefold())
    return wanted in names


def _same_unit(text: str, line: ShoppingLine) -> bool:
    wanted = unit_key(text)
    names = {unit_key(line.unit)}
    for entry in line.entries:
        if entry.unit is not None:
            names.add(unit_key(entry.unit))
            if entry.unit.plural_name:
                names.add(unit_key(entry.unit.plural_name))
    return wanted in names


def _by_id(entries: Iterable[ShoppingEntry]) -> list[ShoppingEntry]:
    return sorted(entries, key=lambda entry: entry.id)
