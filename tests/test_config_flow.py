"""The config flow: setup, reauth, reconfigure and options, against a fake Tandoor."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from unittest.mock import AsyncMock, patch

import aiohttp
import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.config_entries import SOURCE_USER, ConfigEntryState
from homeassistant.const import CONF_API_TOKEN, CONF_SCAN_INTERVAL, CONF_URL
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType, InvalidData
from homeassistant.helpers import issue_registry as ir
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from custom_components.tandoor_groceries.config_flow import unique_id_for
from custom_components.tandoor_groceries.const import (
    CONF_USER_ID,
    CONF_USERNAME,
    DEFAULT_URL,
    DOMAIN,
)

from .conftest import UNIQUE_ID, USER_ID
from .fake_tandoor import FakeTandoor
from .helpers import BASE_URL, TOKEN

NEW_TOKEN = "new-token"
SAM = {"id": 2, "username": "sam", "display_name": "sam"}


@pytest.fixture
def mock_setup_entry() -> Iterator[AsyncMock]:
    """Keep the integration itself from setting up: these tests are about the flow."""
    with patch(
        "custom_components.tandoor_groceries.async_setup_entry", return_value=True
    ) as mock:
        yield mock


def paths(mock: AiohttpClientMocker) -> list[str]:
    return [url.path for _, url, _, _ in mock.mock_calls]


def last_auth(mock: AiohttpClientMocker) -> str:
    return mock.mock_calls[-1][3]["Authorization"]


async def start_user_flow(hass: HomeAssistant) -> str:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {}
    return result["flow_id"]


# -- user step ------------------------------------------------------------------------------


@pytest.mark.usefixtures("mock_setup_entry")
async def test_user_happy_path(
    hass: HomeAssistant, tandoor: FakeTandoor, aioclient_mock: AiohttpClientMocker
) -> None:
    flow_id = await start_user_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_URL: f" {BASE_URL}/ ", CONF_API_TOKEN: f" {TOKEN} "}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "alex (Home)"
    assert result["data"] == {
        CONF_URL: BASE_URL,
        CONF_API_TOKEN: TOKEN,
        CONF_USER_ID: USER_ID,
        CONF_USERNAME: "alex",
    }
    assert result["result"].unique_id == UNIQUE_ID
    # The checks of PLAN.md 3.2 and the token's scope, in order, and nothing else.
    assert paths(aioclient_mock) == [
        "/api/user-space/all_personal/",
        "/api/user-preference/",
        "/api/inventory-location/",
        "/api/access-token/",
    ]
    assert last_auth(aioclient_mock) == f"Bearer {TOKEN}"


async def test_user_form_suggests_the_default_address(hass: HomeAssistant) -> None:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})

    assert result["data_schema"]({CONF_API_TOKEN: TOKEN})[CONF_URL] == DEFAULT_URL


@pytest.mark.parametrize("status", [401, 403])
@pytest.mark.usefixtures("mock_setup_entry")
async def test_user_bad_token(hass: HomeAssistant, tandoor: FakeTandoor, status: int) -> None:
    """Tandoor 2.7.9 answers a wrong token with 403; 401 is treated the same."""
    tandoor.fail_all(status)
    flow_id = await start_user_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_URL: BASE_URL, CONF_API_TOKEN: "wrong"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_auth"}

    # The form can be sent again once the token is right.
    tandoor.status.clear()
    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_URL: BASE_URL, CONF_API_TOKEN: TOKEN}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.parametrize(
    "error", [aiohttp.ClientConnectionError("refused"), TimeoutError()], ids=["refused", "timeout"]
)
async def test_user_cannot_connect(
    hass: HomeAssistant, tandoor: FakeTandoor, error: Exception
) -> None:
    tandoor.errors["/api/user-space/all_personal/"] = error
    flow_id = await start_user_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_URL: BASE_URL, CONF_API_TOKEN: TOKEN}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}


async def test_user_not_tandoor(hass: HomeAssistant, tandoor: FakeTandoor) -> None:
    tandoor.status["/api/user-space/all_personal/"] = 404
    flow_id = await start_user_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_URL: BASE_URL, CONF_API_TOKEN: TOKEN}
    )

    assert result["errors"] == {"base": "not_tandoor"}


@pytest.mark.parametrize("url", ["tandoor.example.com", "ftp://tandoor.test", "https://"])
async def test_user_invalid_url(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, url: str
) -> None:
    flow_id = await start_user_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_URL: url, CONF_API_TOKEN: TOKEN}
    )

    assert result["errors"] == {"base": "invalid_url"}
    assert aioclient_mock.call_count == 0


@pytest.mark.usefixtures("mock_setup_entry")
async def test_user_shopping_add_onhand_on(hass: HomeAssistant, tandoor: FakeTandoor) -> None:
    tandoor.preference[0]["shopping_add_onhand"] = True
    flow_id = await start_user_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_URL: BASE_URL, CONF_API_TOKEN: TOKEN}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "add_onhand_on"}

    # Turned off in Tandoor, the same form goes through.
    tandoor.preference[0]["shopping_add_onhand"] = False
    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_URL: BASE_URL, CONF_API_TOKEN: TOKEN}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_user_without_household(hass: HomeAssistant, tandoor: FakeTandoor) -> None:
    tandoor.user_space[0]["household"] = None
    flow_id = await start_user_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_URL: BASE_URL, CONF_API_TOKEN: TOKEN}
    )

    assert result["errors"] == {"base": "no_household"}


async def test_user_without_pantry_rights(hass: HomeAssistant, tandoor: FakeTandoor) -> None:
    """The token worked for the user's own data, so a 403 on the Pantry is about rights."""
    tandoor.status["/api/inventory-location/"] = 403
    flow_id = await start_user_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_URL: BASE_URL, CONF_API_TOKEN: TOKEN}
    )

    assert result["errors"] == {"base": "no_pantry_access"}


