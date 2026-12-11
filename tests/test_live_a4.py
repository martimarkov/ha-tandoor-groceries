"""Live Pantry and on-hand tests against the local throwaway Tandoor (milestone A4).

Opt in with ``uv run pytest -m live``. Only the local test Tandoor is used (``local_tandoor()``
refuses any address other than 127.0.0.1 or localhost), as test user alex, whose token is read
from the tokens file and never printed. sam's token is read the same way, only to see that on
hand is set for the whole household.

The integration runs in an in-process Home Assistant, pointed at the local Tandoor, with the
Cupboard as its default Pantry place. Changes go through Home Assistant's actions and the to-do
list; Tandoor is then read directly to see what happened.

Everything made is named ``zz-ha-a4-``. The clean-up runs also when a test fails: it deletes the
``zz-ha-a4-`` shopping entries and Pantry entries, clears on hand for the ``zz-ha-a4-`` foods and
deletes those foods, then checks that nothing is left, that no Pantry place or unit was made or
renamed, and that alex's "add to on hand when ticked" is still off. Only this clean-up deletes
Pantry entries; the integration itself only ever creates them.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

import aiohttp
import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    ATTR_ENTITY_ID,
    CONF_API_TOKEN,
    CONF_SCAN_INTERVAL,
    CONF_URL,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from pytest_homeassistant.common import MockConfigEntry
from yarl import URL

from custom_components.tandoor_groceries.const import (
    CONF_COUNT_UNIT,
    CONF_COUNTED_LOCATIONS,
    CONF_DEFAULT_LOCATION,
    CONF_USER_ID,
    CONF_USERNAME,
    DOMAIN,
)
from custom_components.tandoor_groceries.tandoor.api import TandoorClient

from .test_live import TOKENS_FILE, local_tandoor
from .test_live_write import Raw

pytestmark = [pytest.mark.live, pytest.mark.usefixtures("socket_enabled")]

PREFIX = "zz-ha-a4-"
ONION = f"{PREFIX}onion"
TOMATOES = f"{PREFIX}tomatoes"
RICE = f"{PREFIX}rice"
ENTITY = "todo.tandoor_shopping_list"
ON_HAND = "sensor.tandoor_on_hand"
NOTE = f"ha-delivery {PREFIX}shop 1 food rice"


@dataclass
class Live:
    """The local Tandoor and the integration set up against it."""

    hass: HomeAssistant
    raw: Raw
    sam: Raw
    client: TandoorClient
    cupboard: dict[str, Any]


# -- fixtures -----------------------------------------------------------------------------------


@pytest.fixture
async def live(hass: HomeAssistant) -> AsyncIterator[Live]:
    base_url, token = local_tandoor()
    if URL(base_url).host not in ("127.0.0.1", "localhost"):  # local_tandoor() checks too
        pytest.fail(f"Refusing {base_url}")
    sam_token = json.loads(TOKENS_FILE.read_text())["users"]["sam"]["token"]
    async with aiohttp.ClientSession() as session:
        client = TandoorClient(session, base_url, token)
        try:
            space = await client.get_user_space()
        except Exception as err:  # noqa: BLE001
            pytest.skip(f"The local Tandoor isn't answering at {base_url}: {err}")
        raw = Raw(session, base_url, token)
        sam = Raw(session, base_url, sam_token)
        preference = await client.get_user_preference()
        assert preference.shopping_add_onhand is False, "alex's add-to-on-hand must start off"
        await _assert_clean(raw)
        places_before = await raw.results("/api/inventory-location/?page_size=200")
        units_before = await raw.results("/api/unit/?page_size=200")
        assert space.household is not None
        cupboard = next(
            p
            for p in places_before
            if p["name"] == "Cupboard" and p["household_id"] == space.household.id
        )

        entry: MockConfigEntry | None = None
        try:
            entry = MockConfigEntry(
                domain=DOMAIN,
                title=f"{space.display_name} (local)",
                unique_id=f"{URL(base_url).host_port_subcomponent}-{space.user_id}",
                data={
                    CONF_URL: base_url,
                    CONF_API_TOKEN: token,
                    CONF_USER_ID: space.user_id,
                    CONF_USERNAME: space.username,
                },
                options={
                    CONF_SCAN_INTERVAL: 60,
                    CONF_COUNT_UNIT: "piece",
                    CONF_DEFAULT_LOCATION: cupboard["id"],
                    CONF_COUNTED_LOCATIONS: [],
                },
            )
            entry.add_to_hass(hass)
            await hass.config_entries.async_setup(entry.entry_id)
            await hass.async_block_till_done(wait_background_tasks=True)
            assert entry.state is ConfigEntryState.LOADED

            yield Live(hass=hass, raw=raw, sam=sam, client=client, cupboard=cupboard)
        finally:
            if entry is not None and entry.state is ConfigEntryState.LOADED:
                await hass.config_entries.async_unload(entry.entry_id)
                await hass.async_block_till_done()
            await _clean_up(raw)
            # Nothing the integration sent made or renamed a Pantry place or a unit.
            assert await raw.results("/api/inventory-location/?page_size=200") == places_before
            assert {u["id"] for u in await raw.results("/api/unit/?page_size=200")} == {
                u["id"] for u in units_before
            }
            assert (await client.get_user_preference()).shopping_add_onhand is False


async def _zz_foods(tandoor: Raw) -> list[dict[str, Any]]:
    return [
        f
        for f in await tandoor.results(f"/api/food/?query={quote(PREFIX)}&page_size=100")
        if f["name"].startswith(PREFIX)
    ]


async def _zz_pantry(tandoor: Raw) -> list[dict[str, Any]]:
    return [
        e
        for e in await tandoor.results("/api/inventory-entry/?empty=1&page_size=200")
        if e.get("food") and e["food"]["name"].startswith(PREFIX)
    ]


async def _clean_up(tandoor: Raw) -> None:
    """Delete everything zz-ha-a4-: shopping entries, Pantry entries, on hand, foods."""
    for entry in await tandoor.results("/api/shopping-list-entry/?page_size=200"):
        if entry["food"]["name"].startswith(PREFIX):
            await tandoor("DELETE", f"/api/shopping-list-entry/{entry['id']}/", ok404=True)
    for item in await _zz_pantry(tandoor):  # the test's own clean-up; never the integration
        await tandoor("DELETE", f"/api/inventory-entry/{item['id']}/", ok404=True)
    foods = await _zz_foods(tandoor)
    if foods:
        ids = [f["id"] for f in foods]
        await tandoor("PUT", "/api/food/batch_update/", {"foods": ids, "on_hand": False})
        assert not any(f["food_onhand"] for f in await _zz_foods(tandoor))
    for food in foods:
        await tandoor("DELETE", f"/api/food/{food['id']}/", ok404=True)
    await _assert_clean(tandoor)


async def _assert_clean(tandoor: Raw) -> None:
    entries = [
        e["id"]
        for e in await tandoor.results("/api/shopping-list-entry/?page_size=200")
        if e["food"]["name"].startswith(PREFIX)
    ]
    pantry = [e["id"] for e in await _zz_pantry(tandoor)]
    foods = [f["name"] for f in await _zz_foods(tandoor)]
    assert (entries, pantry, foods) == ([], [], []), "zz-ha-a4- things left over"


# -- helpers ------------------------------------------------------------------------------------


async def action(hass: HomeAssistant, service: str, **data: Any) -> dict[str, Any] | None:
    return await hass.services.async_call(
        DOMAIN, service, data, blocking=True, return_response=service == "book_in"
    )


async def add_item(hass: HomeAssistant, text: str) -> None:
    await hass.services.async_call(
        "todo", "add_item", {"item": text}, target={ATTR_ENTITY_ID: ENTITY}, blocking=True
    )


async def items(hass: HomeAssistant) -> dict[str, dict[str, Any]]:
    """The zz-ha-a4- open items Home Assistant shows, by the summary's food name."""
    result = await hass.services.async_call(
        "todo",
        "get_items",
        {"status": ["needs_action"]},
        target={ATTR_ENTITY_ID: ENTITY},
        blocking=True,
        return_response=True,
    )
    return {
        item["summary"].split(" — ")[0]: item
        for item in result[ENTITY]["items"]
        if item["summary"].startswith(PREFIX)
    }


