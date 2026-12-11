"""The "Groceries" device with a gateway: the gateway's health, the mode and the shops' logins.

A fake Tandoor and a fake gateway (tests/fake_gateway.py) answer on one mocker. Time is frozen
at 8 Dec 2026 20:00 in London.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from custom_components.tandoor_groceries.const import (
    CONF_GATEWAY_TOKEN,
    CONF_GATEWAY_URL,
    DOMAIN,
)
from custom_components.tandoor_groceries.coordinator import TandoorData
from custom_components.tandoor_groceries.diagnostics import (
    async_get_config_entry_diagnostics,
)

from .conftest import UNIQUE_ID
from .fake_gateway import GATEWAY_TOKEN, GATEWAY_URL, FakeGateway

MODE = "sensor.groceries_mode"
TESCO = "sensor.groceries_tesco_login"
SAINSBURYS = "sensor.groceries_sainsburys_login"
OCADO = "sensor.groceries_ocado_login"


@pytest.fixture(autouse=True)
async def london_evening(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    await hass.config.async_set_time_zone("Europe/London")
    freezer.move_to("2026-12-08T20:00:00+00:00")


@pytest.fixture
def gateway(aioclient_mock: AiohttpClientMocker) -> FakeGateway:
    fake = FakeGateway()
    fake.register(aioclient_mock)
    return fake


def gateway_entry(entry: MockConfigEntry, options: dict | None = None) -> MockConfigEntry:
    """alex's entry with the fake gateway set."""
    return MockConfigEntry(
        domain=DOMAIN,
        title=entry.title,
        unique_id=entry.unique_id,
        data=dict(entry.data) | {CONF_GATEWAY_URL: GATEWAY_URL, CONF_GATEWAY_TOKEN: GATEWAY_TOKEN},
        options=options or {},
    )


async def set_up(hass: HomeAssistant, entry: MockConfigEntry) -> TandoorData:
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    return entry.runtime_data


