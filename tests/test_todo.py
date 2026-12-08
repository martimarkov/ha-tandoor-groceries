"""The to-do list: one item per food and state, its text, and writing changes back to Tandoor.

Time is frozen at 8 Dec 2026 20:00 UTC (London), when the fixtures were recorded, so the
Pantry's expiry dates mean what they meant then: the fridge's green beans went off on 7 Dec.

The recorded list (tests/fixtures/shopping_list_entry.json) has, among others: onion (food 8)
from Chilli (entry 1071, 1.3333 piece) and typed in (1073, 1 piece), with 3 in the Pantry;
beef mince (food 7, entry 1067, 500 g from Chilli); a ticked "zz-a1-oat milk" (food 107,
entry 1072).
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.components.todo import (
    TodoItem,
    TodoItemStatus,
    TodoListEntityFeature,
)
from homeassistant.config_entries import SOURCE_REAUTH
from homeassistant.const import ATTR_ENTITY_ID, ATTR_SUPPORTED_FEATURES
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from custom_components.tandoor_groceries.const import DOMAIN
from custom_components.tandoor_groceries.coordinator import TandoorData
from custom_components.tandoor_groceries.shopping.items import item_uid

from .conftest import UNIQUE_ID
from .fake_tandoor import FakeTandoor

ENTITY = "todo.tandoor_shopping_list"
WRITE_FEATURES = (
    TodoListEntityFeature.CREATE_TODO_ITEM
    | TodoListEntityFeature.UPDATE_TODO_ITEM
    | TodoListEntityFeature.DELETE_TODO_ITEM
)
SHOPPING = "/api/shopping-list-entry/"
FULL_READ = ("GET", f"{SHOPPING}?page_size=200", None)
GUARD = ("GET", "/api/user-preference/", None)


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


async def test_offers_add_change_and_delete(
    hass: HomeAssistant, tandoor: FakeTandoor, config_entry: MockConfigEntry
) -> None:
    await set_up(hass, config_entry)

    assert hass.states.get(ENTITY).attributes[ATTR_SUPPORTED_FEATURES] == WRITE_FEATURES


async def test_read_only_token_offers_no_changes(
    hass: HomeAssistant, tandoor: FakeTandoor, config_entry: MockConfigEntry
) -> None:
    tandoor.tokens[0]["scope"] = "read"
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


# -- writing back (A3) ----------------------------------------------------------------------------


def sent(mock: AiohttpClientMocker) -> list[tuple[str, str, Any]]:
    """Every request, in order: (method, path with query, JSON body)."""
    return [
        (method.upper(), f"{url.path}?{url.query_string}" if url.query_string else url.path, data)
        for method, url, data, _ in mock.mock_calls
    ]


async def todo(hass: HomeAssistant, service: str, **data: Any) -> None:
    await hass.services.async_call(
        "todo", service, data, target={ATTR_ENTITY_ID: ENTITY}, blocking=True
    )


async def refused(
    hass: HomeAssistant,
    service: str,
    *,
    kind: type[HomeAssistantError] = HomeAssistantError,
    **data: Any,
) -> str | None:
    with pytest.raises(kind) as raised:
        await todo(hass, service, **data)
    return raised.value.translation_key


@pytest.fixture
async def shown(
    hass: HomeAssistant,
    tandoor: FakeTandoor,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> TandoorData:
    """The integration set up, with the requests made so far forgotten."""
    data = await set_up(hass, config_entry)
    aioclient_mock.mock_calls.clear()
    return data


@pytest.mark.usefixtures("shown")
@pytest.mark.parametrize(
    ("typed", "body", "summary"),
    [
        ("2 zz-milk", {"food": {"name": "zz-milk"}, "unit": None, "amount": 2.0}, "zz-milk — 2"),
        ("500 g zz-flour", {"food": {"name": "zz-flour"}, "unit": {"name": "g"}, "amount": 500.0},
         "zz-flour — 500 g"),
        ("zz-salt", {"food": {"name": "zz-salt"}, "unit": None, "amount": 0.0}, "zz-salt"),
    ],
)
async def test_add(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, typed: str, body: dict, summary: str
) -> None:
    await todo(hass, "add_item", item=typed)

    assert sent(aioclient_mock) == [
        GUARD,
        ("POST", SHOPPING, body | {"checked": False}),
        FULL_READ,
    ]
    assert summary in {item["summary"] for item in await get_items(hass)}


@pytest.mark.usefixtures("shown")
async def test_add_finds_an_existing_food_by_name(
    hass: HomeAssistant, tandoor: FakeTandoor
) -> None:
    await todo(hass, "add_item", item="2 Beef Mince")

    items = by_uid(await get_items(hass))
    # The same food (7), so one item: 500 g and 2 (no unit) side by side.
    assert items["food-7"]["summary"] == "beef mince — 2 + 500 g"
    assert tandoor.created_foods == []


@pytest.mark.usefixtures("shown")
async def test_tick(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    await todo(hass, "update_item", item="food-8", status="completed")

    assert sent(aioclient_mock) == [
        GUARD,
        ("POST", f"{SHOPPING}bulk/", {"ids": [1071, 1073], "checked": True}),
        FULL_READ,
    ]
    items = by_uid(await get_items(hass))
    assert "food-8" not in items
    assert items["food-8-done"]["status"] == TodoItemStatus.COMPLETED


@pytest.mark.usefixtures("shown")
async def test_untick(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    await todo(hass, "update_item", item="food-107-done", status="needs_action")

    assert sent(aioclient_mock) == [
        GUARD,
        ("POST", f"{SHOPPING}bulk/", {"ids": [1072], "checked": False}),
        FULL_READ,
    ]
    items = by_uid(await get_items(hass))
    assert items["food-107"]["status"] == TodoItemStatus.NEEDS_ACTION


@pytest.mark.usefixtures("shown")
async def test_tick_by_summary_as_the_frontend_sends_it(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """The to-do card sends the summary back unchanged with the new status."""
    await todo(hass, "update_item", item="food-8", rename="onion — have enough", status="completed")

    assert ("POST", f"{SHOPPING}bulk/", {"ids": [1071, 1073], "checked": True}) in sent(
        aioclient_mock
    )


@pytest.mark.usefixtures("shown")
async def test_rename(
    hass: HomeAssistant, tandoor: FakeTandoor, aioclient_mock: AiohttpClientMocker
) -> None:
    await todo(hass, "update_item", item="food-8", rename="zz-red onion — have enough")

    assert sent(aioclient_mock) == [
        ("GET", f"{SHOPPING}1071/", None),
        ("GET", f"{SHOPPING}1073/", None),
        GUARD,
        ("PATCH", f"{SHOPPING}1071/", {"checked": False, "food": {"name": "zz-red onion"}}),
        ("PATCH", f"{SHOPPING}1073/", {"checked": False, "food": {"name": "zz-red onion"}}),
        FULL_READ,
    ]
    assert tandoor.renamed_foods == []  # no food was renamed, the entries moved
    (red_onion,) = tandoor.created_foods
    items = by_uid(await get_items(hass))
    assert "food-8" not in items
    # The Pantry holds "onion", not "zz-red onion": the whole amount is needed now.
    assert items[f"food-{red_onion['id']}"]["summary"] == "zz-red onion — 2.33"


@pytest.mark.usefixtures("shown")
async def test_amount_up_creates_a_manual_entry(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    await todo(hass, "update_item", item="food-7", rename="beef mince — 750 g")

    assert sent(aioclient_mock) == [
        ("GET", f"{SHOPPING}1067/", None),
        GUARD,
        (
            "POST",
            SHOPPING,
            {"food": {"name": "beef mince"}, "unit": {"name": "g"}, "amount": 250.0, "checked": False},
        ),
        FULL_READ,
    ]
    assert by_uid(await get_items(hass))["food-7"]["summary"] == "beef mince — 750 g"


@pytest.mark.usefixtures("shown")
async def test_amount_up_adds_to_the_manual_entry(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    await todo(hass, "update_item", item="food-8", rename="onion — 4")

    assert ("PATCH", f"{SHOPPING}1073/", {"checked": False, "amount": 2.6667}) in sent(
        aioclient_mock
    )


@pytest.mark.usefixtures("shown")
async def test_amount_down_takes_from_manual_first(
    hass: HomeAssistant, tandoor: FakeTandoor, aioclient_mock: AiohttpClientMocker
) -> None:
    await todo(hass, "update_item", item="food-8", rename="onion — 1")

    assert sent(aioclient_mock) == [
        ("GET", f"{SHOPPING}1071/", None),
        ("GET", f"{SHOPPING}1073/", None),
        GUARD,
        ("DELETE", f"{SHOPPING}1073/", None),
        ("PATCH", f"{SHOPPING}1071/", {"checked": False, "amount": 1.0}),
        FULL_READ,
    ]
    assert tandoor.entry(1071)["amount"] == 1.0
    assert by_uid(await get_items(hass))["food-8"]["summary"] == "onion — have enough"


@pytest.mark.usefixtures("shown")
async def test_delete(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    await todo(hass, "remove_item", item=["food-8", "food-107-done"])

    assert sent(aioclient_mock) == [
        GUARD,
        ("DELETE", f"{SHOPPING}1071/", None),
        ("DELETE", f"{SHOPPING}1072/", None),
        ("DELETE", f"{SHOPPING}1073/", None),
        FULL_READ,
    ]
    items = by_uid(await get_items(hass))
    assert "food-8" not in items
    assert "food-107-done" not in items


@pytest.mark.usefixtures("shown")
async def test_clear_completed(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    await todo(hass, "remove_completed_items")

    assert ("DELETE", f"{SHOPPING}1072/", None) in sent(aioclient_mock)
    assert await get_items(hass, status=[TodoItemStatus.COMPLETED]) == []


@pytest.mark.usefixtures("shown")
async def test_delete_of_an_entry_already_gone_counts_as_done(
    hass: HomeAssistant, tandoor: FakeTandoor
) -> None:
    tandoor.shopping = [e for e in tandoor.shopping if e["id"] != 1073]

    await todo(hass, "remove_item", item=["food-8"])

    assert "food-8" not in by_uid(await get_items(hass))


# -- the conflict rules -------------------------------------------------------------------------


@pytest.mark.usefixtures("shown")
async def test_changed_in_tandoor_since_drawn_is_refused(
    hass: HomeAssistant, tandoor: FakeTandoor, aioclient_mock: AiohttpClientMocker
) -> None:
    tandoor.touch(1073, amount=4.0)  # someone changed it in Tandoor

    # A ServiceValidationError: a conflict, not a fault, so Home Assistant doesn't log it.
    assert await refused(
        hass, "update_item", kind=ServiceValidationError, item="food-8", rename="zz-red onion"
    ) == ("changed_in_tandoor")

    assert sent(aioclient_mock) == [
        ("GET", f"{SHOPPING}1071/", None),
        ("GET", f"{SHOPPING}1073/", None),
        FULL_READ,  # nothing written, and the list read again
    ]
    assert by_uid(await get_items(hass))["food-8"]["summary"] == "onion — buy 2.33 of 5.33"


@pytest.mark.usefixtures("shown")
async def test_gone_from_tandoor_since_drawn_is_refused(
    hass: HomeAssistant, tandoor: FakeTandoor, aioclient_mock: AiohttpClientMocker
) -> None:
    tandoor.shopping = [e for e in tandoor.shopping if e["id"] != 1067]

    assert await refused(hass, "update_item", item="food-7", rename="beef mince — 1 kg") == (
        "mixed_units"
    )
    assert await refused(
        hass, "update_item", kind=ServiceValidationError, item="food-7", rename="beef mince — 1000 g"
    ) == ("changed_in_tandoor")

    assert sent(aioclient_mock) == [("GET", f"{SHOPPING}1067/", None), FULL_READ]
    assert "food-7" not in by_uid(await get_items(hass))


@pytest.mark.usefixtures("shown")
async def test_ticks_and_deletes_do_not_reread(
    hass: HomeAssistant, tandoor: FakeTandoor, aioclient_mock: AiohttpClientMocker
) -> None:
    """Doing them twice changes nothing, so a change in Tandoor meanwhile doesn't stop them."""
    tandoor.touch(1073, amount=4.0)

    await todo(hass, "update_item", item="food-8", status="completed")

    assert [path for _, path, _ in sent(aioclient_mock)] == [
        "/api/user-preference/",
        f"{SHOPPING}bulk/",
        f"{SHOPPING}?page_size=200",
    ]


