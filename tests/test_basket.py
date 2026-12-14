"""Building the basket in Home Assistant: the button, the sensors, the selects and the store.

A fake Tandoor (the recorded shopping list and Pantry) and a fake gateway (its fake shop) answer
on one mocker. Time is frozen at 8 Dec 2026 20:00 in London. Built from the recorded list, the
basket at the fake shop holds beef mince and chopped tomatoes; the rest is covered by the
Pantry, in units that don't match it, ticked, or not sold there.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.config_entries import SOURCE_REAUTH
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from custom_components.tandoor_groceries.basket.runner import Status
from custom_components.tandoor_groceries.const import DOMAIN
from custom_components.tandoor_groceries.coordinator import TandoorData
from custom_components.tandoor_groceries.sensor import BasketTotalSensor

from . import fake_gateway
from .fake_gateway import FakeGateway
from .fake_tandoor import FakeTandoor
from .test_groceries import five_minutes_pass, gateway_entry, set_up

TOTAL = "sensor.groceries_basket_total"
STATUS = "sensor.groceries_basket_status"
RETAILER = "select.groceries_retailer"
SLOT = "select.groceries_delivery_slot"
BUILD = "button.groceries_build_basket"

THURSDAY = "Thu 10 Dec 08:00–09:00, £1.50"
# The recorded list's foods the fake shop has, or the Pantry covers: nothing needs a look.
FOUND_OR_COVERED = ("beef mince", "chopped tomatoes", "chicken breast", "onion")
MINCE = {
    "food": "beef mince",
    "product": "Fake Beef Mince 5% Fat 500g",
    "qty": 1,
    "line_total": 3.99,
    "flags": ["new"],
    "source": "search",
}
TOMATOES = {
    "food": "chopped tomatoes",
    "product": "Fake Chopped Tomatoes 400g",
    "qty": 2,
    "line_total": 1.1,
    "flags": ["new"],
    "source": "search",
}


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
    """alex's entry with the fake gateway, set up."""
    return await set_up(hass, gateway_entry(config_entry))


async def press(hass: HomeAssistant) -> None:
    await hass.services.async_call("button", "press", {"entity_id": BUILD}, blocking=True)
    await hass.async_block_till_done()


async def select(hass: HomeAssistant, entity_id: str, option: str) -> None:
    await hass.services.async_call(
        "select", "select_option", {"entity_id": entity_id, "option": option}, blocking=True
    )
    await hass.async_block_till_done()


def paths(gateway: FakeGateway) -> list[str]:
    return [path for _, path, _, _ in gateway.requests]


def the_entry(hass: HomeAssistant) -> MockConfigEntry:
    return hass.config_entries.async_entries(DOMAIN)[0]


async def reload(hass: HomeAssistant) -> None:
    await hass.config_entries.async_reload(the_entry(hass).entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)


# -- before the first build -----------------------------------------------------------------


@pytest.mark.usefixtures("data")
async def test_before_the_first_build(hass: HomeAssistant) -> None:
    assert hass.states.get(TOTAL).state == STATE_UNKNOWN
    assert hass.states.get(STATUS).state == "idle"
    assert hass.states.get(STATUS).attributes["options"] == [
        "idle", "building", "review", "ready", "failed", "approved", "filling", "dry_run_done",
        "needs_reapproval", "blocked", "cancelled", "expired",
    ]
    retailer = hass.states.get(RETAILER)
    assert retailer.state == "fake"  # the options' default
    # Tesco and Ocado were never logged in on the gateway.
    assert retailer.attributes["options"] == ["fake", "sainsburys"]
    # The slots are read when the shop changes and before a build, not at start.
    assert hass.states.get(SLOT).state == "no_slot"
    assert hass.states.get(SLOT).attributes["options"] == ["no_slot"]
    assert hass.states.get(BUILD).state == STATE_UNKNOWN


# -- building ---------------------------------------------------------------------------------


