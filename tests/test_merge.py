"""Merging shopping entries into lines, with the Pantry taken off (PLAN.md 3.4 and 3.7)."""

from datetime import UTC, date, datetime

from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from custom_components.tandoor_groceries.shopping.merge import (
    ShoppingLine,
    by_food,
    merge,
)
from custom_components.tandoor_groceries.tandoor.api import TandoorClient
from custom_components.tandoor_groceries.tandoor.models import (
    Food,
    Location,
    Meal,
    PantryEntry,
    ShoppingEntry,
    Unit,
)

from .helpers import load_json, make_shopping_entries, register_pages, shopping_pages

TODAY = date(2026, 12, 8)  # the day the fixtures were recorded

ONION = Food(id=8, name="onion")
FLOUR = Food(id=40, name="flour")
G = Unit(id=1, name="g")
KG = Unit(id=9, name="kg")
CUP = Unit(id=30, name="cup")
PIECE = Unit(id=5, name="piece")
LARDER = Location(id=1, name="Larder", is_freezer=False, household_id=1)
FRIDGE = Location(id=2, name="Fridge", is_freezer=False, household_id=1)
NEXT_DOOR = Location(id=9, name="Next door's fridge", is_freezer=False, household_id=2)


def entry(
    entry_id: int,
    food: Food,
    amount: float,
    unit: Unit | None = None,
    *,
    checked: bool = False,
    meal: Meal | None = None,
) -> ShoppingEntry:
    return ShoppingEntry(
        id=entry_id, food=food, unit=unit, amount=amount, checked=checked,
        updated_at=None, meal=meal,
    )


def stock(
    stock_id: int,
    food: Food,
    amount: float,
    unit: Unit,
    *,
    expires: date | None = None,
    location: Location = LARDER,
) -> PantryEntry:
    return PantryEntry(
        id=stock_id, food=food, unit=unit, amount=amount, expires=expires, location=location
    )


def only(lines: list[ShoppingLine]) -> ShoppingLine:
    assert len(lines) == 1, lines
    return lines[0]


async def test_230_entries_over_5_pages_every_line_present(
    aioclient_mock: AiohttpClientMocker, client: TandoorClient
) -> None:
    raw = make_shopping_entries(230)
    register_pages(aioclient_mock, shopping_pages(raw, per_page=50))

    read = await client.get_shopping_entries()
    lines = merge(read.entries, today=TODAY)

    # Worked out from the raw JSON: one line per food, unit (none = piece) and state.
    expected: dict[tuple[int, str, bool], tuple[float, set[int]]] = {}
    for item in raw:
        key = (
            item["food"]["id"],
            (item["unit"] or {"name": "piece"})["name"],
            item["checked"],
        )
        need, ids = expected.get(key, (0.0, set()))
        expected[key] = (need + item["amount"], ids | {item["id"]})

    got = {(l.food.id, l.unit, l.checked): (l.need, set(l.entry_ids)) for l in lines}
    assert got == expected
    assert sorted(i for l in lines for i in l.entry_ids) == sorted(e["id"] for e in raw)
    assert len(lines) == len(expected)


def test_recorded_list_and_pantry() -> None:
    """The list and Pantry recorded from the local Tandoor, merged for household "Home"."""
    entries = [ShoppingEntry.from_api(x) for x in load_json("shopping_list_entry")["results"]]
    pantry = [PantryEntry.from_api(x) for x in load_json("inventory_entry")["results"]]

    lines = {
        (l.food.name, l.checked): l
        for l in merge(entries, pantry, today=TODAY, household_id=1)
    }

    onion = lines["onion", False]  # 1.3333 from the chilli + 1 typed in, both "piece"
    assert onion.need == 2.3333
    assert onion.unit == "piece"
    assert onion.is_count_unit
    assert sorted(onion.entry_ids) == [1071, 1073]
    assert (onion.have, onion.buy, onion.check_units) == (3.0, 0.0, False)
    assert onion.recipe_names == ("Chilli con Carne",)
    assert onion.meals[0].when == datetime(2026, 12, 16, 18, 30, tzinfo=UTC)

    chicken = lines["chicken breast", False]  # fridge 650 g + freezer 500 g; not next door's
    assert (chicken.need, chicken.have, chicken.buy) == (500.0, 1150.0, 0.0)
    assert {p.location.name for p in chicken.pantry} == {"Fridge", "Freezer"}

    beans = lines["green beans", False]  # the fridge's 150 g expired yesterday
    assert (beans.need, beans.have, beans.buy) == (200.0, 100.0, 100.0)
    assert [p.location.name for p in beans.pantry] == ["Freezer"]

    for name in ("jasmine rice", "coconut milk", "green curry paste"):
        line = lines[name, False]  # Pantry in kg, ml, jar; list in g, tin, tbsp
        assert line.check_units, name
        assert line.have == 0.0
        assert line.buy == line.need

    mince = lines["beef mince", False]  # used up: Tandoor leaves out amount-0 entries
    assert (mince.have, mince.buy, mince.check_units) == (0.0, 500.0, False)

    oat_milk = lines["zz-a1-oat milk", True]  # ticked, no unit
    assert oat_milk.checked
    assert oat_milk.unit == "piece"
    assert ("zz-a1-oat milk", False) not in lines

    salt = lines["zz-a1-sea salt", False]  # typed with no amount
    assert (salt.need, salt.buy) == (0.0, 0.0)


