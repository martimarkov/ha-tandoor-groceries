"""The basket card's websocket (C2, websocket.py): the whole basket at once, then each change.

As in test_basket_review.py: a fake Tandoor and a fake gateway answer on one mocker, at 8 Dec
2026 20:00 in London, and the basket is built from the recorded list.
"""

from __future__ import annotations

from typing import Any

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from pytest_homeassistant.typing import MockHAClientWebSocket, WebSocketGenerator

from custom_components.tandoor_groceries.const import DOMAIN
from custom_components.tandoor_groceries.coordinator import TandoorData

from . import fake_gateway
from .fake_gateway import FakeGateway
from .fake_tandoor import FakeTandoor
from .test_basket import (
    FOUND_OR_COVERED,
    SLOT,
    THURSDAY,
    TOTAL,
    press,
    reload,
    select,
    the_entry,
)
from .test_basket_review import (
    COCONUT_MILK,
    COCONUT_WATER,
    KIDNEY_BEANS,
    MINCE,
    POTATO_WATER,
    TOMATOES,
    WATER_FOR_THE_RICE,
    act,
    mince_pies,  # noqa: F401  (a fixture)
    two_minces,  # noqa: F401  (a fixture)
    water,  # noqa: F401  (a fixture)
)
from .test_groceries import gateway_entry, set_up

SUBSCRIBE = "tandoor_groceries/basket/subscribe"

NO_COUNTS = {"lines": 0, "new": 0, "to_check": 0, "left_out": 0, "skipped": 0, "unmatched": 0}
NO_AI = {"status": "off", "reason": None, "checked": 0, "doubts": 0}