async def test_build_with_the_button(
    hass: HomeAssistant, data: TandoorData, gateway: FakeGateway
) -> None:
    gateway.requests.clear()

    await press(hass)

    total = hass.states.get(TOTAL)
    assert total.state == "5.09"
    assert total.attributes["unit_of_measurement"] == "GBP"
    assert total.attributes["device_class"] == "monetary"
    attributes = dict(total.attributes)
    counts = (
        "retailer", "slot", "slot_id", "built_at", "line_count", "new_count", "flagged_count",
        "left_out_count", "skipped_count", "unmatched_count",
    )
    assert {key: attributes[key] for key in counts} == {
        "retailer": "fake",
        "slot": None,
        "slot_id": None,
        "built_at": "2026-12-08T20:00:00+00:00",
        "line_count": 2,
        "new_count": 2,
        "flagged_count": 7,  # 3 foods in units the Pantry doesn't match, 4 not found
        "left_out_count": 6,
        "skipped_count": 0,
        "unmatched_count": 4,
    }
    assert attributes["short_fingerprint"] == data.gateway.basket.proposal.fingerprint[:8]
    assert attributes["lines"] == [MINCE, TOMATOES]
    assert attributes["left_out"] == [
        {"food": "chicken breast", "reason": "covered"},
        {"food": "coconut milk", "reason": "check_units"},
        {"food": "green curry paste", "reason": "check_units"},
        {"food": "jasmine rice", "reason": "check_units"},
        {"food": "onion", "reason": "covered"},
        {"food": "zz-a1-oat milk", "reason": "ticked"},
    ]
    assert attributes["unmatched"][0] == {
        "food": "chilli powder",
        "reason": "nothing_found",
        "message": 'Nothing found for "chilli powder"',
    }
    assert hass.states.get(STATUS).state == "review"
    assert hass.states.get(STATUS).attributes["error"] is None
    # The slots, then one search for everything. Nothing is ever prepared here.
    assert paths(gateway) == ["/v1/slots", "/v1/search-batch"]
    assert gateway.requests[0][2] == {"provider": "fake"}


def test_the_lists_are_not_recorded() -> None:
    assert {"lines", "left_out", "unmatched"} <= BasketTotalSensor._unrecorded_attributes


@pytest.mark.usefixtures("data")
async def test_a_build_reads_tandoor_again_first(
    hass: HomeAssistant, tandoor: FakeTandoor
) -> None:
    """A change made in Tandoor a moment ago is in the basket, without waiting for the poll."""
    mince = next(e for e in tandoor.shopping if e["food"]["name"] == "beef mince")
    mince["amount"] = 1000.0
    mince["updated_at"] = "2026-12-08T19:59:00+00:00"

    await press(hass)

    lines = hass.states.get(TOTAL).attributes["lines"]
    assert lines[0] == MINCE | {"qty": 2, "line_total": 7.98}


async def test_the_pack_choice_option(
    hass: HomeAssistant, tandoor: FakeTandoor, gateway: FakeGateway, config_entry: MockConfigEntry
) -> None:
    """1.2 kg of mince: 3 × 500 g (£11.97, 300 g over) or 2 × 750 g (£11.00, 300 g over)."""
    mince = next(e for e in tandoor.shopping if e["food"]["name"] == "beef mince")
    mince["amount"] = 1200.0
    data = await set_up(hass, gateway_entry(config_entry, {"pack_choice": "least_left_over"}))

    await press(hass)

    line = data.gateway.basket.proposal.lines[0]
    assert line.pack_choice.value == "least_left_over"


