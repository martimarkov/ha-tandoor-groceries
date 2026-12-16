"""The config flow's gateway parts: the setup step, Reconfigure's menu, and the gateway reauth.

A fake Tandoor and a fake gateway (tests/fake_gateway.py) answer on one mocker.
"""

from __future__ import annotations

from collections.abc import Iterator
from unittest.mock import AsyncMock, patch

import aiohttp
import probatio
import pytest
from homeassistant.config_entries import SOURCE_USER
from homeassistant.const import CONF_API_TOKEN, CONF_URL
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType, InvalidData
from homeassistant.helpers.selector import SelectSelector
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from custom_components.tandoor_groceries.const import (
    CONF_GATEWAY_TOKEN,
    CONF_GATEWAY_URL,
    CONF_USER_ID,
    CONF_USERNAME,
    DEFAULT_GATEWAY_URL,
    DOMAIN,
)

from .conftest import USER_ID
from .fake_gateway import GATEWAY_TOKEN, GATEWAY_URL, FakeGateway
from .helpers import BASE_URL, TOKEN
from .phones import add_other_tracker, add_person, add_phone, add_user

OTHER_URL = "http://192.168.1.95:7880"
NEW_TOKEN = "new-gateway-token-0123456789abcdef0123456789"


@pytest.fixture
def mock_setup_entry() -> Iterator[AsyncMock]:
    """Keep the integration itself from setting up: these tests are about the flow."""
    with patch(
        "custom_components.tandoor_groceries.async_setup_entry", return_value=True
    ) as mock:
        yield mock


@pytest.fixture
def gateway(aioclient_mock: AiohttpClientMocker) -> FakeGateway:
    fake = FakeGateway()
    fake.register(aioclient_mock)
    return fake


def health_auth(mock: AiohttpClientMocker) -> list[str]:
    """The Authorization header of every health request."""
    return [
        headers["Authorization"]
        for _, url, _, headers in mock.mock_calls
        if url.path == "/v1/health"
    ]


def with_gateway(entry: MockConfigEntry, url: str = GATEWAY_URL) -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        title=entry.title,
        unique_id=entry.unique_id,
        data=dict(entry.data) | {CONF_GATEWAY_URL: url, CONF_GATEWAY_TOKEN: GATEWAY_TOKEN},
    )


async def to_gateway_step(hass: HomeAssistant) -> dict:
    """Run the user step against the fake Tandoor; return the gateway form."""
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_URL: BASE_URL, CONF_API_TOKEN: TOKEN}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "gateway"
    assert result["errors"] == {}
    return result


def suggested(result: dict, name: str) -> object:
    for marker in result["data_schema"].schema:
        if str(marker) == name:
            return (marker.description or {}).get("suggested_value")
    raise KeyError(name)


# -- the setup step ---------------------------------------------------------------------------


@pytest.mark.usefixtures("mock_setup_entry", "tandoor")
async def test_setup_with_the_gateway(
    hass: HomeAssistant, gateway: FakeGateway, aioclient_mock: AiohttpClientMocker
) -> None:
    result = await to_gateway_step(hass)
    assert suggested(result, CONF_GATEWAY_URL) == DEFAULT_GATEWAY_URL

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_GATEWAY_URL: f" {GATEWAY_URL}/ ", CONF_GATEWAY_TOKEN: f" {GATEWAY_TOKEN} "},
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "alex (Home)"
    assert result["data"] == {
        CONF_URL: BASE_URL,
        CONF_API_TOKEN: TOKEN,
        CONF_USER_ID: USER_ID,
        CONF_USERNAME: "alex",
        CONF_GATEWAY_URL: GATEWAY_URL,
        CONF_GATEWAY_TOKEN: GATEWAY_TOKEN,
    }
    # Only health, which never calls a shop.
    assert [path for _, path, _, _ in gateway.requests] == ["/v1/health"]
    assert health_auth(aioclient_mock) == [f"Bearer {GATEWAY_TOKEN}"]