async def five_minutes_pass(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    freezer.tick(timedelta(minutes=5, seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)


# -- with and without a gateway -------------------------------------------------------------


@pytest.mark.usefixtures("tandoor")
async def test_without_a_gateway_there_is_no_groceries_device(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    data = await set_up(hass, config_entry)

    assert data.gateway is None
    assert hass.states.get(MODE) is None
    assert (
        dr.async_get(hass).async_get_device_by_identifier(
            (DOMAIN, f"{UNIQUE_ID}-groceries"), config_entry.entry_id
        )
        is None
    )


@pytest.mark.usefixtures("tandoor")
async def test_the_groceries_device_and_its_sensors(
    hass: HomeAssistant, gateway: FakeGateway, config_entry: MockConfigEntry
) -> None:
    gateway.logins["sainsburys"] = None
    entry = gateway_entry(config_entry)
    data = await set_up(hass, entry)

    assert data.gateway is not None
    assert data.gateway.coordinator.data.mode_cap == "trolley"
    device = dr.async_get(hass).async_get_device_by_identifier(
        (DOMAIN, f"{UNIQUE_ID}-groceries"), entry.entry_id
    )
    assert device is not None
    assert device.name == "Groceries"
    assert device.entry_type is dr.DeviceEntryType.SERVICE

    registry = er.async_get(hass)
    for entity_id in (MODE, TESCO, SAINSBURYS, OCADO):
        assert registry.async_get(entity_id).device_id == device.id, entity_id
    # The fake shop has no login sensor: it is always logged in.
    assert hass.states.get("sensor.groceries_fake_login") is None

    # Dry run is the default, and lower than the gateway's cap.
    mode = hass.states.get(MODE)
    assert mode.state == "dry"
    assert mode.attributes["options"] == ["dry", "trolley", "live"]
    assert mode.attributes["chosen"] == "dry"
    assert mode.attributes["mode_cap"] == "trolley"

    assert hass.states.get(TESCO).state == "missing"
    assert hass.states.get(TESCO).attributes["friendly_name"] == "Groceries Tesco login"
    assert hass.states.get(TESCO).attributes["last_check"] == "2026-12-09T18:00:00.000Z"
    # Sainsbury's was never checked: the gateway says null.
    assert hass.states.get(SAINSBURYS).state == "unknown"
    assert hass.states.get(SAINSBURYS).attributes["friendly_name"] == (
        "Groceries Sainsbury's login"
    )
    assert registry.async_get(SAINSBURYS).unique_id == f"{UNIQUE_ID}-sainsburys_login"
    # Only health was asked: it never contacts a shop.
    assert {path for _, path, _, _ in gateway.requests} == {"/v1/health"}


@pytest.mark.parametrize(
    ("chosen", "cap", "shown"),
    [("live", "trolley", "trolley"), ("trolley", "dry", "dry"), ("live", "pay", "live")],
)
@pytest.mark.usefixtures("tandoor")
async def test_the_mode_is_the_lower_of_the_option_and_the_cap(
    hass: HomeAssistant,
    gateway: FakeGateway,
    config_entry: MockConfigEntry,
    chosen: str,
    cap: str,
    shown: str,
) -> None:
    gateway.mode_cap = cap
    await set_up(hass, gateway_entry(config_entry, {"mode": chosen}))

    assert hass.states.get(MODE).state == shown


@pytest.mark.usefixtures("tandoor")
async def test_a_login_change_shows_at_the_next_health_read(
    hass: HomeAssistant,
    gateway: FakeGateway,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    gateway.logins["sainsburys"] = None
    await set_up(hass, gateway_entry(config_entry))
    assert hass.states.get(SAINSBURYS).state == "unknown"
    health = gateway.health()
    health["retailers"]["sainsburys"] |= {
        "login": "ok",
        "expires_at": "2026-12-09T20:00:00.000Z",
        "last_check": "2026-12-08T19:55:00.000Z",
    }
    gateway.health = lambda: health  # type: ignore[method-assign]

    await five_minutes_pass(hass, freezer)

    state = hass.states.get(SAINSBURYS)
    assert state.state == "ok"
    assert state.attributes["expires_at"] == "2026-12-09T20:00:00.000Z"


@pytest.mark.usefixtures("tandoor")
async def test_a_shop_switched_on_later_gets_its_sensor(
    hass: HomeAssistant, gateway: FakeGateway, config_entry: MockConfigEntry, freezer
) -> None:
    health = gateway.health()
    health["retailers"]["ocado"] |= {"enabled": False, "login": None}
    original = gateway.health
    gateway.health = lambda: health  # type: ignore[method-assign]
    await set_up(hass, gateway_entry(config_entry))
    assert hass.states.get(OCADO) is None

    gateway.health = original  # type: ignore[method-assign]
    await five_minutes_pass(hass, freezer)

    assert hass.states.get(OCADO).state == "missing"


# -- when the gateway fails -------------------------------------------------------------------


@pytest.mark.usefixtures("tandoor")
async def test_a_gateway_that_is_down_leaves_tandoor_alone(
    hass: HomeAssistant,
    gateway: FakeGateway,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    entry = gateway_entry(config_entry)
    await set_up(hass, entry)
    gateway.fail_next("/v1/health", 500, {"error": "internal", "message": "Boom"})

    await five_minutes_pass(hass, freezer)

    assert entry.state is ConfigEntryState.LOADED
    assert hass.states.get(MODE).state == STATE_UNAVAILABLE
    assert hass.states.get(TESCO).state == STATE_UNAVAILABLE
    assert hass.states.get("todo.tandoor_shopping_list").state == "11"
    assert hass.states.get("sensor.tandoor_on_hand").state == "0"

    await five_minutes_pass(hass, freezer)  # and back

    assert hass.states.get(MODE).state == "dry"


@pytest.mark.usefixtures("tandoor")
async def test_setup_goes_on_when_the_gateway_is_down(
    hass: HomeAssistant, config_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(f"{GATEWAY_URL}/v1/health", status=502)
    entry = gateway_entry(config_entry)

    data = await set_up(hass, entry)

    assert entry.state is ConfigEntryState.LOADED
    assert data.gateway is not None
    assert not data.gateway.coordinator.last_update_success
    assert hass.states.get(MODE).state == STATE_UNAVAILABLE
    assert hass.states.get("todo.tandoor_shopping_list") is not None


@pytest.mark.usefixtures("tandoor")
async def test_a_refused_gateway_token_asks_for_the_gateways_token(
    hass: HomeAssistant,
    gateway: FakeGateway,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    entry = gateway_entry(config_entry)
    await set_up(hass, entry)
    gateway.token = "changed-on-server-0123456789abcdef0123456789"

    await five_minutes_pass(hass, freezer)

    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH
    assert flows[0]["step_id"] == "reauth_gateway"
    assert entry.state is ConfigEntryState.LOADED  # Tandoor's side keeps going
    assert hass.states.get(MODE).state == STATE_UNAVAILABLE


# -- adding a gateway later, and diagnostics -------------------------------------------------------


@pytest.mark.usefixtures("tandoor", "gateway")
async def test_adding_a_gateway_through_reconfigure_adds_the_device(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    await set_up(hass, config_entry)
    assert hass.states.get(MODE) is None

    result = await config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "reconfigure_gateway"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_GATEWAY_URL: GATEWAY_URL, CONF_GATEWAY_TOKEN: GATEWAY_TOKEN}
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    assert result["reason"] == "reconfigure_successful"
    assert config_entry.state is ConfigEntryState.LOADED
    assert hass.states.get(MODE).state == "dry"

    # And unloading takes down what was set up.
    assert await hass.config_entries.async_unload(config_entry.entry_id)
    assert config_entry.state is ConfigEntryState.NOT_LOADED


@pytest.mark.usefixtures("tandoor", "gateway")
async def test_diagnostics_show_the_gateway_without_its_token(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    entry = gateway_entry(config_entry)
    await set_up(hass, entry)

    result = await async_get_config_entry_diagnostics(hass, entry)

    assert result["entry"]["data"][CONF_GATEWAY_TOKEN] == "**REDACTED**"
    assert result["entry"]["data"][CONF_GATEWAY_URL] == GATEWAY_URL
    assert GATEWAY_TOKEN not in str(result)
    assert result["gateway"]["mode_cap"] == "trolley"
    assert result["gateway"]["retailers"]["fake"]["login"] == "ok"