@pytest.mark.usefixtures("data")
async def test_ready_when_nothing_needs_a_look(hass: HomeAssistant, tandoor: FakeTandoor) -> None:
    """New products don't need a look; foods not found or in unmatched units do."""
    await press(hass)
    assert hass.states.get(STATUS).state == "review"  # 3 foods to check units, 4 not found

    everything = list(tandoor.shopping)
    tandoor.shopping[:] = [e for e in everything if e["food"]["name"] in FOUND_OR_COVERED]
    await press(hass)

    assert hass.states.get(STATUS).state == "ready"
    attributes = hass.states.get(TOTAL).attributes
    assert (attributes["line_count"], attributes["new_count"], attributes["flagged_count"]) == (
        2, 2, 0,
    )

    await reload(hass)
    assert hass.states.get(STATUS).state == "ready"

    tandoor.shopping[:] = everything
    await press(hass)
    assert hass.states.get(STATUS).state == "review"


async def test_status_while_building(hass: HomeAssistant, data: TandoorData) -> None:
    seen: list[str] = []
    basket = data.gateway.basket
    basket.async_add_listener(lambda: seen.append(basket.status.value))

    await press(hass)

    assert seen[0] == "building"
    assert seen[-1] == "review"


async def test_one_build_at_a_time(hass: HomeAssistant, data: TandoorData) -> None:
    basket = data.gateway.basket
    second: list[HomeAssistantError] = []
    original = basket._client.search_batch

    async def try_again_meanwhile(*args: Any, **kwargs: Any) -> Any:
        try:
            await basket.async_build()
        except HomeAssistantError as err:
            second.append(err)
        return await original(*args, **kwargs)

    basket._client.search_batch = try_again_meanwhile  # type: ignore[method-assign]

    await press(hass)

    assert len(second) == 1
    assert second[0].translation_key == "build_running"
    assert hass.states.get(STATUS).state == "review"


@pytest.mark.parametrize(
    ("status", "body", "message"),
    [
        pytest.param(
            502,
            {"error": "upstream_error", "kind": "auth", "message": "Login needed"},
            "Fake shop needs a new login",
            id="shop login",
        ),
        pytest.param(
            502,
            {"error": "upstream_error", "kind": "waf", "message": "Access Denied"},
            "Fake shop is blocking automated access right now",
            id="waf",
        ),
        pytest.param(
            502,
            {"error": "upstream_error", "kind": "changed", "message": "No such field"},
            "Fake shop's website has changed, so the gateway needs an update",
            id="changed",
        ),
        pytest.param(
            502,
            {"error": "upstream_error", "kind": "outage", "message": "503"},
            "Fake shop isn't answering properly right now",
            id="outage",
        ),
        pytest.param(
            423,
            {"error": "busy", "reason": "running", "job_id": "j1", "message": "Busy"},
            "The gateway is busy with Fake shop right now. Try again in a minute",
            id="busy",
        ),
        pytest.param(
            403,
            {"error": "retailer_disabled", "message": "Switched off"},
            "Fake shop is switched off at the gateway, or can't do this",
            id="switched off",
        ),
        pytest.param(
            504,
            {"error": "timeout", "message": "Too slow"},
            "The gateway took too long to answer",
            id="timeout",
        ),
        pytest.param(
            400,
            {"error": "bad_request", "message": "queries must be a list"},
            "The gateway refused the request: queries must be a list",
            id="bad request",
        ),
        pytest.param(
            500,
            {"error": "internal", "message": "Boom"},
            "The gateway failed: Boom",
            id="500",
        ),
    ],
)
@pytest.mark.usefixtures("data")
async def test_a_failed_build_says_why(
    hass: HomeAssistant, gateway: FakeGateway, status: int, body: dict, message: str
) -> None:
    gateway.fail_next("/v1/search-batch", status, body)

    with pytest.raises(HomeAssistantError) as raised:
        await press(hass)

    assert raised.value.translation_key == "build_failed"
    assert raised.value.translation_placeholders == {"error": message}
    state = hass.states.get(STATUS)
    assert state.state == "failed"
    assert state.attributes["error"] == message
    assert hass.states.get(TOTAL).state == STATE_UNKNOWN  # no basket yet

    await press(hass)  # and once it works again

    assert hass.states.get(STATUS).state == "review"
    assert hass.states.get(STATUS).attributes["error"] is None


