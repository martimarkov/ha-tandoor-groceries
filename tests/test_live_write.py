"""Live write-back tests against the local throwaway Tandoor (milestone A3).

Opt in with ``uv run pytest -m live``. Only the local test Tandoor is used (``local_tandoor()``
refuses any address other than 127.0.0.1 or localhost), as test user alex, whose token is read
from the tokens file and never printed.

Each test sets up:
- a recipe ``zz-ha-a3-stew`` (2 servings) with ``zz-ha-a3-onion`` 2 piece and ``zz-ha-a3-flour``
  200 g, and two meal plans for it with "add to shopping list" on (20 and 22 Dec), so the list
  holds onion 4 (2 + 2) and flour 400 g (200 + 200);
- the integration itself, in an in-process Home Assistant, pointed at the local Tandoor.

Changes are made through the to-do list, so Home Assistant's services, the entity, the writer
(writer.py), the edit planning (shopping/edits.py) and the client all take part. Tandoor is then
read directly to see what happened. Afterwards everything ``zz-ha-a3-`` is deleted again (the
entries, the meal plans, the recipe with its steps and ingredients, the foods), also when a test
fails, and the clean-up checks that nothing is left. A test that turns on alex's
``shopping_add_onhand`` turns it off again in a ``finally``; a throwaway read-only token is
deleted the same way.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import quote

import aiohttp
import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import ATTR_ENTITY_ID, CONF_API_TOKEN, CONF_URL
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from pytest_homeassistant.common import MockConfigEntry
from yarl import URL

from custom_components.tandoor_groceries.config_flow import CheckFailed, check_tandoor
from custom_components.tandoor_groceries.const import (
    CONF_USER_ID,
    CONF_USERNAME,
    DOMAIN,
)
from custom_components.tandoor_groceries.tandoor.api import (
    TandoorClient,
    TandoorWriteDenied,
)
from custom_components.tandoor_groceries.tandoor.models import ShoppingEntry

from .test_live import local_tandoor

pytestmark = [pytest.mark.live, pytest.mark.usefixtures("socket_enabled")]

PREFIX = "zz-ha-a3-"
ONION = f"{PREFIX}onion"
RED_ONION = f"{PREFIX}red-onion"
FLOUR = f"{PREFIX}flour"
MILK = f"{PREFIX}milk"
ENTITY = "todo.tandoor_shopping_list"
DAYS = ("2026-12-20", "2026-12-22")  # the second is the latest meal


class Raw:
    """Plain calls to the local Tandoor for what the integration never does (recipes, plans)."""

    def __init__(self, session: aiohttp.ClientSession, base_url: str, token: str) -> None:
        self._session = session
        self._base = base_url.rstrip("/")
        self._headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}

    async def __call__(self, method: str, path: str, body: Any = None, *, ok404: bool = False) -> Any:
        async with self._session.request(
            method, self._base + path, json=body, headers=self._headers
        ) as response:
            if ok404 and response.status == 404:
                return None
            if response.status >= 400:
                # Tandoor's error replies carry no token; successful ones may (access-token).
                detail = (await response.text())[:300]
                raise AssertionError(f"{method} {path}: HTTP {response.status} {detail}")
            text = await response.text()
            return await response.json(content_type=None) if text else None

    async def results(self, path: str) -> list[dict[str, Any]]:
        data = await self("GET", path)
        return data["results"] if isinstance(data, dict) else data


@dataclass
class Stew:
    """What the setup made in Tandoor."""

    recipe_id: int
    plan_ids: list[int]
    food_ids: dict[str, int]


@dataclass
class Live:
    """The local Tandoor and the integration set up against it."""

    hass: HomeAssistant
    raw: Raw
    client: TandoorClient
    stew: Stew
    user_id: int


# -- fixtures -----------------------------------------------------------------------------------


@pytest.fixture
async def raw() -> AsyncIterator[tuple[Raw, TandoorClient, str, str]]:
    base_url, token = local_tandoor()
    if URL(base_url).host not in ("127.0.0.1", "localhost"):  # local_tandoor() checks too
        pytest.fail(f"Refusing {base_url}")
    async with aiohttp.ClientSession() as session:
        client = TandoorClient(session, base_url, token)
        try:
            await client.get_user_space()
        except Exception as err:  # noqa: BLE001
            pytest.skip(f"The local Tandoor isn't answering at {base_url}: {err}")
        yield Raw(session, base_url, token), client, base_url, token


@pytest.fixture
async def live(
    hass: HomeAssistant, raw: tuple[Raw, TandoorClient, str, str]
) -> AsyncIterator[Live]:
    """The stew in Tandoor and the integration in Home Assistant; everything zz- removed after."""
    tandoor, client, base_url, token = raw
    space = await client.get_user_space()
    preference = await client.get_user_preference()
    assert preference.shopping_add_onhand is False, "alex's add-to-on-hand must start off"
    await _assert_clean(tandoor)

    plan_ids: list[int] = []
    recipe_id: int | None = None
    entry: MockConfigEntry | None = None
    try:
        recipe = await tandoor(
            "POST",
            "/api/recipe/",
            {
                "name": f"{PREFIX}stew",
                "servings": 2,
                "keywords": [],
                "steps": [
                    {
                        "instruction": f"{PREFIX}test step, deleted straight after",
                        "ingredients": [
                            {"food": {"name": ONION}, "unit": {"name": "piece"}, "amount": 2},
                            {"food": {"name": FLOUR}, "unit": {"name": "g"}, "amount": 200},
                        ],
                    }
                ],
            },
        )
        recipe_id = recipe["id"]
        dinner = next(
            t for t in await tandoor.results("/api/meal-type/") if t["name"] == "Dinner"
        )
        for number, day in enumerate(DAYS, start=1):
            plan = await tandoor(
                "POST",
                "/api/meal-plan/",
                {
                    "recipe": recipe_id,
                    "servings": 2,
                    "meal_type": dinner["id"],
                    "from_date": f"{day}T18:30:00+00:00",
                    "title": f"{PREFIX}stew-{number}",
                    "note": "ha-tandoor-groceries A3 live test; deleted straight after",
                    "addshopping": True,
                },
            )
            plan_ids.append(plan["id"])
        foods = {
            ingredient["food"]["name"]: ingredient["food"]["id"]
            for step in recipe["steps"]
            for ingredient in step["ingredients"]
        }
        stew = Stew(recipe_id=recipe_id, plan_ids=plan_ids, food_ids=foods)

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
        )
        entry.add_to_hass(hass)
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert entry.state is ConfigEntryState.LOADED

        yield Live(hass=hass, raw=tandoor, client=client, stew=stew, user_id=space.user_id)
    finally:
        if entry is not None and entry.state is ConfigEntryState.LOADED:
            await hass.config_entries.async_unload(entry.entry_id)
            await hass.async_block_till_done()
        await _clean_up(tandoor, recipe_id, plan_ids)


async def _clean_up(tandoor: Raw, recipe_id: int | None, plan_ids: list[int]) -> None:
    """Delete everything zz-ha-a3-: entries, meal plans, the recipe's parts, recipe, foods."""
    for entry in await tandoor.results("/api/shopping-list-entry/?page_size=200"):
        if entry["food"]["name"].startswith(PREFIX):
            await tandoor("DELETE", f"/api/shopping-list-entry/{entry['id']}/", ok404=True)
    plans = await tandoor.results("/api/meal-plan/?page_size=200")
    for plan in plans:
        if plan["id"] in plan_ids or (plan.get("title") or "").startswith(PREFIX):
            await tandoor("DELETE", f"/api/meal-plan/{plan['id']}/", ok404=True)
    recipes = await tandoor.results(f"/api/recipe/?query={quote(PREFIX)}&page_size=100")
    ids = {r["id"] for r in recipes if r["name"].startswith(PREFIX)} | (
        {recipe_id} if recipe_id else set()
    )
    for rid in ids:
        recipe = await tandoor("GET", f"/api/recipe/{rid}/", ok404=True)
        if recipe is None:
            continue
        # Tandoor leaves a deleted recipe's steps behind, and steps can only be reached while
        # their recipe exists: delete ingredients and steps first.
        for step in recipe["steps"]:
            for ingredient in step["ingredients"]:
                await tandoor("DELETE", f"/api/ingredient/{ingredient['id']}/", ok404=True)
            await tandoor("DELETE", f"/api/step/{step['id']}/", ok404=True)
        await tandoor("DELETE", f"/api/recipe/{rid}/", ok404=True)
    for food in await tandoor.results(f"/api/food/?query={quote(PREFIX)}&page_size=100"):
        if food["name"].startswith(PREFIX):
            await tandoor("DELETE", f"/api/food/{food['id']}/", ok404=True)
    await _assert_clean(tandoor)


