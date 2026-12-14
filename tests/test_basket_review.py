"""Reviewing the basket (C2): the changes the card makes to it, and how they are kept.

As in test_basket.py, a fake Tandoor and a fake gateway answer on one mocker, at 8 Dec 2026
20:00 in London. Built from the recorded list, the basket holds beef mince (food 7) and two
tins of chopped tomatoes (food 4). Coconut milk (13), green curry paste (12) and jasmine rice
(15) are in units the Pantry doesn't match; chilli powder (30), green beans (14), kidney beans
(29) and sea salt (108) aren't sold there; chicken breast (11) and onion (8) are covered.
"""

from __future__ import annotations

import copy
from dataclasses import replace
from decimal import Decimal
from typing import Any

import probatio
import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from custom_components.tandoor_groceries.basket.builder import ProposalLine
from custom_components.tandoor_groceries.basket.matching import Flag
from custom_components.tandoor_groceries.basket.memory import ProductMemory
from custom_components.tandoor_groceries.basket.runner import BasketRunner
from custom_components.tandoor_groceries.const import DOMAIN
from custom_components.tandoor_groceries.coordinator import TandoorData

from .fake_gateway import FakeGateway
from .fake_tandoor import FakeTandoor
from .helpers import UNITS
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


def memory(hass: HomeAssistant) -> ProductMemory:
    return the_entry(hass).runtime_data.gateway.memory


async def act(hass: HomeAssistant, service: str, **fields: Any) -> None:
    await hass.services.async_call(DOMAIN, service, fields, blocking=True)
    await hass.async_block_till_done()


def lines(hass: HomeAssistant) -> list[tuple[str, tuple[int, ...], int]]:
    """Each line's product, foods and packs."""
    return [(x.product_uid, x.food_ids, x.qty) for x in basket(hass).proposal.lines]


def left_out(hass: HomeAssistant) -> dict[int, str]:
    return {x.line.food.id: x.reason for x in basket(hass).proposal.left_out}


def unmatched(hass: HomeAssistant) -> list[int]:
    return [x.line.food.id for x in basket(hass).proposal.unmatched]


def fingerprint(hass: HomeAssistant) -> str:
    return hass.states.get(TOTAL).attributes["short_fingerprint"]


def to_check(hass: HomeAssistant) -> tuple[str, int]:
    """The status, and the count of what needs a look."""
    return hass.states.get(STATUS).state, hass.states.get(TOTAL).attributes["flagged_count"]


MINCE_LINE = ("fake-mince-500g", (MINCE,), 1)
TOMATOES_LINE = ("fake-tomatoes-400g", (TOMATOES,), 2)


@pytest.fixture
def two_minces(tandoor: FakeTandoor) -> None:
    """Kidney beans (29) become 200 g of beef mince: one line of two 500 g packs for 7 and 29."""
    entry = next(e for e in tandoor.shopping if e["food"]["id"] == KIDNEY_BEANS)
    entry["food"]["name"] = "beef mince"
    entry["amount"] = 200.0
    entry["unit"] = UNITS["g"]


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
    assert (saved["version"], saved["minor_version"]) == (1, 3)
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
    assert (saved["version"], saved["minor_version"]) == (1, 3)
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


# -- choose_product -----------------------------------------------------------------------------


@pytest.mark.usefixtures("data")
async def test_choose_one_of_the_lines_other_products(
    hass: HomeAssistant, gateway: FakeGateway
) -> None:
    await press(hass)
    before = fingerprint(hass)
    gateway.requests.clear()

    await act(hass, "choose_product", food_id=MINCE, product_uid="fake-mince-750g")

    assert lines(hass) == [("fake-mince-750g", (MINCE,), 1), TOMATOES_LINE]
    line = basket(hass).proposal.lines[0]
    assert (line.source, line.flags) == ("memory", frozenset())
    assert [x.product.product_uid for x in line.alternatives] == ["fake-mince-500g"]
    assert basket(hass).proposal.total == Decimal("6.60")
    assert hass.states.get(TOTAL).state == "6.60"
    assert fingerprint(hass) != before
    assert gateway.requests == []  # the search had found it
    remembered = memory(hass).get("fake", MINCE)
    assert (remembered.product_uid, remembered.confirmed) == ("fake-mince-750g", True)

    # The next basket buys it too.
    await press(hass)

    assert lines(hass) == [("fake-mince-750g", (MINCE,), 1), TOMATOES_LINE]
    assert basket(hass).proposal.lines[0].source == "memory"
    assert "/v1/products/lookup" in paths(gateway)


