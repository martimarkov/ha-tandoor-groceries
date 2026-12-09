"""The actions: refresh reads the whole list and the Pantry now; all exist before any entry.

have_it and set_on_hand are tested in test_onhand.py, book_in in test_book_in.py.
"""

from __future__ import annotations

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.setup import async_setup_component
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from custom_components.tandoor_groceries.const import DOMAIN
from custom_components.tandoor_groceries.coordinator import TandoorData

from .fake_tandoor import FakeTandoor

SHOPPING = "/api/shopping-list-entry/"


async def set_up(hass: HomeAssistant, entry: MockConfigEntry) -> TandoorData:
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert entry.state is ConfigEntryState.LOADED
    return entry.runtime_data


async def refresh(hass: HomeAssistant, **data: str) -> None:
    await hass.services.async_call(DOMAIN, "refresh", data, blocking=True)


def paths(mock: AiohttpClientMocker) -> list[str]:
    return [
        f"{url.path}?{url.query_string}" if url.path == SHOPPING else url.path
        for _, url, _, _ in mock.mock_calls
    ]


async def test_registered_without_any_entry(hass: HomeAssistant) -> None:
    assert await async_setup_component(hass, DOMAIN, {})

    assert hass.services.has_service(DOMAIN, "refresh")
    with pytest.raises(ServiceValidationError):
        await refresh(hass)
    for service, data in (
        ("have_it", {"item_id": "food-8"}),
        ("set_on_hand", {"food_id": 8, "on_hand": True}),
        ("book_in", {"food_id": 8, "amount": 1}),
    ):
        assert hass.services.has_service(DOMAIN, service)
        with pytest.raises(ServiceValidationError):
            await hass.services.async_call(DOMAIN, service, data, blocking=True)


@pytest.mark.parametrize("with_id", [True, False], ids=["entry", "all"])
async def test_refresh_reads_the_whole_list_and_the_pantry(
    hass: HomeAssistant,
    tandoor: FakeTandoor,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    with_id: bool,
) -> None:
    data = await set_up(hass, config_entry)
    await data.shopping.async_refresh()  # an incremental read: the next one wouldn't be full
    tandoor.shopping = tandoor.shopping[:5]
    aioclient_mock.mock_calls.clear()

    await refresh(hass, **({"config_entry_id": config_entry.entry_id} if with_id else {}))

    assert paths(aioclient_mock) == [
        f"{SHOPPING}?page_size=200",
        "/api/inventory-location/",
        "/api/unit/",
        "/api/inventory-entry/",
    ]
    assert len(data.shopping.data.entries) == 5
    assert data.shopping.data.full_read is True


async def test_unknown_entry_is_refused(
    hass: HomeAssistant, tandoor: FakeTandoor, config_entry: MockConfigEntry
) -> None:
    await set_up(hass, config_entry)

    with pytest.raises(ServiceValidationError):
        await refresh(hass, config_entry_id="not-an-entry")


async def test_entry_not_loaded_is_refused(
    hass: HomeAssistant, tandoor: FakeTandoor, config_entry: MockConfigEntry
) -> None:
    await set_up(hass, config_entry)
    await hass.config_entries.async_unload(config_entry.entry_id)

    with pytest.raises(ServiceValidationError):
        await refresh(hass, config_entry_id=config_entry.entry_id)


async def test_a_failed_read_is_reported(
    hass: HomeAssistant, tandoor: FakeTandoor, config_entry: MockConfigEntry
) -> None:
    await set_up(hass, config_entry)
    tandoor.status[SHOPPING] = 500

    with pytest.raises(HomeAssistantError) as raised:
        await refresh(hass, config_entry_id=config_entry.entry_id)

    assert raised.value.translation_key == "update_failed"
