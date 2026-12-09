"""The Pantry on the list under the options: the places that count, the count unit, and the
redraw just after midnight (PLAN.md 3.7).

Time is frozen at 8 Dec 2026 20:00 UTC (London), when the fixtures were recorded. The recorded
Pantry (tests/fixtures/inventory_entry.json) holds, among others: onion 3 piece in the Cupboard;
chicken breast 650 g in the Fridge (use by 11 Dec), 500 g in the Freezer and 1000 g next door;
green beans 150 g in the Fridge (went off on 7 Dec) and 100 g in the Freezer; jasmine rice 1 kg
in the Cupboard; coconut milk 800 ml in the Cupboard. Places: Fridge 1, Freezer 2, Cupboard 3.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.const import ATTR_ENTITY_ID
from homeassistant.core import HomeAssistant
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from custom_components.tandoor_groceries.const import DOMAIN
from custom_components.tandoor_groceries.coordinator import TandoorData, shown_items
from custom_components.tandoor_groceries.options import PantryOptions

from .fake_tandoor import FakeTandoor

ENTITY = "todo.tandoor_shopping_list"


@pytest.fixture(autouse=True)
async def london_evening(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    await hass.config.async_set_time_zone("Europe/London")
    freezer.move_to("2026-12-08T20:00:00+00:00")


def entry_with(config_entry: MockConfigEntry, **options: Any) -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        title=config_entry.title,
        unique_id=config_entry.unique_id,
        data=dict(config_entry.data),
        options=options,
    )


async def set_up(hass: HomeAssistant, entry: MockConfigEntry) -> TandoorData:
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    return entry.runtime_data


async def shown(hass: HomeAssistant) -> dict[str, dict[str, Any]]:
    """The to-do items by uid, as todo.get_items gives them."""
    result = await hass.services.async_call(
        "todo",
        "get_items",
        {},
        target={ATTR_ENTITY_ID: ENTITY},
        blocking=True,
        return_response=True,
    )
    return {item["uid"]: item for item in result[ENTITY]["items"]}


def summaries(items: dict[str, dict[str, Any]], *uids: str) -> dict[str, str]:
    return {uid: items[uid]["summary"] for uid in uids}


# -- reading the options ------------------------------------------------------------------------


def test_options_default_when_not_saved() -> None:
    assert PantryOptions.from_options({}) == PantryOptions("piece", None, frozenset())
    assert PantryOptions.from_options({}).location_ids is None


def test_options_as_saved() -> None:
    options = PantryOptions.from_options(
        {"count_unit": " pc ", "default_location": 3, "counted_locations": [1, 3]}
    )

    assert options == PantryOptions("pc", 3, frozenset({1, 3}))
    assert options.location_ids == {1, 3}
    # Cleared on the form: the default unit and every place again.
    cleared = {"count_unit": "", "default_location": None, "counted_locations": []}
    assert PantryOptions.from_options(cleared) == PantryOptions()


# -- the places that count ------------------------------------------------------------------------


async def test_every_place_of_our_household_counts_by_default(
    hass: HomeAssistant, tandoor: FakeTandoor, config_entry: MockConfigEntry
) -> None:
    await set_up(hass, config_entry)

    items = await shown(hass)

    assert summaries(items, "food-8", "food-11", "food-14", "food-15") == {
        "food-8": "onion — have enough",
        "food-11": "chicken breast — have enough",
        "food-14": "green beans — buy 100 g of 200 g",
        "food-15": "jasmine rice — check units",
    }
    assert items["food-11"]["description"] == (
        "For: Thai Green Curry (Mon) · "
        "Pantry: 650 g in Fridge, use by 11 Dec; 500 g in Freezer, use by 8 Mar"
    )


async def test_only_the_counted_places_count(
    hass: HomeAssistant, tandoor: FakeTandoor, config_entry: MockConfigEntry
) -> None:
    await set_up(hass, entry_with(config_entry, counted_locations=[2]))  # the Freezer only

    items = await shown(hass)

    assert summaries(items, "food-8", "food-11", "food-14", "food-15") == {
        "food-8": "onion — 2.33",  # in the Cupboard
        "food-11": "chicken breast — have enough",
        "food-14": "green beans — buy 100 g of 200 g",
        "food-15": "jasmine rice — 300 g",  # its 1 kg is in the Cupboard
    }
    assert items["food-11"]["description"] == (
        "For: Thai Green Curry (Mon) · Pantry: 500 g in Freezer, use by 8 Mar"
    )


async def test_a_place_of_another_household_never_counts(
    hass: HomeAssistant, tandoor: FakeTandoor, config_entry: MockConfigEntry
) -> None:
    """Next door's fridge (place 4) counts even less when chosen: it isn't ours."""
    tandoor.inventory = [e for e in tandoor.inventory if e["inventory_location"]["id"] == 4]
    await set_up(hass, entry_with(config_entry, counted_locations=[4]))

    items = await shown(hass)

    assert items["food-11"]["summary"] == "chicken breast — 500 g"


# -- the count unit -------------------------------------------------------------------------------


async def test_another_count_unit(
    hass: HomeAssistant, tandoor: FakeTandoor, config_entry: MockConfigEntry
) -> None:
    await set_up(hass, entry_with(config_entry, count_unit="tin"))

    items = await shown(hass)

    assert summaries(items, "food-4", "food-8", "food-13") == {
        "food-4": "chopped tomatoes — 1.33",  # tins are counted now
        "food-8": "onion — have enough",  # piece is a unit like any other now
        "food-13": "coconut milk — check units",
    }
    assert "Pantry: 3 piece in Cupboard" in items["food-8"]["description"]
    assert items["food-13"]["description"].endswith("Need 1 · Pantry has 800 ml")


async def test_pantry_in_the_count_unit_shows_as_a_bare_number(
    hass: HomeAssistant, tandoor: FakeTandoor, config_entry: MockConfigEntry
) -> None:
    tandoor.inventory.append(tandoor.pantry_entry(90, 15, "jasmine rice", 2, "piece"))
    await set_up(hass, config_entry)

    items = await shown(hass)

    assert items["food-15"]["description"] == (
        "For: Thai Green Curry (Mon) · Need 300 g · Pantry has 1 kg + 2"
    )


# -- the writer and actions see what the list shows -------------------------------------------------


async def test_writer_sees_the_items_the_list_shows(
    hass: HomeAssistant, tandoor: FakeTandoor, config_entry: MockConfigEntry
) -> None:
    entry = entry_with(config_entry, counted_locations=[2], count_unit="tin")
    data = await set_up(hass, entry)
    entity = hass.data["entity_components"]["todo"].get_entity(ENTITY)

    items = shown_items(entry)

    assert items == entity.items
    assert data.writer is not None
    assert {item.uid: item.summary for item in items}["food-8"] == "onion — 2.33 piece"


# -- a new day ------------------------------------------------------------------------------------


async def test_redrawn_after_midnight_when_a_pantry_entry_expires(
    hass: HomeAssistant,
    tandoor: FakeTandoor,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    tandoor.shopping.append(tandoor.shopping_entry(3001, 600, "zz-onion", 3))
    tandoor.inventory.append(
        tandoor.pantry_entry(91, 600, "zz-onion", 1, "piece", expires="2026-12-08")
    )
    await set_up(hass, config_entry)
    assert (await shown(hass))["food-600"]["summary"] == "zz-onion — buy 2 of 3"

    # Just before midnight it is still good today.
    freezer.move_to("2026-12-08T23:59:30+00:00")
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert (await shown(hass))["food-600"]["summary"] == "zz-onion — buy 2 of 3"

    # Nothing changed in Tandoor: only the redraw at 00:00:05 drops it.
    freezer.move_to("2026-12-09T00:00:06+00:00")
    async_fire_time_changed(hass, datetime.fromisoformat("2026-12-09T00:00:06+00:00"))
    await hass.async_block_till_done()

    items = await shown(hass)
    assert items["food-600"]["summary"] == "zz-onion — 3"
    assert items["food-600"].get("description") is None
