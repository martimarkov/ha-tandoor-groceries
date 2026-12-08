"""Planning edits (shopping/edits.py): what each to-do change sends to Tandoor. Pure: no HTTP."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from custom_components.tandoor_groceries.shopping.edits import (
    BAD_AMOUNT,
    EMPTY_ITEM,
    MIXED_UNITS,
    ONE_CHANGE_AT_A_TIME,
    UNTICK_FIRST,
    Bulk,
    Change,
    Create,
    Delete,
    EditRefused,
    Patch,
    plan_add,
    plan_delete,
    plan_update,
)
from custom_components.tandoor_groceries.shopping.items import FoodItem, food_items
from custom_components.tandoor_groceries.shopping.merge import merge
from custom_components.tandoor_groceries.tandoor.models import (
    Food,
    Location,
    Meal,
    PantryEntry,
    ShoppingEntry,
    Unit,
)

TODAY = date(2026, 12, 8)
UNITS = {name: Unit(id=i, name=name) for i, name in enumerate(["g", "kg", "piece", "tin"], 1)}
UNIT_NAMES = list(UNITS)
ONION = Food(id=8, name="Onion", plural_name="Onions")
FLOUR = Food(id=9, name="Flour")
UPDATED = datetime(2026, 12, 8, 19, 0, tzinfo=UTC)


def entry(
    entry_id: int,
    food: Food,
    amount: float,
    unit: str | None = None,
    *,
    checked: bool = False,
    recipe: str | None = None,
    day: int | None = None,
) -> ShoppingEntry:
    """A shopping entry; with ``recipe`` it comes from a meal on 2026-12-<day> (or no day)."""
    return ShoppingEntry(
        id=entry_id,
        food=food,
        unit=UNITS[unit] if unit else None,
        amount=amount,
        checked=checked,
        updated_at=UPDATED,
        meal=Meal(recipe, datetime(2026, 12, day, 18, 30, tzinfo=UTC) if day else None)
        if recipe
        else None,
        list_recipe=900 + entry_id if recipe else None,
    )


def items(*entries: ShoppingEntry, pantry: tuple[PantryEntry, ...] = ()) -> dict[str, FoodItem]:
    return {item.uid: item for item in food_items(merge(entries, pantry, today=TODAY))}


def refused(item: FoodItem, summary: str, completed: bool | None = None) -> str:
    with pytest.raises(EditRefused) as raised:
        plan_update(item, summary, item.checked if completed is None else completed)
    return raised.value.key


# -- add ----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("typed", "expected"),
    [
        ("2 milk", Create("milk", 2, None)),
        ("500 g flour", Create("flour", 500, "g")),
        ("500g flour", Create("flour", 500, "g")),
        ("Flour — 2 kg", Create("Flour", 2, "kg")),
        ("Onion – 3", Create("Onion", 3, None)),
        ("milk", Create("milk", 0, None)),  # amount 0: shown as the name alone
        ("1,5 kg  potatoes", Create("potatoes", 1.5, "kg")),
        # An unknown unit: all of the text is the food name.
        ("Rice — 2 cups", Create("Rice — 2 cups", 0, None)),
        ("self-raising flour", Create("self-raising flour", 0, None)),
    ],
)
def test_add(typed: str, expected: Create) -> None:
    plan = plan_add(typed, UNIT_NAMES)

    assert plan.change is Change.ADD
    assert plan.operations == (expected,)
    assert plan.rereads is False


def test_add_nothing_is_refused() -> None:
    with pytest.raises(EditRefused) as raised:
        plan_add("   ", UNIT_NAMES)
    assert raised.value.key == EMPTY_ITEM


# -- tick and untick ----------------------------------------------------------------------------


def test_tick_sends_the_open_entries_only() -> None:
    shown = items(
        entry(1, ONION, 2, recipe="Chilli", day=9),
        entry(2, ONION, 1),
        entry(3, ONION, 4, checked=True),
    )

    plan = plan_update(shown["food-8"], shown["food-8"].summary, completed=True)

    assert plan.change is Change.TICK
    assert plan.operations == (Bulk((1, 2), True),)
    assert plan.rereads is False


def test_untick_sends_the_done_entries_only() -> None:
    shown = items(entry(1, ONION, 2), entry(3, ONION, 4, checked=True), entry(5, ONION, 1, checked=True))

    plan = plan_update(shown["food-8-done"], shown["food-8-done"].summary, completed=False)

    assert plan.change is Change.UNTICK
    assert plan.operations == (Bulk((3, 5), False),)


def test_status_unchanged_and_text_unchanged_is_no_change() -> None:
    shown = items(entry(1, ONION, 2))

    plan = plan_update(shown["food-8"], "Onion — 2", completed=False)

    assert plan.change is Change.NONE
    assert plan.operations == ()


# -- rename -------------------------------------------------------------------------------------


def test_rename_moves_every_entry_by_name_and_keeps_checked() -> None:
    shown = items(entry(2, ONION, 1), entry(1, ONION, 2, recipe="Chilli", day=9))
    assert shown["food-8"].summary == "Onion — 3"

    plan = plan_update(shown["food-8"], "Red onion — 3", completed=False)

    assert plan.change is Change.RENAME
    assert plan.rereads is True
    assert plan.operations == (
        Patch(1, checked=False, food_name="Red onion"),
        Patch(2, checked=False, food_name="Red onion"),
    )
    # Never a food id: only the name, and the amount stays out of it.
    assert all(op.amount is None and op.food_name == "Red onion" for op in plan.operations)


def test_rename_with_the_amount_part_removed() -> None:
    shown = items(entry(1, ONION, 3))

    plan = plan_update(shown["food-8"], "Red onion", completed=False)

    assert plan.operations == (Patch(1, checked=False, food_name="Red onion"),)


@pytest.mark.parametrize("summary", ["onion — 3", "ONION — 3", "  Onion   —  3 ", "Onions — 3"])
def test_letter_case_spacing_or_the_plural_is_no_rename(summary: str) -> None:
    shown = items(entry(1, ONION, 3))

    assert plan_update(shown["food-8"], summary, completed=False).change is Change.NONE


def test_rename_a_done_item_is_refused() -> None:
    shown = items(entry(1, ONION, 3, checked=True))

    assert refused(shown["food-8-done"], "Red onion — 3") == UNTICK_FIRST


def test_rename_keeps_pantry_text_as_no_amount_change() -> None:
    """'buy 2 of 3' and 'have enough' left as they were are no amount change."""
    larder = Location(id=1, name="Larder", is_freezer=False, household_id=1)
    pantry = (PantryEntry(id=1, food=ONION, unit=UNITS["piece"], amount=1, expires=None, location=larder),)
    shown = items(entry(1, ONION, 3), pantry=pantry)
    assert shown["food-8"].summary == "Onion — buy 2 of 3"

    plan = plan_update(shown["food-8"], "Red onion — buy 2 of 3", completed=False)
    assert plan.operations == (Patch(1, checked=False, food_name="Red onion"),)

    assert plan_update(shown["food-8"], "Onion — buy 2 of 3", completed=False).change is Change.NONE

    enough = items(entry(1, ONION, 1), pantry=pantry)["food-8"]
    assert enough.summary == "Onion — have enough"
    assert plan_update(enough, "Red onion — have enough", completed=False).change is Change.RENAME


def test_name_with_a_dash_inside_is_read_right() -> None:
    odd = Food(id=20, name="Rhône – red")
    shown = items(entry(1, odd, 2))
    assert shown["food-20"].summary == "Rhône – red — 2"

    plan = plan_update(shown["food-20"], "Rhône – red — 3", completed=False)

    assert plan.change is Change.AMOUNT


# -- one change at a time -----------------------------------------------------------------------


def test_name_and_amount_together_are_refused() -> None:
    shown = items(entry(1, ONION, 3))

    assert refused(shown["food-8"], "Red onion — 5") == ONE_CHANGE_AT_A_TIME


def test_status_and_text_together_are_refused() -> None:
    shown = items(entry(1, ONION, 3))

    assert refused(shown["food-8"], "Red onion — 3", completed=True) == ONE_CHANGE_AT_A_TIME
    assert refused(shown["food-8"], "Onion — 5", completed=True) == ONE_CHANGE_AT_A_TIME


def test_an_amount_that_is_not_a_number_is_refused() -> None:
    shown = items(entry(1, ONION, 3))

    assert refused(shown["food-8"], "Onion — lots") == BAD_AMOUNT
    assert refused(shown["food-8"], "Onion — buy 3 of 3") == BAD_AMOUNT


def test_an_empty_name_is_refused() -> None:
    shown = items(entry(1, ONION, 3))

    assert refused(shown["food-8"], "— 3") == EMPTY_ITEM


# -- amount up ----------------------------------------------------------------------------------


def test_amount_up_goes_on_the_newest_manual_entry() -> None:
    shown = items(
        entry(1, ONION, 2, "piece", recipe="Chilli", day=9),
        entry(4, ONION, 1, "piece"),
        entry(6, ONION, 0.5, "piece"),
    )
    assert shown["food-8"].summary == "Onion — 3.5"

    plan = plan_update(shown["food-8"], "Onion — 5", completed=False)

    assert plan.change is Change.AMOUNT
    assert plan.rereads is True
    assert plan.operations == (Patch(6, checked=False, amount=2.0),)


def test_amount_up_without_a_manual_entry_creates_one_in_the_same_unit() -> None:
    shown = items(entry(1, FLOUR, 200, "g", recipe="Bread", day=9))

    plan = plan_update(shown["food-9"], "Flour — 500 g", completed=False)

    assert plan.operations == (Create("Flour", 300, "g"),)


def test_amount_up_on_a_count_line_with_no_unit() -> None:
    shown = items(entry(1, ONION, 2, recipe="Chilli", day=9))

    plan = plan_update(shown["food-8"], "Onion — 3", completed=False)

    assert plan.operations == (Create("Onion", 1, None),)


def test_amount_given_for_a_name_alone() -> None:
    """'milk' typed with no amount (0) shows as the name; adding ' — 2' sets 2 on that entry."""
    milk = Food(id=30, name="milk")
    shown = items(entry(1, milk, 0))
    assert shown["food-30"].summary == "milk"

    plan = plan_update(shown["food-30"], "milk — 2", completed=False)

    assert plan.operations == (Patch(1, checked=False, amount=2),)


@pytest.mark.parametrize("summary", ["Flour — 500", "Flour — 500 g", "Flour — 500 G"])
def test_amount_in_the_items_unit_or_none(summary: str) -> None:
    shown = items(entry(1, FLOUR, 200, "g"))

    assert plan_update(shown["food-9"], summary, completed=False).operations == (
        Patch(1, checked=False, amount=500),
    )


def test_amount_unchanged_in_number_is_no_change() -> None:
    shown = items(entry(1, ONION, 3))

    assert plan_update(shown["food-8"], "Onion — 3.0", completed=False).change is Change.NONE


# -- amount down --------------------------------------------------------------------------------


def test_amount_down_takes_from_manual_first_then_the_latest_meal() -> None:
    shown = items(
        entry(1, ONION, 2, recipe="Chilli", day=9),  # Wednesday
        entry(2, ONION, 1, recipe="Soup", day=12),  # Saturday
        entry(3, ONION, 3, recipe="Dal", day=12),  # also Saturday, higher id: taken first
        entry(4, ONION, 1),  # typed in
        entry(5, ONION, 0.5),  # typed in, newest
    )
    assert shown["food-8"].summary == "Onion — 7.5"

    plan = plan_update(shown["food-8"], "Onion — 3", completed=False)

    # 4.5 to take off: manual 0.5 and 1 (deleted), then Dal 3 (deleted), then 0 left.
    assert plan.operations == (Delete(5), Delete(4), Delete(3))

    plan = plan_update(shown["food-8"], "Onion — 2.5", completed=False)
    # 5 to take off: manual 1.5, Dal 3, then 0.5 off Soup; Wednesday's Chilli stays.
    assert plan.operations == (Delete(5), Delete(4), Delete(3), Patch(2, checked=False, amount=0.5))


def test_amount_down_patches_a_partly_used_manual_entry() -> None:
    shown = items(entry(1, ONION, 2, recipe="Chilli", day=9), entry(4, ONION, 3))

    plan = plan_update(shown["food-8"], "Onion — 4", completed=False)

    assert plan.operations == (Patch(4, checked=False, amount=2),)


def test_amount_down_a_recipe_with_no_date_counts_as_latest() -> None:
    shown = items(
        entry(1, ONION, 2, recipe="Chilli", day=9),
        entry(2, ONION, 2, recipe="Added from the recipe page"),
    )

    plan = plan_update(shown["food-8"], "Onion — 3", completed=False)

    assert plan.operations == (Patch(2, checked=False, amount=1),)


def test_amount_down_skips_entries_with_no_amount_unless_all_goes() -> None:
    shown = items(entry(1, ONION, 2, recipe="Chilli", day=9), entry(4, ONION, 0))

    assert plan_update(shown["food-8"], "Onion — 1", completed=False).operations == (
        Patch(1, checked=False, amount=1),
    )
    assert plan_update(shown["food-8"], "Onion — 0", completed=False).operations == (
        Delete(4),
        Delete(1),
    )


def test_fractional_recipe_amounts() -> None:
    shown = items(entry(1, Food(id=4, name="chopped tomatoes"), 1.3333, "tin", recipe="Chilli", day=9))
    assert shown["food-4"].summary == "chopped tomatoes — 1.33 tin"

    assert plan_update(shown["food-4"], "chopped tomatoes — 2 tin", completed=False).operations == (
        Create("chopped tomatoes", 0.6667, "tin"),
    )
    assert plan_update(shown["food-4"], "chopped tomatoes — 1 tin", completed=False).operations == (
        Patch(1, checked=False, amount=1),
    )


# -- refusals for amounts -----------------------------------------------------------------------


def test_amount_on_mixed_units_is_refused() -> None:
    shown = items(entry(1, FLOUR, 500, "g"), entry(2, FLOUR, 1, "kg"))
    assert shown["food-9"].summary == "Flour — 500 g + 1 kg"

    assert refused(shown["food-9"], "Flour — 2 kg") == MIXED_UNITS
    # Renaming such an item is fine.
    assert plan_update(shown["food-9"], "Wholemeal flour — 500 g + 1 kg", completed=False).change is (
        Change.RENAME
    )


def test_amount_in_another_unit_is_refused() -> None:
    shown = items(entry(1, FLOUR, 500, "g"))

    assert refused(shown["food-9"], "Flour — 1 kg") == MIXED_UNITS
    assert refused(shown["food-9"], "Flour — 2 handfuls") == MIXED_UNITS


def test_amount_on_a_done_item_is_refused() -> None:
    shown = items(entry(1, FLOUR, 500, "g", checked=True))

    assert refused(shown["food-9-done"], "Flour — 700 g") == UNTICK_FIRST


# -- delete -------------------------------------------------------------------------------------


def test_delete_every_entry_shown() -> None:
    shown = items(
        entry(3, ONION, 2, recipe="Chilli", day=9),
        entry(1, ONION, 1),
        entry(2, ONION, 1, checked=True),
        entry(7, FLOUR, 200, "g"),
    )

    plan = plan_delete([shown["food-8"], shown["food-9"]])

    assert plan.change is Change.DELETE
    assert plan.operations == (Delete(1), Delete(3), Delete(7))  # not the ticked onion
    assert plan.rereads is False
    assert plan_delete([shown["food-8-done"]]).operations == (Delete(2),)
