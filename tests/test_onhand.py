"""Food "on hand": never touched by the shopping list (PLAN.md 3.5 rules 4-6), changed only by
the actions "We have it" and "Set on hand" (3.6).

- Every PATCH carries ``checked``: Tandoor treats a missing one as false, which clears
  ``completed_at`` and, with the user's ``shopping_add_onhand`` on, the food's on hand too.
- To-do edits send nothing to ``/api/food/``: on hand changes only through the actions.
- ``have_it`` runs the on-hand guard, deletes the line's open entries, sets on hand with
  ``food/batch_update``, records the food in the on-hand store, and reads the list again.
  ``set_on_hand`` sets or clears it, and the store follows.
- With ``shopping_add_onhand`` on, Home Assistant refuses every change and raises a notice;
  the setting is also checked at setup and every hour, which raises and clears the notice.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.const import ATTR_ENTITY_ID
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import issue_registry as ir
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from custom_components.tandoor_groceries.const import DOMAIN
from custom_components.tandoor_groceries.coordinator import TandoorData, shown_items
from custom_components.tandoor_groceries.onhand import store_key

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


async def todo(hass: HomeAssistant, service: str, **data: Any) -> None:
    await hass.services.async_call(
        "todo", service, data, target={ATTR_ENTITY_ID: ENTITY}, blocking=True
    )


def onhand_notice(hass: HomeAssistant, entry: MockConfigEntry) -> ir.IssueEntry | None:
    return ir.async_get(hass).async_get_issue(DOMAIN, f"add_onhand_on_{entry.entry_id}")


async def action(hass: HomeAssistant, service: str, **data: Any) -> None:
    await hass.services.async_call(DOMAIN, service, data, blocking=True)


def stored(hass_storage: dict[str, Any], entry: MockConfigEntry) -> dict[str, Any] | None:
    saved = hass_storage.get(store_key(entry.entry_id))
    return saved["data"] if saved else None


def writes(mock: AiohttpClientMocker) -> list[tuple[str, str, Any]]:
    return [
        (method.upper(), url.path, data)
        for method, url, data, _ in mock.mock_calls
        if method.upper() != "GET"
    ]


async def test_every_patch_has_checked_and_nothing_goes_to_food(
    hass: HomeAssistant,
    tandoor: FakeTandoor,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    await set_up(hass, config_entry)

    await todo(hass, "add_item", item="2 zz-milk")
    await todo(hass, "update_item", item="food-8", rename="onion — 4")  # up: PATCH the manual one
    await todo(hass, "update_item", item="food-8", rename="onion — 1")  # down: DELETE + PATCH
    await todo(hass, "update_item", item="food-7", rename="zz-lamb mince — 500 g")  # rename
    await todo(hass, "update_item", item="food-14", status="completed")  # tick
    await todo(hass, "update_item", item="food-14-done", status="needs_action")  # untick
    await todo(hass, "remove_item", item=["food-11"])

    patches = [body for method, _, body in writes(aioclient_mock) if method == "PATCH"]
    assert len(patches) == 3
    assert all("checked" in body for body in patches)
    assert all("id" not in body.get("food", {}) for body in patches)
    assert {method for method, _, _ in writes(aioclient_mock)} == {"POST", "PATCH", "DELETE"}
    assert not [url for _, url, _, _ in aioclient_mock.mock_calls if url.path.startswith("/api/food")]
    assert tandoor.renamed_foods == []


async def test_add_onhand_on_refuses_every_change_and_raises_a_notice(
    hass: HomeAssistant,
    tandoor: FakeTandoor,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    await set_up(hass, config_entry)
    tandoor.preference[0]["shopping_add_onhand"] = True  # turned on in Tandoor after setup
    aioclient_mock.mock_calls.clear()

    for service, data in (
        ("add_item", {"item": "2 zz-milk"}),
        ("update_item", {"item": "food-8", "status": "completed"}),
        ("update_item", {"item": "food-8", "rename": "onion — 4"}),
        ("remove_item", {"item": ["food-8"]}),
    ):
        with pytest.raises(HomeAssistantError) as raised:
            await todo(hass, service, **data)
        assert raised.value.translation_key == "add_onhand_on"
    for service, data in (
        ("have_it", {"item_id": "food-8"}),
        ("set_on_hand", {"food_id": 8, "on_hand": True}),
        ("set_on_hand", {"food": "onion", "on_hand": False}),
    ):
        with pytest.raises(HomeAssistantError) as raised:
            await action(hass, service, **data)
        assert raised.value.translation_key == "add_onhand_on"

    assert writes(aioclient_mock) == []
    issue = onhand_notice(hass, config_entry)
    assert issue is not None
    assert issue.is_fixable is False
    assert issue.translation_placeholders == {"username": "alex"}

    # Turned off again: the next change goes through and the notice goes.
    tandoor.preference[0]["shopping_add_onhand"] = False
    await todo(hass, "update_item", item="food-8", status="completed")
    assert onhand_notice(hass, config_entry) is None


async def hour_passes(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    freezer.tick(timedelta(hours=1, seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)


async def test_hourly_check_raises_and_clears_the_notice(
    hass: HomeAssistant,
    tandoor: FakeTandoor,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    await set_up(hass, config_entry)
    assert onhand_notice(hass, config_entry) is None

    tandoor.preference[0]["shopping_add_onhand"] = True
    await hour_passes(hass, freezer)
    assert onhand_notice(hass, config_entry) is not None

    tandoor.preference[0]["shopping_add_onhand"] = False
    await hour_passes(hass, freezer)
    assert onhand_notice(hass, config_entry) is None


async def test_check_at_setup_raises_the_notice(
    hass: HomeAssistant, tandoor: FakeTandoor, config_entry: MockConfigEntry
) -> None:
    """Turned on in Tandoor while Home Assistant was off: the notice is there from the start."""
    tandoor.preference[0]["shopping_add_onhand"] = True

    await set_up(hass, config_entry)

    assert onhand_notice(hass, config_entry) is not None


async def test_hourly_check_that_cannot_read_keeps_the_notice(
    hass: HomeAssistant,
    tandoor: FakeTandoor,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    tandoor.preference[0]["shopping_add_onhand"] = True
    await set_up(hass, config_entry)

    tandoor.status["/api/user-preference/"] = 500
    await hour_passes(hass, freezer)

    assert onhand_notice(hass, config_entry) is not None


# -- "We have it" and "Set on hand" (A4) ----------------------------------------------------------


async def test_have_it_deletes_then_sets_on_hand_then_remembers(
    hass: HomeAssistant,
    tandoor: FakeTandoor,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    hass_storage: dict[str, Any],
) -> None:
    data = await set_up(hass, config_entry)
    aioclient_mock.mock_calls.clear()

    await action(hass, "have_it", item_id="food-8")

    calls = [(method.upper(), url.path) for method, url, _, _ in aioclient_mock.mock_calls]
    assert calls[:4] == [
        ("GET", "/api/user-preference/"),  # the on-hand guard first
        ("DELETE", "/api/shopping-list-entry/1071/"),
        ("DELETE", "/api/shopping-list-entry/1073/"),
        ("PUT", "/api/food/batch_update/"),
    ]
    assert calls[4] == ("GET", "/api/shopping-list-entry/")  # then the list is read again
    assert tandoor.batch_updates == [{"foods": [8], "on_hand": True}]
    assert tandoor.on_hand == {8}
    assert [(f.food_id, f.name) for f in data.onhand.foods] == [(8, "onion")]
    assert stored(hass_storage, config_entry) == {
        "8": {"name": "onion", "since": "2026-12-08T20:00:00+00:00"}
    }
    assert "food-8" not in {item.uid for item in shown_items(config_entry)}
    state = hass.states.get(ENTITY)
    assert state.state == "10"


async def test_have_it_by_food_takes_its_open_line_too(
    hass: HomeAssistant,
    tandoor: FakeTandoor,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    await set_up(hass, config_entry)

    await action(hass, "have_it", food_id=7)  # beef mince, open on the list

    assert [(m, path) for m, path, _ in writes(aioclient_mock)] == [
        ("DELETE", "/api/shopping-list-entry/1067/"),
        ("PUT", "/api/food/batch_update/"),
    ]
    assert tandoor.on_hand == {7}


async def test_have_it_for_a_food_not_on_the_list(
    hass: HomeAssistant,
    tandoor: FakeTandoor,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Oat milk (107) is only ticked: nothing to delete; Tandoor is asked for its name."""
    data = await set_up(hass, config_entry)

    await action(hass, "have_it", food_id=107)

    assert [(m, path) for m, path, _ in writes(aioclient_mock)] == [
        ("PUT", "/api/food/batch_update/")
    ]
    assert tandoor.entry(1072)["checked"] is True  # the ticked line stays
    assert [(f.food_id, f.name) for f in data.onhand.foods] == [(107, "zz-a1-oat milk")]


