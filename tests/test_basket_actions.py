"""The basket's actions: ``build_basket`` and ``set_pack_choice``.

As in test_basket.py, a fake Tandoor and a fake gateway answer on one mocker, at 8 Dec 2026
20:00 in London. For the pack choice, the list's kidney beans become 1 kg of plain flour, and
the fake shop gets a 500 g bag next to its 1.5 kg one: 1 × 1.5 kg is cheapest (£0.95), 2 × 500 g
leaves least over (£1.20).
"""

from __future__ import annotations

from typing import Any

import probatio
import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from custom_components.tandoor_groceries.const import DOMAIN
from custom_components.tandoor_groceries.coordinator import TandoorData

from .fake_gateway import FakeGateway, product
from .fake_tandoor import FakeTandoor
from .helpers import UNITS
from .test_basket import MINCE, THURSDAY, TOMATOES, reload
from .test_groceries import gateway_entry, set_up

FLOUR_ID = 29


@pytest.fixture(autouse=True)
async def london_evening(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    await hass.config.async_set_time_zone("Europe/London")
    freezer.move_to("2026-12-08T20:00:00+00:00")


@pytest.fixture
def gateway(aioclient_mock: AiohttpClientMocker) -> FakeGateway:
    fake = FakeGateway()
    fake.products["fake-plain-flour-500g"] = product(
        "fake-plain-flour-500g", "Fake Plain Flour 500g", 0.60, "500g", "kg", 1.20
    )
    fake.register(aioclient_mock)
    return fake


@pytest.fixture
def flour(tandoor: FakeTandoor) -> None:
    entry = next(e for e in tandoor.shopping if e["food"]["id"] == FLOUR_ID)
    entry["food"]["name"] = "plain flour"
    entry["amount"] = 1000.0
    entry["unit"] = UNITS["g"]


@pytest.fixture
async def data(
    hass: HomeAssistant, tandoor: FakeTandoor, gateway: FakeGateway, config_entry: MockConfigEntry
) -> TandoorData:
    return await set_up(hass, gateway_entry(config_entry))


async def build(hass: HomeAssistant, **data: Any) -> dict[str, Any]:
    return await hass.services.async_call(
        DOMAIN, "build_basket", data, blocking=True, return_response=True
    )


async def set_pack_choice(hass: HomeAssistant, **data: Any) -> None:
    await hass.services.async_call(DOMAIN, "set_pack_choice", data, blocking=True)


def flour_line(response: dict[str, Any]) -> dict[str, Any]:
    return next(line for line in response["lines"] if line["food"] == "plain flour")


# -- build_basket -----------------------------------------------------------------------------


@pytest.mark.usefixtures("data")
async def test_build_basket_answers_the_basket(hass: HomeAssistant, gateway: FakeGateway) -> None:
    response = await build(hass)

    fingerprint = hass.states.get("sensor.groceries_basket_total").attributes["short_fingerprint"]
    assert response == {
        "retailer": "fake",
        "slot_id": None,
        "slot": None,
        "total": 5.09,
        "short_fingerprint": fingerprint,
        "line_count": 2,
        "new_count": 2,
        "flagged_count": 7,
        "left_out_count": 6,
        "skipped_count": 0,
        "unmatched_count": 4,
        "lines": [MINCE, TOMATOES],
        "left_out": response["left_out"],
        "unmatched": response["unmatched"],
    }
    assert len(response["left_out"]) == 6
    assert hass.states.get("sensor.groceries_basket_status").state == "review"
    assert "/v1/prepare" not in [path for _, path, _, _ in gateway.requests]


@pytest.mark.usefixtures("data")
async def test_build_basket_without_a_response(hass: HomeAssistant) -> None:
    await hass.services.async_call(DOMAIN, "build_basket", {}, blocking=True)

    assert hass.states.get("sensor.groceries_basket_total").state == "5.09"


@pytest.mark.usefixtures("data")
async def test_build_basket_for_a_shop_and_slot(hass: HomeAssistant, gateway: FakeGateway) -> None:
    await hass.services.async_call(
        "select", "select_option",
        {"entity_id": "select.groceries_retailer", "option": "sainsburys"}, blocking=True,
    )

    response = await build(hass, retailer="fake", slot_id="fake-2026-12-10-08")

    assert response["retailer"] == "fake"
    assert response["slot_id"] == "fake-2026-12-10-08"
    assert response["slot"] == THURSDAY
    # They are now the selects' choices too.
    assert hass.states.get("select.groceries_retailer").state == "fake"
    assert hass.states.get("select.groceries_delivery_slot").state == THURSDAY


@pytest.mark.usefixtures("data")
async def test_build_basket_refuses_a_shop_the_gateway_doesnt_have(hass: HomeAssistant) -> None:
    with pytest.raises(ServiceValidationError) as raised:
        await build(hass, retailer="waitrose")

    assert raised.value.translation_key == "unknown_retailer"
    assert raised.value.translation_placeholders == {
        "retailer": "waitrose",
        "shops": "fake, sainsburys",
    }
    assert hass.states.get("sensor.groceries_basket_status").state == "idle"


@pytest.mark.parametrize(
    ("retailer", "login", "key", "shop", "shops"),
    [
        ("tesco", "missing", "retailer_never_logged_in", "Tesco", "fake, sainsburys"),
        ("sainsburys", None, "retailer_login_not_checked", "Sainsbury's", "fake"),
    ],
    ids=["never logged in", "not checked yet"],
)
async def test_build_basket_refuses_a_shop_without_a_login(
    hass: HomeAssistant,
    tandoor: FakeTandoor,
    gateway: FakeGateway,
    config_entry: MockConfigEntry,
    retailer: str,
    login: str | None,
    key: str,
    shop: str,
    shops: str,
) -> None:
    gateway.logins[retailer] = login
    await set_up(hass, gateway_entry(config_entry))
    gateway.requests.clear()

    with pytest.raises(ServiceValidationError) as raised:
        await build(hass, retailer=retailer)

    assert raised.value.translation_key == key
    assert raised.value.translation_placeholders == {"shop": shop, "shops": shops}
    assert gateway.requests == []  # refused before asking the gateway anything
    assert hass.states.get("select.groceries_retailer").state == "fake"
    assert hass.states.get("sensor.groceries_basket_status").state == "idle"


async def test_build_basket_takes_a_shop_whose_login_expired(
    hass: HomeAssistant,
    tandoor: FakeTandoor,
    gateway: FakeGateway,
    config_entry: MockConfigEntry,
) -> None:
    gateway.logins["tesco"] = "expired"
    await set_up(hass, gateway_entry(config_entry))

    response = await build(hass, retailer="tesco")

    assert response["retailer"] == "tesco"
    assert hass.states.get("select.groceries_retailer").state == "tesco"


@pytest.mark.usefixtures("data")
async def test_build_basket_refuses_a_slot_not_offered(hass: HomeAssistant) -> None:
    with pytest.raises(ServiceValidationError) as raised:
        await build(hass, slot_id="fake-2026-12-11-18")

    assert raised.value.translation_key == "slot_not_available"


@pytest.mark.usefixtures("tandoor")
async def test_the_basket_actions_need_a_gateway(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    await set_up(hass, config_entry)

    calls = (("build_basket", {}), ("set_pack_choice", {"food_id": 7, "choice": "cheapest"}))
    for service, fields in calls:
        with pytest.raises(ServiceValidationError) as raised:
            await hass.services.async_call(DOMAIN, service, fields, blocking=True)
        assert raised.value.translation_key == "no_gateway"
        assert raised.value.translation_placeholders == {"entry": "alex (Home)"}


# -- set_pack_choice --------------------------------------------------------------------------


@pytest.mark.usefixtures("flour", "data")
async def test_a_foods_own_pack_choice_changes_its_line(hass: HomeAssistant) -> None:
    cheapest = flour_line(await build(hass))
    assert (cheapest["product"], cheapest["qty"], cheapest["line_total"]) == (
        "Fake Plain Flour 1.5kg", 1, 0.95,
    )

    await set_pack_choice(hass, food="Plain Flour", choice="least_left_over")
    least = flour_line(await build(hass))

    assert (least["product"], least["qty"], least["line_total"]) == (
        "Fake Plain Flour 500g", 2, 1.2,
    )

    await set_pack_choice(hass, food_id=FLOUR_ID, choice="default")
    assert flour_line(await build(hass)) == cheapest


@pytest.mark.usefixtures("flour")
async def test_a_foods_own_choice_wins_over_the_options(
    hass: HomeAssistant, tandoor: FakeTandoor, gateway: FakeGateway, config_entry: MockConfigEntry
) -> None:
    await set_up(hass, gateway_entry(config_entry, {"pack_choice": "least_left_over"}))
    assert flour_line(await build(hass))["product"] == "Fake Plain Flour 500g"

    await set_pack_choice(hass, food_id=FLOUR_ID, choice="cheapest")

    assert flour_line(await build(hass))["product"] == "Fake Plain Flour 1.5kg"


@pytest.mark.usefixtures("flour", "data")
async def test_a_foods_own_choice_survives_a_reload(hass: HomeAssistant) -> None:
    await set_pack_choice(hass, food_id=FLOUR_ID, choice="least_left_over")

    await reload(hass)

    entry = hass.config_entries.async_entries(DOMAIN)[0]
    assert entry.runtime_data.gateway.memory.pack_choice(FLOUR_ID).value == "least_left_over"
    assert flour_line(await build(hass))["product"] == "Fake Plain Flour 500g"


@pytest.mark.usefixtures("data")
async def test_set_pack_choice_for_a_food_tandoor_doesnt_have(hass: HomeAssistant) -> None:
    for fields in ({"food": "unicorn"}, {"food_id": 4242}):
        with pytest.raises(ServiceValidationError) as raised:
            await set_pack_choice(hass, choice="cheapest", **fields)
        assert raised.value.translation_key == "food_not_found"


@pytest.mark.parametrize(
    "fields",
    [
        {"food_id": 7, "choice": "dearest"},
        {"food_id": 7},
        {"choice": "cheapest"},
        {"food_id": 7, "food": "beef mince", "choice": "cheapest"},
    ],
    ids=["unknown choice", "no choice", "no food", "both"],
)
@pytest.mark.usefixtures("data")
async def test_set_pack_choice_checks_its_fields(hass: HomeAssistant, fields: dict) -> None:
    with pytest.raises(probatio.Invalid):
        await set_pack_choice(hass, **fields)
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    assert entry.runtime_data.gateway.memory.pack_choices() == {}
