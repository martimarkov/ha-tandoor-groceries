"""Food "on hand" is never touched by the shopping list (PLAN.md 3.5 rules 4-6, 3.6).

- Every PATCH carries ``checked``: Tandoor treats a missing one as false, which clears
  ``completed_at`` and, with the user's ``shopping_add_onhand`` on, the food's on hand too.
- Nothing is ever sent to ``/api/food/``: on hand changes only through A4's "We have it".
- With ``shopping_add_onhand`` on, Home Assistant refuses every change and raises a notice;
  the setting is also checked at setup and every hour, which raises and clears the notice.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.const import ATTR_ENTITY_ID
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from custom_components.tandoor_groceries.const import DOMAIN
from custom_components.tandoor_groceries.coordinator import TandoorData

from .fake_tandoor import FakeTandoor

ENTITY = "todo.tandoor_shopping_list"


@pytest.fixture(autouse=True)
async def london_evening(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    await hass.config.async_set_time_zone("Europe/London")
    freezer.move_to("2026-12-08T20:00:00+00:00")


async def set_up(hass: HomeAssistant, entry: MockConfigEntry) -> TandoorData:
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    return entry.runtime_data


async def todo(hass: HomeAssistant, service: str, **data: Any) -> None:
    await hass.services.async_call(
        "todo", service, data, target={ATTR_ENTITY_ID: ENTITY}, blocking=True
    )


def onhand_notice(hass: HomeAssistant, entry: MockConfigEntry) -> ir.IssueEntry | None:
    return ir.async_get(hass).async_get_issue(DOMAIN, f"add_onhand_on_{entry.entry_id}")


def writes(mock: AiohttpClientMocker) -> list[tuple[str, str, Any]]:
    return [
        (method.upper(), url.path, data)
        for method, url, data, _ in mock.mock_calls
        if method.upper() != "GET"
    ]


async def test_every_patch_has_checked_and_nothing_goes_to_food(
    hass: HomeAssistant,
    tandoor: FakeTandoor,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    await set_up(hass, config_entry)

    await todo(hass, "add_item", item="2 zz-milk")
    await todo(hass, "update_item", item="food-8", rename="onion — 4")  # up: PATCH the manual one
    await todo(hass, "update_item", item="food-8", rename="onion — 1")  # down: DELETE + PATCH
    await todo(hass, "update_item", item="food-7", rename="zz-lamb mince — 500 g")  # rename
    await todo(hass, "update_item", item="food-14", status="completed")  # tick
    await todo(hass, "update_item", item="food-14-done", status="needs_action")  # untick
    await todo(hass, "remove_item", item=["food-11"])

    patches = [body for method, _, body in writes(aioclient_mock) if method == "PATCH"]
    assert len(patches) == 3
    assert all("checked" in body for body in patches)
    assert all("id" not in body.get("food", {}) for body in patches)
    assert {method for method, _, _ in writes(aioclient_mock)} == {"POST", "PATCH", "DELETE"}
    assert not [url for _, url, _, _ in aioclient_mock.mock_calls if url.path.startswith("/api/food")]
    assert tandoor.renamed_foods == []


async def test_add_onhand_on_refuses_every_change_and_raises_a_notice(
    hass: HomeAssistant,
    tandoor: FakeTandoor,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    await set_up(hass, config_entry)
    tandoor.preference[0]["shopping_add_onhand"] = True  # turned on in Tandoor after setup
    aioclient_mock.mock_calls.clear()

    for service, data in (
        ("add_item", {"item": "2 zz-milk"}),
        ("update_item", {"item": "food-8", "status": "completed"}),
        ("update_item", {"item": "food-8", "rename": "onion — 4"}),
        ("remove_item", {"item": ["food-8"]}),
    ):
        with pytest.raises(HomeAssistantError) as raised:
            await todo(hass, service, **data)
        assert raised.value.translation_key == "add_onhand_on"

    assert writes(aioclient_mock) == []
    issue = onhand_notice(hass, config_entry)
    assert issue is not None
    assert issue.is_fixable is False
    assert issue.translation_placeholders == {"username": "alex"}

    # Turned off again: the next change goes through and the notice goes.
    tandoor.preference[0]["shopping_add_onhand"] = False
    await todo(hass, "update_item", item="food-8", status="completed")
    assert onhand_notice(hass, config_entry) is None


async def hour_passes(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    freezer.tick(timedelta(hours=1, seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)


async def test_hourly_check_raises_and_clears_the_notice(
    hass: HomeAssistant,
    tandoor: FakeTandoor,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    await set_up(hass, config_entry)
    assert onhand_notice(hass, config_entry) is None

    tandoor.preference[0]["shopping_add_onhand"] = True
    await hour_passes(hass, freezer)
    assert onhand_notice(hass, config_entry) is not None

    tandoor.preference[0]["shopping_add_onhand"] = False
    await hour_passes(hass, freezer)
    assert onhand_notice(hass, config_entry) is None


async def test_check_at_setup_raises_the_notice(
    hass: HomeAssistant, tandoor: FakeTandoor, config_entry: MockConfigEntry
) -> None:
    """Turned on in Tandoor while Home Assistant was off: the notice is there from the start."""
    tandoor.preference[0]["shopping_add_onhand"] = True

    await set_up(hass, config_entry)

    assert onhand_notice(hass, config_entry) is not None


async def test_hourly_check_that_cannot_read_keeps_the_notice(
    hass: HomeAssistant,
    tandoor: FakeTandoor,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    tandoor.preference[0]["shopping_add_onhand"] = True
    await set_up(hass, config_entry)

    tandoor.status["/api/user-preference/"] = 500
    await hour_passes(hass, freezer)

    assert onhand_notice(hass, config_entry) is not None