@pytest.mark.usefixtures("data")
async def test_choose_any_product_the_shop_has(hass: HomeAssistant, gateway: FakeGateway) -> None:
    await press(hass)
    gateway.requests.clear()

    # Chilli powder wasn't found: a product the gateway can look up will do.
    await act(hass, "choose_product", food_id=CHILLI, product_uid="fake-garlic-4")

    assert paths(gateway) == ["/v1/products/lookup"]
    assert lines(hass) == [("fake-garlic-4", (CHILLI,), 1), MINCE_LINE, TOMATOES_LINE]
    assert unmatched(hass) == [GREEN_BEANS, KIDNEY_BEANS, SALT]
    # Teaspoons can't be counted against a pack: still to check, until its packs are set.
    assert basket(hass).proposal.lines[0].flags == {Flag.CHECK_QUANTITY}


@pytest.mark.parametrize("uid", ["fake-unicorn", "fake-cheddar-400g"], ids=["gone", "out of stock"])
@pytest.mark.usefixtures("data")
async def test_choose_a_product_the_shop_doesnt_sell(hass: HomeAssistant, uid: str) -> None:
    await press(hass)
    before = basket(hass).proposal

    with pytest.raises(ServiceValidationError) as raised:
        await act(hass, "choose_product", food_id=MINCE, product_uid=uid)

    assert raised.value.translation_key == "product_not_available"
    assert raised.value.translation_placeholders == {"product": uid, "shop": "Fake shop"}
    assert basket(hass).proposal is before
    assert memory(hass).get("fake", MINCE) is None


# -- a line with two foods ----------------------------------------------------------------------


@pytest.mark.usefixtures("two_minces", "data")
async def test_confirming_a_line_confirms_each_of_its_foods(hass: HomeAssistant) -> None:
    await press(hass)
    assert lines(hass)[0] == ("fake-mince-500g", (MINCE, KIDNEY_BEANS), 2)
    before = fingerprint(hass)

    await act(hass, "confirm_line", food_id=KIDNEY_BEANS)

    line = basket(hass).proposal.lines[0]
    assert (line.food_ids, line.qty, line.flags) == ((MINCE, KIDNEY_BEANS), 2, frozenset())
    assert basket(hass).proposal.is_confirmed(line)
    for food in (MINCE, KIDNEY_BEANS):
        remembered = memory(hass).get("fake", food)
        assert (remembered.product_uid, remembered.confirmed) == ("fake-mince-500g", True)
    assert hass.states.get(TOTAL).attributes["new_count"] == 1  # the tomatoes
    assert fingerprint(hass) == before  # the same products, packs and prices


@pytest.mark.usefixtures("two_minces", "data")
async def test_another_product_for_one_food_of_a_line(hass: HomeAssistant) -> None:
    await press(hass)

    await act(hass, "choose_product", food_id=KIDNEY_BEANS, product_uid="fake-mince-750g")

    # The shared line is counted again for the mince left on it.
    assert lines(hass) == [
        ("fake-mince-750g", (KIDNEY_BEANS,), 1), MINCE_LINE, TOMATOES_LINE,
    ]
    assert memory(hass).get("fake", MINCE) is None


@pytest.mark.usefixtures("two_minces", "data")
async def test_one_food_of_a_line_just_this_week(hass: HomeAssistant) -> None:
    await press(hass)
    await act(hass, "set_line_quantity", food_id=KIDNEY_BEANS, quantity=3)
    assert lines(hass)[0] == ("fake-mince-500g", (MINCE, KIDNEY_BEANS), 3)

    await act(hass, "drop_line", food_id=KIDNEY_BEANS)

    # Counted again for the mince alone: the 3 packs were for both foods.
    assert lines(hass) == [MINCE_LINE, TOMATOES_LINE]
    assert left_out(hass)[KIDNEY_BEANS] == "this_week"