@pytest.mark.parametrize(
    ("data", "key"),
    [
        ({"item_id": "food-107-done"}, "not_an_open_item"),  # a ticked line
        ({"item_id": "onion"}, "not_an_open_item"),
        ({"item_id": "food-999"}, "changed_in_tandoor"),  # not on the list (any more)
        ({"food_id": 999}, "food_not_found"),
    ],
)
async def test_have_it_refusals_send_nothing(
    hass: HomeAssistant,
    tandoor: FakeTandoor,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    data: dict[str, Any],
    key: str,
) -> None:
    runtime = await set_up(hass, config_entry)

    with pytest.raises(ServiceValidationError) as raised:
        await action(hass, "have_it", **data)

    assert raised.value.translation_key == key
    assert writes(aioclient_mock) == []
    assert runtime.onhand.foods == []


async def test_have_it_needs_one_of_line_or_food(
    hass: HomeAssistant, tandoor: FakeTandoor, config_entry: MockConfigEntry
) -> None:
    await set_up(hass, config_entry)

    for data in ({}, {"item_id": "food-8", "food_id": 8}):
        with pytest.raises(Exception, match="exactly one"):
            await action(hass, "have_it", **data)


async def test_set_on_hand_then_need_it_again(
    hass: HomeAssistant,
    tandoor: FakeTandoor,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    hass_storage: dict[str, Any],
) -> None:
    data = await set_up(hass, config_entry)
    aioclient_mock.mock_calls.clear()

    await action(hass, "set_on_hand", food="ONION", on_hand=True)  # by name, any case
    assert tandoor.on_hand == {8}
    assert [(f.food_id, f.name) for f in data.onhand.foods] == [(8, "onion")]
    await action(hass, "set_on_hand", food_id=14, on_hand=True)
    assert [f.name for f in data.onhand.foods] == ["green beans", "onion"]

    await action(hass, "set_on_hand", food_id=8, on_hand=False)  # "Need it again"

    assert tandoor.on_hand == {14}
    assert tandoor.batch_updates == [
        {"foods": [8], "on_hand": True},
        {"foods": [14], "on_hand": True},
        {"foods": [8], "on_hand": False},
    ]
    assert [f.name for f in data.onhand.foods] == ["green beans"]
    assert set(stored(hass_storage, config_entry)) == {"14"}
    # The list itself isn't touched: no shopping-list writes and no re-read.
    assert {(m, path) for m, path, _ in writes(aioclient_mock)} == {
        ("PUT", "/api/food/batch_update/")
    }
    assert not [
        url for _, url, _, _ in aioclient_mock.mock_calls if url.path == "/api/shopping-list-entry/"
    ]


