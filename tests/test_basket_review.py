"""Reviewing the basket (C2): the changes the card makes to it, and how they are kept.

As in test_basket.py, a fake Tandoor and a fake gateway answer on one mocker, at 8 Dec 2026
20:00 in London. Built from the recorded list, the basket holds beef mince (food 7) and two
tins of chopped tomatoes (food 4). Coconut milk (13), green curry paste (12) and jasmine rice
(15) are in units the Pantry doesn't match; chilli powder (30), green beans (14), kidney beans
(29) and sea salt (108) aren't sold there; chicken breast (11) and onion (8) are covered.
"""

from __future__ import annotations

from typing import Any

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from custom_components.tandoor_groceries.basket.runner import BasketRunner
from custom_components.tandoor_groceries.const import DOMAIN
from custom_components.tandoor_groceries.coordinator import TandoorData

from .fake_gateway import FakeGateway
from .fake_tandoor import FakeTandoor
from .test_basket import STATUS, TOTAL, paths, press, reload, the_entry
from .test_groceries import gateway_entry, set_up

MINCE, TOMATOES = 7, 4
COCONUT_MILK, CURRY_PASTE, RICE = 13, 12, 15
CHILLI, GREEN_BEANS, KIDNEY_BEANS, SALT = 30, 14, 29, 108
CHICKEN, ONION = 11, 8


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
    return await set_up(hass, gateway_entry(config_entry))


def basket(hass: HomeAssistant) -> BasketRunner:
    return the_entry(hass).runtime_data.gateway.basket


def store_key(hass: HomeAssistant) -> str:
    return f"{DOMAIN}.{the_entry(hass).entry_id}.basket"


# -- the store ----------------------------------------------------------------------------------


@pytest.mark.usefixtures("data")
async def test_a_restart_keeps_the_other_products_and_the_decisions(
    hass: HomeAssistant, gateway: FakeGateway, hass_storage: dict[str, Any]
) -> None:
    await press(hass)
    runner = basket(hass)
    await runner.async_drop_line(TOMATOES)
    await runner.async_resolve_unit_mismatch(COCONUT_MILK, "have_enough")
    await runner.async_set_line_quantity(MINCE, 2)
    before = runner.proposal
    assert before.lines[0].alternatives  # the drop-down's other products
    saved = hass_storage[store_key(hass)]
    assert (saved["version"], saved["minor_version"]) == (1, 2)
    gateway.requests.clear()

    await reload(hass)

    after = basket(hass).proposal
    assert after.decisions == before.decisions
    assert after.sourcing == before.sourcing
    assert [x.alternatives for x in after.lines] == [x.alternatives for x in before.lines]
    assert (after.total, after.fingerprint) == (before.total, before.fingerprint)
    assert after.editable
    assert hass.states.get(STATUS).state == "review"  # curry paste and rice, 4 not found
    assert paths(gateway) == ["/v1/health"]  # nothing searched again


@pytest.mark.usefixtures("data")
async def test_a_basket_saved_by_version_0_1(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    await press(hass)
    saved = hass_storage[store_key(hass)]
    # As 0.1 saved it: store version 1.1, without what the basket was built from.
    saved["minor_version"] = 1
    for field in ("shopping", "sourcing", "decisions"):
        del saved["data"]["proposal"][field]

    await reload(hass)

    assert hass.states.get(TOTAL).state == "5.09"
    assert hass.states.get(STATUS).state == "review"
    saved = hass_storage[store_key(hass)]
    assert (saved["version"], saved["minor_version"]) == (1, 2)
    proposal = saved["data"]["proposal"]
    assert (proposal["shopping"], proposal["sourcing"], proposal["decisions"]) == (None, [], {})
    runner = basket(hass)
    assert not runner.proposal.editable
    with pytest.raises(ServiceValidationError) as raised:
        await runner.async_drop_line(MINCE)
    assert raised.value.translation_key == "basket_outdated"
    await runner.async_food_on_hand(MINCE)  # "We have it" leaves such a basket as it is
    assert [x.food_ids for x in runner.proposal.lines] == [(MINCE,), (TOMATOES,)]

    await press(hass)

    assert basket(hass).proposal.editable