async def food(tandoor: Raw, name: str) -> dict[str, Any]:
    (found,) = [f for f in await _zz_foods(tandoor) if f["name"] == name]
    return found


async def shopping(live: Live, name: str) -> list[int]:
    listed = await live.client.get_shopping_entries()
    return [e.id for e in listed.entries if e.food.name == name]


# -- the cases ----------------------------------------------------------------------------------


async def test_book_in_refuses_a_food_tandoor_does_not_have(live: Live) -> None:
    """A typo mustn't make a new food (answer 28)."""
    with pytest.raises(ServiceValidationError) as raised:
        await action(live.hass, "book_in", food=RICE, amount=2, unit="kg", note=NOTE)

    assert raised.value.translation_key == "food_not_found"
    assert await _zz_pantry(live.raw) == []
    assert [f["name"] for f in await _zz_foods(live.raw)] == []


async def test_book_in_twice_with_one_note_gives_one_entry(live: Live) -> None:
    await add_item(live.hass, f"1 {RICE}")  # the food, as a typed-in line makes it
    first = await action(live.hass, "book_in", food=RICE, amount=2, unit="kg", note=NOTE)
    second = await action(live.hass, "book_in", food=RICE, amount=2, unit="kg", note=NOTE)

    assert first["created"] is True
    assert second == {"created": False, "entry_id": first["entry_id"]}
    (entry,) = await _zz_pantry(live.raw)
    assert entry["id"] == first["entry_id"]
    assert (entry["food"]["name"], entry["amount"], entry["unit"]["name"]) == (RICE, 2.0, "kg")
    assert entry["note"] == NOTE
    assert entry["inventory_location"]["id"] == live.cupboard["id"]
    assert entry["inventory_location"]["name"] == "Cupboard"
    # Tandoor logged it as one "add".
    logs = await live.raw.results(f"/api/inventory-log/?entry_id={entry['id']}")
    assert [log["booking_type"] for log in logs] == ["add"]