@pytest.mark.usefixtures("mock_setup_entry", "tandoor", "gateway")
async def test_setup_skips_the_gateway_without_a_token(hass: HomeAssistant) -> None:
    result = await to_gateway_step(hass)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_GATEWAY_URL: GATEWAY_URL, CONF_GATEWAY_TOKEN: "  "}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert CONF_GATEWAY_URL not in result["data"]
    assert CONF_GATEWAY_TOKEN not in result["data"]


@pytest.mark.usefixtures("mock_setup_entry", "tandoor", "gateway")
async def test_setup_wrong_gateway_token_then_right(hass: HomeAssistant) -> None:
    result = await to_gateway_step(hass)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_GATEWAY_URL: GATEWAY_URL, CONF_GATEWAY_TOKEN: "wrong"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "gateway"
    assert result["errors"] == {"base": "invalid_auth"}
    assert suggested(result, CONF_GATEWAY_URL) == GATEWAY_URL  # what was typed stays

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_GATEWAY_URL: GATEWAY_URL, CONF_GATEWAY_TOKEN: GATEWAY_TOKEN}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_GATEWAY_TOKEN] == GATEWAY_TOKEN


@pytest.mark.parametrize(
    ("answer", "url", "error"),
    [
        pytest.param({"exc": aiohttp.ClientConnectionError("refused")}, OTHER_URL,
                     "cannot_connect", id="nothing answers"),
        pytest.param({"text": "<html>router</html>"}, OTHER_URL, "cannot_connect",
                     id="not the gateway"),
        pytest.param({"status": 500}, OTHER_URL, "cannot_connect", id="500"),
        pytest.param(None, "gateway.test:7880", "invalid_url", id="no scheme"),
        pytest.param(None, "", "invalid_url", id="no address"),
    ],
)
@pytest.mark.usefixtures("mock_setup_entry", "tandoor", "gateway")
async def test_setup_gateway_errors(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    answer: dict | None,
    url: str,
    error: str,
) -> None:
    if answer is not None:
        aioclient_mock.get(f"{OTHER_URL}/v1/health", **answer)
    result = await to_gateway_step(hass)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_GATEWAY_URL: url, CONF_GATEWAY_TOKEN: GATEWAY_TOKEN}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}


@pytest.mark.usefixtures("mock_setup_entry", "tandoor", "gateway")
async def test_setup_gateway_unexpected_error(hass: HomeAssistant) -> None:
    result = await to_gateway_step(hass)

    with patch(
        "custom_components.tandoor_groceries.config_flow.GatewayClient.health",
        side_effect=RuntimeError("boom"),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_GATEWAY_URL: GATEWAY_URL, CONF_GATEWAY_TOKEN: GATEWAY_TOKEN}
        )

    assert result["errors"] == {"base": "unknown"}


# -- Reconfigure: the supermarket gateway -------------------------------------------------------


async def reconfigure_gateway(hass: HomeAssistant, entry: MockConfigEntry) -> dict:
    entry.add_to_hass(hass)
    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.MENU
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "reconfigure_gateway"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure_gateway"
    return result


@pytest.mark.usefixtures("mock_setup_entry", "gateway")
async def test_reconfigure_adds_a_gateway(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    result = await reconfigure_gateway(hass, config_entry)
    assert suggested(result, CONF_GATEWAY_URL) == DEFAULT_GATEWAY_URL

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_GATEWAY_URL: GATEWAY_URL, CONF_GATEWAY_TOKEN: GATEWAY_TOKEN}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert config_entry.data[CONF_GATEWAY_URL] == GATEWAY_URL
    assert config_entry.data[CONF_GATEWAY_TOKEN] == GATEWAY_TOKEN
    assert config_entry.data[CONF_API_TOKEN] == TOKEN  # Tandoor's stays


@pytest.mark.usefixtures("mock_setup_entry")
async def test_reconfigure_a_blank_token_keeps_the_saved_one(
    hass: HomeAssistant, config_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    FakeGateway(base_url=OTHER_URL).register(aioclient_mock)
    entry = with_gateway(config_entry)
    result = await reconfigure_gateway(hass, entry)
    assert suggested(result, CONF_GATEWAY_URL) == GATEWAY_URL

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_GATEWAY_URL: OTHER_URL}
    )
    await hass.async_block_till_done()

    assert result["reason"] == "reconfigure_successful"
    assert entry.data[CONF_GATEWAY_URL] == OTHER_URL
    assert entry.data[CONF_GATEWAY_TOKEN] == GATEWAY_TOKEN
    assert health_auth(aioclient_mock) == [f"Bearer {GATEWAY_TOKEN}"]