@pytest.mark.usefixtures("data")
async def test_a_failed_build_keeps_the_last_basket(
    hass: HomeAssistant, gateway: FakeGateway
) -> None:
    await press(hass)
    gateway.fail_next("/v1/search-batch", 502, {"error": "upstream_error", "kind": "outage"})

    with pytest.raises(HomeAssistantError):
        await press(hass)

    assert hass.states.get(STATUS).state == "failed"
    assert hass.states.get(TOTAL).state == "5.09"


async def test_the_gateway_out_of_reach(
    hass: HomeAssistant, data: TandoorData, aioclient_mock: AiohttpClientMocker
) -> None:
    basket = data.gateway.basket
    aioclient_mock.clear_requests()
    aioclient_mock.get("http://gateway.test:7880/v1/slots", exc=TimeoutError())
    aioclient_mock.post("http://gateway.test:7880/v1/search-batch", exc=TimeoutError())
    FakeTandoor().register(aioclient_mock)

    with pytest.raises(HomeAssistantError):
        await basket.async_build()

    assert basket.status is Status.FAILED
    assert basket.error == "Can't reach the groceries gateway"
    assert basket.slots_error == "Can't reach the groceries gateway"


@pytest.mark.usefixtures("data")
async def test_a_refused_token_asks_for_the_gateways_new_one(
    hass: HomeAssistant, gateway: FakeGateway
) -> None:
    gateway.token = "changed-on-server-0123456789abcdef0123456789"

    with pytest.raises(HomeAssistantError):
        await press(hass)
    await hass.async_block_till_done()

    assert hass.states.get(STATUS).attributes["error"].startswith(
        "The gateway refused Home Assistant's token"
    )
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [(f["context"]["source"], f["step_id"]) for f in flows] == [
        (SOURCE_REAUTH, "reauth_gateway")
    ]


@pytest.mark.usefixtures("data")
async def test_tandoor_out_of_reach(hass: HomeAssistant, tandoor: FakeTandoor) -> None:
    tandoor.status["/api/shopping-list-entry/"] = 500

    with pytest.raises(HomeAssistantError) as raised:
        await press(hass)

    error = hass.states.get(STATUS).attributes["error"]
    assert error.startswith("Can't read Tandoor's shopping list:")
    assert raised.value.translation_placeholders == {"error": error}


# -- the shop and the slot ----------------------------------------------------------------------


@pytest.mark.usefixtures("data")
async def test_choosing_a_slot_changes_the_fingerprint(hass: HomeAssistant) -> None:
    await press(hass)
    before = hass.states.get(TOTAL).attributes["short_fingerprint"]
    # Only the available slot is offered; the full one isn't.
    assert hass.states.get(SLOT).attributes["options"] == ["no_slot", THURSDAY]

    await select(hass, SLOT, THURSDAY)
    assert hass.states.get(SLOT).state == THURSDAY
    assert hass.states.get(SLOT).attributes["slot_id"] == "fake-2026-12-10-08"
    await press(hass)

    total = hass.states.get(TOTAL)
    assert total.attributes["slot"] == THURSDAY
    assert total.attributes["slot_id"] == "fake-2026-12-10-08"
    assert total.attributes["short_fingerprint"] != before
    assert total.state == "5.09"  # the slot's price isn't part of the goods


@pytest.mark.usefixtures("data")
async def test_a_slot_read_that_fails_leaves_no_slot(
    hass: HomeAssistant, gateway: FakeGateway
) -> None:
    await press(hass)
    await select(hass, SLOT, THURSDAY)
    gateway.fail_next(
        "/v1/slots", 502, {"error": "upstream_error", "kind": "waf", "message": "Access Denied"}
    )

    await press(hass)  # the basket is still built, without a slot

    slot = hass.states.get(SLOT)
    assert slot.state == "no_slot"
    assert slot.attributes["options"] == ["no_slot"]
    assert slot.attributes["error"] == "Fake shop is blocking automated access right now"
    assert hass.states.get(TOTAL).attributes["slot"] is None
    assert hass.states.get(STATUS).state == "review"


