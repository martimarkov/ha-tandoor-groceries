"""The read-only to-do list: one item per food and state, ids, summaries and descriptions.

Time is frozen at 8 Dec 2026 20:00 UTC (London), when the fixtures were recorded, so the
Pantry's expiry dates mean what they meant then: the fridge's green beans went off on 7 Dec.
"""

from __future__ import annotations

from typing import Any

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.components.todo import TodoItemStatus, TodoListEntityFeature
from homeassistant.const import ATTR_ENTITY_ID, ATTR_SUPPORTED_FEATURES
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant.common import MockConfigEntry

from custom_components.tandoor_groceries.const import DOMAIN
from custom_components.tandoor_groceries.coordinator import TandoorData
from custom_components.tandoor_groceries.shopping.items import item_uid

from .conftest import UNIQUE_ID
from .fake_tandoor import FakeTandoor

ENTITY = "todo.tandoor_shopping_list"


@pytest.fixture(autouse=True)
async def london_evening(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    await hass.config.async_set_time_zone("Europe/London")
    freezer.move_to("2026-12-08T20:00:00+00:00")


async def set_up(hass: HomeAssistant, entry: MockConfigEntry) -> TandoorData:
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    return entry.runtime_data


async def get_items(hass: HomeAssistant, **data: Any) -> list[dict[str, Any]]:
    result = await hass.services.async_call(
        "todo",
        "get_items",
        data,
        target={ATTR_ENTITY_ID: ENTITY},
        blocking=True,
        return_response=True,
    )
    return result[ENTITY]["items"]


def by_uid(items: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {item["uid"]: item for item in items}


# -- the entity ---------------------------------------------------------------------------------


async def test_entity_and_device(
    hass: HomeAssistant, tandoor: FakeTandoor, config_entry: MockConfigEntry
) -> None:
    await set_up(hass, config_entry)

    entity = er.async_get(hass).async_get(ENTITY)
    assert entity is not None
    assert entity.unique_id == f"{UNIQUE_ID}-shopping_list"
    assert entity.translation_key == "shopping_list"
    device = dr.async_get(hass).async_get(entity.device_id)
    assert device is not None
    assert device.name == "Tandoor"
    assert device.identifiers == {(DOMAIN, UNIQUE_ID)}
    assert device.entry_type is dr.DeviceEntryType.SERVICE

    state = hass.states.get(ENTITY)
    assert state is not None
    assert state.attributes["friendly_name"] == "Tandoor Shopping list"
    # The state is the number of open items: 12 foods, one of them only ticked.
    assert state.state == "11"


async def test_read_only(
    hass: HomeAssistant, tandoor: FakeTandoor, config_entry: MockConfigEntry
) -> None:
    await set_up(hass, config_entry)

    assert hass.states.get(ENTITY).attributes[ATTR_SUPPORTED_FEATURES] == 0
    for service, data in (
        ("add_item", {"item": "milk"}),
        ("update_item", {"item": item_uid(8, False), "status": "completed"}),
        ("remove_item", {"item": [item_uid(8, False)]}),
    ):
        with pytest.raises(HomeAssistantError):
            await hass.services.async_call(
                "todo", service, data, target={ATTR_ENTITY_ID: ENTITY}, blocking=True
            )
    assert TodoListEntityFeature(0) == 0


# -- items ----------------------------------------------------------------------------------


async def test_one_item_per_food_and_state(
    hass: HomeAssistant, tandoor: FakeTandoor, config_entry: MockConfigEntry
) -> None:
    await set_up(hass, config_entry)

    items = await get_items(hass)
    uids = [item["uid"] for item in items]

    assert len(uids) == len(set(uids)) == 12
    assert all(uid.startswith("food-") for uid in uids)
    # Onion has two open entries (Chilli and typed by hand): one item, amounts added up.
    onion = by_uid(items)["food-8"]
    assert onion["summary"] == "onion — have enough"  # 2.33 needed, 3 in the Pantry
    assert onion["status"] == TodoItemStatus.NEEDS_ACTION
    done = by_uid(items)["food-107-done"]
    assert done["summary"] == "zz-a1-oat milk — 2"
    assert done["status"] == TodoItemStatus.COMPLETED
    assert done["completed"] is not None
    assert "food-107" not in by_uid(items)


async def test_summaries_and_descriptions(
    hass: HomeAssistant, tandoor: FakeTandoor, config_entry: MockConfigEntry
) -> None:
    await set_up(hass, config_entry)

    items = by_uid(await get_items(hass))

    assert {uid: item["summary"] for uid, item in items.items()} == {
        "food-7": "beef mince — 500 g",
        "food-11": "chicken breast — have enough",
        "food-30": "chilli powder — 1.33 tsp",
        "food-4": "chopped tomatoes — 1.33 tin",
        "food-13": "coconut milk — check units",
        "food-12": "green curry paste — check units",
        "food-14": "green beans — buy 100 g of 200 g",
        "food-15": "jasmine rice — check units",
        "food-29": "kidney beans — 1.33 tin",
        "food-8": "onion — have enough",
        "food-107-done": "zz-a1-oat milk — 2",
        "food-108": "zz-a1-sea salt",
    }
    # The fridge's beans are past their date; only the freezer's count.
    assert items["food-14"]["description"] == (
        "For: Thai Green Curry (Mon) · Pantry: 100 g in Freezer, use by 6 Feb"
    )
    assert items["food-15"]["description"] == (
        "For: Thai Green Curry (Mon) · Need 300 g · Pantry has 1 kg"
    )
    # Next door's chicken (another household) doesn't count.
    assert "Next door" not in items["food-11"]["description"]
    assert items["food-8"]["description"].startswith("For: Chilli con Carne (Wed) · Pantry: 3 in")
    assert items["food-108"].get("description") is None


async def test_several_units_make_one_item(
    hass: HomeAssistant, tandoor: FakeTandoor, config_entry: MockConfigEntry
) -> None:
    tandoor.shopping += [
        tandoor.shopping_entry(
            3001, 400, "zz-flour", 500, "g", recipe="zz-bread", day="2026-12-10"
        ),
        tandoor.shopping_entry(3002, 400, "zz-flour", 1, "kg"),
        tandoor.shopping_entry(3003, 400, "zz-flour", 2, "tbsp", checked=True),
        tandoor.shopping_entry(3004, 400, "zz-flour", 100, "g", checked=True),
    ]
    await set_up(hass, config_entry)

    items = by_uid(await get_items(hass))

    assert items["food-400"]["summary"] == "zz-flour — 500 g + 1 kg"
    assert items["food-400"]["description"] == "For: zz-bread (Thu)"
    assert items["food-400-done"]["summary"] == "zz-flour — 100 g + 2 tbsp"
    assert items["food-400-done"]["status"] == TodoItemStatus.COMPLETED


async def test_snapshot_keeps_the_entries_behind_each_item(
    hass: HomeAssistant, tandoor: FakeTandoor, config_entry: MockConfigEntry
) -> None:
    await set_up(hass, config_entry)
    entity = hass.data["entity_components"]["todo"].get_entity(ENTITY)

    onion = next(item for item in entity.items if item.uid == "food-8")

    assert [entry_id for entry_id, _ in onion.snapshot] == [1071, 1073]
    assert all(updated is not None for _, updated in onion.snapshot)


async def test_status_filter(
    hass: HomeAssistant, tandoor: FakeTandoor, config_entry: MockConfigEntry
) -> None:
    await set_up(hass, config_entry)

    done = await get_items(hass, status=[TodoItemStatus.COMPLETED])

    assert [item["uid"] for item in done] == ["food-107-done"]


# -- following Tandoor ----------------------------------------------------------------------


async def test_list_changes_show_after_a_read(
    hass: HomeAssistant, tandoor: FakeTandoor, config_entry: MockConfigEntry
) -> None:
    data = await set_up(hass, config_entry)
    later = "2026-12-08T19:59:00.000000Z"
    tandoor.timestamp = "2026-12-08T20:00:00.000000+00:00"
    tandoor.shopping.append(
        tandoor.shopping_entry(
            3010, 401, "zz-milk", 2, recipe="zz-porridge", day="2026-12-09", updated_at=later
        )
    )
    for entry in tandoor.shopping:
        if entry["food"]["id"] == 7:  # beef mince ticked in Tandoor
            entry.update(checked=True, completed_at=later, updated_at=later)

    await data.shopping.async_refresh()
    await hass.async_block_till_done()

    items = by_uid(await get_items(hass))
    assert items["food-401"]["summary"] == "zz-milk — 2"
    assert items["food-401"]["description"] == "For: zz-porridge (Wed)"
    assert "food-7" not in items
    assert items["food-7-done"]["status"] == TodoItemStatus.COMPLETED
    assert hass.states.get(ENTITY).state == "11"  # +milk, -mince


async def test_pantry_changes_show(
    hass: HomeAssistant, tandoor: FakeTandoor, config_entry: MockConfigEntry
) -> None:
    data = await set_up(hass, config_entry)
    tandoor.inventory = [i for i in tandoor.inventory if i["food"]["name"] != "green beans"]

    await data.pantry.async_refresh()
    await hass.async_block_till_done()

    items = by_uid(await get_items(hass))
    assert items["food-14"]["summary"] == "green beans — 200 g"


async def test_unavailable_when_the_list_cannot_be_read(
    hass: HomeAssistant, tandoor: FakeTandoor, config_entry: MockConfigEntry
) -> None:
    data = await set_up(hass, config_entry)
    tandoor.status["/api/shopping-list-entry/"] = 500

    await data.shopping.async_refresh()
    await hass.async_block_till_done()

    assert hass.states.get(ENTITY).state == "unavailable"


def test_item_uids() -> None:
    assert item_uid(12, False) == "food-12"
    assert item_uid(12, True) == "food-12-done"