@pytest.mark.usefixtures("mock_setup_entry", "gateway")
async def test_reconfigure_needs_a_token_when_none_is_saved(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    result = await reconfigure_gateway(hass, config_entry)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_GATEWAY_URL: GATEWAY_URL}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "token_needed"}
    assert CONF_GATEWAY_URL not in config_entry.data


@pytest.mark.usefixtures("mock_setup_entry", "gateway")
async def test_reconfigure_wrong_token(hass: HomeAssistant, config_entry: MockConfigEntry) -> None:
    entry = with_gateway(config_entry)
    result = await reconfigure_gateway(hass, entry)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_GATEWAY_URL: GATEWAY_URL, CONF_GATEWAY_TOKEN: "wrong"}
    )

    assert result["errors"] == {"base": "invalid_auth"}
    assert entry.data[CONF_GATEWAY_TOKEN] == GATEWAY_TOKEN


@pytest.mark.usefixtures("mock_setup_entry", "gateway")
async def test_reconfigure_clearing_both_stops_using_the_gateway(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    entry = with_gateway(config_entry)
    result = await reconfigure_gateway(hass, entry)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_GATEWAY_URL: "", CONF_GATEWAY_TOKEN: ""}
    )
    await hass.async_block_till_done()

    assert result["reason"] == "reconfigure_successful"
    assert entry.data == dict(config_entry.data)


# -- the gateway's reauth -----------------------------------------------------------------------


@pytest.mark.usefixtures("mock_setup_entry", "tandoor")
async def test_gateway_reauth_asks_for_the_gateway_token_only(
    hass: HomeAssistant,
    gateway: FakeGateway,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    entry = with_gateway(config_entry)
    entry.add_to_hass(hass)
    gateway.token = NEW_TOKEN  # the gateway's token was changed on the server

    result = await entry.start_reauth_flow(hass, data={"gateway": True})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_gateway"
    assert result["description_placeholders"]["url"] == GATEWAY_URL
    assert set(result["data_schema"]({CONF_GATEWAY_TOKEN: "x"})) == {CONF_GATEWAY_TOKEN}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_GATEWAY_TOKEN: GATEWAY_TOKEN}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_auth"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_GATEWAY_TOKEN: f" {NEW_TOKEN} "}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_GATEWAY_TOKEN] == NEW_TOKEN
    assert entry.data[CONF_API_TOKEN] == TOKEN
    # Tandoor wasn't asked anything.
    assert {url.host for _, url, _, _ in aioclient_mock.mock_calls} == {"gateway.test"}