@pytest.mark.usefixtures("two_minces", "data")
async def test_we_have_it(hass: HomeAssistant, tandoor: FakeTandoor) -> None:
    await press(hass)
    before = fingerprint(hass)

    await act(hass, "have_it", food_id=KIDNEY_BEANS)

    # Tandoor has it on hand, without its line; the basket leaves it out.
    assert tandoor.on_hand == {KIDNEY_BEANS}
    assert all(entry["food"]["id"] != KIDNEY_BEANS for entry in tandoor.shopping)
    assert left_out(hass)[KIDNEY_BEANS] == "on_hand"
    assert lines(hass) == [MINCE_LINE, TOMATOES_LINE]
    assert fingerprint(hass) != before

    await act(hass, "have_it", item_id="food-4")  # as the to-do list's line

    assert left_out(hass)[TOMATOES] == "on_hand"
    assert lines(hass) == [MINCE_LINE]
    assert basket(hass).proposal.total == Decimal("3.99")


# -- the other actions --------------------------------------------------------------------------


@pytest.mark.usefixtures("data")
async def test_confirm_a_line(hass: HomeAssistant) -> None:
    await press(hass)

    await act(hass, "confirm_line", food_id=TOMATOES, product_uid="fake-tomatoes-400g")

    assert lines(hass) == [TOMATOES_LINE, MINCE_LINE]  # products used as is come first
    assert basket(hass).proposal.lines[0].flags == frozenset()
    assert memory(hass).get("fake", TOMATOES).confirmed


@pytest.mark.usefixtures("data")
async def test_set_a_lines_packs_for_this_basket_only(hass: HomeAssistant) -> None:
    await press(hass)
    before = fingerprint(hass)

    await act(hass, "set_line_quantity", food_id=TOMATOES, quantity=5)

    assert lines(hass) == [MINCE_LINE, ("fake-tomatoes-400g", (TOMATOES,), 5)]
    proposal = basket(hass).proposal
    assert proposal.total == Decimal("6.74")
    assert proposal.quantity_set(proposal.lines[1])
    assert fingerprint(hass) != before

    await press(hass)  # the packs carry over to the next build (answer 44)

    assert lines(hass) == [MINCE_LINE, ("fake-tomatoes-400g", (TOMATOES,), 5)]
    assert basket(hass).proposal.quantity_set(basket(hass).proposal.lines[1])


@pytest.mark.usefixtures("data")
async def test_forget_a_product_and_search_again(
    hass: HomeAssistant, gateway: FakeGateway
) -> None:
    await press(hass)
    await act(hass, "choose_product", food_id=MINCE, product_uid="fake-mince-750g")
    gateway.requests.clear()

    await act(hass, "forget_product", food_id=MINCE)

    assert memory(hass).get("fake", MINCE) is None
    assert lines(hass) == [MINCE_LINE, TOMATOES_LINE]
    assert basket(hass).proposal.lines[0].flags == {Flag.NEW}
    assert gateway.calls("/v1/search-batch") == [
        {"provider": "fake", "queries": ["beef mince"], "limit": 5}
    ]


@pytest.mark.usefixtures("data")
async def test_a_search_that_fails_changes_nothing(
    hass: HomeAssistant, gateway: FakeGateway
) -> None:
    await press(hass)
    await act(hass, "choose_product", food_id=MINCE, product_uid="fake-mince-750g")
    before = basket(hass).proposal
    gateway.fail_next("/v1/search-batch", 502, {"error": "upstream_error", "kind": "auth"})

    with pytest.raises(HomeAssistantError) as raised:
        await act(hass, "forget_product", food_id=MINCE)

    assert raised.value.translation_key == "change_failed"
    assert raised.value.translation_placeholders == {"error": "Fake shop needs a new login"}
    assert basket(hass).proposal is before
    assert memory(hass).get("fake", MINCE).product_uid == "fake-mince-750g"