@pytest.mark.usefixtures("mock_setup_entry")
async def test_user_read_only_token(hass: HomeAssistant, tandoor: FakeTandoor) -> None:
    """Tandoor refuses writes from a token without "write" in its scope."""
    tandoor.tokens[0]["scope"] = "read"
    flow_id = await start_user_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_URL: BASE_URL, CONF_API_TOKEN: TOKEN}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "token_read_only"}

    tandoor.tokens[0]["scope"] = "read write"
    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_URL: BASE_URL, CONF_API_TOKEN: TOKEN}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.parametrize(
    "change",
    [
        {"token": "tda_************_******_***********zzzz"},  # not ours
        {"status": 403},  # Tandoor won't list the tokens
    ],
    ids=["not-listed", "403"],
)
@pytest.mark.usefixtures("mock_setup_entry")
async def test_user_token_scope_unknown_passes(
    hass: HomeAssistant, tandoor: FakeTandoor, change: dict
) -> None:
    tandoor.tokens[0]["scope"] = "read"
    if "token" in change:
        tandoor.tokens[0]["token"] = change["token"]
    else:
        tandoor.status["/api/access-token/"] = change["status"]
    flow_id = await start_user_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_URL: BASE_URL, CONF_API_TOKEN: TOKEN}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_user_unexpected_error(hass: HomeAssistant, tandoor: FakeTandoor) -> None:
    tandoor.errors["/api/user-preference/"] = RuntimeError("boom")
    flow_id = await start_user_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_URL: BASE_URL, CONF_API_TOKEN: TOKEN}
    )

    assert result["errors"] == {"base": "unknown"}


async def test_user_already_set_up(
    hass: HomeAssistant, tandoor: FakeTandoor, config_entry: MockConfigEntry
) -> None:
    config_entry.add_to_hass(hass)
    flow_id = await start_user_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_URL: BASE_URL, CONF_API_TOKEN: "another-token"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.parametrize(
    ("url", "user_id", "expected"),
    [
        ("https://tandoor.example.com", 3, "tandoor.example.com-3"),
        ("http://192.168.1.80:8002", 3, "192.168.1.80:8002-3"),
        ("http://127.0.0.1:8080", 2, "127.0.0.1:8080-2"),
        ("http://tandoor.test:80", 1, "tandoor.test-1"),
    ],
)
def test_unique_id(url: str, user_id: int, expected: str) -> None:
    assert unique_id_for(url, user_id) == expected


# -- reauth ---------------------------------------------------------------------------------