@pytest.mark.usefixtures("mock_setup_entry", "tandoor", "gateway")
async def test_tandoor_reauth_is_unchanged(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    entry = with_gateway(config_entry)
    entry.add_to_hass(hass)

    result = await entry.start_reauth_flow(hass)

    assert result["step_id"] == "reauth_confirm"


# -- the basket's options -----------------------------------------------------------------------


def field(result: dict, name: str) -> tuple[object, object]:
    for marker, selector in result["data_schema"].schema.items():
        if str(marker) == name:
            return marker, selector
    raise KeyError(name)


async def open_options(hass: HomeAssistant, entry: MockConfigEntry) -> dict:
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    return result


PANTRY_INPUT = {"scan_interval": 60, "count_unit": "piece"}


@pytest.mark.usefixtures("tandoor", "gateway")
async def test_options_with_a_gateway_offer_the_basket(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    entry = with_gateway(config_entry)
    result = await open_options(hass, entry)

    assert result["data_schema"]({}) == PANTRY_INPUT | {
        "mode": "dry",
        "retailer": "fake",
        "pack_choice": "cheapest",
        "limit": 120.0,
        "low_basket_threshold": 50.0,
        "low_basket_charge": 7.5,
        "approval_expiry": 30,
        "ai_timeout": 60,
    }
    assert field(result, "mode")[1].config["options"] == ["dry", "trolley", "live"]
    assert field(result, "mode")[1].config["translation_key"] == "mode"
    # The shops the gateway has switched on that had a login, by id, with its labels: Tesco
    # and Ocado were never logged in.
    assert field(result, "retailer")[1].config["options"] == [
        {"value": "fake", "label": "Fake shop"},
        {"value": "sainsburys", "label": "Sainsbury's"},
    ]
    assert field(result, "pack_choice")[1].config["options"] == ["cheapest", "least_left_over"]
    # The foods to skip are one text box, with the default patterns one to a line.
    marker, skip = field(result, "skip_foods")
    assert marker.description == {"suggested_value": "water\nwater for *\nreserved *water"}
    assert skip.config["multiline"] is True

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        PANTRY_INPUT
        | {"mode": "trolley", "retailer": "sainsburys", "pack_choice": "least_left_over"}
        | {"skip_foods": marker.description["suggested_value"]},
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options == {
        "scan_interval": 60,
        "count_unit": "piece",
        "default_location": None,
        "counted_locations": [],
        "mode": "trolley",
        "retailer": "sainsburys",
        "pack_choice": "least_left_over",
        "limit": 120.0,
        "low_basket_threshold": 50.0,
        "low_basket_charge": 7.5,
        "approvers": [],
        "approval_expiry": 30,
        "skip_foods": ["water", "water for *", "reserved *water"],
        "ai_entity": None,
        "ai_timeout": 60,
    }


@pytest.mark.usefixtures("tandoor", "gateway")
async def test_options_save_the_low_basket_delivery_numbers(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    entry = with_gateway(config_entry)
    result = await open_options(hass, entry)
    for name, low, high in (
        ("low_basket_threshold", 0, 1000),
        ("low_basket_charge", 0, 50),
    ):
        config = field(result, name)[1].config
        assert (config["min"], config["max"], config["step"]) == (low, high, 0.01)
        assert config["unit_of_measurement"] == "£"
    # A number outside its range is refused by the form, as the limit is.
    for bad in (
        {"low_basket_threshold": -1},
        {"low_basket_threshold": 1000.01},
        {"low_basket_charge": 50.01},
        {"low_basket_charge": -0.5},
    ):
        with pytest.raises(InvalidData):
            await hass.config_entries.options.async_configure(
                result["flow_id"], PANTRY_INPUT | bad
            )

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        PANTRY_INPUT | {"low_basket_threshold": 40, "low_basket_charge": 6.25},
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options["low_basket_threshold"] == 40.0
    assert entry.options["low_basket_charge"] == 6.25


@pytest.mark.usefixtures("tandoor", "gateway")
async def test_options_offer_an_ai_model_and_a_time_limit_for_the_ai_check(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    entry = with_gateway(config_entry)
    result = await open_options(hass, entry)

    # An entity selector limited to ai_task, with nothing chosen: the check is off.
    marker, model = field(result, "ai_entity")
    assert marker.description == {"suggested_value": None}
    assert model.config["domain"] == ["ai_task"]
    assert model.config["multiple"] is False
    config = field(result, "ai_timeout")[1].config
    assert (config["min"], config["max"], config["step"]) == (10, 300, 1)
    assert config["unit_of_measurement"] == "s"
    # A time outside 10 to 300 seconds is refused by the form.
    for bad in (9, 301):
        with pytest.raises(InvalidData):
            await hass.config_entries.options.async_configure(
                result["flow_id"], PANTRY_INPUT | {"ai_timeout": bad}
            )
    # So is an entity of another kind.
    with pytest.raises(InvalidData):
        await hass.config_entries.options.async_configure(
            result["flow_id"], PANTRY_INPUT | {"ai_entity": "conversation.some_agent"}
        )

    # An ai_task entity that doesn't exist is allowed: the check reports it as unavailable.
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        PANTRY_INPUT | {"ai_entity": "ai_task.not_there_yet", "ai_timeout": 120},
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options["ai_entity"] == "ai_task.not_there_yet"
    assert entry.options["ai_timeout"] == 120

    # The form suggests what was saved; clearing the box switches the check off again.
    again = await hass.config_entries.options.async_init(entry.entry_id)
    assert field(again, "ai_entity")[0].description == {"suggested_value": "ai_task.not_there_yet"}
    assert field(again, "ai_timeout")[0].default() == 120
    result = await hass.config_entries.options.async_configure(
        again["flow_id"], PANTRY_INPUT | {"ai_timeout": 120}
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options["ai_entity"] is None


@pytest.mark.usefixtures("tandoor", "gateway")
async def test_options_save_the_foods_to_skip_one_pattern_to_a_line(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    entry = with_gateway(config_entry)
    result = await open_options(hass, entry)

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        PANTRY_INPUT
        | {"skip_foods": "  Water  \n\n   \nSalt   and   pepper\nwater\r\n*  ice cubes "},
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    assert result["type"] is FlowResultType.CREATE_ENTRY
    # Trimmed, blank lines gone, a pattern written twice (in any case) kept once.
    assert entry.options["skip_foods"] == ["Water", "Salt and pepper", "* ice cubes"]


@pytest.mark.usefixtures("tandoor", "gateway")
async def test_options_with_the_skip_list_emptied_skip_nothing(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    entry = with_gateway(config_entry)
    result = await open_options(hass, entry)

    # An emptied text box is left out of the form's answer altogether.
    result = await hass.config_entries.options.async_configure(result["flow_id"], PANTRY_INPUT)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options["skip_foods"] == []
    # It stays empty when the form is opened again: the defaults don't come back.
    again = await hass.config_entries.options.async_init(entry.entry_id)
    assert field(again, "skip_foods")[0].description == {"suggested_value": ""}


@pytest.mark.usefixtures("tandoor", "gateway")
@pytest.mark.parametrize(
    ("typed", "error"),
    [
        ("\n".join(f"food {n}" for n in range(101)), "skip_foods_too_many"),
        ("x" * 101, "skip_foods_too_long"),
        ("water\n*", "skip_foods_no_text"),
        ("  ?* \n", "skip_foods_no_text"),
    ],
)
async def test_options_refuse_a_skip_list_that_doesnt_fit(
    hass: HomeAssistant, config_entry: MockConfigEntry, typed: str, error: str
) -> None:
    entry = with_gateway(config_entry)
    result = await open_options(hass, entry)

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], PANTRY_INPUT | {"limit": 99.0, "skip_foods": typed}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"skip_foods": error}
    # What was typed stays in the box to be put right; nothing was saved.
    assert field(result, "skip_foods")[0].description == {"suggested_value": typed}
    assert "skip_foods" not in entry.options


@pytest.mark.usefixtures("tandoor", "gateway")
async def test_options_accept_the_most_patterns_of_the_longest_length(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    entry = with_gateway(config_entry)
    result = await open_options(hass, entry)
    patterns = [f"{n:03d}" + "x" * 97 for n in range(100)]

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], PANTRY_INPUT | {"skip_foods": "\n".join(patterns)}
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options["skip_foods"] == patterns


@pytest.mark.usefixtures("tandoor", "gateway")
async def test_a_skip_list_error_and_a_count_unit_error_are_both_shown(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    entry = with_gateway(config_entry)
    result = await open_options(hass, entry)

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"scan_interval": 60, "count_unit": "  ", "skip_foods": "*"}
    )

    assert result["errors"] == {"count_unit": "count_unit_empty", "skip_foods": "skip_foods_no_text"}


@pytest.mark.usefixtures("tandoor", "gateway")
async def test_options_save_the_limit_expiry_and_approvers_with_their_phones(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    add_user(hass, "user-a", "User A")
    add_user(hass, "user-b", "User B")
    add_person(hass, "Person A", "user-a", [add_phone(hass, "Phone A"), add_phone(hass, "Phone B")])
    entry = with_gateway(config_entry)
    result = await open_options(hass, entry)
    users = field(result, "approvers")[1].config["options"]
    assert {o["value"] for o in users} == {"user-a", "user-b"}

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        PANTRY_INPUT
        | {"limit": 95.5, "approval_expiry": 20, "approvers": ["user-a", "user-b"]},
    )

    # One form for each approver, in the order chosen, titled with their name; only the last
    # one saves.
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "approver"
    assert result["description_placeholders"] == {"name": "User A"}
    assert result["last_step"] is False
    assert [str(marker) for marker in result["data_schema"].schema] == ["notify"]

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"notify": "mobile_app_phone_b"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "approver"
    assert result["description_placeholders"] == {"name": "User B"}
    assert result["last_step"] is True
    assert entry.options == {}  # nothing is saved until the last form

    result = await hass.config_entries.options.async_configure(result["flow_id"], {})
    await hass.async_block_till_done(wait_background_tasks=True)

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options["limit"] == 95.5
    assert entry.options["approval_expiry"] == 20
    assert entry.options["approvers"] == [
        {"user_id": "user-a", "notify": "mobile_app_phone_b"},
        {"user_id": "user-b", "notify": None},
    ]


@pytest.mark.usefixtures("tandoor", "gateway")
async def test_options_choosing_nobody_clears_the_approvers(
    hass: HomeAssistant, config_entry: MockConfigEntry, hass_admin_user
) -> None:
    entry = with_gateway(config_entry)
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        entry,
        options={"approvers": [{"user_id": hass_admin_user.id, "notify": "mobile_app_phone_a"}]},
    )
    result = await open_options(hass, entry)
    assert field(result, "approvers")[0].description == {"suggested_value": [hass_admin_user.id]}

    result = await hass.config_entries.options.async_configure(result["flow_id"], PANTRY_INPUT)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options["approvers"] == []


@pytest.mark.usefixtures("tandoor", "gateway")
async def test_the_approvers_form_is_a_dropdown_of_the_persons_phones(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    add_user(hass, "user-a", "User A")
    add_person(
        hass,
        "Person A",
        "user-a",
        [add_phone(hass, "Phone A", friendly_name="Phone A (kitchen)"), add_phone(hass, "Phone B")],
    )
    add_phone(hass, "Phone C")  # somebody else's, so not offered
    result = await open_options(hass, with_gateway(config_entry))

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], PANTRY_INPUT | {"approvers": ["user-a"]}
    )

    marker, selector = field(result, "notify")
    assert isinstance(selector, SelectSelector)
    assert selector.config["mode"] == "dropdown"
    assert selector.config["custom_value"] is False
    assert selector.config["multiple"] is False
    assert selector.config["options"] == [
        {"value": "mobile_app_phone_a", "label": "Phone A (kitchen)"},
        {"value": "mobile_app_phone_b", "label": "Phone B"},
    ]
    assert isinstance(marker, probatio.Optional)  # it may stay empty
    assert marker.description == {"suggested_value": None}  # two phones: none is chosen
    assert result["last_step"] is True
    # Only what is listed can be chosen: no typing a name.
    with pytest.raises(InvalidData):
        await hass.config_entries.options.async_configure(
            result["flow_id"], {"notify": "mobile_app_phone_c"}
        )


@pytest.mark.usefixtures("tandoor", "gateway")
async def test_the_approvers_only_phone_is_chosen_for_them(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    add_user(hass, "user-a", "User A")
    add_person(hass, "Person A", "user-a", [add_phone(hass, "Phone A")])
    add_phone(hass, "Phone B")
    entry = with_gateway(config_entry)
    result = await open_options(hass, entry)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], PANTRY_INPUT | {"approvers": ["user-a"]}
    )
    assert field(result, "notify")[0].description == {"suggested_value": "mobile_app_phone_a"}
    assert field(result, "notify")[1].config["options"] == [
        {"value": "mobile_app_phone_a", "label": "Phone A"}
    ]

    # Saving the form as it stands (the browser sends the suggested value) keeps it ...
    saved = await hass.config_entries.options.async_configure(
        result["flow_id"], {"notify": "mobile_app_phone_a"}
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    assert saved["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options["approvers"] == [{"user_id": "user-a", "notify": "mobile_app_phone_a"}]


@pytest.mark.usefixtures("tandoor", "gateway")
async def test_the_saved_phone_of_an_approver_is_suggested(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    add_user(hass, "user-a", "User A")
    add_person(hass, "Person A", "user-a", [add_phone(hass, "Phone A"), add_phone(hass, "Phone B")])
    entry = with_gateway(config_entry)
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        entry, options={"approvers": [{"user_id": "user-a", "notify": "mobile_app_phone_b"}]}
    )
    result = await open_options(hass, entry)

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], PANTRY_INPUT | {"approvers": ["user-a"]}
    )

    assert field(result, "notify")[0].description == {"suggested_value": "mobile_app_phone_b"}
    assert len(field(result, "notify")[1].config["options"]) == 2


@pytest.mark.usefixtures("tandoor", "gateway")
async def test_an_approver_can_be_left_with_no_phone(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    add_user(hass, "user-a", "User A")
    add_person(hass, "Person A", "user-a", [add_phone(hass, "Phone A")])
    entry = with_gateway(config_entry)
    result = await open_options(hass, entry)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], PANTRY_INPUT | {"approvers": ["user-a"]}
    )

    # ... and clearing it, which sends nothing for the field, leaves them with no phone.
    result = await hass.config_entries.options.async_configure(result["flow_id"], {})
    await hass.async_block_till_done(wait_background_tasks=True)

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options["approvers"] == [{"user_id": "user-a", "notify": None}]


