"""The action book_in: one Pantry entry, created with POST only, safe to run twice (PLAN.md 3.8).

The recorded places are the Fridge (1), Freezer (2) and Cupboard (3) of our household "Home",
and next door's fridge (4) of another household. Food 8 is "onion".
"""

from __future__ import annotations

from typing import Any

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.const import ATTR_ENTITY_ID
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import issue_registry as ir
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from custom_components.tandoor_groceries.const import DOMAIN
from custom_components.tandoor_groceries.coordinator import TandoorData
from custom_components.tandoor_groceries.writer import delivery_note

from .fake_tandoor import FakeTandoor

ENTITY = "todo.tandoor_shopping_list"
PANTRY = "/api/inventory-entry/"
NOTE = "ha-delivery sainsburys 1234567 food 8"


@pytest.fixture(autouse=True)
async def london_evening(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    await hass.config.async_set_time_zone("Europe/London")
    freezer.move_to("2026-12-08T20:00:00+00:00")


def entry_with(config_entry: MockConfigEntry, **options: Any) -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        title=config_entry.title,
        unique_id=config_entry.unique_id,
        data=dict(config_entry.data),
        options=options,
    )


async def set_up(hass: HomeAssistant, entry: MockConfigEntry) -> TandoorData:
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    return entry.runtime_data


async def book_in(hass: HomeAssistant, **data: Any) -> dict[str, Any]:
    return await hass.services.async_call(
        DOMAIN, "book_in", data, blocking=True, return_response=True
    )


def posts(tandoor: FakeTandoor) -> list[dict[str, Any]]:
    """The bodies of every Pantry write; each must be a POST to the list."""
    assert all(method == "POST" and path == PANTRY for method, path, _ in tandoor.pantry_writes)
    return [body for _, _, body in tandoor.pantry_writes]


def no_pantry_change_but_post(mock: AiohttpClientMocker) -> None:
    """Home Assistant never sends PATCH, PUT or DELETE to a Pantry entry."""
    methods = {
        method.upper() for method, url, _, _ in mock.mock_calls if url.path.startswith(PANTRY)
    }
    assert methods <= {"GET", "POST"}


# -- the cases ------------------------------------------------------------------------------------


