"""Setup and the coordinators: what is read when, the cursor, full reads, and reauth."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import aiohttp
import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import CONF_SCAN_INTERVAL
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from yarl import URL

from custom_components.tandoor_groceries.const import DOMAIN
from custom_components.tandoor_groceries.coordinator import TandoorData
from custom_components.tandoor_groceries.tandoor.api import TandoorError

from .fake_tandoor import FakeTandoor
from .helpers import TOKEN

SHOPPING = "/api/shopping-list-entry/"
# The recorded list's server time (tests/fixtures/shopping_list_entry.json).
RECORDED_AT = datetime(2026, 12, 8, 19, 4, 22, 832301, tzinfo=UTC)


async def set_up(hass: HomeAssistant, entry: MockConfigEntry) -> TandoorData:
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert entry.state is ConfigEntryState.LOADED
    return entry.runtime_data


def requests(mock: AiohttpClientMocker, path: str | None = None) -> list[URL]:
    return [url for _, url, _, _ in mock.mock_calls if path is None or url.path == path]


def list_reads(mock: AiohttpClientMocker) -> list[URL]:
    """Reads of the shopping list itself, leaving out the count check (page_size=1)."""
    return [url for url in requests(mock, SHOPPING) if url.query.get("page_size") != "1"]


def count_checks(mock: AiohttpClientMocker) -> list[URL]:
    return [url for url in requests(mock, SHOPPING) if url.query.get("page_size") == "1"]


def reauth_flows(hass: HomeAssistant) -> list[dict]:
    return [
        flow
        for flow in hass.config_entries.flow.async_progress()
        if flow["context"]["source"] == SOURCE_REAUTH
    ]


# -- setup --------------------------------------------------------------------------------------


async def test_setup_reads_list_pantry_and_token(
    hass: HomeAssistant,
    tandoor: FakeTandoor,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    data = await set_up(hass, config_entry)

    assert data.user.username == "alex"
    assert len(data.shopping.data.entries) == 13
    assert data.shopping.data.full_read is True
    # The first read is a full one: no updated_after.
    (first,) = requests(aioclient_mock, SHOPPING)
    assert "updated_after" not in first.query
    assert data.token.data is not None
    assert data.token.data.id == 7
    assert data.token.data.expires == datetime(2027, 12, 8, 19, 0, tzinfo=UTC)
    assert [url.path for url in requests(aioclient_mock)] == [
        "/api/user-space/all_personal/",
        SHOPPING,
        "/api/inventory-location/",
        "/api/unit/",
        "/api/inventory-entry/",
        "/api/access-token/",
        "/api/connector-config/",
        "/api/user-preference/",
    ]
    for _, _, _, headers in aioclient_mock.mock_calls:
        assert headers["Authorization"] == f"Bearer {TOKEN}"


async def test_poll_interval_comes_from_the_options(
    hass: HomeAssistant, tandoor: FakeTandoor, config_entry: MockConfigEntry
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=config_entry.unique_id,
        data=dict(config_entry.data),
        options={CONF_SCAN_INTERVAL: 120},
    )
    data = await set_up(hass, entry)

    assert data.shopping.update_interval == timedelta(seconds=120)
    assert data.pantry.update_interval == timedelta(minutes=5)
    assert data.token.update_interval == timedelta(days=1)


async def test_default_poll_interval_is_60_seconds(
    hass: HomeAssistant, tandoor: FakeTandoor, config_entry: MockConfigEntry
) -> None:
    data = await set_up(hass, config_entry)

    assert data.shopping.update_interval == timedelta(seconds=60)


async def test_unload(
    hass: HomeAssistant, tandoor: FakeTandoor, config_entry: MockConfigEntry
) -> None:
    await set_up(hass, config_entry)

    assert await hass.config_entries.async_unload(config_entry.entry_id)
    assert config_entry.state is ConfigEntryState.NOT_LOADED


@pytest.mark.parametrize("status", [401, 403])
async def test_refused_token_at_setup_starts_reauth(
    hass: HomeAssistant, tandoor: FakeTandoor, config_entry: MockConfigEntry, status: int
) -> None:
    tandoor.fail_all(status)
    config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.SETUP_ERROR
    (flow,) = reauth_flows(hass)
    assert flow["context"]["entry_id"] == config_entry.entry_id


async def test_unreachable_at_setup_retries_later(
    hass: HomeAssistant, tandoor: FakeTandoor, config_entry: MockConfigEntry
) -> None:
    tandoor.errors["/api/user-space/all_personal/"] = aiohttp.ClientConnectionError("refused")
    config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.SETUP_RETRY
    assert reauth_flows(hass) == []


# -- the shopping list --------------------------------------------------------------------------


async def test_incremental_cursor_is_the_server_timestamp_minus_2_seconds(
    hass: HomeAssistant,
    tandoor: FakeTandoor,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    data = await set_up(hass, config_entry)
    assert data.shopping.cursor == RECORDED_AT - timedelta(seconds=2)

    # Tandoor's clock is now 10 minutes ahead of ours: only its clock counts.
    tandoor.timestamp = "2026-12-08T19:30:00.000000+00:00"
    aioclient_mock.mock_calls.clear()
    await data.shopping.async_refresh()

    (url,) = list_reads(aioclient_mock)
    assert datetime.fromisoformat(url.query["updated_after"]) == RECORDED_AT - timedelta(
        seconds=2
    )
    assert data.shopping.data.full_read is False
    assert data.shopping.cursor == datetime(2026, 12, 8, 19, 29, 58, tzinfo=UTC)

    aioclient_mock.mock_calls.clear()
    await data.shopping.async_refresh()

    (url,) = list_reads(aioclient_mock)
    assert url.query["updated_after"] == "2026-12-08T19:29:58+00:00"


async def test_incremental_read_merges_changes(
    hass: HomeAssistant, tandoor: FakeTandoor, config_entry: MockConfigEntry
) -> None:
    data = await set_up(hass, config_entry)
    later = "2026-12-08T19:10:00.000000Z"
    onion = next(e for e in tandoor.shopping if e["id"] == 1073)
    onion.update(checked=True, completed_at=later, updated_at=later)
    tandoor.shopping.append(tandoor.shopping_entry(2000, 300, "zz-milk", 2, updated_at=later))
    tandoor.timestamp = "2026-12-08T19:10:05.000000+00:00"

    await data.shopping.async_refresh()

    entries = {e.id: e for e in data.shopping.data.entries}
    assert data.shopping.data.full_read is False
    assert len(entries) == 14
    assert entries[1073].checked is True
    assert entries[2000].food.name == "zz-milk"


async def test_every_tenth_read_is_full(
    hass: HomeAssistant,
    tandoor: FakeTandoor,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    data = await set_up(hass, config_entry)
    aioclient_mock.mock_calls.clear()

    for _ in range(9):
        await data.shopping.async_refresh()
        assert data.shopping.data.full_read is False
    await data.shopping.async_refresh()

    assert data.shopping.data.full_read is True
    assert ["updated_after" in url.query for url in list_reads(aioclient_mock)] == (
        [True] * 9 + [False]
    )
    # Each incremental read is followed by the count check; the full read isn't.
    assert len(count_checks(aioclient_mock)) == 9
    assert (data.shopping.full_reads, data.shopping.incremental_reads) == (2, 9)
    assert data.shopping.count_mismatches == 0


def chilli_ids(tandoor: FakeTandoor) -> set[int]:
    return {
        e["id"]
        for e in tandoor.shopping
        if (e["list_recipe_data"] or {}).get("meal_plan_data", {}).get("recipe_name")
        == "Chilli con Carne"
    }


async def test_count_mismatch_reads_everything_at_once(
    hass: HomeAssistant,
    tandoor: FakeTandoor,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """A meal plan deleted in Tandoor takes its entries with it: gone within one poll."""
    data = await set_up(hass, config_entry)
    chilli = chilli_ids(tandoor)
    assert len(chilli) == 5
    tandoor.shopping = [e for e in tandoor.shopping if e["id"] not in chilli]
    aioclient_mock.mock_calls.clear()

    await data.shopping.async_refresh()

    assert data.shopping.data.full_read is True
    assert not chilli & {e.id for e in data.shopping.data.entries}
    assert len(data.shopping.data.entries) == 8
    reads = requests(aioclient_mock, SHOPPING)
    assert [("updated_after" in u.query, u.query["page_size"]) for u in reads] == [
        (True, "200"),  # the incremental read sees nothing
        (False, "1"),  # the count: 8, not 13
        (False, "200"),  # so the whole list is read
    ]
    assert data.shopping.count_mismatches == 1
    assert data.shopping.reads_since_full == 0


async def test_matching_count_needs_no_full_read(
    hass: HomeAssistant,
    tandoor: FakeTandoor,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    data = await set_up(hass, config_entry)
    aioclient_mock.mock_calls.clear()

    await data.shopping.async_refresh()

    assert data.shopping.data.full_read is False
    assert len(requests(aioclient_mock, SHOPPING)) == 2
    assert data.shopping.count_mismatches == 0


async def test_count_at_tandoors_cap_starts_no_full_read(
    hass: HomeAssistant, tandoor: FakeTandoor, config_entry: MockConfigEntry
) -> None:
    """At 1000 the count can't be compared: deletions then wait for the tenth read."""
    data = await set_up(hass, config_entry)
    chilli = chilli_ids(tandoor)
    tandoor.shopping = [e for e in tandoor.shopping if e["id"] not in chilli]
    tandoor.shopping_count = 1000

    await data.shopping.async_refresh()

    assert data.shopping.data.full_read is False
    assert chilli <= {e.id for e in data.shopping.data.entries}
    assert data.shopping.count_mismatches == 0