@pytest.mark.usefixtures("data")
async def test_a_slot_no_longer_offered_is_dropped(
    hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch
) -> None:
    await press(hass)
    await select(hass, SLOT, THURSDAY)
    full = [dict(s, available=False) for s in fake_gateway.SLOTS]
    monkeypatch.setattr(fake_gateway, "SLOTS", full)

    await press(hass)

    assert hass.states.get(SLOT).state == "no_slot"
    assert hass.states.get(TOTAL).attributes["slot_id"] is None


@pytest.mark.usefixtures("data")
async def test_changing_the_shop_reads_its_slots(hass: HomeAssistant, gateway: FakeGateway) -> None:
    await press(hass)
    await select(hass, SLOT, THURSDAY)
    gateway.requests.clear()

    await select(hass, RETAILER, "sainsburys")

    assert hass.states.get(RETAILER).state == "sainsburys"
    assert hass.states.get(SLOT).state == "no_slot"  # a slot belongs to its shop
    assert [(path, query) for _, path, query, _ in gateway.requests] == [
        ("/v1/slots", {"provider": "sainsburys"})
    ]
    # The last basket stays what it was until the next build.
    assert hass.states.get(TOTAL).attributes["retailer"] == "fake"


@pytest.mark.parametrize(
    ("logins", "offered"),
    [
        ({}, ["fake", "sainsburys"]),
        ({"tesco": "expired", "ocado": "error"}, ["fake", "tesco", "sainsburys", "ocado"]),
        ({"sainsburys": None}, ["fake"]),  # not checked yet, as just after a gateway restart
        ({"fake": "expired", "sainsburys": "missing"}, ["fake"]),  # the fake shop always
    ],
    ids=["default", "expired and error count", "not checked yet", "fake shop"],
)
@pytest.mark.usefixtures("data")
async def test_the_shop_select_offers_only_shops_that_had_a_login(
    hass: HomeAssistant,
    gateway: FakeGateway,
    freezer: FrozenDateTimeFactory,
    logins: dict[str, str | None],
    offered: list[str],
) -> None:
    gateway.logins |= logins
    await five_minutes_pass(hass, freezer)

    assert hass.states.get(RETAILER).attributes["options"] == offered


@pytest.mark.usefixtures("data")
async def test_a_shop_never_logged_in_cant_be_chosen(hass: HomeAssistant) -> None:
    with pytest.raises(ServiceValidationError):
        await select(hass, RETAILER, "tesco")

    assert hass.states.get(RETAILER).state == "fake"


@pytest.mark.usefixtures("data")
async def test_the_chosen_shop_stays_offered_without_a_login(
    hass: HomeAssistant, gateway: FakeGateway, freezer: FrozenDateTimeFactory
) -> None:
    await select(hass, RETAILER, "sainsburys")

    # The gateway restarts and hasn't checked Sainsbury's yet; Tesco is logged in by then.
    gateway.logins |= {"sainsburys": None, "tesco": "ok"}
    await five_minutes_pass(hass, freezer)

    retailer = hass.states.get(RETAILER)
    assert retailer.state == "sainsburys"
    assert retailer.attributes["options"] == ["fake", "tesco", "sainsburys"]


@pytest.mark.usefixtures("data")
async def test_the_selects_follow_the_gateway(
    hass: HomeAssistant, gateway: FakeGateway, freezer: FrozenDateTimeFactory
) -> None:
    gateway.fail_next("/v1/health", 500, {"error": "internal", "message": "Boom"})
    await five_minutes_pass(hass, freezer)

    for entity_id in (RETAILER, SLOT, BUILD):
        assert hass.states.get(entity_id).state == STATE_UNAVAILABLE, entity_id
    # The last basket's sensors don't depend on the gateway answering.
    assert hass.states.get(STATUS).state == "idle"