@pytest.mark.usefixtures("mock_setup_entry")
async def test_reauth(
    hass: HomeAssistant,
    tandoor: FakeTandoor,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    config_entry.add_to_hass(hass)
    result = await config_entry.start_reauth_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"
    assert result["description_placeholders"]["username"] == "alex"
    # Only a token is asked for.
    assert set(result["data_schema"]({CONF_API_TOKEN: "x"})) == {CONF_API_TOKEN}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_TOKEN: NEW_TOKEN}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert config_entry.data[CONF_API_TOKEN] == NEW_TOKEN
    assert config_entry.data[CONF_URL] == BASE_URL
    assert last_auth(aioclient_mock) == f"Bearer {NEW_TOKEN}"


@pytest.mark.usefixtures("mock_setup_entry")
async def test_reauth_with_another_users_token_keeps_the_form_open(
    hass: HomeAssistant,
    tandoor: FakeTandoor,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    config_entry.add_to_hass(hass)
    alex = dict(tandoor.user_space[0]["user"])
    tandoor.user_space[0]["user"] |= SAM
    result = await config_entry.start_reauth_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_TOKEN: "sams-token"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"
    assert result["errors"] == {"base": "wrong_account"}
    assert config_entry.data[CONF_API_TOKEN] == TOKEN
    # Found out from the first check; the others aren't run with someone else's token.
    assert paths(aioclient_mock) == ["/api/user-space/all_personal/"]

    # The same prompt takes the right token.
    tandoor.user_space[0]["user"] = alex
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_TOKEN: NEW_TOKEN}
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert config_entry.data[CONF_API_TOKEN] == NEW_TOKEN


@pytest.mark.usefixtures("mock_setup_entry")
async def test_reauth_refuses_a_read_only_token(
    hass: HomeAssistant, tandoor: FakeTandoor, config_entry: MockConfigEntry
) -> None:
    config_entry.add_to_hass(hass)
    tandoor.tokens[0]["scope"] = "read"
    result = await config_entry.start_reauth_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_TOKEN: NEW_TOKEN}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "token_read_only"}
    assert config_entry.data[CONF_API_TOKEN] == TOKEN


@pytest.mark.usefixtures("mock_setup_entry")
async def test_reauth_bad_token_then_good(
    hass: HomeAssistant, tandoor: FakeTandoor, config_entry: MockConfigEntry
) -> None:
    config_entry.add_to_hass(hass)
    tandoor.fail_all(403)
    result = await config_entry.start_reauth_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_TOKEN: "still-wrong"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_auth"}

    tandoor.status.clear()
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_TOKEN: NEW_TOKEN}
    )
    await hass.async_block_till_done()
    assert result["reason"] == "reauth_successful"


@pytest.mark.usefixtures("mock_setup_entry")
async def test_reauth_refuses_shopping_add_onhand(
    hass: HomeAssistant, tandoor: FakeTandoor, config_entry: MockConfigEntry
) -> None:
    config_entry.add_to_hass(hass)
    tandoor.preference[0]["shopping_add_onhand"] = True
    result = await config_entry.start_reauth_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_TOKEN: NEW_TOKEN}
    )

    assert result["errors"] == {"base": "add_onhand_on"}
    assert config_entry.data[CONF_API_TOKEN] == TOKEN


# -- reconfigure ----------------------------------------------------------------------------

LAN_URL = "http://192.168.1.80:8002"


@pytest.mark.usefixtures("mock_setup_entry")
async def test_reconfigure_address(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    FakeTandoor(base_url=LAN_URL).register(aioclient_mock)
    config_entry.add_to_hass(hass)
    result = await config_entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    assert result["data_schema"]({})[CONF_URL] == BASE_URL

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_URL: LAN_URL + "/"}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert config_entry.data[CONF_URL] == LAN_URL
    assert config_entry.data[CONF_API_TOKEN] == TOKEN
    # The unique id stays, so entity ids don't change with the address.
    assert config_entry.unique_id == UNIQUE_ID
    assert {url.host for _, url, _, _ in aioclient_mock.mock_calls} == {"192.168.1.80"}