@pytest.mark.usefixtures("tandoor", "gateway")
async def test_an_approver_with_no_phone_linked_is_offered_every_phone(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    add_user(hass, "user-a", "User A")
    add_phone(hass, "Phone B")
    add_phone(hass, "Phone A")
    add_person(hass, "Person A", "user-a", [add_other_tracker(hass, "Laptop")])
    entry = with_gateway(config_entry)
    result = await open_options(hass, entry)

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], PANTRY_INPUT | {"approvers": ["user-a"]}
    )

    assert field(result, "notify")[1].config["options"] == [
        {"value": "mobile_app_phone_a", "label": "Phone A"},
        {"value": "mobile_app_phone_b", "label": "Phone B"},
    ]
    assert field(result, "notify")[0].description == {"suggested_value": None}
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"notify": "mobile_app_phone_b"}
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    assert entry.options["approvers"] == [{"user_id": "user-a", "notify": "mobile_app_phone_b"}]


@pytest.mark.usefixtures("tandoor", "gateway")
async def test_an_approver_may_be_asked_when_no_phone_exists_at_all(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    add_user(hass, "user-a", "User A")
    entry = with_gateway(config_entry)
    result = await open_options(hass, entry)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], PANTRY_INPUT | {"approvers": ["user-a"]}
    )
    assert field(result, "notify")[1].config["options"] == []

    result = await hass.config_entries.options.async_configure(result["flow_id"], {})
    await hass.async_block_till_done(wait_background_tasks=True)

    assert entry.options["approvers"] == [{"user_id": "user-a", "notify": None}]