@pytest.mark.usefixtures("data")
async def test_decide_a_food_in_other_units(hass: HomeAssistant, gateway: FakeGateway) -> None:
    await memory(hass).async_set_search_words(COCONUT_MILK, "chickpeas")
    await press(hass)
    gateway.requests.clear()

    await act(hass, "resolve_unit_mismatch", food_id=CURRY_PASTE, decision="have_enough")

    assert left_out(hass)[CURRY_PASTE] == "have_enough"
    assert to_check(hass) == ("review", 6)
    assert gateway.requests == []

    # Bought anyway, its whole need is priced now.
    await act(hass, "resolve_unit_mismatch", food_id=COCONUT_MILK, decision="buy_anyway")

    assert gateway.calls("/v1/search-batch") == [
        {"provider": "fake", "queries": ["chickpeas"], "limit": 5}
    ]
    assert ("fake-chickpeas-400g", (COCONUT_MILK,), 1) in lines(hass)
    assert COCONUT_MILK not in left_out(hass)
    assert to_check(hass) == ("review", 5)

    await act(hass, "resolve_unit_mismatch", food_id=COCONUT_MILK, decision="have_enough")

    assert left_out(hass)[COCONUT_MILK] == "have_enough"
    assert lines(hass) == [MINCE_LINE, TOMATOES_LINE]


@pytest.mark.usefixtures("data")
async def test_just_this_week(
    hass: HomeAssistant, tandoor: FakeTandoor, aioclient_mock: AiohttpClientMocker
) -> None:
    await press(hass)
    shopping = copy.deepcopy(tandoor.shopping)
    calls = len(aioclient_mock.mock_calls)

    await act(hass, "drop_line", food_id=TOMATOES)

    assert lines(hass) == [MINCE_LINE]
    assert left_out(hass)[TOMATOES] == "this_week"
    assert basket(hass).proposal.total == Decimal("3.99")
    # Tandoor is untouched: nothing was even sent.
    assert aioclient_mock.mock_calls[calls:] == []
    assert (tandoor.shopping, tandoor.on_hand) == (shopping, set())

    # Foods not found, or still to decide, can be left out too.
    await act(hass, "drop_line", food_id=CHILLI)
    await act(hass, "drop_line", food_id=RICE)
    assert (left_out(hass)[CHILLI], left_out(hass)[RICE]) == ("this_week", "this_week")

    await press(hass)  # the next basket still leaves them out (answer 44)

    assert lines(hass) == [MINCE_LINE]
    assert {left_out(hass)[TOMATOES], left_out(hass)[CHILLI]} == {"this_week"}


WATER_FOR_THE_RICE, POTATO_WATER, COCONUT_WATER = 9001, 9002, 9003


@pytest.fixture
def water(tandoor: FakeTandoor) -> None:
    """Recipe water and a coconut water on the list, as a real week has them."""
    tandoor.shopping.extend(
        [
            tandoor.shopping_entry(9101, WATER_FOR_THE_RICE, "Water for the Rice", 1),
            tandoor.shopping_entry(9102, POTATO_WATER, "Reserved Potato Water", 1),
            tandoor.shopping_entry(9103, COCONUT_WATER, "Coconut Water", 1),
        ]
    )


@pytest.mark.usefixtures("data", "water")
async def test_recipe_water_is_skipped_in_a_build_and_never_searched(
    hass: HomeAssistant, gateway: FakeGateway
) -> None:
    gateway.requests.clear()

    await press(hass)

    # The default skip list: the two kinds of recipe water, not the coconut water.
    assert left_out(hass)[WATER_FOR_THE_RICE] == "skipped"
    assert left_out(hass)[POTATO_WATER] == "skipped"
    assert COCONUT_WATER not in left_out(hass)
    assert COCONUT_WATER in unmatched(hass)
    searched = [q for call in gateway.calls("/v1/search-batch") for q in call["queries"]]
    assert "Coconut Water" in searched
    assert not [q for q in searched if "Rice" in q or "Potato" in q]
    # Skipped foods don't count against the basket: only the coconut water is one more to check.
    assert to_check(hass) == ("review", 8)