# -- kept over a restart ------------------------------------------------------------------------


@pytest.mark.usefixtures("data")
async def test_the_basket_and_choices_survive_a_reload(
    hass: HomeAssistant, gateway: FakeGateway
) -> None:
    await press(hass)
    await select(hass, SLOT, THURSDAY)
    await press(hass)
    before = dict(hass.states.get(TOTAL).attributes)
    gateway.requests.clear()

    await reload(hass)

    assert hass.states.get(TOTAL).state == "5.09"
    assert dict(hass.states.get(TOTAL).attributes) == before
    assert hass.states.get(STATUS).state == "review"
    assert hass.states.get(SLOT).state == THURSDAY
    assert paths(gateway) == ["/v1/health"]  # nothing built or searched again
    proposal = the_entry(hass).runtime_data.gateway.basket.proposal
    assert proposal.total == Decimal("5.09")
    assert proposal.fingerprint.startswith(before["short_fingerprint"])


@pytest.mark.usefixtures("data")
async def test_a_shop_chosen_on_the_select_is_kept(hass: HomeAssistant) -> None:
    await select(hass, RETAILER, "sainsburys")

    await reload(hass)

    assert hass.states.get(RETAILER).state == "sainsburys"


@pytest.mark.usefixtures("data")
async def test_a_new_shop_in_the_options_wins_over_the_select(hass: HomeAssistant) -> None:
    await select(hass, RETAILER, "sainsburys")

    hass.config_entries.async_update_entry(the_entry(hass), options={"retailer": "tesco"})
    await reload(hass)

    # Tesco was never logged in, but as the chosen shop it stays offered.
    assert hass.states.get(RETAILER).state == "tesco"
    assert hass.states.get(RETAILER).attributes["options"] == ["fake", "sainsburys", "tesco"]


@pytest.mark.usefixtures("data")
async def test_a_failure_survives_a_reload(hass: HomeAssistant, gateway: FakeGateway) -> None:
    gateway.fail_next("/v1/search-batch", 502, {"error": "upstream_error", "kind": "auth"})
    with pytest.raises(HomeAssistantError):
        await press(hass)

    await reload(hass)

    assert hass.states.get(STATUS).state == "failed"
    assert hass.states.get(STATUS).attributes["error"] == "Fake shop needs a new login"


@pytest.mark.usefixtures("tandoor", "gateway")
async def test_a_saved_basket_that_cant_be_read_is_left_out(
    hass: HomeAssistant, config_entry: MockConfigEntry, hass_storage: dict[str, Any]
) -> None:
    entry = gateway_entry(config_entry)
    key = f"{DOMAIN}.{entry.entry_id}.basket"
    hass_storage[key] = {
        "version": 1,
        "minor_version": 1,
        "key": key,
        "data": {"status": "review", "proposal": {"retailer": "fake", "lines": "garbage"}},
    }

    await set_up(hass, entry)

    assert hass.states.get(TOTAL).state == STATE_UNKNOWN
    assert hass.states.get(STATUS).state == "idle"


async def test_removing_the_entry_deletes_its_basket_and_product_memory(
    hass: HomeAssistant, data: TandoorData, hass_storage: dict[str, Any]
) -> None:
    await press(hass)
    await data.gateway.memory.async_set_pack_choice(80, "least_left_over")
    entry = the_entry(hass)
    keys = {f"{DOMAIN}.{entry.entry_id}.basket", f"{DOMAIN}.{entry.entry_id}.products"}
    assert keys <= set(hass_storage)

    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()

    assert not keys & set(hass_storage)


async def test_an_unknown_slot_is_refused(hass: HomeAssistant, data: TandoorData) -> None:
    basket = data.gateway.basket

    with pytest.raises(ServiceValidationError) as raised:
        await basket.async_build(slot_id="fake-2026-12-11-18")  # full

    assert raised.value.translation_key == "slot_not_available"
    assert basket.status is Status.IDLE  # as it was