@pytest.mark.usefixtures("mock_setup_entry")
async def test_reconfigure_to_another_users_tandoor(
    hass: HomeAssistant, config_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    other = FakeTandoor(base_url=LAN_URL)
    other.user_space[0]["user"] |= SAM
    other.register(aioclient_mock)
    config_entry.add_to_hass(hass)
    result = await config_entry.start_reconfigure_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_URL: LAN_URL}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    assert result["errors"] == {"base": "wrong_account"}
    assert config_entry.data[CONF_URL] == BASE_URL


async def test_reconfigure_cannot_connect(
    hass: HomeAssistant, config_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    other = FakeTandoor(base_url=LAN_URL)
    other.errors["/api/user-space/all_personal/"] = aiohttp.ClientConnectionError("refused")
    other.register(aioclient_mock)
    config_entry.add_to_hass(hass)
    result = await config_entry.start_reconfigure_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_URL: LAN_URL}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}
    assert config_entry.data[CONF_URL] == BASE_URL


# -- options --------------------------------------------------------------------------------


@pytest.mark.usefixtures("mock_setup_entry")
async def test_options_poll_interval(hass: HomeAssistant, config_entry: MockConfigEntry) -> None:
    config_entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["data_schema"]({})[CONF_SCAN_INTERVAL] == 60

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_SCAN_INTERVAL: 120}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert config_entry.options == {CONF_SCAN_INTERVAL: 120}


@pytest.mark.parametrize("seconds", [10, 301])
async def test_options_poll_interval_out_of_range(
    hass: HomeAssistant, config_entry: MockConfigEntry, seconds: int
) -> None:
    config_entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(config_entry.entry_id)

    with pytest.raises(InvalidData):
        await hass.config_entries.options.async_configure(
            result["flow_id"], {CONF_SCAN_INTERVAL: seconds}
        )


# -- Tandoor's own Home Assistant connector (checked after setup, then hourly) -------------------

HA_CONNECTOR = {
    "id": 1,
    "name": "Home Assistant",
    "type": "HomeAssistant",
    "url": "http://homeassistant.local:8123/",
    "todo_entity": "todo.shopping_list",
    "enabled": True,
    "on_shopping_list_entry_created_enabled": True,
    "on_shopping_list_entry_updated_enabled": False,
    "on_shopping_list_entry_deleted_enabled": True,
    "supports_description_field": True,
    "created_by": 1,
}


async def set_up_entry(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)


def connector_issue(hass: HomeAssistant, entry: MockConfigEntry) -> ir.IssueEntry | None:
    return ir.async_get(hass).async_get_issue(DOMAIN, f"connector_enabled_{entry.entry_id}")


async def test_connector_403_does_not_start_reauth(
    hass: HomeAssistant, tandoor: FakeTandoor, config_entry: MockConfigEntry
) -> None:
    """Non-admins get 403 from /api/connector-config/, as a bad token does: "can't tell"."""
    tandoor.status["/api/connector-config/"] = 403

    await set_up_entry(hass, config_entry)

    assert config_entry.state is ConfigEntryState.LOADED
    assert hass.config_entries.flow.async_progress() == []
    assert connector_issue(hass, config_entry) is None


async def test_enabled_connector_raises_a_notice_until_turned_off(
    hass: HomeAssistant,
    tandoor: FakeTandoor,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    tandoor.connectors = [HA_CONNECTOR]

    await set_up_entry(hass, config_entry)

    issue = connector_issue(hass, config_entry)
    assert issue is not None
    assert issue.translation_key == "connector_enabled"
    assert issue.translation_placeholders == {"name": "Home Assistant"}
    assert issue.is_fixable is False

    # Turned off in Tandoor: the next hourly check clears it.
    tandoor.connectors = [HA_CONNECTOR | {"enabled": False}]
    freezer.tick(timedelta(hours=1, seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert connector_issue(hass, config_entry) is None


async def test_connector_check_keeps_the_notice_when_it_cannot_tell(
    hass: HomeAssistant,
    tandoor: FakeTandoor,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    tandoor.connectors = [HA_CONNECTOR]
    await set_up_entry(hass, config_entry)
    assert connector_issue(hass, config_entry) is not None

    tandoor.status["/api/connector-config/"] = 403
    freezer.tick(timedelta(hours=1, seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert connector_issue(hass, config_entry) is not None
    assert hass.config_entries.flow.async_progress() == []