@pytest.mark.usefixtures("tandoor", "gateway")
async def test_a_saved_phone_stays_to_choose_even_when_it_is_no_longer_listed(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    add_user(hass, "user-a", "User A")
    add_person(hass, "Person A", "user-a", [add_phone(hass, "Phone A"), add_phone(hass, "Phone B")])
    entry = with_gateway(config_entry)
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        entry, options={"approvers": [{"user_id": "user-a", "notify": "mobile_app_old_phone"}]}
    )
    result = await open_options(hass, entry)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], PANTRY_INPUT | {"approvers": ["user-a"]}
    )

    # It is offered, by its service name, and the form starts on it.
    assert field(result, "notify")[1].config["options"] == [
        {"value": "mobile_app_phone_a", "label": "Phone A"},
        {"value": "mobile_app_phone_b", "label": "Phone B"},
        {"value": "mobile_app_old_phone", "label": "mobile_app_old_phone"},
    ]
    assert field(result, "notify")[0].description == {"suggested_value": "mobile_app_old_phone"}

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"notify": "mobile_app_old_phone"}
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    assert entry.options["approvers"] == [{"user_id": "user-a", "notify": "mobile_app_old_phone"}]


@pytest.mark.usefixtures("tandoor", "gateway")
async def test_an_approver_is_called_by_their_person_when_the_user_has_no_name(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    add_user(hass, "user-a", "")
    add_person(hass, "Person A", "user-a", [])
    result = await open_options(hass, with_gateway(config_entry))

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], PANTRY_INPUT | {"approvers": ["user-a"]}
    )

    assert result["description_placeholders"] == {"name": "Person A"}