async def _assert_clean(tandoor: Raw) -> None:
    entries = [
        e["id"]
        for e in await tandoor.results("/api/shopping-list-entry/?page_size=200")
        if e["food"]["name"].startswith(PREFIX)
    ]
    plans = [
        p["id"]
        for p in await tandoor.results("/api/meal-plan/?page_size=200")
        if (p.get("title") or "").startswith(PREFIX)
    ]
    recipes = [
        r["id"]
        for r in await tandoor.results(f"/api/recipe/?query={quote(PREFIX)}&page_size=100")
        if r["name"].startswith(PREFIX)
    ]
    foods = [
        f["name"]
        for f in await tandoor.results(f"/api/food/?query={quote(PREFIX)}&page_size=100")
        if f["name"].startswith(PREFIX)
    ]
    assert (entries, plans, recipes, foods) == ([], [], [], []), "zz-ha-a3- things left over"


# -- helpers ------------------------------------------------------------------------------------


async def todo(hass: HomeAssistant, service: str, **data: Any) -> None:
    await hass.services.async_call(
        "todo", service, data, target={ATTR_ENTITY_ID: ENTITY}, blocking=True
    )


async def items(hass: HomeAssistant) -> dict[str, dict[str, Any]]:
    """The zz-ha-a3- items Home Assistant shows, by summary's food name."""
    result = await hass.services.async_call(
        "todo",
        "get_items",
        {},
        target={ATTR_ENTITY_ID: ENTITY},
        blocking=True,
        return_response=True,
    )
    return {
        item["summary"].split(" — ")[0] + ("" if item["status"] == "needs_action" else " (done)"): item
        for item in result[ENTITY]["items"]
        if item["summary"].startswith(PREFIX)
    }