async def test_book_in_by_food_id_sends_exact_names_and_ids(
    hass: HomeAssistant,
    tandoor: FakeTandoor,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    await set_up(hass, config_entry)

    result = await book_in(
        hass, food_id=8, amount=2, location="cupboard", expires="2026-12-20", note=NOTE
    )

    (body,) = posts(tandoor)
    assert body == {
        # The place with its id and exact current name, so Tandoor neither makes a new one nor
        # renames it; the food likewise; the unit by name (the count unit by default).
        "inventory_location": {"id": 3, "name": "Cupboard"},
        "food": {"id": 8, "name": "onion"},
        "unit": {"name": "piece"},
        "amount": 2.0,
        "expires": "2026-12-20",
        "note": NOTE,
    }
    assert result == {"created": True, "entry_id": tandoor.inventory[-1]["id"]}
    assert tandoor.renamed_foods == []
    assert tandoor.renamed_locations == []
    assert tandoor.created_locations == []
    no_pantry_change_but_post(aioclient_mock)


async def test_running_twice_with_the_same_note_creates_nothing(
    hass: HomeAssistant,
    tandoor: FakeTandoor,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    await set_up(hass, config_entry)

    first = await book_in(hass, food_id=8, amount=1, location="3", note=NOTE)
    tandoor.inventory[-1]["amount"] = 0.0  # used up since: still the same booking
    second = await book_in(hass, food_id=8, amount=1, location="3", note=NOTE)

    assert first["created"] is True
    assert second == {"created": False, "entry_id": first["entry_id"]}
    assert len(posts(tandoor)) == 1
    # The check read the food's entries, the empty ones too.
    checks = [
        dict(url.query)
        for method, url, _, _ in aioclient_mock.mock_calls
        if method.upper() == "GET" and url.path == PANTRY and "food_id" in url.query
    ]
    assert checks and all(q["food_id"] == "8" and "empty" in q for q in checks)
    no_pantry_change_but_post(aioclient_mock)


async def test_another_note_or_no_note_books_again(
    hass: HomeAssistant, tandoor: FakeTandoor, config_entry: MockConfigEntry
) -> None:
    await set_up(hass, config_entry)

    await book_in(hass, food_id=8, amount=1, location="3", note=NOTE)
    await book_in(hass, food_id=8, amount=1, location="3", note=delivery_note("tesco", "9", 8))
    await book_in(hass, food_id=8, amount=1, location="3")
    await book_in(hass, food_id=8, amount=1, location="3")

    assert len(posts(tandoor)) == 4
    assert posts(tandoor)[-1]["note"] is None


async def test_book_in_by_name_finds_the_food_without_renaming_it(
    hass: HomeAssistant, tandoor: FakeTandoor, config_entry: MockConfigEntry
) -> None:
    await set_up(hass, config_entry)

    await book_in(hass, food="ONION", amount=1, unit="TIN", location="Fridge")

    (body,) = posts(tandoor)
    assert body["food"] == {"id": 8, "name": "onion"}
    assert body["unit"] == {"name": "tin"}  # Tandoor's own name for it
    assert body["inventory_location"] == {"id": 1, "name": "Fridge"}
    assert tandoor.renamed_foods == []


async def test_book_in_refuses_a_food_tandoor_does_not_have(
    hass: HomeAssistant, tandoor: FakeTandoor, config_entry: MockConfigEntry
) -> None:
    """A typo mustn't make a new food in Tandoor (answer 28): the name must be one it has."""
    await set_up(hass, config_entry)

    with pytest.raises(ServiceValidationError) as raised:
        await book_in(hass, food="zz-dragon fruit", amount=2, location="3", note="n1")

    assert raised.value.translation_key == "food_not_found"
    assert raised.value.translation_placeholders == {"food": "zz-dragon fruit"}
    assert posts(tandoor) == []
    assert tandoor.created_foods == []


async def test_the_place_must_be_ours(
    hass: HomeAssistant,
    tandoor: FakeTandoor,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    await set_up(hass, config_entry)

    for place in ("4", "Next door's fridge", "Garage", "99"):
        with pytest.raises(ServiceValidationError) as raised:
            await book_in(hass, food_id=8, amount=1, location=place)
        assert raised.value.translation_key == "not_our_location"
        assert raised.value.translation_placeholders == {"location": place}

    assert posts(tandoor) == []
    no_pantry_change_but_post(aioclient_mock)


async def test_the_default_place_comes_from_the_options(
    hass: HomeAssistant, tandoor: FakeTandoor, config_entry: MockConfigEntry
) -> None:
    await set_up(hass, entry_with(config_entry, default_location=2, count_unit="tin"))

    await book_in(hass, food_id=8, amount=1)

    (body,) = posts(tandoor)
    assert body["inventory_location"] == {"id": 2, "name": "Freezer"}
    assert body["unit"] == {"name": "tin"}  # the count unit from the options


async def test_no_place_given_and_no_default(
    hass: HomeAssistant, tandoor: FakeTandoor, config_entry: MockConfigEntry
) -> None:
    await set_up(hass, config_entry)

    with pytest.raises(ServiceValidationError) as raised:
        await book_in(hass, food_id=8, amount=1)

    assert raised.value.translation_key == "no_location"
    assert posts(tandoor) == []


async def test_the_place_is_sent_with_the_name_tandoor_has_now(
    hass: HomeAssistant, tandoor: FakeTandoor, config_entry: MockConfigEntry
) -> None:
    """Renamed in Tandoor after the last read: the new name is sent, so nothing is renamed back."""
    await set_up(hass, entry_with(config_entry, default_location=3))
    tandoor.locations[2]["name"] = "Larder"

    await book_in(hass, food_id=8, amount=1)

    assert posts(tandoor)[0]["inventory_location"] == {"id": 3, "name": "Larder"}
    assert tandoor.renamed_locations == []


async def test_only_units_tandoor_has(
    hass: HomeAssistant, tandoor: FakeTandoor, config_entry: MockConfigEntry
) -> None:
    await set_up(hass, config_entry)

    with pytest.raises(ServiceValidationError) as raised:
        await book_in(hass, food_id=8, amount=1, unit="pices", location="3")

    assert raised.value.translation_key == "unknown_unit"
    assert posts(tandoor) == []


async def test_a_typed_count_unit_tandoor_lacks_is_still_used(
    hass: HomeAssistant, tandoor: FakeTandoor, config_entry: MockConfigEntry
) -> None:
    """The count unit was chosen in the options on purpose; Tandoor makes it if needed."""
    await set_up(hass, entry_with(config_entry, count_unit="pcs", default_location=3))

    await book_in(hass, food_id=8, amount=3)

    assert posts(tandoor)[0]["unit"] == {"name": "pcs"}


@pytest.mark.parametrize(
    "data",
    [
        {"amount": 1},  # no food
        {"food_id": 8, "food": "onion", "amount": 1},  # both
        {"food_id": 8},  # no amount
        {"food_id": 8, "amount": 0},
        {"food_id": 8, "amount": -1},
        {"food_id": 8, "amount": 1, "note": "x" * 257},
        {"food_id": 8, "amount": 1, "expires": "next week"},
    ],
)
async def test_refused_before_asking_tandoor(
    hass: HomeAssistant,
    tandoor: FakeTandoor,
    config_entry: MockConfigEntry,
    data: dict[str, Any],
) -> None:
    await set_up(hass, entry_with(config_entry, default_location=3))

    with pytest.raises(Exception):  # noqa: B017  (Home Assistant's schema error)
        await book_in(hass, **data)

    assert posts(tandoor) == []


async def test_unknown_food_id(
    hass: HomeAssistant, tandoor: FakeTandoor, config_entry: MockConfigEntry
) -> None:
    await set_up(hass, entry_with(config_entry, default_location=3))

    with pytest.raises(ServiceValidationError) as raised:
        await book_in(hass, food_id=999, amount=1)

    assert raised.value.translation_key == "food_not_found"
    assert posts(tandoor) == []


async def test_the_pantry_is_read_again_and_the_list_follows(
    hass: HomeAssistant,
    tandoor: FakeTandoor,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    tandoor.shopping.append(tandoor.shopping_entry(3001, 600, "zz-onion", 3))
    await set_up(hass, entry_with(config_entry, default_location=3))
    aioclient_mock.mock_calls.clear()

    await book_in(hass, food="zz-onion", amount=1)

    after_post = [
        url.path
        for method, url, _, _ in aioclient_mock.mock_calls[
            [m.upper() for m, *_ in aioclient_mock.mock_calls].index("POST") + 1 :
        ]
    ]
    assert after_post == ["/api/inventory-location/", "/api/unit/", PANTRY]
    items = await hass.services.async_call(
        "todo",
        "get_items",
        {},
        target={ATTR_ENTITY_ID: ENTITY},
        blocking=True,
        return_response=True,
    )
    summary = {i["uid"]: i["summary"] for i in items[ENTITY]["items"]}["food-600"]
    assert summary == "zz-onion — buy 2 of 3"


async def test_without_asking_for_a_response(
    hass: HomeAssistant, tandoor: FakeTandoor, config_entry: MockConfigEntry
) -> None:
    await set_up(hass, entry_with(config_entry, default_location=3))

    await hass.services.async_call(DOMAIN, "book_in", {"food_id": 8, "amount": 1}, blocking=True)

    assert len(posts(tandoor)) == 1


async def test_read_only_token(
    hass: HomeAssistant, tandoor: FakeTandoor, config_entry: MockConfigEntry
) -> None:
    entry = entry_with(config_entry, default_location=3)
    await set_up(hass, entry)
    tandoor.write_status = 403

    with pytest.raises(HomeAssistantError) as raised:
        await book_in(hass, food_id=8, amount=1)

    assert raised.value.translation_key == "token_read_only"
    assert ir.async_get(hass).async_get_issue(DOMAIN, f"token_read_only_{entry.entry_id}")


def test_delivery_note() -> None:
    assert delivery_note("sainsburys", "1234567", 12) == "ha-delivery sainsburys 1234567 food 12"