async def test_count_that_cannot_be_read_keeps_the_incremental_read(
    hass: HomeAssistant, tandoor: FakeTandoor, config_entry: MockConfigEntry
) -> None:
    data = await set_up(hass, config_entry)

    with patch.object(
        data.client, "get_shopping_count", side_effect=TandoorError("HTTP 500")
    ):
        await data.shopping.async_refresh()

    assert data.shopping.last_update_success is True
    assert data.shopping.data.full_read is False


async def test_full_refresh_reads_everything_now(
    hass: HomeAssistant,
    tandoor: FakeTandoor,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    data = await set_up(hass, config_entry)
    await data.shopping.async_refresh()  # an incremental read: the cursor is set
    aioclient_mock.mock_calls.clear()

    await data.shopping.async_full_refresh()

    (url,) = requests(aioclient_mock, SHOPPING)
    assert "updated_after" not in url.query
    assert data.shopping.data.full_read is True


async def test_missing_server_timestamp_means_a_full_read_next(
    hass: HomeAssistant, tandoor: FakeTandoor, config_entry: MockConfigEntry
) -> None:
    data = await set_up(hass, config_entry)
    tandoor.timestamp = None  # type: ignore[assignment]

    await data.shopping.async_refresh()
    assert data.shopping.data.full_read is False
    assert data.shopping.cursor is None

    await data.shopping.async_refresh()
    assert data.shopping.data.full_read is True


@pytest.mark.parametrize("status", [401, 403])
async def test_refused_token_while_polling_starts_reauth(
    hass: HomeAssistant, tandoor: FakeTandoor, config_entry: MockConfigEntry, status: int
) -> None:
    data = await set_up(hass, config_entry)
    assert reauth_flows(hass) == []

    tandoor.fail_all(status)  # a revoked token: Tandoor 2.7.9 answers 403 everywhere
    await data.shopping.async_refresh()
    await hass.async_block_till_done()

    assert data.shopping.last_update_success is False
    (flow,) = reauth_flows(hass)
    assert flow["context"]["entry_id"] == config_entry.entry_id
    assert flow["step_id"] == "reauth_confirm"


async def test_unreachable_while_polling_keeps_the_list(
    hass: HomeAssistant, tandoor: FakeTandoor, config_entry: MockConfigEntry
) -> None:
    data = await set_up(hass, config_entry)
    tandoor.errors[SHOPPING] = aiohttp.ClientConnectionError("refused")

    await data.shopping.async_refresh()

    assert data.shopping.last_update_success is False
    assert len(data.shopping.data.entries) == 13
    assert reauth_flows(hass) == []


async def test_full_list_raises_a_notice(
    hass: HomeAssistant, tandoor: FakeTandoor, config_entry: MockConfigEntry
) -> None:
    tandoor.shopping_count = 1000
    data = await set_up(hass, config_entry)
    issue_id = f"shopping_list_full_{config_entry.entry_id}"

    assert data.shopping.data.capped is True
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is not None

    tandoor.shopping_count = None
    for _ in range(10):  # until the next full read
        await data.shopping.async_refresh()
    assert data.shopping.data.capped is False
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None


# -- the Pantry ---------------------------------------------------------------------------------


async def test_pantry_keeps_only_our_household(
    hass: HomeAssistant, tandoor: FakeTandoor, config_entry: MockConfigEntry
) -> None:
    data = await set_up(hass, config_entry)

    pantry = data.pantry.data
    assert pantry.household_id == 1
    assert [loc.name for loc in pantry.locations] == ["Fridge", "Freezer", "Cupboard"]
    assert len(pantry.entries) == 8  # 9 recorded, one of them next door
    assert "Next door's fridge" not in {item.location.name for item in pantry.entries}


async def test_units_are_read_with_the_places(
    hass: HomeAssistant, tandoor: FakeTandoor, config_entry: MockConfigEntry
) -> None:
    data = await set_up(hass, config_entry)

    assert "g" in data.pantry.data.unit_names
    assert len(data.pantry.data.units) == 13


async def test_pantry_places_are_read_hourly(
    hass: HomeAssistant,
    tandoor: FakeTandoor,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    data = await set_up(hass, config_entry)
    aioclient_mock.mock_calls.clear()

    await data.pantry.async_refresh()
    assert len(requests(aioclient_mock, "/api/inventory-entry/")) == 1
    assert requests(aioclient_mock, "/api/inventory-location/") == []
    assert requests(aioclient_mock, "/api/unit/") == []

    freezer.tick(timedelta(hours=1))
    await data.pantry.async_refresh()
    assert len(requests(aioclient_mock, "/api/inventory-location/")) == 1
    assert len(requests(aioclient_mock, "/api/unit/")) == 1

    await data.pantry.async_full_refresh()  # the refresh service: places and units at once
    assert len(requests(aioclient_mock, "/api/unit/")) == 2


async def test_pantry_403_does_not_start_reauth(
    hass: HomeAssistant, tandoor: FakeTandoor, config_entry: MockConfigEntry
) -> None:
    data = await set_up(hass, config_entry)
    tandoor.status["/api/inventory-entry/"] = 403

    await data.pantry.async_refresh()
    await hass.async_block_till_done()

    assert data.pantry.last_update_success is False
    assert reauth_flows(hass) == []


# -- the token's expiry -------------------------------------------------------------------------


async def test_token_not_listed(
    hass: HomeAssistant, tandoor: FakeTandoor, config_entry: MockConfigEntry
) -> None:
    tandoor.tokens[0]["token"] = "tda_************_******_***********abcd"
    data = await set_up(hass, config_entry)

    assert data.token.data is None


async def test_token_reads_never_keep_a_full_token(
    hass: HomeAssistant, tandoor: FakeTandoor, config_entry: MockConfigEntry
) -> None:
    """Tandoor shows a whole token while it is under 15 s old; only its last 4 are kept."""
    full = "tda_0123abcd_4567_89ef_0123_4567890" + TOKEN[-4:]
    tandoor.tokens[0]["token"] = full
    data = await set_up(hass, config_entry)

    assert data.token.data is not None
    assert data.token.data.last4 == TOKEN[-4:]
    assert full not in repr(data.token.data)


async def test_token_failure_does_not_block_setup(
    hass: HomeAssistant, tandoor: FakeTandoor, config_entry: MockConfigEntry
) -> None:
    tandoor.status["/api/access-token/"] = 403
    data = await set_up(hass, config_entry)

    assert data.token.last_update_success is False
    assert reauth_flows(hass) == []


async def test_token_list_is_read_daily(
    hass: HomeAssistant,
    tandoor: FakeTandoor,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    await set_up(hass, config_entry)
    aioclient_mock.mock_calls.clear()

    freezer.tick(timedelta(hours=1, seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert requests(aioclient_mock, "/api/access-token/") == []
    assert len(requests(aioclient_mock, "/api/connector-config/")) == 1

    freezer.tick(timedelta(days=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert len(requests(aioclient_mock, "/api/access-token/")) == 1


def read_only_notice(hass: HomeAssistant, entry: MockConfigEntry) -> ir.IssueEntry | None:
    return ir.async_get(hass).async_get_issue(DOMAIN, f"token_read_only_{entry.entry_id}")


async def test_read_only_token_raises_a_notice_until_replaced(
    hass: HomeAssistant,
    tandoor: FakeTandoor,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    tandoor.tokens[0]["scope"] = "read"
    data = await set_up(hass, config_entry)

    issue = read_only_notice(hass, config_entry)
    assert issue is not None
    assert issue.translation_key == "token_read_only"
    assert data.token.data is not None
    assert data.token.data.can_write is False

    tandoor.tokens[0]["scope"] = "read write"
    freezer.tick(timedelta(days=1, seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert read_only_notice(hass, config_entry) is None


async def test_token_not_listed_leaves_the_notice_as_it_is(
    hass: HomeAssistant, tandoor: FakeTandoor, config_entry: MockConfigEntry
) -> None:
    tandoor.tokens[0]["scope"] = "read"
    data = await set_up(hass, config_entry)
    assert read_only_notice(hass, config_entry) is not None

    tandoor.tokens[0]["token"] = "tda_************_******_***********abcd"
    await data.token.async_refresh()

    assert read_only_notice(hass, config_entry) is not None