def test_one_line_per_food_and_unit_no_unit_is_piece() -> None:
    lines = merge(
        [
            entry(1, ONION, 2),  # no unit
            entry(2, ONION, 1, PIECE),
            entry(3, FLOUR, 500, G),
            entry(4, FLOUR, 250, G),
            entry(5, FLOUR, 1, CUP),
        ],
        today=TODAY,
    )

    assert [(l.food.name, l.unit, l.need, l.entry_ids) for l in lines] == [
        ("flour", "cup", 1.0, (5,)),
        ("flour", "g", 750.0, (3, 4)),
        ("onion", "piece", 3.0, (1, 2)),
    ]
    assert lines[2].is_count_unit
    assert not lines[1].is_count_unit


def test_another_count_unit() -> None:
    lines = merge([entry(1, ONION, 2), entry(2, ONION, 1, PIECE)], today=TODAY, count_unit="pc")
    # No unit now means "pc"; "piece" is just another unit, so it has a line of its own.
    assert [(l.unit, l.is_count_unit, l.need) for l in lines] == [
        ("pc", True, 2.0),
        ("piece", False, 1.0),
    ]


def test_open_and_ticked_entries_make_separate_lines() -> None:
    lines = merge(
        [entry(1, ONION, 2, checked=True), entry(2, ONION, 3), entry(3, ONION, 1, checked=True)],
        [stock(1, ONION, 10, PIECE)],
        today=TODAY,
    )

    open_line, done = lines
    assert (open_line.checked, open_line.need, open_line.entry_ids) == (False, 3.0, (2,))
    assert (done.checked, done.need, done.entry_ids) == (True, 3.0, (1, 3))
    assert (done.have, done.buy, done.pantry) == (0.0, 0.0, ())  # no Pantry on done lines
    assert by_food(lines) == {(ONION.id, False): [open_line], (ONION.id, True): [done]}


def test_pantry_same_unit_subtracts() -> None:
    line = only(merge([entry(1, ONION, 3)], [stock(1, ONION, 1, PIECE)], today=TODAY))
    assert (line.need, line.have, line.buy, line.check_units) == (3.0, 1.0, 2.0, False)

    line = only(merge([entry(1, ONION, 3)], [stock(1, ONION, 5, PIECE)], today=TODAY))
    assert (line.have, line.buy) == (5.0, 0.0)  # never below 0


def test_pantry_expired_entries_are_ignored() -> None:
    pantry = [
        stock(1, ONION, 1, PIECE, expires=date(2026, 12, 7)),  # yesterday
        stock(2, ONION, 1, PIECE, expires=TODAY),  # still good today
        stock(3, ONION, 1, PIECE),  # no date
    ]
    line = only(merge([entry(1, ONION, 5)], pantry, today=TODAY))
    assert line.have == 2.0
    assert [p.id for p in line.pantry] == [2, 3]


def test_pantry_empty_entries_are_ignored() -> None:
    line = only(merge([entry(1, ONION, 3)], [stock(1, ONION, 0, PIECE)], today=TODAY))
    assert (line.have, line.check_units) == (0.0, False)


def test_pantry_only_in_another_unit_means_check_units() -> None:
    line = only(merge([entry(1, FLOUR, 200, G)], [stock(1, FLOUR, 1, KG)], today=TODAY))

    assert line.check_units  # 1 kg is not converted to 1000 g
    assert (line.have, line.buy) == (0.0, 200.0)
    assert [p.id for p in line.pantry_other_units] == [1]


def test_pantry_in_the_same_and_another_unit_subtracts_the_same() -> None:
    line = only(
        merge(
            [entry(1, FLOUR, 500, G)],
            [stock(1, FLOUR, 200, G), stock(2, FLOUR, 1, KG)],
            today=TODAY,
        )
    )
    assert (line.have, line.buy, line.check_units) == (200.0, 300.0, False)


def test_pantry_count_unit_matches_no_unit() -> None:
    line = only(merge([entry(1, ONION, 3)], [stock(1, ONION, 2, PIECE)], today=TODAY))
    assert (line.have, line.buy, line.check_units) == (2.0, 1.0, False)


def test_pantry_locations_and_household() -> None:
    pantry = [
        stock(1, ONION, 1, PIECE, location=LARDER),
        stock(2, ONION, 2, PIECE, location=FRIDGE),
        stock(3, ONION, 4, PIECE, location=NEXT_DOOR),
    ]
    need = [entry(1, ONION, 10)]

    assert only(merge(need, pantry, today=TODAY)).have == 7.0
    assert only(merge(need, pantry, today=TODAY, household_id=1)).have == 3.0
    assert only(merge(need, pantry, today=TODAY, location_ids={FRIDGE.id})).have == 2.0
    other_places = only(merge(need, pantry, today=TODAY, location_ids={99}))
    assert (other_places.have, other_places.check_units) == (0.0, False)


def test_recipes_once_each_earliest_first() -> None:
    dal = Meal("Dal", datetime(2026, 12, 16, 18, 30, tzinfo=UTC), 2)
    chilli = Meal("Chilli con carne", datetime(2026, 12, 14, 18, 30, tzinfo=UTC), 1)
    line = only(
        merge(
            [entry(1, ONION, 1, meal=dal), entry(2, ONION, 2, meal=chilli),
             entry(3, ONION, 1, meal=dal), entry(4, ONION, 1)],
            today=TODAY,
        )
    )
    assert line.recipe_names == ("Chilli con carne", "Dal")