async def test_set_on_hand_for_an_unknown_food(
    hass: HomeAssistant,
    tandoor: FakeTandoor,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    await set_up(hass, config_entry)

    for data in ({"food": "zz-unicorn"}, {"food_id": 999}):
        with pytest.raises(ServiceValidationError) as raised:
            await action(hass, "set_on_hand", on_hand=True, **data)
        assert raised.value.translation_key == "food_not_found"
    assert writes(aioclient_mock) == []


async def test_on_hand_with_a_read_only_token(
    hass: HomeAssistant, tandoor: FakeTandoor, config_entry: MockConfigEntry
) -> None:
    data = await set_up(hass, config_entry)
    tandoor.write_status = 403  # reads still work

    with pytest.raises(HomeAssistantError) as raised:
        await action(hass, "set_on_hand", food_id=8, on_hand=True)

    assert raised.value.translation_key == "token_read_only"
    assert data.onhand.foods == []
    assert ir.async_get(hass).async_get_issue(DOMAIN, f"token_read_only_{config_entry.entry_id}")


async def test_the_on_hand_list_is_kept_and_removed_with_the_entry(
    hass: HomeAssistant,
    tandoor: FakeTandoor,
    config_entry: MockConfigEntry,
    hass_storage: dict[str, Any],
) -> None:
    await set_up(hass, config_entry)
    await action(hass, "set_on_hand", food_id=8, on_hand=True)

    await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done()
    assert [f.name for f in config_entry.runtime_data.onhand.foods] == ["onion"]

    await hass.config_entries.async_remove(config_entry.entry_id)
    await hass.async_block_till_done()
    assert stored(hass_storage, config_entry) is None


# -- the nightly check (answer 29) ------------------------------------------------------------


async def night_falls(hass: HomeAssistant, freezer: FrozenDateTimeFactory, when: str) -> None:
    freezer.move_to(when)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)