@pytest.mark.usefixtures("data", "water")
async def test_a_skipped_food_stays_skipped_after_a_change_and_a_restart(
    hass: HomeAssistant, tandoor: FakeTandoor
) -> None:
    await press(hass)

    await act(hass, "drop_line", food_id=TOMATOES)
    await reload(hass)

    assert left_out(hass)[WATER_FOR_THE_RICE] == "skipped"
    assert basket(hass).proposal.skip == ("water", "water for *", "reserved *water")
    await act(hass, "drop_line", food_id=MINCE)  # changing the saved basket needs no sourcing
    assert left_out(hass)[POTATO_WATER] == "skipped"
    assert left_out(hass)[MINCE] == "this_week"


@pytest.mark.usefixtures("data", "water")
async def test_a_changed_skip_list_applies_from_the_next_build(
    hass: HomeAssistant, gateway: FakeGateway
) -> None:
    await press(hass)
    entry = the_entry(hass)

    hass.config_entries.async_update_entry(entry, options={**entry.options, "skip_foods": []})
    await reload(hass)  # the options are read when the entry is set up

    # The basket in hand was built with the old list and keeps it; a new build skips nothing.
    assert left_out(hass)[WATER_FOR_THE_RICE] == "skipped"
    await press(hass)
    assert WATER_FOR_THE_RICE not in left_out(hass)
    assert WATER_FOR_THE_RICE in unmatched(hass)
    assert basket(hass).proposal.skip == ()


# -- a product that looks wrong, and a product two foods share (PLAN.md 4.22) ---------------------


@pytest.fixture
def mince_pies(gateway: FakeGateway) -> None:
    """The fake shop sells its mince as pies: the search for beef mince finds a ready meal."""
    for uid in ("fake-mince-500g", "fake-mince-750g"):
        gateway.products[uid]["name"] = gateway.products[uid]["name"].replace("Mince", "Mince Pie")


def mince_line(hass: HomeAssistant) -> ProposalLine:
    return next(x for x in basket(hass).proposal.lines if MINCE in x.food_ids)


@pytest.mark.usefixtures("mince_pies", "data")
async def test_a_product_that_looks_wrong_holds_the_basket_until_the_line_is_confirmed(
    hass: HomeAssistant,
) -> None:
    await press(hass)

    pie = mince_line(hass)
    assert pie.product.name == "Fake Beef Mince Pie 5% Fat 500g"
    assert pie.flags == {Flag.NEW, Flag.UNLIKELY_MATCH}
    assert [(d.food_id, d.reason) for d in pie.doubts] == [(MINCE, "ready_meal")]
    assert to_check(hass) == ("review", 8)  # the 7 of the recorded week, and this line

    await act(hass, "confirm_line", food_id=MINCE)

    assert (mince_line(hass).flags, mince_line(hass).doubts) == (frozenset(), ())
    assert to_check(hass) == ("review", 7)
    assert memory(hass).get("fake", MINCE).confirmed
    await press(hass)  # remembered and confirmed: not doubted again
    assert mince_line(hass).flags == frozenset()
    assert to_check(hass) == ("review", 7)


@pytest.mark.usefixtures("mince_pies", "data")
async def test_choosing_another_product_or_search_words_settles_an_unlikely_match(
    hass: HomeAssistant,
) -> None:
    await press(hass)

    await act(hass, "choose_product", food_id=MINCE, product_uid="fake-mince-750g")

    assert mince_line(hass).product_uid == "fake-mince-750g"
    assert (mince_line(hass).flags, mince_line(hass).doubts) == (frozenset(), ())
    assert to_check(hass) == ("review", 7)

    await act(hass, "forget_product", food_id=MINCE)  # searched again: doubted again
    assert mince_line(hass).flags == {Flag.NEW, Flag.UNLIKELY_MATCH}
    assert to_check(hass) == ("review", 8)

    await act(hass, "set_search_words", food_id=MINCE, words="beef mince")

    # The same products are found, but the food now has words of its own.
    assert mince_line(hass).flags == {Flag.NEW}
    assert to_check(hass) == ("review", 7)
    await press(hass)
    assert mince_line(hass).flags == {Flag.NEW}