async def entries(live: Live, food: str | None = None) -> list[ShoppingEntry]:
    """Tandoor's zz-ha-a3- entries (or one food's), read directly."""
    listed = await live.client.get_shopping_entries()
    return sorted(
        (e for e in listed.entries if e.food.name.startswith(PREFIX))
        if food is None
        else (e for e in listed.entries if e.food.name == food),
        key=lambda e: e.id,
    )


async def on_hand(live: Live) -> dict[str, bool]:
    foods = await live.raw.results(f"/api/food/?query={quote(PREFIX)}&page_size=100")
    return {f["name"]: bool(f["food_onhand"]) for f in foods if f["name"].startswith(PREFIX)}


async def refused(hass: HomeAssistant, service: str, **data: Any) -> str | None:
    with pytest.raises(HomeAssistantError) as raised:
        await todo(hass, service, **data)
    return raised.value.translation_key


# -- the cases ----------------------------------------------------------------------------------


async def test_the_stew_shows_as_two_items(live: Live) -> None:
    shown = await items(live.hass)

    assert shown[ONION]["summary"] == f"{ONION} — 4"
    assert shown[FLOUR]["summary"] == f"{FLOUR} — 400 g"
    assert {e.meal.meal_plan_id for e in await entries(live, ONION) if e.meal} == set(
        live.stew.plan_ids
    )
    assert all(not e.is_manual for e in await entries(live))


async def test_add(live: Live) -> None:
    await todo(live.hass, "add_item", item=f"3 {MILK}")

    (milk,) = await entries(live, MILK)
    assert (milk.amount, milk.unit, milk.is_manual, milk.checked) == (3.0, None, True, False)
    assert (await items(live.hass))[MILK]["summary"] == f"{MILK} — 3"
    assert set((await on_hand(live)).values()) == {False}


async def test_tick_then_untick(live: Live) -> None:
    onion_uid = (await items(live.hass))[ONION]["uid"]

    await todo(live.hass, "update_item", item=onion_uid, status="completed")
    assert [e.checked for e in await entries(live, ONION)] == [True, True]
    assert all(e.completed_at is not None for e in await entries(live, ONION))
    done = (await items(live.hass))[f"{ONION} (done)"]
    assert done["uid"] == f"{onion_uid}-done"

    await todo(live.hass, "update_item", item=done["uid"], status="needs_action")
    assert [e.checked for e in await entries(live, ONION)] == [False, False]
    assert all(e.completed_at is None for e in await entries(live, ONION))
    assert set((await on_hand(live)).values()) == {False}


async def test_rename_moves_the_entries_and_the_recipe_keeps_its_food(live: Live) -> None:
    onion_uid = (await items(live.hass))[ONION]["uid"]

    await todo(live.hass, "update_item", item=onion_uid, rename=f"{RED_ONION} — 4")

    assert await entries(live, ONION) == []
    moved = await entries(live, RED_ONION)
    assert len(moved) == 2
    assert all(not e.checked and e.meal is not None for e in moved)
    recipe = await live.raw("GET", f"/api/recipe/{live.stew.recipe_id}/")
    names = {i["food"]["name"] for step in recipe["steps"] for i in step["ingredients"]}
    assert names == {ONION, FLOUR}  # the recipe still has the onion; no food was renamed
    shown = await items(live.hass)
    assert shown[RED_ONION]["summary"] == f"{RED_ONION} — 4"
    assert ONION not in shown
    assert set((await on_hand(live)).values()) == {False}