@pytest.mark.usefixtures("tandoor")
async def test_options_without_a_gateway_hide_the_basket_and_keep_it(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    saved = {
        "mode": "live",
        "retailer": "tesco",
        "pack_choice": "least_left_over",
        "limit": 80.0,
        "low_basket_threshold": 40.0,
        "low_basket_charge": 6.0,
        "approvers": [{"user_id": "user-a", "notify": "mobile_app_phone_a"}],
        "approval_expiry": 15,
        "skip_foods": ["salt", "* ice"],
        "ai_entity": "ai_task.some_model",
        "ai_timeout": 120,
    }
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=config_entry.title,
        unique_id=config_entry.unique_id,
        data=dict(config_entry.data),
        options=saved,
    )
    result = await open_options(hass, entry)
    for name in saved:
        with pytest.raises(KeyError):
            field(result, name)

    await hass.config_entries.options.async_configure(result["flow_id"], PANTRY_INPUT)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert {key: entry.options[key] for key in saved} == saved


@pytest.mark.usefixtures("tandoor")
async def test_options_when_the_gateway_doesnt_answer(
    hass: HomeAssistant, config_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(f"{GATEWAY_URL}/v1/health", exc=aiohttp.ClientConnectionError("down"))
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=config_entry.title,
        unique_id=config_entry.unique_id,
        data=with_gateway(config_entry).data,
        options={"retailer": "sainsburys"},
    )
    result = await open_options(hass, entry)

    assert field(result, "retailer")[1].config["options"] == [
        {"value": "sainsburys", "label": "sainsburys"},
        {"value": "fake", "label": "Fake shop"},
    ]
    assert result["data_schema"]({})["retailer"] == "sainsburys"