@pytest.mark.usefixtures("mince_pies", "data")
async def test_leaving_out_an_unlikely_match_this_week_clears_it(hass: HomeAssistant) -> None:
    await press(hass)

    await act(hass, "drop_line", food_id=MINCE)

    assert left_out(hass)[MINCE] == "this_week"
    assert to_check(hass) == ("review", 7)


@pytest.mark.usefixtures("mince_pies", "data")
async def test_an_unlikely_match_and_its_reason_survive_a_restart(hass: HomeAssistant) -> None:
    await press(hass)

    await reload(hass)

    assert mince_line(hass).flags == {Flag.NEW, Flag.UNLIKELY_MATCH}
    assert [(d.food_id, d.food, d.reason) for d in mince_line(hass).doubts] == [
        (MINCE, "beef mince", "ready_meal")
    ]
    assert to_check(hass) == ("review", 8)
    await act(hass, "confirm_line", food_id=MINCE)  # the saved basket can still be changed
    assert to_check(hass) == ("review", 7)


@pytest.mark.usefixtures("two_minces", "data")
async def test_two_foods_on_one_product_hold_the_basket_until_the_line_is_confirmed(
    hass: HomeAssistant,
) -> None:
    await press(hass)

    shared = mince_line(hass)
    assert shared.food_ids == (MINCE, KIDNEY_BEANS)
    assert shared.flags == {Flag.NEW, Flag.SHARED_PRODUCT}
    assert shared.doubts == ()  # both are "beef mince" to the shop
    assert to_check(hass) == ("review", 7)

    await act(hass, "confirm_line", food_id=KIDNEY_BEANS)

    assert mince_line(hass).flags == frozenset()
    assert to_check(hass) == ("review", 6)  # kidney beans are no longer one of the foods not found
    await press(hass)  # both foods now have it remembered, confirmed: shared, but settled
    assert mince_line(hass).food_ids == (MINCE, KIDNEY_BEANS)
    assert mince_line(hass).flags == frozenset()
    assert to_check(hass) == ("review", 6)


@pytest.mark.usefixtures("two_minces", "data")
async def test_forgetting_one_of_two_foods_on_a_product_flags_the_line_again(
    hass: HomeAssistant,
) -> None:
    await press(hass)
    await act(hass, "confirm_line", food_id=MINCE)
    await press(hass)
    assert mince_line(hass).flags == frozenset()

    await act(hass, "forget_product", food_id=KIDNEY_BEANS)

    # One food has its product confirmed; the other found the same product by search.
    assert mince_line(hass).flags == {Flag.NEW, Flag.SHARED_PRODUCT}
    assert to_check(hass) == ("review", 7)


@pytest.mark.usefixtures("data")
async def test_search_words(hass: HomeAssistant, gateway: FakeGateway) -> None:
    await press(hass)
    gateway.requests.clear()

    await act(hass, "set_search_words", food_id=KIDNEY_BEANS, words="  chickpeas\n")

    assert memory(hass).search_words(KIDNEY_BEANS) == "chickpeas"
    assert gateway.calls("/v1/search-batch") == [
        {"provider": "fake", "queries": ["chickpeas"], "limit": 5}
    ]
    assert lines(hass) == [MINCE_LINE, TOMATOES_LINE, ("fake-chickpeas-400g", (KIDNEY_BEANS,), 2)]
    assert KIDNEY_BEANS not in unmatched(hass)

    # Kept for the next basket.
    gateway.requests.clear()
    await press(hass)
    assert "chickpeas" in gateway.calls("/v1/search-batch")[0]["queries"]

    # Without words, the name is searched again.
    await act(hass, "set_search_words", food_id=KIDNEY_BEANS)

    assert memory(hass).search_words(KIDNEY_BEANS) is None
    assert KIDNEY_BEANS in unmatched(hass)


@pytest.mark.usefixtures("data")
async def test_search_words_forget_the_remembered_product(hass: HomeAssistant) -> None:
    await press(hass)
    await act(hass, "choose_product", food_id=MINCE, product_uid="fake-mince-750g")

    await act(hass, "set_search_words", food_id=MINCE, words="mince")

    assert memory(hass).get("fake", MINCE) is None
    assert lines(hass) == [MINCE_LINE, TOMATOES_LINE]
    assert basket(hass).proposal.lines[0].query == "mince"