@pytest.fixture(autouse=True)
async def london_evening(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    await hass.config.async_set_time_zone("Europe/London")
    freezer.move_to("2026-12-08T20:00:00+00:00")


@pytest.fixture
def gateway(aioclient_mock: AiohttpClientMocker) -> FakeGateway:
    fake = FakeGateway()
    fake.register(aioclient_mock)
    return fake


@pytest.fixture
async def data(
    hass: HomeAssistant, tandoor: FakeTandoor, gateway: FakeGateway, config_entry: MockConfigEntry
) -> TandoorData:
    return await set_up(hass, gateway_entry(config_entry))


async def subscribe(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, **fields: Any
) -> MockHAClientWebSocket:
    """A client subscribed to the basket (its first event waits to be read)."""
    client = await hass_ws_client(hass)
    await client.send_json_auto_id({"type": SUBSCRIBE, **fields})
    answer = await client.receive_json()
    assert answer["success"], answer
    return client


async def refused(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, **fields: Any
) -> dict[str, Any]:
    """The error a subscription gets."""
    client = await hass_ws_client(hass)
    await client.send_json_auto_id({"type": SUBSCRIBE, **fields})
    answer = await client.receive_json()
    assert not answer["success"], answer
    return answer["error"]


async def event(client: MockHAClientWebSocket) -> dict[str, Any]:
    """The next event."""
    message = await client.receive_json()
    assert message["type"] == "event", message
    return message["event"]


def header(basket: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in basket.items()
            if key not in ("lines", "left_out", "skipped", "unmatched")}


NOT_APPROVING = {
    "limit": None,
    "delivery": None,
    "delivery_listed": None,
    "delivery_note": None,
    "delivery_threshold": None,
    "spend": None,
    "over_by": None,
    "can_approve": False,
    "approve_reason": None,
    "approvers": [],
    "approval": None,
    "result": None,
}


def unavailable(entry_id: str) -> dict[str, Any]:
    return {
        **NOT_APPROVING,
        "version": 2,
        "entry_id": entry_id,
        "available": False,
        "status": None,
        "error": None,
        "editable": False,
        "retailer": None,
        "shop": None,
        "slot_id": None,
        "slot": None,
        "mode": None,
        "total": None,
        "fingerprint": None,
        "built_at": None,
        "counts": NO_COUNTS,
        "ai": NO_AI,
        "lines": [],
        "left_out": [],
        "skipped": [],
        "unmatched": [],
    }


def mince_product(uid: str = "fake-mince-500g") -> dict[str, Any]:
    if uid == "fake-mince-750g":
        return {
            "uid": uid,
            "name": "Fake Beef Mince 5% Fat 750g",
            "size": None,
            "price": 5.5,
            "unit_price": {"measure": "kg", "price": 7.33},
            "in_stock": True,
        }
    return {
        "uid": uid,
        "name": "Fake Beef Mince 5% Fat 500g",
        "size": "500g",
        "price": 3.99,
        "unit_price": {"measure": "kg", "price": 7.98},
        "in_stock": True,
    }


def need(food_id: int, food: str, unit: str, amount: float, **more: Any) -> dict[str, Any]:
    """A shopping line with nothing in the Pantry, as the message has it."""
    return {
        "food_id": food_id,
        "food": food,
        "unit": unit,
        "need": amount,
        "have": 0,
        "buy": amount,
        "check_units": False,
        "search_words": None,
        **more,
    }


# -- the first message --------------------------------------------------------------------------


@pytest.mark.usefixtures("data")
async def test_the_first_message_is_the_whole_basket(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    await press(hass)
    await select(hass, SLOT, THURSDAY)
    await press(hass)

    basket = await event(await subscribe(hass, hass_ws_client))

    assert header(basket) == {
        "version": 2,
        "entry_id": the_entry(hass).entry_id,
        "available": True,
        "status": "review",
        "error": None,
        "editable": True,
        "retailer": "fake",
        "shop": "Fake shop",
        "slot_id": "fake-2026-12-10-08",
        "slot": THURSDAY,
        "mode": "dry",
        "total": 5.09,
        "fingerprint": hass.states.get(TOTAL).attributes["short_fingerprint"],
        "built_at": "2026-12-08T20:00:00+00:00",
        "counts": {
            "lines": 2, "new": 2, "to_check": 7, "left_out": 6, "skipped": 0, "unmatched": 4,
        },
        "ai": NO_AI,  # no AI model is chosen in this entry's options
        # No approvers are set in this entry's options, so nobody can approve.
        "limit": 120.0,
        "delivery": 1.5,
        "delivery_listed": 1.5,
        "delivery_note": None,
        "delivery_threshold": None,
        "spend": 6.59,
        "over_by": 0.0,
        "can_approve": False,
        "approve_reason": "no_approvers",
        "approvers": [],
        "approval": None,
        "result": None,
    }
    assert basket["lines"][0] == {
        "food_ids": [MINCE],
        "foods": ["beef mince"],
        "needs": [need(MINCE, "beef mince", "g", 500)],
        "product": mince_product(),
        "qty": 1,
        "line_total": 3.99,
        "flags": ["new"],
        "needs_review": False,
        "doubts": [],
        "shared_foods": [],
        "ai": None,
        "source": "search",
        "query": "beef mince",
        "confirmed": False,
        "quantity_set": False,
        "pack_choice": "cheapest",
        "alternatives": [
            {"product": mince_product("fake-mince-750g"), "qty": 1, "line_total": 5.5, "flags": []}
        ],
    }
    tomatoes = basket["lines"][1]
    assert (tomatoes["food_ids"], tomatoes["product"]["uid"], tomatoes["qty"]) == (
        [TOMATOES], "fake-tomatoes-400g", 2
    )
    assert tomatoes["line_total"] == 1.1
    assert [(item["food"], item["reason"]) for item in basket["left_out"]] == [
        ("chicken breast", "covered"),
        ("coconut milk", "check_units"),
        ("green curry paste", "check_units"),
        ("jasmine rice", "check_units"),
        ("onion", "covered"),
        ("zz-a1-oat milk", "ticked"),
    ]
    assert basket["left_out"][1] == need(
        COCONUT_MILK, "coconut milk", "tin", 1, check_units=True, reason="check_units"
    )
    assert basket["unmatched"][2] == need(
        KIDNEY_BEANS,
        "kidney beans",
        "tin",
        1.3333,
        reason="nothing_found",
        message='Nothing found for "kidney beans"',
        query="kidney beans",
        flags=[],
    )
    assert [item["food_id"] for item in basket["unmatched"]] == [30, 14, 29, 108]


# -- the foods skipped, and why a line needs a look (0.3.3) -----------------------------------------


@pytest.mark.usefixtures("data", "water")
async def test_the_message_lists_the_skipped_foods_with_the_pattern_that_matched(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    await press(hass)

    basket = await event(await subscribe(hass, hass_ws_client))

    assert basket["skipped"] == [
        {"food_id": POTATO_WATER, "food": "Reserved Potato Water", "pattern": "reserved *water"},
        {"food_id": WATER_FOR_THE_RICE, "food": "Water for the Rice", "pattern": "water for *"},
    ]
    # The skipped needs are left out too, with their reason; they don't count as needing a look.
    skipped = [item for item in basket["left_out"] if item["reason"] == "skipped"]
    assert [(item["food_id"], item["food"]) for item in skipped] == [
        (POTATO_WATER, "Reserved Potato Water"), (WATER_FOR_THE_RICE, "Water for the Rice"),
    ]
    assert basket["counts"]["skipped"] == 2
    assert basket["counts"]["left_out"] == 8  # the six of the week, and these two
    assert basket["counts"]["to_check"] == 8  # coconut water, not skipped, is one more
    assert COCONUT_WATER not in [item["food_id"] for item in basket["skipped"]]


@pytest.mark.usefixtures("data")
async def test_nothing_skipped_is_an_empty_list(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    await press(hass)

    basket = await event(await subscribe(hass, hass_ws_client))

    assert (basket["skipped"], basket["counts"]["skipped"]) == ([], 0)


@pytest.mark.usefixtures("mince_pies", "data")
async def test_the_message_says_why_a_product_looks_unlikely_in_keys(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    await press(hass)

    client = await subscribe(hass, hass_ws_client)
    mince = (await event(client))["lines"][0]

    assert mince["flags"] == ["new", "unlikely_match"]
    assert (mince["needs_review"], mince["shared_foods"]) == (True, [])
    assert mince["doubts"] == [{"food_id": MINCE, "food": "beef mince", "reason": "ready_meal"}]

    await act(hass, "confirm_line", food_id=MINCE)

    settled = (await event(client))["lines"][0]
    assert (settled["flags"], settled["doubts"], settled["confirmed"]) == ([], [], True)


@pytest.mark.usefixtures("two_minces", "data")
async def test_the_message_names_the_foods_that_share_a_product(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    await press(hass)

    client = await subscribe(hass, hass_ws_client)
    shared = (await event(client))["lines"][0]

    assert shared["food_ids"] == [MINCE, KIDNEY_BEANS]
    assert shared["flags"] == ["new", "shared_product"]
    # One name for each food, though the two of them are called the same in this week's list.
    assert shared["shared_foods"] == ["beef mince", "beef mince"]
    assert (shared["doubts"], shared["needs_review"]) == ([], True)

    await act(hass, "confirm_line", food_id=MINCE)

    settled = (await event(client))["lines"][0]
    assert (settled["flags"], settled["needs_review"]) == ([], False)
    assert settled["shared_foods"] == ["beef mince", "beef mince"]  # still two foods on it


@pytest.mark.parametrize(
    ("price", "delivery", "note", "threshold", "over_by", "reason"),
    [
        # Under £50 at Sainsbury's: £7.50 counts, not the slot's £4.00 (£12.59 against £12).
        (4.0, 7.5, "low_basket", 50.0, 0.59, "over_limit"),
        # A slot that lists more than the low-basket charge keeps its price: no note.
        (9.0, 9.0, None, None, 2.09, "over_limit"),
    ],
)
async def test_the_message_says_which_delivery_charge_counts(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_admin_user: Any,
    tandoor: FakeTandoor,
    gateway: FakeGateway,
    config_entry: MockConfigEntry,
    monkeypatch: pytest.MonkeyPatch,
    price: float,
    delivery: float,
    note: str | None,
    threshold: float | None,
    over_by: float,
    reason: str,
) -> None:
    tandoor.shopping[:] = [e for e in tandoor.shopping if e["food"]["name"] in FOUND_OR_COVERED]
    options = {
        "retailer": "sainsburys",
        "limit": 12,
        "approvers": [{"user_id": hass_admin_user.id, "notify": None}],
    }
    await set_up(hass, gateway_entry(config_entry, options))
    monkeypatch.setitem(fake_gateway.SLOTS[0], "price", price)
    await press(hass)
    await select(hass, SLOT, f"Thu 10 Dec 08:00–09:00, £{price:.2f}")
    await press(hass)

    basket = await event(await subscribe(hass, hass_ws_client))

    assert basket["version"] == 2
    assert (basket["status"], basket["retailer"], basket["total"]) == ("ready", "sainsburys", 5.09)
    assert (
        basket["delivery"], basket["delivery_listed"], basket["delivery_note"],
        basket["delivery_threshold"],
    ) == (delivery, price, note, threshold)
    assert (basket["spend"], basket["over_by"]) == (round(5.09 + delivery, 2), over_by)
    assert (basket["can_approve"], basket["approve_reason"]) == (False, reason)


async def test_the_message_has_no_delivery_charge_without_a_slot(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, data: TandoorData
) -> None:
    await press(hass)

    basket = await event(await subscribe(hass, hass_ws_client))

    assert (basket["slot_id"], basket["delivery"], basket["delivery_listed"]) == (None, None, None)
    assert (basket["delivery_note"], basket["delivery_threshold"], basket["spend"]) == (
        None, None, 5.09,
    )


# -- updates ------------------------------------------------------------------------------------


@pytest.mark.usefixtures("data")
async def test_a_message_after_each_change(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    client = await subscribe(hass, hass_ws_client)

    # Before the first build: the shop chosen, no basket yet.
    first = await event(client)
    assert header(first) == {
        **header(unavailable(the_entry(hass).entry_id)),
        "limit": 120.0,
        "approve_reason": "no_basket",
        "available": True,
        "status": "idle",
        "retailer": "fake",
        "shop": "Fake shop",
        "mode": "dry",
    }
    assert (first["lines"], first["left_out"], first["skipped"], first["unmatched"]) == (
        [], [], [], []
    )

    await press(hass)

    building = await event(client)
    assert (building["status"], building["editable"], building["lines"]) == ("building", False, [])
    built = await event(client)
    assert (built["status"], built["editable"], built["total"]) == ("review", True, 5.09)

    await act(hass, "drop_line", food_id=TOMATOES)

    dropped = await event(client)
    assert (dropped["total"], dropped["counts"]["lines"]) == (3.99, 1)
    assert dropped["fingerprint"] not in (None, built["fingerprint"])
    assert {"food_id": TOMATOES, "reason": "this_week"}.items() <= dropped["left_out"][1].items()

    await act(hass, "set_search_words", food_id=KIDNEY_BEANS, words="chickpeas")

    found = await event(client)
    chickpeas = found["lines"][1]
    assert (chickpeas["product"]["uid"], chickpeas["needs"][0]["search_words"]) == (
        "fake-chickpeas-400g", "chickpeas"
    )
    assert KIDNEY_BEANS not in [item["food_id"] for item in found["unmatched"]]

    await act(hass, "choose_product", food_id=MINCE, product_uid="fake-mince-750g")

    chosen = await event(client)
    mince = chosen["lines"][0]
    assert (mince["product"], mince["source"], mince["confirmed"], mince["flags"]) == (
        mince_product("fake-mince-750g"), "memory", True, []
    )
    assert [other["product"]["uid"] for other in mince["alternatives"]] == ["fake-mince-500g"]

    await act(hass, "set_line_quantity", food_id=MINCE, quantity=2)

    assert (await event(client))["lines"][0] | {"alternatives": []} == mince | {
        "qty": 2, "line_total": 11.0, "quantity_set": True, "alternatives": []
    }

    await act(hass, "have_it", food_id=MINCE)

    have_it = await event(client)
    assert MINCE not in [food for line in have_it["lines"] for food in line["food_ids"]]
    assert {"food_id": MINCE, "reason": "on_hand"}.items() <= have_it["left_out"][0].items()


async def read_health(hass: HomeAssistant) -> None:
    """Read the gateway's health, as every 5 minutes (moving the clock would close the socket)."""
    await the_entry(hass).runtime_data.gateway.coordinator.async_refresh()
    await hass.async_block_till_done()


@pytest.mark.usefixtures("tandoor")
async def test_only_what_changed_is_sent(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    gateway: FakeGateway,
    config_entry: MockConfigEntry,
) -> None:
    await set_up(hass, gateway_entry(config_entry, {"mode": "trolley"}))
    await press(hass)
    client = await subscribe(hass, hass_ws_client)
    assert (await event(client))["mode"] == "trolley"

    # Nothing to send while nothing changes: neither for the health read again, nor a reload.
    await read_health(hass)
    await reload(hass)
    gateway.mode_cap = "dry"
    await read_health(hass)

    assert (await event(client))["mode"] == "dry"  # the first message since

    gateway.fail_next("/v1/health", 503)
    await read_health(hass)

    assert (await event(client))["mode"] is None


# -- which entry --------------------------------------------------------------------------------


@pytest.mark.usefixtures("data")
async def test_an_entry_set_up_after_the_card_subscribed(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    await press(hass)
    entry_id = the_entry(hass).entry_id
    await hass.config_entries.async_unload(entry_id)
    await hass.async_block_till_done()

    client = await subscribe(hass, hass_ws_client, entry_id=entry_id)
    assert await event(client) == unavailable(entry_id)

    await hass.config_entries.async_setup(entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    basket = await event(client)
    assert (basket["available"], basket["status"], basket["total"]) == (True, "review", 5.09)


@pytest.mark.usefixtures("tandoor")
async def test_an_entry_without_a_gateway(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, config_entry: MockConfigEntry
) -> None:
    await set_up(hass, config_entry)

    client = await subscribe(hass, hass_ws_client)

    assert await event(client) == unavailable(config_entry.entry_id)


@pytest.mark.usefixtures("data")
async def test_several_entries(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, config_entry: MockConfigEntry
) -> None:
    with_gateway = the_entry(hass).entry_id
    other = MockConfigEntry(domain=DOMAIN, title="sam (Home)", unique_id="sam", data={})
    other.add_to_hass(hass)

    # Without entry_id: the one with a gateway.
    client = await subscribe(hass, hass_ws_client)
    assert (await event(client))["entry_id"] == with_gateway

    client = await subscribe(hass, hass_ws_client, entry_id=other.entry_id)
    assert await event(client) == unavailable(other.entry_id)

    await hass.config_entries.async_unload(with_gateway)
    await hass.async_block_till_done()

    error = await refused(hass, hass_ws_client)
    assert error["code"] == "invalid_format"
    assert "entry_id" in error["message"]


@pytest.mark.usefixtures("data")
async def test_an_entry_that_isnt_there(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    error = await refused(hass, hass_ws_client, entry_id="not-an-entry")

    assert error["code"] == "not_found"


async def test_without_any_entry(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    assert await async_setup_component(hass, DOMAIN, {})

    error = await refused(hass, hass_ws_client)

    assert error == {"code": "not_found", "message": "Tandoor Groceries isn't set up"}
