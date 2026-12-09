"""The sensors (token expiry, foods on hand) and the notice that the token runs out soon.

The fake Tandoor lists our token as expiring on 8 Dec 2027 19:00 UTC; time is frozen at
8 Dec 2026 20:00 UTC (London).
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.const import ATTR_DEVICE_CLASS, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from custom_components.tandoor_groceries.const import DOMAIN
from custom_components.tandoor_groceries.coordinator import TandoorData

from .conftest import UNIQUE_ID
from .fake_tandoor import FakeTandoor

EXPIRES = "sensor.tandoor_token_expires"
ON_HAND = "sensor.tandoor_on_hand"
TODO = "todo.tandoor_shopping_list"


@pytest.fixture(autouse=True)
async def london_evening(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    await hass.config.async_set_time_zone("Europe/London")
    freezer.move_to("2026-12-08T20:00:00+00:00")


async def set_up(hass: HomeAssistant, entry: MockConfigEntry) -> TandoorData:
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    return entry.runtime_data


def expiring_notice(hass: HomeAssistant, entry: MockConfigEntry) -> ir.IssueEntry | None:
    return ir.async_get(hass).async_get_issue(DOMAIN, f"token_expiring_{entry.entry_id}")


async def a_day_passes(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    freezer.tick(timedelta(days=1, seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)


async def action(hass: HomeAssistant, service: str, **data: Any) -> None:
    await hass.services.async_call(DOMAIN, service, data, blocking=True)


# -- the token's expiry ---------------------------------------------------------------------------


async def test_token_expiry_sensor(
    hass: HomeAssistant, tandoor: FakeTandoor, config_entry: MockConfigEntry
) -> None:
    await set_up(hass, config_entry)

    state = hass.states.get(EXPIRES)
    assert state.state == "2027-12-08T19:00:00+00:00"
    assert state.attributes[ATTR_DEVICE_CLASS] == "timestamp"
    assert state.attributes["friendly_name"] == "Tandoor Token expires"
    entity = er.async_get(hass).async_get(EXPIRES)
    assert entity.unique_id == f"{UNIQUE_ID}-token_expires"
    assert entity.entity_category is er.EntityCategory.DIAGNOSTIC
    # The same device as the to-do list.
    assert entity.device_id == er.async_get(hass).async_get(TODO).device_id
    device = dr.async_get(hass).async_get(entity.device_id)
    assert device.name == "Tandoor"


async def test_token_expiry_unknown_when_our_token_is_not_listed(
    hass: HomeAssistant, tandoor: FakeTandoor, config_entry: MockConfigEntry
) -> None:
    tandoor.tokens = []
    await set_up(hass, config_entry)

    assert hass.states.get(EXPIRES).state == STATE_UNKNOWN


async def test_token_expiry_unknown_when_it_never_runs_out(
    hass: HomeAssistant, tandoor: FakeTandoor, config_entry: MockConfigEntry
) -> None:
    tandoor.tokens[0]["expires"] = None
    await set_up(hass, config_entry)

    assert hass.states.get(EXPIRES).state == STATE_UNKNOWN
    assert expiring_notice(hass, config_entry) is None


async def test_token_expiry_unavailable_when_tandoor_wont_say(
    hass: HomeAssistant, tandoor: FakeTandoor, config_entry: MockConfigEntry
) -> None:
    tandoor.status["/api/access-token/"] = 500
    await set_up(hass, config_entry)

    assert hass.states.get(EXPIRES).state == STATE_UNAVAILABLE


async def test_summer_time_expiry_is_read_with_its_offset(
    hass: HomeAssistant, tandoor: FakeTandoor, config_entry: MockConfigEntry
) -> None:
    """Tandoor writes the date in its own time zone: "+01:00" in summer."""
    tandoor.tokens[0]["expires"] = "2027-07-01T08:00:00+01:00"
    await set_up(hass, config_entry)

    assert hass.states.get(EXPIRES).state == "2027-07-01T07:00:00+00:00"


# -- the notice 14 days before --------------------------------------------------------------------


async def test_no_notice_while_the_token_has_long_to_go(
    hass: HomeAssistant, tandoor: FakeTandoor, config_entry: MockConfigEntry
) -> None:
    tandoor.tokens[0]["expires"] = "2026-12-23T07:29:57Z"  # 14 days and a bit
    await set_up(hass, config_entry)

    assert expiring_notice(hass, config_entry) is None


async def test_notice_from_14_days_before_until_a_new_token(
    hass: HomeAssistant,
    tandoor: FakeTandoor,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    tandoor.tokens[0]["expires"] = "2026-12-23T07:29:57Z"
    await set_up(hass, config_entry)
    assert expiring_notice(hass, config_entry) is None

    await a_day_passes(hass, freezer)  # the daily read: now within 14 days

    issue = expiring_notice(hass, config_entry)
    assert issue is not None
    assert issue.translation_key == "token_expiring"
    assert issue.severity is ir.IssueSeverity.WARNING
    assert issue.is_fixable is False
    assert issue.translation_placeholders == {"username": "alex", "date": "23 December 2026"}

    # A new token (here: the same one given a later date) clears it at the next daily read.
    tandoor.tokens[0]["expires"] = "2027-12-09T19:00:00Z"
    await a_day_passes(hass, freezer)
    assert expiring_notice(hass, config_entry) is None
    assert hass.states.get(EXPIRES).state == "2027-12-09T19:00:00+00:00"


async def test_notice_at_setup_for_a_token_running_out_soon(
    hass: HomeAssistant, tandoor: FakeTandoor, config_entry: MockConfigEntry
) -> None:
    tandoor.tokens[0]["expires"] = "2026-12-10T00:30:00Z"
    await set_up(hass, config_entry)

    issue = expiring_notice(hass, config_entry)
    assert issue is not None
    assert issue.translation_placeholders["date"] == "10 December 2026"


async def test_not_listed_leaves_the_notice_as_it_is(
    hass: HomeAssistant,
    tandoor: FakeTandoor,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    tandoor.tokens[0]["expires"] = "2026-12-10T00:30:00Z"
    await set_up(hass, config_entry)
    tandoor.tokens = []

    await a_day_passes(hass, freezer)

    assert expiring_notice(hass, config_entry) is not None


# -- foods on hand --------------------------------------------------------------------------------


async def test_on_hand_sensor_follows_the_actions(
    hass: HomeAssistant, tandoor: FakeTandoor, config_entry: MockConfigEntry
) -> None:
    await set_up(hass, config_entry)
    state = hass.states.get(ON_HAND)
    assert (state.state, state.attributes["foods"]) == ("0", [])
    assert er.async_get(hass).async_get(ON_HAND).unique_id == f"{UNIQUE_ID}-on_hand"

    await action(hass, "have_it", item_id="food-8")
    await action(hass, "set_on_hand", food="green beans", on_hand=True)
    state = hass.states.get(ON_HAND)
    assert (state.state, state.attributes["foods"]) == ("2", ["green beans", "onion"])

    await action(hass, "set_on_hand", food_id=8, on_hand=False)
    state = hass.states.get(ON_HAND)
    assert (state.state, state.attributes["foods"]) == ("1", ["green beans"])