# -- review and ready ---------------------------------------------------------------------------


@pytest.mark.usefixtures("data")
async def test_ready_and_review_follow_the_changes(hass: HomeAssistant) -> None:
    await press(hass)
    assert to_check(hass) == ("review", 7)  # 3 foods in other units, 4 not found

    for food in (COCONUT_MILK, CURRY_PASTE, RICE):
        await act(hass, "resolve_unit_mismatch", food_id=food, decision="have_enough")
    for food in (GREEN_BEANS, KIDNEY_BEANS, SALT):
        await act(hass, "drop_line", food_id=food)
    assert to_check(hass) == ("review", 1)  # chilli powder

    # Garlic for it: a pack can't be counted in teaspoons, so its packs need a look.
    await act(hass, "set_search_words", food_id=CHILLI, words="garlic")
    assert to_check(hass) == ("review", 1)

    await act(hass, "set_line_quantity", food_id=CHILLI, quantity=2)
    assert to_check(hass) == ("ready", 0)
    assert hass.states.get(TOTAL).attributes["new_count"] == 3  # new lines don't need a look

    await act(hass, "set_search_words", food_id=CHILLI, words="")
    assert to_check(hass) == ("review", 1)  # not found again


@pytest.mark.usefixtures("data")
async def test_each_change_to_what_is_bought_gives_a_new_fingerprint(hass: HomeAssistant) -> None:
    await memory(hass).async_set_search_words(COCONUT_MILK, "chickpeas")
    await press(hass)
    seen = [fingerprint(hass)]

    for service, fields in (
        ("choose_product", {"food_id": MINCE, "product_uid": "fake-mince-750g"}),
        ("set_line_quantity", {"food_id": TOMATOES, "quantity": 3}),
        ("set_search_words", {"food_id": KIDNEY_BEANS, "words": "chickpeas"}),
        ("resolve_unit_mismatch", {"food_id": COCONUT_MILK, "decision": "buy_anyway"}),
        ("forget_product", {"food_id": MINCE}),
        ("drop_line", {"food_id": TOMATOES}),
        ("have_it", {"food_id": KIDNEY_BEANS}),
    ):
        await act(hass, service, **fields)
        assert fingerprint(hass) not in seen, service
        seen.append(fingerprint(hass))
        assert fingerprint(hass) == basket(hass).proposal.fingerprint[:8]

    # Confirming changes nothing bought, nor does leaving out what wasn't bought.
    await act(hass, "confirm_line", food_id=COCONUT_MILK)
    await act(hass, "resolve_unit_mismatch", food_id=RICE, decision="have_enough")
    assert fingerprint(hass) == seen[-1]


# -- one change at a time, never during a build -------------------------------------------------


async def test_no_change_while_a_build_runs(hass: HomeAssistant, data: TandoorData) -> None:
    await press(hass)
    runner = basket(hass)
    refused: list[str | None] = []
    search_batch = runner._client.search_batch

    async def meanwhile(*args: Any, **kwargs: Any) -> Any:
        try:
            await runner.async_drop_line(TOMATOES)
        except ServiceValidationError as err:
            refused.append(err.translation_key)
        await act(hass, "have_it", food_id=MINCE)  # goes through, and counts
        return await search_batch(*args, **kwargs)

    runner._client.search_batch = meanwhile  # type: ignore[method-assign]
    await press(hass)

    assert refused == ["build_running"]
    # The list was read before "We have it": the new basket leaves the mince out all the same.
    assert left_out(hass)[MINCE] == "on_hand"
    assert lines(hass) == [TOMATOES_LINE]


# -- refusals -----------------------------------------------------------------------------------


@pytest.mark.usefixtures("data")
async def test_without_a_basket(hass: HomeAssistant) -> None:
    with pytest.raises(ServiceValidationError) as raised:
        await act(hass, "drop_line", food_id=MINCE)

    assert raised.value.translation_key == "no_basket"


