"""Reading Tandoor 2.7.9's JSON (recorded from the local test Tandoor) into dataclasses."""

from datetime import UTC, date, datetime

import pytest

from custom_components.tandoor_groceries.tandoor.models import (
    Location,
    PantryEntry,
    ShoppingEntries,
    ShoppingEntry,
    Unit,
    UserPreference,
    UserSpace,
    _amount,
)

from .helpers import load_json


def test_shopping_entries_from_a_meal_plan_and_typed_in() -> None:
    page = load_json("shopping_list_entry")
    entries = {e.id: e for e in map(ShoppingEntry.from_api, page["results"])}

    assert len(entries) == page["count"] == 13

    curry = entries[1062]
    assert curry.food.id == 11
    assert curry.food.name == "chicken breast"
    assert curry.food.on_hand is None  # the shopping list's short food object has no on-hand
    assert curry.unit == Unit(id=1, name="g", plural_name="g", base_unit="g")
    assert curry.amount == 500.0
    assert curry.checked is False
    assert curry.meal is not None
    assert curry.meal.name == "Thai Green Curry"
    assert curry.meal.when == datetime(2026, 12, 14, 18, 30, tzinfo=UTC)
    assert curry.meal.meal_plan_id == 569
    assert curry.updated_at == datetime(2026, 12, 8, 19, 3, 57, 361404, tzinfo=UTC)
    assert curry.list_recipe == 216
    assert curry.is_manual is False

    assert entries[1068].amount == 1.3333  # scaled recipe amounts keep Tandoor's 4 decimals

    typed = entries[1072]  # typed by hand, no unit, ticked
    assert typed.food.name == "zz-a1-oat milk"
    assert typed.unit is None
    assert typed.meal is None
    assert typed.checked is True
    assert typed.completed_at is not None
    assert typed.list_recipe is None
    assert typed.is_manual is True

    assert entries[1074].amount == 0.0  # typed with no amount


def test_shopping_entries_cap() -> None:
    assert ShoppingEntries(entries=(), timestamp=None, count=999).capped is False
    assert ShoppingEntries(entries=(), timestamp=None, count=1000).capped is True


def test_pantry_entries() -> None:
    page = load_json("inventory_entry")
    entries = {e.id: e for e in map(PantryEntry.from_api, page["results"])}

    assert len(entries) == 9
    rice = entries[4]
    assert rice.food is not None
    assert rice.food.name == "jasmine rice"
    assert rice.food.on_hand is False
    assert rice.unit is not None
    assert rice.unit.name == "kg"
    assert rice.amount == 1.0
    assert rice.expires is None
    assert rice.location == Location(
        id=3, name="Cupboard", is_freezer=False, household_id=1, household_name="Home"
    )
    assert rice.note == "MealSwipe seed: rice"

    beans = entries[7]
    assert beans.expires == date(2026, 12, 7)
    assert entries[3].location.household_id == 2  # next door's fridge


def test_pantry_entry_with_string_amount_and_no_food() -> None:
    data = load_json("inventory_entry")["results"][0] | {
        "amount": "2.5000000000000000",
        "food": None,
    }
    entry = PantryEntry.from_api(data)
    assert entry.amount == 2.5
    assert entry.food is None


def test_locations_and_units() -> None:
    locations = [Location.from_api(x) for x in load_json("inventory_location")["results"]]
    assert [(x.name, x.household_id) for x in locations] == [
        ("Fridge", 1),
        ("Freezer", 1),
        ("Cupboard", 1),
        ("Next door's fridge", 2),
    ]
    assert locations[1].is_freezer is True

    units = {u.name: u for u in map(Unit.from_api, load_json("unit")["results"])}
    assert units["piece"].id == 5
    assert units["kg"].base_unit == "kg"


def test_user_preference_and_space() -> None:
    preference = UserPreference.from_api(load_json("user_preference")[0])
    assert preference.shopping_add_onhand is False
    assert preference.user_id == 1
    assert preference.username == "alex"
    assert preference.shopping_recent_days == 7

    space = UserSpace.from_api(load_json("user_space_all_personal")[0])
    assert space.user_id == 1
    assert space.space_id == 1
    assert space.household is not None
    assert space.household.name == "Home"
    assert space.groups == ("admin",)
    assert space.active is True


@pytest.mark.parametrize(
    ("value", "expected"),
    [(None, 0.0), ("", 0.0), (3, 3.0), (1.3333, 1.3333), ("1,5", 1.5), ("3.0000000000000000", 3.0)],
)
def test_amount(value: object, expected: float) -> None:
    assert _amount(value) == expected
