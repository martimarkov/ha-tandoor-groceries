"""The config flow's gateway parts: the setup step, Reconfigure's menu, and the gateway reauth.

A fake Tandoor and a fake gateway (tests/fake_gateway.py) answer on one mocker.
"""

from __future__ import annotations

from collections.abc import Iterator
from unittest.mock import AsyncMock, patch

import aiohttp
import pytest
from homeassistant.config_entries import SOURCE_USER
from homeassistant.const import CONF_API_TOKEN, CONF_URL
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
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