@pytest.mark.parametrize(
    ("service", "fields"),
    [
        ("choose_product", {"food_id": ONION, "product_uid": "fake-onions-3"}),  # covered
        ("confirm_line", {"food_id": CHILLI}),  # not found: no line to confirm
        ("confirm_line", {"food_id": MINCE, "product_uid": "fake-tomatoes-400g"}),
        ("forget_product", {"food_id": 999}),
        ("set_line_quantity", {"food_id": CHILLI, "quantity": 2}),
        ("resolve_unit_mismatch", {"food_id": 999, "decision": "buy_anyway"}),
        ("drop_line", {"food_id": CHICKEN}),  # covered
        ("set_search_words", {"food_id": COCONUT_MILK, "words": "coconut"}),  # to decide
    ],
)
@pytest.mark.usefixtures("data")
async def test_a_food_the_action_cant_change(
    hass: HomeAssistant, service: str, fields: dict[str, Any]
) -> None:
    await press(hass)
    before = basket(hass).proposal

    with pytest.raises(ServiceValidationError) as raised:
        await act(hass, service, **fields)

    assert raised.value.translation_key == "food_not_in_basket"
    assert raised.value.translation_placeholders == {"food_id": str(fields["food_id"])}
    assert basket(hass).proposal is before


@pytest.mark.usefixtures("data")
async def test_a_food_with_no_line_in_other_units(hass: HomeAssistant) -> None:
    await press(hass)

    with pytest.raises(ServiceValidationError) as raised:
        await act(hass, "resolve_unit_mismatch", food_id=MINCE, decision="have_enough")

    assert raised.value.translation_key == "no_unit_mismatch"
    assert raised.value.translation_placeholders == {"food": "beef mince"}


@pytest.mark.usefixtures("data")
async def test_a_food_on_two_lines_needs_the_lines_product(hass: HomeAssistant) -> None:
    await press(hass)
    runner = basket(hass)
    mince, tomatoes = runner.proposal.lines
    # The same food on two products, as a food in two units can be.
    runner.proposal = replace(runner.proposal, lines=(mince, replace(tomatoes, lines=mince.lines)))

    for service, fields in (("confirm_line", {}), ("set_line_quantity", {"quantity": 2})):
        with pytest.raises(ServiceValidationError) as raised:
            await act(hass, service, food_id=MINCE, **fields)
        assert raised.value.translation_key == "food_on_several_lines"
        assert raised.value.translation_placeholders == {"food": "beef mince"}

    await act(hass, "set_line_quantity", food_id=MINCE, quantity=2, product_uid="fake-mince-500g")


@pytest.mark.usefixtures("tandoor")
async def test_the_review_actions_need_a_gateway(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    await set_up(hass, config_entry)

    for service, fields in (
        ("choose_product", {"product_uid": "fake-mince-750g"}),
        ("confirm_line", {}),
        ("forget_product", {}),
        ("set_line_quantity", {"quantity": 2}),
        ("resolve_unit_mismatch", {"decision": "have_enough"}),
        ("drop_line", {}),
        ("set_search_words", {"words": "mince"}),
    ):
        with pytest.raises(ServiceValidationError) as raised:
            await act(hass, service, food_id=MINCE, **fields)
        assert raised.value.translation_key == "no_gateway", service


@pytest.mark.parametrize(
    ("service", "fields"),
    [
        ("choose_product", {"food_id": MINCE}),
        ("choose_product", {"food_id": MINCE, "product_uid": " "}),
        ("confirm_line", {}),
        ("set_line_quantity", {"food_id": MINCE, "quantity": 0}),
        ("set_line_quantity", {"food_id": MINCE, "quantity": 21}),
        ("set_line_quantity", {"food_id": MINCE, "quantity": "lots"}),
        ("resolve_unit_mismatch", {"food_id": MINCE, "decision": "maybe"}),
        ("drop_line", {"food_id": 0}),
    ],
)
@pytest.mark.usefixtures("data")
async def test_the_review_actions_check_their_fields(
    hass: HomeAssistant, service: str, fields: dict[str, Any]
) -> None:
    await press(hass)

    with pytest.raises(probatio.Invalid):
        await act(hass, service, **fields)