@pytest.mark.usefixtures("tandoor")
async def test_options_a_shop_switched_off_since_isnt_offered(
    hass: HomeAssistant, config_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    gateway = FakeGateway()
    health = gateway.health()
    health["retailers"]["ocado"] |= {"enabled": False, "login": "ok", "reason": "Switched off"}
    aioclient_mock.get(f"{GATEWAY_URL}/v1/health", json=health)
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=config_entry.title,
        unique_id=config_entry.unique_id,
        data=with_gateway(config_entry).data,
        options={"retailer": "ocado"},
    )
    result = await open_options(hass, entry)

    values = [o["value"] for o in field(result, "retailer")[1].config["options"]]
    assert values == ["fake", "sainsburys"]
    assert result["data_schema"]({})["retailer"] == "fake"


@pytest.mark.parametrize(
    ("logins", "offered"),
    [
        ({"tesco": "expired", "sainsburys": None}, ["fake", "tesco"]),
        ({"ocado": "error", "sainsburys": "missing"}, ["fake", "ocado"]),
        ({"fake": "expired", "sainsburys": None}, ["fake"]),
    ],
    ids=["expired counts, not checked doesn't", "error counts, missing doesn't", "fake shop"],
)
@pytest.mark.usefixtures("tandoor")
async def test_options_offer_only_shops_that_had_a_login(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    gateway: FakeGateway,
    logins: dict[str, str | None],
    offered: list[str],
) -> None:
    gateway.logins |= logins
    result = await open_options(hass, with_gateway(config_entry))

    values = [o["value"] for o in field(result, "retailer")[1].config["options"]]
    assert values == offered
    assert result["data_schema"]({})["retailer"] == "fake"


@pytest.mark.usefixtures("tandoor", "gateway")
async def test_options_keep_a_saved_shop_never_logged_in(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=config_entry.title,
        unique_id=config_entry.unique_id,
        data=with_gateway(config_entry).data,
        options={"retailer": "ocado"},
    )
    result = await open_options(hass, entry)

    # Saving the other options doesn't move the basket to another shop.
    assert field(result, "retailer")[1].config["options"] == [
        {"value": "fake", "label": "Fake shop"},
        {"value": "sainsburys", "label": "Sainsbury's"},
        {"value": "ocado", "label": "Ocado"},
    ]
    assert result["data_schema"]({})["retailer"] == "ocado"
