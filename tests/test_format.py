"""Summary and description text (PLAN.md 3.4), and reading typed items (3.5)."""

from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

import pytest

from custom_components.tandoor_groceries.shopping.format import (
    format_amount_unit,
    format_description,
    format_number,
    format_summary,
    parse_item,
)
from custom_components.tandoor_groceries.shopping.merge import by_food, merge
from custom_components.tandoor_groceries.tandoor.models import (
    Food,
    Location,
    Meal,
    PantryEntry,
    ShoppingEntry,
    Unit,
)

from .helpers import load_json

TODAY = date(2026, 12, 8)
ONION = Food(id=8, name="Onion")
FLOUR = Food(id=40, name="Flour")
SALT = Food(id=85, name="Salt")
G = Unit(id=1, name="g")
CUP = Unit(id=30, name="cup")
PACK = Unit(id=31, name="pack")
PIECE = Unit(id=5, name="piece")
LARDER = Location(id=1, name="Larder", is_freezer=False, household_id=1)
CHILLI = Meal("Chilli con carne", datetime(2026, 12, 14, 18, 30, tzinfo=UTC), 1)  # a Monday
DAL = Meal("Dal", datetime(2026, 12, 16, 18, 30, tzinfo=UTC), 2)  # a Wednesday


def entry(
    entry_id: int, food: Food, amount: float, unit: Unit | None = None, *,
    checked: bool = False, meal: Meal | None = None,
) -> ShoppingEntry:
    return ShoppingEntry(
        id=entry_id, food=food, unit=unit, amount=amount, checked=checked,
        updated_at=None, meal=meal,
    )


def stock(
    stock_id: int, food: Food, amount: float, unit: Unit, expires: date | None = None
) -> PantryEntry:
    return PantryEntry(
        id=stock_id, food=food, unit=unit, amount=amount, expires=expires, location=LARDER
    )


def text(entries: list[ShoppingEntry], pantry: list[PantryEntry] = ()) -> tuple[str, str | None]:
    """Summary and description of the single to-do item these entries make."""
    (lines,) = by_food(merge(entries, pantry, today=TODAY)).values()
    return format_summary(lines), format_description(lines)


@pytest.mark.parametrize(
    ("amount", "expected"),
    [(2.0, "2"), (1.5, "1.5"), (1.3333, "1.33"), (2.3333, "2.33"), (1500.0, "1500"), (0.25, "0.25")],
)
def test_format_number(amount: float, expected: str) -> None:
    assert format_number(amount) == expected


def test_format_amount_unit() -> None:
    assert format_amount_unit(2.0, "kg") == "2 kg"
    assert format_amount_unit(3.0, None) == "3"
    assert format_amount_unit(0.0, "g") == "g"
    assert format_amount_unit(0.0, None) is None


def test_summary_pantry_has_none() -> None:
    assert text([entry(1, ONION, 3)]) == ("Onion — 3", None)


def test_summary_pantry_covers_part() -> None:
    summary, description = text([entry(1, ONION, 3)], [stock(1, ONION, 1, PIECE)])
    assert summary == "Onion — buy 2 of 3"
    assert description == "Pantry: 1 in Larder"


def test_summary_pantry_covers_all() -> None:
    summary, _ = text([entry(1, ONION, 2), entry(2, ONION, 1, PIECE)], [stock(1, ONION, 3, PIECE)])
    assert summary == "Onion — have enough"


def test_summary_and_description_check_units() -> None:
    assert text([entry(1, FLOUR, 200, G)], [stock(1, FLOUR, 1, PACK)]) == (
        "Flour — check units",
        "Need 200 g · Pantry has 1 pack",
    )


def test_check_units_shows_the_count_unit_as_a_bare_number() -> None:
    lines = merge([entry(1, FLOUR, 200, G)], [stock(1, FLOUR, 2, PIECE)], today=TODAY)
    assert format_description(lines) == "Need 200 g · Pantry has 2"
    # With another count unit, "piece" is a unit like any other.
    lines = merge(
        [entry(1, FLOUR, 200, G)], [stock(1, FLOUR, 2, PIECE)], today=TODAY, count_unit="pc"
    )
    assert format_description(lines, count_unit="pc") == "Need 200 g · Pantry has 2 piece"


def test_summary_several_units() -> None:
    assert text([entry(1, FLOUR, 500, G), entry(2, FLOUR, 1, CUP)])[0] == "Flour — 1 cup + 500 g"
    # With the Pantry, each unit says how it stands.
    summary, _ = text(
        [entry(1, FLOUR, 500, G), entry(2, FLOUR, 1, CUP)], [stock(1, FLOUR, 600, G)]
    )
    assert summary == "Flour — 1 cup (check units) + 500 g (have enough)"