async def test_the_nightly_check_follows_tandoor(
    hass: HomeAssistant,
    tandoor: FakeTandoor,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    data = await set_up(hass, config_entry)
    store = data.onhand
    await store.async_mark(8, "onion")  # still on hand in Tandoor
    await store.async_mark(12, "green curry paste")  # cleared in Tandoor itself
    await store.async_mark(13, "coconut milk")  # deleted from Tandoor since
    await store.async_mark(14, "green beans")  # Tandoor can't answer for it tonight
    await store.async_mark(11, "chicken")  # renamed in Tandoor to "chicken breast"
    since = {food.food_id: food.since for food in store.foods}
    tandoor.on_hand = {8, 11, 13, 14}
    tandoor.status["/api/food/13/"] = 404
    tandoor.status["/api/food/14/"] = 500
    assert hass.states.get("sensor.tandoor_on_hand").state == "5"

    await night_falls(hass, freezer, "2026-12-09T03:09:59+00:00")  # not yet
    assert len(store.foods) == 5

    await night_falls(hass, freezer, "2026-12-09T03:10:00+00:00")  # 03:10 in London

    assert [(food.food_id, food.name) for food in store.foods] == [
        (11, "chicken breast"),
        (14, "green beans"),
        (8, "onion"),
    ]
    assert {food.food_id: food.since for food in store.foods} == {
        key: since[key] for key in (8, 11, 14)
    }
    state = hass.states.get("sensor.tandoor_on_hand")
    assert (state.state, state.attributes["foods"]) == (
        "3",
        ["chicken breast", "green beans", "onion"],
    )

    # The next night Tandoor answers for the green beans again, cleared since.
    tandoor.status.clear()
    tandoor.on_hand.discard(14)
    await night_falls(hass, freezer, "2026-12-10T03:10:00+00:00")

    assert [food.name for food in store.foods] == ["chicken breast", "onion"]


async def test_the_nightly_check_only_reads(
    hass: HomeAssistant,
    tandoor: FakeTandoor,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    data = await set_up(hass, config_entry)
    await data.onhand.async_mark(8, "onion")
    tandoor.on_hand = {8}
    aioclient_mock.mock_calls.clear()

    await night_falls(hass, freezer, "2026-12-09T03:10:00+00:00")

    food_calls = [(method, url.path) for method, url, _, _ in aioclient_mock.mock_calls
                  if url.path.startswith("/api/food/")]
    assert food_calls == [("GET", "/api/food/8/")]