async def test_amount_up_then_down(live: Live) -> None:
    flour_uid = (await items(live.hass))[FLOUR]["uid"]

    # Up: 400 g -> 500 g puts 100 g on a new typed-in entry.
    await todo(live.hass, "update_item", item=flour_uid, rename=f"{FLOUR} — 500 g")
    flour = await entries(live, FLOUR)
    manual = [e for e in flour if e.is_manual]
    assert [(e.amount, e.unit.name if e.unit else None) for e in manual] == [(100.0, "g")]
    assert sorted(e.amount for e in flour if not e.is_manual) == [200.0, 200.0]
    assert (await items(live.hass))[FLOUR]["summary"] == f"{FLOUR} — 500 g"

    # Down: 500 g -> 150 g takes 350 g: the typed-in 100 g, then the latest meal's 200 g
    # (22 Dec), then 50 g off the 20 Dec meal.
    await todo(live.hass, "update_item", item=flour_uid, rename=f"{FLOUR} — 150 g")
    (left,) = await entries(live, FLOUR)
    assert left.amount == 150.0
    assert left.meal is not None
    assert left.meal.meal_plan_id == live.stew.plan_ids[0]
    assert (await items(live.hass))[FLOUR]["summary"] == f"{FLOUR} — 150 g"
    assert set((await on_hand(live)).values()) == {False}


async def test_changed_in_tandoor_is_refused(live: Live) -> None:
    onion_uid = (await items(live.hass))[ONION]["uid"]  # the list as drawn
    first = (await entries(live, ONION))[0]
    await asyncio.sleep(0.01)
    await live.client.patch_shopping_entry(first.id, checked=False, amount=3)  # someone, in Tandoor

    key = await refused(live.hass, "update_item", item=onion_uid, rename=f"{RED_ONION} — 4")

    assert key == "changed_in_tandoor"
    assert await entries(live, RED_ONION) == []
    assert len(await entries(live, ONION)) == 2
    # The full read after the refusal shows Tandoor's amount.
    assert (await items(live.hass))[ONION]["summary"] == f"{ONION} — 5"


async def test_add_onhand_on_refuses_writes(live: Live) -> None:
    onion_uid = (await items(live.hass))[ONION]["uid"]
    path = f"/api/user-preference/{live.user_id}/"
    try:
        await live.raw("PATCH", path, {"shopping_add_onhand": True})
        assert (await live.client.get_user_preference()).shopping_add_onhand is True

        key = await refused(live.hass, "update_item", item=onion_uid, status="completed")
        assert key == "add_onhand_on"
        key = await refused(live.hass, "add_item", item=f"3 {MILK}")
        assert key == "add_onhand_on"
    finally:
        await live.raw("PATCH", path, {"shopping_add_onhand": False})
    assert (await live.client.get_user_preference()).shopping_add_onhand is False

    assert [e.checked for e in await entries(live, ONION)] == [False, False]
    assert await entries(live, MILK) == []
    assert set((await on_hand(live)).values()) == {False}


async def test_read_only_token_gets_403_on_writes(live: Live) -> None:
    """A token without "write" reads fine and gets 403 on writes, as a revoked one would."""
    expires = (datetime.now(UTC) + timedelta(days=1)).isoformat()
    created = await live.raw("POST", "/api/access-token/", {"scope": "read", "expires": expires})
    token_id = created["id"]
    try:
        read_only = created["token"]  # shown in full only in this reply; kept in memory only
        session = aiohttp.ClientSession()
        try:
            client = TandoorClient(session, live.client.base_url, read_only)
            assert (await client.get_user_space()).user_id == live.user_id
            ids = [e.id for e in await entries(live, ONION)]
            with pytest.raises(TandoorWriteDenied):
                await client.bulk_check(ids, True)
            listed = [t for t in await client.get_access_tokens() if t.id == token_id]
            assert [(t.scope, t.can_write) for t in listed] == [("read", False)]
        finally:
            await session.close()
        with pytest.raises(CheckFailed) as raised:
            await check_tandoor(live.hass, live.client.base_url, read_only)
        assert raised.value.error == "token_read_only"
    finally:
        await live.raw("DELETE", f"/api/access-token/{token_id}/", ok404=True)
    assert token_id not in {t["id"] for t in await live.raw.results("/api/access-token/")}
    assert [e.checked for e in await entries(live, ONION)] == [False, False]