def test_summary_units_shown_when_buying_part() -> None:
    summary, description = text(
        [entry(1, FLOUR, 500, G)], [stock(1, FLOUR, 200, G, expires=date(2027, 1, 3))]
    )
    assert summary == "Flour — buy 300 g of 500 g"
    assert description == "Pantry: 200 g in Larder, use by 3 Jan"


def test_summary_no_amount_is_the_name_alone() -> None:
    assert text([entry(1, SALT, 0)]) == ("Salt", None)


def test_summary_done_line_shows_what_was_needed() -> None:
    summary, _ = text([entry(1, ONION, 3, checked=True)], [stock(1, ONION, 3, PIECE)])
    assert summary == "Onion — 3"


def test_description_recipes_and_pantry() -> None:
    summary, description = text(
        [entry(1, ONION, 1, meal=DAL), entry(2, ONION, 2, meal=CHILLI), entry(3, ONION, 1)],
        [stock(1, ONION, 1, PIECE, expires=date(2026, 12, 12))],
    )
    assert summary == "Onion — buy 3 of 4"
    assert description == "For: Chilli con carne (Mon), Dal (Wed) · Pantry: 1 in Larder, use by 12 Dec"


def test_description_meal_day_in_home_time_zone() -> None:
    late = Meal("Midnight feast", datetime(2026, 12, 14, 23, 30, tzinfo=UTC), 3)  # Mon in UTC
    (lines,) = by_food(merge([entry(1, ONION, 1, meal=late)], today=TODAY)).values()
    assert format_description(lines) == "For: Midnight feast (Mon)"
    assert format_description(lines, tz=ZoneInfo("Asia/Tokyo")) == "For: Midnight feast (Tue)"


def test_recorded_list_summaries() -> None:
    """The recorded list and Pantry, as the to-do list would show them (run with -s to see)."""
    entries = [ShoppingEntry.from_api(x) for x in load_json("shopping_list_entry")["results"]]
    pantry = [PantryEntry.from_api(x) for x in load_json("inventory_entry")["results"]]
    lines = merge(entries, pantry, today=TODAY, household_id=1)

    shown = {}
    for (_, done), food_lines in by_food(lines).items():
        shown[format_summary(food_lines), done] = format_description(food_lines)
        mark = "[x]" if done else "[ ]"
        print(f"{mark} {format_summary(food_lines)}  |  {format_description(food_lines)}")

    assert shown == {
        ("beef mince — 500 g", False): "For: Chilli con Carne (Wed)",
        ("chicken breast — have enough", False): (
            "For: Thai Green Curry (Mon) · "
            "Pantry: 650 g in Fridge, use by 11 Dec; 500 g in Freezer, use by 8 Mar"
        ),
        ("chilli powder — 1.33 tsp", False): "For: Chilli con Carne (Wed)",
        ("chopped tomatoes — 1.33 tin", False): "For: Chilli con Carne (Wed)",
        ("coconut milk — check units", False): (
            "For: Thai Green Curry (Mon) · Need 1 tin · Pantry has 800 ml"
        ),
        ("green beans — buy 100 g of 200 g", False): (
            "For: Thai Green Curry (Mon) · Pantry: 100 g in Freezer, use by 6 Feb"
        ),
        ("green curry paste — check units", False): (
            "For: Thai Green Curry (Mon) · Need 3 tbsp · Pantry has 1 jar"
        ),
        ("jasmine rice — check units", False): (
            "For: Thai Green Curry (Mon) · Need 300 g · Pantry has 1 kg"
        ),
        ("kidney beans — 1.33 tin", False): "For: Chilli con Carne (Wed)",
        ("onion — have enough", False): "For: Chilli con Carne (Wed) · Pantry: 3 in Cupboard",
        ("zz-a1-oat milk — 2", True): None,
        ("zz-a1-sea salt", False): None,
    }


@pytest.mark.parametrize(
    ("typed", "expected"),
    [
        ("milk", ("milk", 0.0, None)),
        ("2 milk", ("milk", 2.0, None)),
        ("500 g flour", ("flour", 500.0, "g")),
        ("500g flour", ("flour", 500.0, "g")),
        ("1,5 kg  plain flour", ("plain flour", 1.5, "kg")),
        ("2 large eggs", ("large eggs", 2.0, None)),  # "large" isn't a Tandoor unit
        ("Flour — 2 kg", ("Flour", 2.0, "kg")),
        ("Onion — 3", ("Onion", 3.0, None)),
        ("self-raising flour", ("self-raising flour", 0.0, None)),
        ("7up", ("7up", 0.0, None)),
        ("", ("", 0.0, None)),
        (None, ("", 0.0, None)),
    ],
)
def test_parse_item(typed: str | None, expected: tuple[str, float, str | None]) -> None:
    assert parse_item(typed, units=["g", "kg", "Tin"]) == expected


def test_parse_item_unit_keeps_tandoors_spelling() -> None:
    assert parse_item("2 TIN chickpeas", units=["g", "Tin"]) == ("chickpeas", 2.0, "Tin")