async def test_item_not_shown_is_refused(
    hass: HomeAssistant, shown: TandoorData, aioclient_mock: AiohttpClientMocker
) -> None:
    entity = hass.data["entity_components"]["todo"].get_entity(ENTITY)

    with pytest.raises(ServiceValidationError) as raised:
        await entity.async_update_todo_item(
            TodoItem(uid="food-999", summary="ghost", status=TodoItemStatus.COMPLETED)
        )

    assert raised.value.translation_key == "changed_in_tandoor"
    assert aioclient_mock.mock_calls == []


@pytest.mark.usefixtures("shown")
async def test_two_quick_ticks_send_one(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Both found the item shown; the second waits, finds it ticked meanwhile, and is refused."""
    entity = hass.data["entity_components"]["todo"].get_entity(ENTITY)
    tick = TodoItem(uid="food-8", summary="onion — have enough", status=TodoItemStatus.COMPLETED)

    results = await asyncio.gather(
        entity.async_update_todo_item(tick),
        entity.async_update_todo_item(tick),
        return_exceptions=True,
    )

    errors = [r for r in results if isinstance(r, Exception)]
    assert len(errors) == 1
    assert errors[0].translation_key == "changed_in_tandoor"
    assert [path for _, path, _ in sent(aioclient_mock)].count(f"{SHOPPING}bulk/") == 1


@pytest.mark.usefixtures("shown")
@pytest.mark.parametrize(
    ("data", "key"),
    [
        ({"item": "food-8", "rename": "zz-red onion — 5"}, "one_change_at_a_time"),
        ({"item": "food-8", "rename": "onion — 5", "status": "completed"}, "one_change_at_a_time"),
        ({"item": "food-107-done", "rename": "zz-oat milk"}, "untick_first"),
        ({"item": "food-8", "rename": "onion — lots"}, "bad_amount"),
        ({"item": "food-8", "rename": "onion — 200 g"}, "mixed_units"),
    ],
)
async def test_refused_edits_send_nothing(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, data: dict, key: str
) -> None:
    assert await refused(hass, "update_item", **data) == key
    assert aioclient_mock.mock_calls == []


@pytest.mark.usefixtures("shown")
async def test_unchanged_text_sends_nothing(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    await todo(hass, "update_item", item="food-8", rename="Onion — have enough")

    assert aioclient_mock.mock_calls == []


@pytest.mark.usefixtures("shown")
async def test_failed_write_is_followed_by_a_full_read(
    hass: HomeAssistant, tandoor: FakeTandoor, aioclient_mock: AiohttpClientMocker
) -> None:
    tandoor.status[f"{SHOPPING}bulk/"] = 500

    assert await refused(hass, "update_item", item="food-8", status="completed") == "write_failed"
    assert sent(aioclient_mock)[-1] == FULL_READ


# -- a 403 on a write ------------------------------------------------------------------------


def notice(hass: HomeAssistant, key: str, entry: MockConfigEntry) -> ir.IssueEntry | None:
    return ir.async_get(hass).async_get_issue(DOMAIN, f"{key}_{entry.entry_id}")


def reauth_flows(hass: HomeAssistant) -> list[dict]:
    return [
        f for f in hass.config_entries.flow.async_progress() if f["context"]["source"] == SOURCE_REAUTH
    ]


@pytest.mark.usefixtures("shown")
async def test_read_only_token_raises_a_notice_not_reauth(
    hass: HomeAssistant,
    tandoor: FakeTandoor,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    tandoor.write_status = 403

    assert await refused(hass, "update_item", item="food-8", status="completed") == (
        "token_read_only"
    )

    assert [path for _, path, _ in sent(aioclient_mock)] == [
        "/api/user-preference/",
        f"{SHOPPING}bulk/",
        "/api/user-space/all_personal/",  # still answers: the token works, it can only read
        f"{SHOPPING}?page_size=200",
    ]
    issue = notice(hass, "token_read_only", config_entry)
    assert issue is not None
    assert issue.translation_placeholders == {"username": "alex"}
    await hass.async_block_till_done()
    assert reauth_flows(hass) == []

    # A new token with write access: the next change goes through and clears the notice.
    tandoor.write_status = None
    await todo(hass, "update_item", item="food-8", status="completed")
    assert notice(hass, "token_read_only", config_entry) is None


@pytest.mark.usefixtures("shown")
async def test_revoked_token_on_a_write_starts_reauth(
    hass: HomeAssistant, tandoor: FakeTandoor, config_entry: MockConfigEntry
) -> None:
    tandoor.write_status = 403
    tandoor.status["/api/user-space/all_personal/"] = 403

    assert await refused(hass, "update_item", item="food-8", status="completed") == "auth_failed"

    await hass.async_block_till_done()
    (flow,) = reauth_flows(hass)
    assert flow["context"]["entry_id"] == config_entry.entry_id
    assert notice(hass, "token_read_only", config_entry) is None


@pytest.mark.usefixtures("shown")
async def test_revoked_token_before_the_write_starts_reauth(
    hass: HomeAssistant, tandoor: FakeTandoor
) -> None:
    tandoor.fail_all(403)

    assert await refused(hass, "add_item", item="milk") == "auth_failed"

    await hass.async_block_till_done()
    assert len(reauth_flows(hass)) == 1