async def test_one_onion_in_the_pantry_against_three_needed(live: Live) -> None:
    await add_item(live.hass, f"3 {ONION}")

    result = await action(live.hass, "book_in", food=ONION, amount=1)

    assert result["created"] is True
    (entry,) = await _zz_pantry(live.raw)
    assert entry["unit"]["name"] == "piece"  # the count unit
    shown = (await items(live.hass))[ONION]
    assert shown["summary"] == f"{ONION} — buy 2 of 3"
    assert shown["description"] == "Pantry: 1 in Cupboard"


async def test_a_tin_against_grams_needs_checking(live: Live) -> None:
    await add_item(live.hass, f"200 g {TOMATOES}")

    await action(live.hass, "book_in", food=TOMATOES, amount=1, unit="tin")

    shown = (await items(live.hass))[TOMATOES]
    assert shown["summary"] == f"{TOMATOES} — check units"
    assert shown["description"] == "Need 200 g · Pantry has 1 tin"


async def test_have_it_then_need_it_again(live: Live) -> None:
    await add_item(live.hass, f"3 {ONION}")
    await add_item(live.hass, f"1 {ONION}")  # a second entry on the same line
    shown = (await items(live.hass))[ONION]
    assert shown["summary"] == f"{ONION} — 4"
    assert len(await shopping(live, ONION)) == 2
    onion = await food(live.raw, ONION)
    assert onion["food_onhand"] is False

    await action(live.hass, "have_it", item_id=shown["uid"])

    assert await shopping(live, ONION) == []
    assert ONION not in await items(live.hass)
    assert (await food(live.raw, ONION))["food_onhand"] is True
    # On hand is for the household: sam sees it too.
    assert (await food(live.sam, ONION))["food_onhand"] is True
    state = live.hass.states.get(ON_HAND)
    assert (state.state, state.attributes["foods"]) == ("1", [ONION])

    await action(live.hass, "set_on_hand", food_id=onion["id"], on_hand=False)

    assert (await food(live.raw, ONION))["food_onhand"] is False
    assert (await food(live.sam, ONION))["food_onhand"] is False
    state = live.hass.states.get(ON_HAND)
    assert (state.state, state.attributes["foods"]) == ("0", [])


async def test_set_on_hand_by_name(live: Live) -> None:
    await add_item(live.hass, f"1 tin {TOMATOES}")  # makes the food

    await action(live.hass, "set_on_hand", food=TOMATOES.upper(), on_hand=True)
    assert (await food(live.raw, TOMATOES))["food_onhand"] is True

    await action(live.hass, "set_on_hand", food=TOMATOES, on_hand=False)
    assert (await food(live.raw, TOMATOES))["food_onhand"] is False
