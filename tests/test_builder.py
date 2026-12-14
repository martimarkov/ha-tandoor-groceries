"""The basket proposal from shopping lines, against the fake gateway (PLAN.md 5.2 to 5.4)."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from collections.abc import AsyncIterator, Callable, Iterable
from dataclasses import replace
from decimal import Decimal
from typing import Any

import pytest
from homeassistant.core import HomeAssistant
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from custom_components.tandoor_groceries.basket.builder import (
    Decisions,
    Proposal,
    Sourcing,
    async_build_proposal,
    async_source,
    classify,
)
from custom_components.tandoor_groceries.basket.delivery import DeliveryRule
from custom_components.tandoor_groceries.basket.matching import Flag, PackChoice
from custom_components.tandoor_groceries.basket.memory import ProductMemory, RememberedProduct
from custom_components.tandoor_groceries.gateway.api import GatewayClient, GatewayUpstreamError
from custom_components.tandoor_groceries.gateway.models import (
    PrepareResult,
    Product,
    QueryError,
)
from custom_components.tandoor_groceries.shopping.merge import ShoppingLine
from custom_components.tandoor_groceries.tandoor.models import Food

from .fake_gateway import CATALOGUE, GATEWAY_TOKEN, GATEWAY_URL, FakeGateway, product

PRODUCTS = {p["product_uid"]: Product.from_api(p) for p in CATALOGUE}

ONION = Food(id=8, name="onion")
MINCE = Food(id=12, name="mince")
BEEF_MINCE = Food(id=13, name="beef mince")
FLOUR = Food(id=40, name="flour")
CHEDDAR = Food(id=51, name="cheddar")
MATURE_CHEDDAR = Food(id=52, name="mature cheddar")
GARLIC = Food(id=60, name="garlic")
OLIVE_OIL = Food(id=62, name="olive oil")
EGGS = Food(id=70, name="eggs")
FREE_RANGE_EGGS = Food(id=71, name="free range eggs")
MILK = Food(id=80, name="milk")
UNICORN = Food(id=99, name="unicorn")


def line(
    food: Food,
    need: float,
    unit: str | None = None,
    *,
    have: float = 0.0,
    checked: bool = False,
    check_units: bool = False,
) -> ShoppingLine:
    """A shopping line as merge() makes it (no unit: the count unit)."""
    buy = 0.0 if checked else need if check_units else max(0.0, need - have)
    return ShoppingLine(
        food=food,
        unit=unit or "piece",
        is_count_unit=unit in (None, "piece"),
        checked=checked,
        need=need,
        have=have,
        buy=buy,
        check_units=check_units,
        entries=(),
    )


class Memory:
    """A product memory in a dict, for tests that don't need Home Assistant's storage."""

    def __init__(
        self,
        records: dict[tuple[str, int], RememberedProduct] | None = None,
        pack_choices: dict[int, PackChoice] | None = None,
        words: dict[int, str] | None = None,
    ) -> None:
        self.records = records or {}
        self.pack_choices = pack_choices or {}
        self.words = words or {}

    def get(self, retailer: str, food_id: int) -> RememberedProduct | None:
        return self.records.get((retailer, food_id))

    def pack_choice(self, food_id: int) -> PackChoice | None:
        return self.pack_choices.get(food_id)

    def search_words(self, food_id: int) -> str | None:
        return self.words.get(food_id)


def remembered(uid: str, **kwargs: object) -> RememberedProduct:
    return RememberedProduct.from_product(PRODUCTS[uid], **kwargs)  # type: ignore[arg-type]


@pytest.fixture
def gateway(aioclient_mock: AiohttpClientMocker) -> FakeGateway:
    fake = FakeGateway()
    fake.register(aioclient_mock)
    return fake


@pytest.fixture
async def gw(aioclient_mock: AiohttpClientMocker) -> AsyncIterator[GatewayClient]:
    session = aioclient_mock.create_session(asyncio.get_running_loop())
    try:
        yield GatewayClient(session, GATEWAY_URL, GATEWAY_TOKEN)
    finally:
        await session.close()


async def build(
    gw: GatewayClient,
    lines: Iterable[ShoppingLine],
    memory: Memory | ProductMemory | None = None,
    **kwargs: object,
) -> Proposal:
    return await async_build_proposal(gw, memory or Memory(), "fake", lines, **kwargs)  # type: ignore[arg-type]


def products(proposal: Proposal) -> list[tuple[str, int]]:
    return [(x.product_uid, x.qty) for x in proposal.lines]


# -- left out -------------------------------------------------------------------------------------


async def test_ticked_covered_and_check_units_lines_are_left_out(
    gateway: FakeGateway, gw: GatewayClient
) -> None:
    ticked = line(MILK, 1, "l", checked=True)
    covered = line(ONION, 3, have=4)
    check_units = line(FLOUR, 500, "g", check_units=True)

    proposal = await build(gw, [ticked, covered, check_units])

    assert proposal.lines == ()
    assert [(x.line, x.reason) for x in proposal.left_out] == [
        (ticked, "ticked"), (covered, "covered"), (check_units, "check_units"),
    ]
    assert proposal.total == 0
    assert gateway.requests == []  # nothing to look up or search


async def test_buy_anyway_buys_the_whole_need(gateway: FakeGateway, gw: GatewayClient) -> None:
    flour = line(FLOUR, 2000, "g", check_units=True)

    proposal = await build(gw, [flour], buy_anyway={FLOUR.id})

    assert products(proposal) == [("fake-plain-flour-1500g", 2)]
    assert proposal.left_out == ()


async def test_part_covered_buys_the_rest(gateway: FakeGateway, gw: GatewayClient) -> None:
    proposal = await build(gw, [line(ONION, 5, have=2)])

    assert products(proposal) == [("fake-onion-loose", 3)]


async def test_a_line_typed_without_an_amount_is_1_pack(
    gateway: FakeGateway, gw: GatewayClient
) -> None:
    proposal = await build(gw, [line(MILK, 0)])

    assert products(proposal) == [("fake-milk-4pt", 1)]
    assert proposal.lines[0].flags == {Flag.NEW}


# -- skipped foods (PLAN.md 4.22) -----------------------------------------------------------------

WATER = Food(id=201, name="Water")
WATER_FOR_THE_RICE = Food(id=202, name="Water for the Rice")
POTATO_WATER = Food(id=203, name="Reserved Potato Water")
COCONUT_WATER = Food(id=204, name="Coconut Water")
WATER_CHESTNUTS = Food(id=205, name="Water Chestnuts")
DEFAULT_SKIP = ("water", "water for *", "reserved *water")


async def test_skipped_foods_are_left_out_and_never_searched_or_priced(
    gateway: FakeGateway, gw: GatewayClient
) -> None:
    water = [line(food, 500, "ml") for food in (WATER, WATER_FOR_THE_RICE, POTATO_WATER)]

    proposal = await build(gw, [line(MILK, 1), *water], skip_foods=DEFAULT_SKIP)

    assert products(proposal) == [("fake-milk-4pt", 1)]
    assert [(x.line, x.reason) for x in proposal.left_out] == [(w, "skipped") for w in water]
    assert gateway.calls("/v1/search-batch") == [
        {"provider": "fake", "queries": ["milk"], "limit": 5}
    ]
    assert proposal.total == Decimal("1.65")  # nothing was priced for the water
    assert set(proposal.sourcing) == {MILK.id}  # and no sourcing was made for it
    assert proposal.skip == DEFAULT_SKIP


async def test_skipped_foods_do_not_hold_the_basket_in_review(
    gateway: FakeGateway, gw: GatewayClient
) -> None:
    memory = Memory({("fake", ONION.id): remembered("fake-onions-3", confirmed=True)})

    proposal = await build(
        gw, [line(ONION, 3), line(WATER_FOR_THE_RICE, 500, "ml")], memory, skip_foods=DEFAULT_SKIP
    )

    assert [x.reason for x in proposal.left_out] == ["skipped"]
    assert (proposal.to_check, proposal.needs_review) == (0, False)
    # Skipping nothing, the water is searched and, finding nothing, holds the basket.
    unskipped = await build(gw, [line(ONION, 3), line(WATER_FOR_THE_RICE, 500, "ml")], memory)
    assert unskipped.left_out == ()
    assert [x.line.food for x in unskipped.unmatched] == [WATER_FOR_THE_RICE]
    assert unskipped.needs_review


async def test_only_foods_that_match_a_whole_pattern_are_skipped(
    gateway: FakeGateway, gw: GatewayClient
) -> None:
    proposal = await build(
        gw,
        [line(COCONUT_WATER, 1, "l"), line(WATER_CHESTNUTS, 200, "g"), line(WATER, 1, "l")],
        skip_foods=DEFAULT_SKIP,
    )

    assert [x.line.food for x in proposal.left_out] == [WATER]
    # Coconut Water and Water Chestnuts were searched for, as any food is.
    assert gateway.calls("/v1/search-batch") == [
        {"provider": "fake", "queries": ["Coconut Water", "Water Chestnuts"], "limit": 5}
    ]
    assert {x.line.food for x in proposal.unmatched} == {COCONUT_WATER, WATER_CHESTNUTS}


async def test_with_no_skip_list_nothing_is_skipped(
    gateway: FakeGateway, gw: GatewayClient
) -> None:
    proposal = await build(gw, [line(WATER, 1, "l")])

    assert proposal.left_out == ()
    assert proposal.skip == ()
    assert gateway.calls("/v1/search-batch") == [{"provider": "fake", "queries": ["Water"], "limit": 5}]


async def test_a_skipped_food_is_left_out_by_its_plural_name_too() -> None:
    cubes = Food(id=210, name="Ice cube", plural_name="Ice cubes")
    ice = line(cubes, 6)

    left_out, wanted = classify([ice], Decisions(), ["ice cubes"])

    assert [(x.line, x.reason) for x in left_out] == [(ice, "skipped")]
    assert wanted == []


async def test_ticked_and_on_hand_come_before_skipped_and_the_rest_after_it() -> None:
    ticked = line(WATER, 1, "l", checked=True)
    on_hand = line(WATER_FOR_THE_RICE, 1, "l")
    covered = line(POTATO_WATER, 1, "l", have=2)
    plain = line(Food(id=211, name="Water for pasta"), 1, "l")
    units = line(Food(id=212, name="Water for soup"), 1, "l", check_units=True)
    decisions = Decisions(on_hand=frozenset({WATER_FOR_THE_RICE.id}))

    left_out, wanted = classify([ticked, on_hand, covered, plain, units], decisions, DEFAULT_SKIP)

    assert [x.reason for x in left_out] == ["ticked", "on_hand", "skipped", "skipped", "skipped"]
    assert wanted == []


async def test_a_skipped_food_stays_skipped_when_the_basket_is_changed(
    gateway: FakeGateway, gw: GatewayClient
) -> None:
    shopping = [line(ONION, 3), line(WATER_FOR_THE_RICE, 500, "ml")]
    proposal = await build(gw, shopping, skip_foods=DEFAULT_SKIP)

    # Put together again with a decision, without the gateway and with no skip list passed in:
    # the basket keeps the patterns it was built with.
    gateway.requests.clear()
    changed = proposal.changed(decisions=Decisions(this_week=frozenset({ONION.id})))

    assert [(x.line.food, x.reason) for x in changed.left_out] == [
        (ONION, "this_week"), (WATER_FOR_THE_RICE, "skipped"),
    ]
    assert gateway.requests == []
    assert changed.skip == DEFAULT_SKIP


async def test_the_skip_list_and_plural_names_are_saved_with_the_basket(
    gateway: FakeGateway, gw: GatewayClient
) -> None:
    cubes = Food(id=210, name="Ice cube", plural_name="Ice cubes")
    proposal = await build(
        gw, [line(ONION, 3), line(cubes, 6), line(WATER, 1, "l")], skip_foods=["ice cubes", "water"]
    )
    assert [x.reason for x in proposal.left_out] == ["skipped", "skipped"]

    saved = json.loads(json.dumps(proposal.as_dict()))
    loaded = Proposal.from_dict(saved)

    assert saved["skip_foods"] == ["ice cubes", "water"]
    assert loaded.skip == ("ice cubes", "water")
    assert [(x.line.food, x.reason) for x in loaded.left_out] == [
        (cubes, "skipped"), (WATER, "skipped")
    ]
    # It reads back as built, and changing it later skips the same foods: no sourcing is missing.
    assert loaded.as_dict() == saved
    assert [x.reason for x in loaded.changed().left_out] == ["skipped", "skipped"]
    assert loaded.changed().fingerprint == proposal.fingerprint


async def test_a_basket_saved_before_the_skip_list_skips_nothing(
    gateway: FakeGateway, gw: GatewayClient
) -> None:
    saved = (await build(gw, [line(ONION, 3)])).as_dict()
    del saved["skip_foods"]
    for item in saved["shopping"]:
        del item["plural_name"]

    old = Proposal.from_dict(saved)

    assert old.skip == ()
    assert old.shopping is not None and old.shopping[0].food.plural_name is None
    assert old.changed().fingerprint == old.fingerprint


async def test_the_skipped_foods_with_the_pattern_each_matched(
    gateway: FakeGateway, gw: GatewayClient
) -> None:
    proposal = await build(
        gw,
        [
            line(WATER_FOR_THE_RICE, 500, "ml"),
            line(WATER_FOR_THE_RICE, 2, "tbsp"),
            line(POTATO_WATER, 500, "ml"),
            line(ONION, 1),
        ],
        skip_foods=DEFAULT_SKIP,
    )

    assert proposal.skipped_foods() == (
        (WATER_FOR_THE_RICE, "water for *"), (POTATO_WATER, "reserved *water"),
    )


# -- memory first ---------------------------------------------------------------------------------


async def test_remembered_foods_come_first(gateway: FakeGateway, gw: GatewayClient) -> None:
    memory = Memory({("fake", ONION.id): remembered("fake-onions-3")})

    proposal = await build(gw, [line(ONION, 3), line(MINCE, 1, "kg")], memory)

    onion, mince = proposal.lines
    # Memory says the 3-pack, not 3 loose onions.
    assert (onion.product_uid, onion.qty, onion.source) == ("fake-onions-3", 1, "memory")
    assert onion.flags == frozenset()
    assert onion.query is None
    assert (mince.product_uid, mince.qty, mince.source) == ("fake-mince-500g", 2, "search")
    assert mince.flags == {Flag.NEW}
    assert [a.product.product_uid for a in mince.alternatives] == ["fake-mince-750g"]
    assert proposal.total == Decimal("8.83")
    # One lookup for the remembered product, one search for the rest.
    assert gateway.calls("/v1/products/lookup") == [
        {"provider": "fake", "product_uids": ["fake-onions-3"]}
    ]
    assert gateway.calls("/v1/search-batch") == [
        {"provider": "fake", "queries": ["mince"], "limit": 5}
    ]


async def test_the_memory_in_home_assistants_storage(
    hass: HomeAssistant, gateway: FakeGateway, gw: GatewayClient
) -> None:
    memory = ProductMemory(hass, "entry-1")
    await memory.async_load()
    await memory.remember("fake", ONION.id, remembered("fake-red-onions-3"))

    proposal = await build(gw, [line(ONION, 3)], memory)

    assert products(proposal) == [("fake-red-onions-3", 1)]
    assert proposal.lines[0].source == "memory"


async def test_remembered_prices_are_current(gateway: FakeGateway, gw: GatewayClient) -> None:
    gateway.products["fake-onions-3"]["price"] = 0.99
    memory = Memory({("fake", ONION.id): remembered("fake-onions-3")})

    proposal = await build(gw, [line(ONION, 3)], memory)

    assert proposal.lines[0].unit_price == Decimal("0.99")


async def test_a_fixed_quantity_rule_wins(gateway: FakeGateway, gw: GatewayClient) -> None:
    memory = Memory({("fake", EGGS.id): remembered("fake-eggs-6", quantity=3)})

    proposal = await build(gw, [line(EGGS, 6)], memory)

    assert products(proposal) == [("fake-eggs-6", 3)]
    assert proposal.lines[0].flags == frozenset()


@pytest.mark.parametrize(
    "make_unavailable",
    [
        pytest.param(lambda g: g.products["fake-cheddar-400g"].update(in_stock=False),
                     id="out of stock"),
        pytest.param(lambda g: g.products["fake-cheddar-400g"].update(price=None, in_stock=True),
                     id="no price"),
        pytest.param(lambda g: g.products.pop("fake-cheddar-400g"), id="gone"),
    ],
)
async def test_usual_product_unavailable(
    gateway: FakeGateway, gw: GatewayClient, make_unavailable: object
) -> None:
    make_unavailable(gateway)  # type: ignore[operator]
    memory = Memory({("fake", CHEDDAR.id): remembered("fake-cheddar-400g")})

    proposal = await build(gw, [line(CHEDDAR, 400, "g")], memory)

    (cheddar,) = proposal.lines
    assert (cheddar.product_uid, cheddar.qty, cheddar.source) == (
        "fake-mild-cheddar-400g", 1, "search",
    )
    assert cheddar.flags == {Flag.NEW, Flag.USUAL_UNAVAILABLE}


async def test_the_remembered_hint_is_searched(gateway: FakeGateway, gw: GatewayClient) -> None:
    gateway.products["fake-onions-3"]["in_stock"] = False
    memory = Memory(
        {("fake", ONION.id): remembered("fake-onions-3", hint="red onions")}
    )

    proposal = await build(gw, [line(ONION, 3)], memory)

    assert products(proposal) == [("fake-red-onions-3", 1)]
    assert proposal.lines[0].query == "red onions"
    assert gateway.calls("/v1/search-batch")[0]["queries"] == ["red onions"]


async def test_search_words_replace_the_name(gateway: FakeGateway, gw: GatewayClient) -> None:
    memory = Memory(words={ONION.id: "red onions"})

    proposal = await build(gw, [line(ONION, 3), line(MINCE, 500, "g")], memory)

    assert products(proposal) == [("fake-red-onions-3", 1), ("fake-mince-500g", 1)]
    assert proposal.lines[0].query == "red onions"
    assert gateway.calls("/v1/search-batch")[0]["queries"] == ["red onions", "mince"]


async def test_search_words_win_over_the_remembered_hint(
    gateway: FakeGateway, gw: GatewayClient
) -> None:
    gateway.products["fake-onions-3"]["in_stock"] = False
    memory = Memory(
        {("fake", ONION.id): remembered("fake-onions-3", hint="brown onions")},
        words={ONION.id: "red onions"},
    )

    proposal = await build(gw, [line(ONION, 3)], memory)

    assert products(proposal) == [("fake-red-onions-3", 1)]
    assert proposal.lines[0].flags == {Flag.NEW, Flag.USUAL_UNAVAILABLE}
    assert gateway.calls("/v1/search-batch")[0]["queries"] == ["red onions"]


async def test_a_usable_remembered_product_is_not_searched_for(
    gateway: FakeGateway, gw: GatewayClient
) -> None:
    memory = Memory(
        {("fake", ONION.id): remembered("fake-onions-3")}, words={ONION.id: "red onions"}
    )

    proposal = await build(gw, [line(ONION, 3)], memory)

    assert products(proposal) == [("fake-onions-3", 1)]
    assert proposal.lines[0].source == "memory"
    assert gateway.calls("/v1/search-batch") == []


# -- search ---------------------------------------------------------------------------------------


async def test_a_failed_query_leaves_its_line_unmatched(
    gateway: FakeGateway, gw: GatewayClient
) -> None:
    gateway.query_errors["garlic"] = {
        "status": 502, "code": "upstream", "kind": "outage", "message": "The shop is down.",
    }
    garlic = line(GARLIC, 6, "clove")

    proposal = await build(gw, [garlic, line(MINCE, 500, "g")])

    assert products(proposal) == [("fake-mince-500g", 1)]
    (unmatched,) = proposal.unmatched
    assert (unmatched.line, unmatched.query) == (garlic, "garlic")
    assert unmatched.reason == "search_failed"
    assert unmatched.message == "The shop is down."
    assert unmatched.error is not None and unmatched.error.kind == "outage"
    assert proposal.needs_review


async def test_when_the_whole_search_fails_the_build_fails(
    gateway: FakeGateway, gw: GatewayClient
) -> None:
    gateway.query_errors["garlic"] = {
        "status": 502, "code": "upstream", "kind": "auth", "message": "Logged out.",
    }
    with pytest.raises(GatewayUpstreamError) as err:
        await build(gw, [line(GARLIC, 6, "clove")])
    assert err.value.kind == "auth"


async def test_nothing_found_and_nothing_available(
    gateway: FakeGateway, gw: GatewayClient
) -> None:
    proposal = await build(gw, [line(UNICORN, 1), line(MATURE_CHEDDAR, 400, "g")])

    assert proposal.lines == ()
    assert [(u.query, u.reason) for u in proposal.unmatched] == [
        ("unicorn", "nothing_found"), ("mature cheddar", "none_available"),
    ]


async def test_a_food_with_no_name_to_search_is_unmatched(
    gateway: FakeGateway, gw: GatewayClient
) -> None:
    blank = line(Food(id=98, name=" \t "), 1)

    proposal = await build(gw, [blank, line(MINCE, 500, "g")])

    assert products(proposal) == [("fake-mince-500g", 1)]
    assert [(u.line, u.reason) for u in proposal.unmatched] == [(blank, "nothing_found")]
    assert gateway.calls("/v1/search-batch")[0]["queries"] == ["mince"]


async def test_one_query_per_food_and_hint(gateway: FakeGateway, gw: GatewayClient) -> None:
    proposal = await build(gw, [line(FLOUR, 500, "g"), line(FLOUR, 1, "cup")])

    assert gateway.calls("/v1/search-batch")[0]["queries"] == ["flour"]
    # Both lines are on the same bag: 1 for the 500 g, and 1 to check for the cup.
    (flour,) = proposal.lines
    assert (flour.product_uid, flour.qty) == ("fake-plain-flour-1500g", 2)
    assert Flag.CHECK_QUANTITY in flour.flags


# -- what needs a look --------------------------------------------------------------------------


async def test_new_lines_alone_need_no_look(gateway: FakeGateway, gw: GatewayClient) -> None:
    proposal = await build(gw, [line(MINCE, 500, "g"), line(ONION, 3, have=4)])

    assert proposal.lines[0].flags == {Flag.NEW}
    assert not proposal.lines[0].needs_review
    assert proposal.to_check == 0
    assert not proposal.needs_review


async def test_what_needs_a_look(gateway: FakeGateway, gw: GatewayClient) -> None:
    gateway.products["fake-olive-oil-500ml"]["in_stock"] = False  # only the 1 L bottle is left

    proposal = await build(
        gw,
        [
            line(OLIVE_OIL, 1, "l"),  # the 1 L bottle, whose stock the shop doesn't say
            line(FLOUR, 1, "cup"),  # cups can't be counted against a bag
            line(MINCE, 500, "g"),  # new, and nothing else
            line(CHEDDAR, 1, check_units=True),  # one food in units the Pantry doesn't match,
            line(CHEDDAR, 200, "g", check_units=True),  # on two lines
            line(UNICORN, 1),  # one food not found,
            line(UNICORN, 5, "g"),  # on two lines
        ],
    )

    assert [(x.product_uid, x.needs_review) for x in proposal.lines] == [
        ("fake-olive-oil-1l", True), ("fake-plain-flour-1500g", True), ("fake-mince-500g", False),
    ]
    assert proposal.to_check == 4  # two lines, one food to decide, one food not found
    assert proposal.needs_review


# -- merging --------------------------------------------------------------------------------------


async def test_two_foods_on_one_product_are_one_line(
    gateway: FakeGateway, gw: GatewayClient
) -> None:
    mince, beef_mince = line(MINCE, 250, "g"), line(BEEF_MINCE, 200, "g")

    proposal = await build(gw, [mince, beef_mince])

    (merged,) = proposal.lines
    assert merged.product_uid == "fake-mince-500g"
    assert merged.food_ids == (MINCE.id, BEEF_MINCE.id)
    assert merged.food_names == ("mince", "beef mince")
    assert merged.lines == (mince, beef_mince)
    # 450 g together is one 500 g pack, not one each.
    assert merged.qty == 1
    assert proposal.total == Decimal("3.99")


async def test_merged_lines_with_a_fixed_rule_add_up(
    gateway: FakeGateway, gw: GatewayClient
) -> None:
    memory = Memory({("fake", EGGS.id): remembered("fake-eggs-6", quantity=2)})

    proposal = await build(gw, [line(EGGS, 6), line(FREE_RANGE_EGGS, 6)], memory)

    (eggs,) = proposal.lines
    assert (eggs.product_uid, eggs.qty, eggs.source) == ("fake-eggs-6", 3, "search")
    assert eggs.food_ids == (EGGS.id, FREE_RANGE_EGGS.id)
    assert eggs.flags == {Flag.NEW, Flag.SHARED_PRODUCT}  # two foods, and not confirmed for both


# -- changing a basket (the card's actions, runner.py) ------------------------------------------


async def test_put_together_again_it_is_the_same_basket(
    gateway: FakeGateway, gw: GatewayClient
) -> None:
    memory = Memory({("fake", EGGS.id): remembered("fake-eggs-6", quantity=2)})
    proposal = await build(
        gw,
        [line(ONION, 3), line(MINCE, 250, "g"), line(BEEF_MINCE, 200, "g"), line(EGGS, 6),
         line(UNICORN, 1), line(CHEDDAR, 1, check_units=True), line(GARLIC, 2, have=3)],
        memory,
    )
    gateway.requests.clear()

    again = proposal.changed()

    assert again == proposal
    assert gateway.requests == []  # the gateway isn't asked


async def test_a_food_left_out_this_week_or_on_hand(
    gateway: FakeGateway, gw: GatewayClient
) -> None:
    # 650 g of mince for two foods: two 500 g packs on one line.
    proposal = await build(gw, [line(MINCE, 250, "g"), line(BEEF_MINCE, 400, "g"), line(EGGS, 6)])
    merged, eggs = proposal.lines
    assert (merged.food_ids, merged.qty) == ((MINCE.id, BEEF_MINCE.id), 2)

    week = proposal.changed(decisions=Decisions(this_week=frozenset({BEEF_MINCE.id})))

    # The shared line is counted again for the food left on it.
    assert [(x.product_uid, x.food_ids, x.qty) for x in week.lines] == [
        ("fake-mince-500g", (MINCE.id,), 1), (eggs.product_uid, (EGGS.id,), eggs.qty),
    ]
    assert [(x.line.food, x.reason) for x in week.left_out] == [(BEEF_MINCE, "this_week")]
    assert week.total == proposal.total - Decimal("3.99")
    assert week.fingerprint != proposal.fingerprint

    on_hand = week.changed(decisions=replace(week.decisions, on_hand=frozenset({EGGS.id})))
    assert [(x.line.food, x.reason) for x in on_hand.left_out] == [
        (BEEF_MINCE, "this_week"), (EGGS, "on_hand"),
    ]
    assert on_hand.total == Decimal("3.99")


async def test_ticked_and_covered_lines_keep_their_reason(
    gateway: FakeGateway, gw: GatewayClient
) -> None:
    ticked, covered = line(MILK, 1, "l", checked=True), line(ONION, 3, have=4)
    proposal = await build(gw, [ticked, covered])
    decided = Decisions(on_hand=frozenset({MILK.id}), this_week=frozenset({ONION.id}))

    assert [(x.line, x.reason) for x in proposal.changed(decisions=decided).left_out] == [
        (ticked, "ticked"), (covered, "covered"),
    ]


async def test_check_units_decisions(gateway: FakeGateway, gw: GatewayClient) -> None:
    flour = line(FLOUR, 2000, "g", check_units=True)
    proposal = await build(gw, [line(MINCE, 250, "g"), flour])
    assert proposal.to_check == 1  # the flour, not decided yet

    enough = proposal.changed(decisions=Decisions(units={FLOUR.id: "have_enough"}))
    assert [(x.line, x.reason) for x in enough.left_out] == [(flour, "have_enough")]
    assert (enough.to_check, enough.needs_review) == (0, False)
    assert enough.fingerprint == proposal.fingerprint  # nothing bought changed

    # Bought anyway, the food needs its product: the runner sources it, one food at a time.
    gateway.requests.clear()
    found = await async_source(gw, Memory(), "fake", [FLOUR])
    assert gateway.calls("/v1/search-batch") == [
        {"provider": "fake", "queries": ["flour"], "limit": 5}
    ]
    anyway = proposal.changed(
        sourcing={**proposal.sourcing, **found}, decisions=Decisions(units={FLOUR.id: "buy_anyway"})
    )
    built = await build(gw, [line(MINCE, 250, "g"), flour], buy_anyway={FLOUR.id})
    assert anyway.lines == built.lines
    assert anyway.fingerprint == built.fingerprint
    assert anyway.left_out == ()


async def test_a_number_of_packs_set_on_the_card(gateway: FakeGateway, gw: GatewayClient) -> None:
    # A cup can't be counted against a bag: 1 bag, to check.
    proposal = await build(gw, [line(FLOUR, 1, "cup"), line(MINCE, 250, "g"),
                                line(BEEF_MINCE, 200, "g")])
    bag, mince = proposal.lines
    assert (bag.qty, bag.flags) == (1, {Flag.NEW, Flag.CHECK_QUANTITY})
    assert proposal.needs_review

    three = proposal.changed(decisions=Decisions(quantities={bag.key: 3}))

    assert (three.lines[0].qty, three.lines[0].flags) == (3, {Flag.NEW})
    assert three.quantity_set(three.lines[0]) and not three.quantity_set(three.lines[1])
    assert three.total == proposal.total + 2 * bag.unit_price
    assert three.fingerprint != proposal.fingerprint
    # What is left to look at is the mince line, which two foods share.
    assert [x.flags for x in three.lines if x.needs_review] == [{Flag.NEW, Flag.SHARED_PRODUCT}]

    # It holds for the line's product and foods: a merged line that loses one is counted again.
    four = proposal.changed(decisions=Decisions(quantities={mince.key: 4}))
    assert four.lines[1].qty == 4
    week = four.changed(decisions=replace(four.decisions, this_week=frozenset({BEEF_MINCE.id})))
    assert (week.lines[1].food_ids, week.lines[1].qty) == ((MINCE.id,), 1)
    assert not week.quantity_set(week.lines[1])


async def test_a_confirmed_line(gateway: FakeGateway, gw: GatewayClient) -> None:
    gateway.products["fake-olive-oil-500ml"]["in_stock"] = False  # only the 1 L bottle is left
    proposal = await build(gw, [line(OLIVE_OIL, 1, "l")])
    (oil,) = proposal.lines
    assert oil.flags == {Flag.NEW, Flag.STOCK_UNKNOWN}
    assert not proposal.is_confirmed(oil)

    confirmed = proposal.changed(
        sourcing={OLIVE_OIL.id: proposal.sourcing[OLIVE_OIL.id].using(oil.product)},
        decisions=Decisions(confirmed={OLIVE_OIL.id: oil.product_uid}),
    )

    (oil,) = confirmed.lines
    assert (oil.flags, oil.source) == (frozenset(), "memory")
    assert confirmed.is_confirmed(oil)
    assert not confirmed.needs_review
    assert confirmed.fingerprint == proposal.fingerprint  # the same product, packs and price


async def test_another_product_for_one_food_of_a_merged_line(
    gateway: FakeGateway, gw: GatewayClient
) -> None:
    proposal = await build(gw, [line(MINCE, 250, "g"), line(BEEF_MINCE, 400, "g")])
    (merged,) = proposal.lines
    assert [x.product.product_uid for x in merged.alternatives] == ["fake-mince-750g"]
    bigger = merged.alternatives[0].product

    sourcing = dict(proposal.sourcing)
    sourcing[BEEF_MINCE.id] = sourcing[BEEF_MINCE.id].using(bigger)
    changed = proposal.changed(sourcing=sourcing)

    # Products used as is come first; the 500 g line is counted again for the mince alone.
    assert [(x.product_uid, x.food_ids, x.qty, x.source) for x in changed.lines] == [
        ("fake-mince-750g", (BEEF_MINCE.id,), 1, "memory"),
        ("fake-mince-500g", (MINCE.id,), 1, "search"),
    ]
    assert changed.lines[0].alternatives[0].product.product_uid == "fake-mince-500g"
    assert changed.total == Decimal("9.49")


def test_decisions_and_sourcing_round_trip() -> None:
    decisions = Decisions(
        units={40: "buy_anyway", 51: "have_enough"},
        this_week=frozenset({8}),
        on_hand=frozenset({12}),
        quantities={("fake-mince-500g", frozenset({12, 13})): 3},
        confirmed={13: "fake-mince-500g"},
    )
    sourcing = Sourcing(
        99,
        "unicorn",
        PackChoice.LEAST_LEFT_OVER,
        error=QueryError(502, "upstream_error", "waf", "Blocked"),
        usual_unavailable=True,
    )
    eggs = Sourcing(70, "eggs", product=PRODUCTS["fake-eggs-6"], fixed=2, confirmed=True,
                    candidates=(PRODUCTS["fake-eggs-12"],))

    assert Decisions.from_dict(json.loads(json.dumps(decisions.as_dict()))) == decisions
    for each in (sourcing, eggs):
        assert Sourcing.from_dict(json.loads(json.dumps(each.as_dict()))) == each
    assert Decisions.from_dict({}) == Decisions()
    with pytest.raises(ValueError):
        Decisions.from_dict({"units": {"40": "maybe"}})
    with pytest.raises(ValueError):
        Decisions.from_dict({"quantities": [{"product_uid": "x", "food_ids": [1], "qty": 0}]})
    with pytest.raises(ValueError):
        Sourcing.from_dict({**eggs.as_dict(), "fixed": 100})


async def test_a_basket_saved_by_version_0_1_reads_but_cant_be_changed(
    gateway: FakeGateway, gw: GatewayClient
) -> None:
    saved = (await build(gw, [line(ONION, 3), line(UNICORN, 1)])).as_dict()
    for key in ("shopping", "sourcing", "decisions"):
        del saved[key]

    old = Proposal.from_dict(saved)

    assert not old.editable
    assert old.foods() == {ONION.id: ONION, UNICORN.id: UNICORN}
    assert [x.alternatives for x in old.lines] == [()]
    with pytest.raises(ValueError):
        old.changed()


# -- the pack choice (answer 35 and its follow-up) ---------------------------------------------


@pytest.fixture
def flour_500g(gateway: FakeGateway) -> None:
    """A 500 g bag next to the 1.5 kg one: 2 x £0.60 for 1 kg, against 1 x £0.95."""
    gateway.products["fake-plain-flour-500g"] = product(
        "fake-plain-flour-500g", "Fake Plain Flour 500g", 0.60, "500g", "kg", 1.20
    )


@pytest.mark.usefixtures("flour_500g")
async def test_the_baskets_pack_choice(gateway: FakeGateway, gw: GatewayClient) -> None:
    # 1 kg of flour, 1.2 litres of milk.
    lines = [line(FLOUR, 1, "kg"), line(MILK, 1.2, "l")]

    cheapest = await build(gw, lines)
    least = await build(gw, lines, pack_choice=PackChoice.LEAST_LEFT_OVER)

    assert products(cheapest) == [("fake-plain-flour-1500g", 1), ("fake-milk-4pt", 1)]
    assert cheapest.total == Decimal("2.60")
    assert {x.pack_choice for x in cheapest.lines} == {PackChoice.CHEAPEST}
    assert products(least) == [("fake-plain-flour-500g", 2), ("fake-milk-1pt", 3)]
    assert least.total == Decimal("3.30")
    assert {x.pack_choice for x in least.lines} == {PackChoice.LEAST_LEFT_OVER}
    assert least.fingerprint != cheapest.fingerprint


@pytest.mark.usefixtures("flour_500g")
async def test_a_foods_own_pack_choice_overrides_the_baskets(
    gateway: FakeGateway, gw: GatewayClient
) -> None:
    lines = [line(FLOUR, 1, "kg"), line(MILK, 1.2, "l")]

    memory = Memory(pack_choices={FLOUR.id: PackChoice.LEAST_LEFT_OVER})
    proposal = await build(gw, lines, memory)
    assert products(proposal) == [("fake-plain-flour-500g", 2), ("fake-milk-4pt", 1)]
    assert [x.pack_choice for x in proposal.lines] == [
        PackChoice.LEAST_LEFT_OVER, PackChoice.CHEAPEST,
    ]

    memory = Memory(pack_choices={MILK.id: PackChoice.CHEAPEST})
    proposal = await build(gw, lines, memory, pack_choice=PackChoice.LEAST_LEFT_OVER)
    assert products(proposal) == [("fake-plain-flour-500g", 2), ("fake-milk-4pt", 1)]


@pytest.mark.usefixtures("flour_500g")
async def test_the_pack_choice_from_home_assistants_storage(
    hass: HomeAssistant, gateway: FakeGateway, gw: GatewayClient
) -> None:
    memory = ProductMemory(hass, "entry-1")
    await memory.async_load()
    await memory.async_set_pack_choice(FLOUR.id, PackChoice.LEAST_LEFT_OVER)

    proposal = await build(gw, [line(FLOUR, 1, "kg")], memory)
    assert products(proposal) == [("fake-plain-flour-500g", 2)]

    await memory.async_set_pack_choice(FLOUR.id, None)
    proposal = await build(gw, [line(FLOUR, 1, "kg")], memory)
    assert products(proposal) == [("fake-plain-flour-1500g", 1)]


@pytest.mark.usefixtures("flour_500g")
async def test_two_foods_on_one_product_take_the_first_foods_choice(
    gateway: FakeGateway, gw: GatewayClient
) -> None:
    plain_flour = Food(id=41, name="plain flour")
    memory = Memory(pack_choices={plain_flour.id: PackChoice.LEAST_LEFT_OVER})

    # 250 g of plain flour and 250 g of flour: either way each is one 500 g bag, so they share
    # it, and the merged line carries the first food's choice.
    proposal = await build(gw, [line(plain_flour, 250, "g"), line(FLOUR, 250, "g")], memory)

    (merged,) = proposal.lines
    assert (merged.product_uid, merged.qty) == ("fake-plain-flour-500g", 1)
    assert merged.food_ids == (plain_flour.id, FLOUR.id)
    assert merged.pack_choice == PackChoice.LEAST_LEFT_OVER


# -- fingerprint and the prepare body -------------------------------------------------------------


async def test_the_fingerprint(gateway: FakeGateway, gw: GatewayClient) -> None:
    lines = [line(ONION, 3), line(MINCE, 1, "kg")]

    first = await build(gw, lines, slot_id="fake-2026-12-10-08")
    same = await build(gw, list(reversed(lines)), slot_id="fake-2026-12-10-08")
    more = await build(gw, [line(ONION, 4), line(MINCE, 1, "kg")], slot_id="fake-2026-12-10-08")
    other_slot = await build(gw, lines, slot_id="fake-2026-12-11-08")
    gateway.products["fake-mince-500g"]["price"] = 4.05
    dearer = await build(gw, lines, slot_id="fake-2026-12-10-08")

    assert re.fullmatch(r"[0-9a-f]{64}", first.fingerprint)
    assert first.short_fingerprint == first.fingerprint[:8]
    assert same.fingerprint == first.fingerprint
    assert products(more) != products(first)
    assert more.fingerprint != first.fingerprint
    assert other_slot.fingerprint != first.fingerprint
    assert dearer.fingerprint != first.fingerprint


async def test_the_slots_price_is_in_the_fingerprint_and_the_spend(
    gateway: FakeGateway, gw: GatewayClient
) -> None:
    lines = [line(ONION, 3), line(MINCE, 1, "kg")]
    slot = "fake-2026-12-10-08"

    priced = await build(gw, lines, slot_id=slot, slot_price=Decimal("1.5"))
    dearer = await build(gw, lines, slot_id=slot, slot_price=Decimal("4.5"))
    unknown = await build(gw, lines, slot_id=slot)
    none = await build(gw, lines)

    assert len({priced.fingerprint, dearer.fingerprint, unknown.fingerprint}) == 3
    assert priced.slot_price == Decimal("1.5")
    assert priced.spend == priced.total + Decimal("1.5")
    assert none.slot_price is None
    assert none.spend == none.total
    # Without a slot the fingerprint is what it was before slots had a price.
    assert none.fingerprint == (await build(gw, lines, slot_price=Decimal("9"))).fingerprint
    saved = json.loads(json.dumps(priced.as_dict()))
    assert Proposal.from_dict(saved).slot_price == Decimal("1.5")
    assert Proposal.from_dict(saved).changed().fingerprint == priced.fingerprint
    assert Proposal.from_dict({k: v for k, v in saved.items() if k != "slot_price"}).slot_price is None


def old_fingerprint(proposal: Proposal) -> str:
    """The fingerprint as it was computed before the delivery rule: no delivery charge in it."""
    payload: dict[str, Any] = {
        "retailer": proposal.retailer,
        "slot": proposal.slot_id,
        "lines": sorted(
            (
                {
                    "foods": sorted(line.food_ids),
                    "product": line.product_uid,
                    "qty": line.qty,
                    "unit_price": f"{line.unit_price:.2f}",
                }
                for line in proposal.lines
            ),
            key=lambda x: (x["product"], x["foods"]),
        ),
    }
    if proposal.slot_id is not None:
        payload["slot_price"] = (
            f"{proposal.slot_price:.2f}" if proposal.slot_price is not None else None
        )
    text = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(text.encode()).hexdigest()


async def test_the_delivery_charge_counts_in_the_spend_and_only_a_different_one_in_the_fingerprint(
    gateway: FakeGateway, gw: GatewayClient
) -> None:
    lines = [line(ONION, 3), line(MINCE, 1, "kg")]
    slot, rule = "fake-2026-12-10-08", DeliveryRule(Decimal(50), Decimal("7.50"))
    kwargs: dict[str, Any] = {"slot_id": slot, "slot_price": Decimal(4), "delivery_rule": rule}

    def sainsburys(**more: Any) -> Any:
        return async_build_proposal(gw, Memory(), "sainsburys", lines, **(kwargs | more))

    low = await sainsburys()
    listed = await sainsburys(delivery_rule=None)
    off = await sainsburys(delivery_rule=DeliveryRule(Decimal(0), Decimal("7.50")))
    dearer = await sainsburys(delivery_rule=DeliveryRule(Decimal(50), Decimal("8")))
    fake = await build(gw, lines, **kwargs)

    # Under £50 at Sainsbury's the low-basket charge counts, the listed price is kept beside it.
    assert (low.slot_price, low.delivery, low.delivery_note) == (
        Decimal(4), Decimal("7.50"), "low_basket",
    )
    assert low.spend == low.total + Decimal("7.50")
    assert len({low.fingerprint, listed.fingerprint, dearer.fingerprint}) == 3
    assert dearer.delivery == Decimal(8)
    # Where the listed price counts, the fingerprint is what it was before the rule.
    for unchanged in (listed, off, fake):
        assert (unchanged.delivery, unchanged.delivery_note) == (Decimal(4), None)
        assert unchanged.fingerprint == old_fingerprint(unchanged)
    assert listed.fingerprint == off.fingerprint
    assert low.fingerprint != old_fingerprint(low)
    # No slot, no charge: the fingerprint is the one from before slots had a price.
    none = await sainsburys(slot_id=None, slot_price=None)
    assert (none.delivery, none.spend) == (None, none.total)
    assert none.fingerprint == old_fingerprint(none)


async def test_a_saved_basket_reads_its_delivery_charge_and_is_counted_again_under_new_options(
    gateway: FakeGateway, gw: GatewayClient
) -> None:
    lines = [line(ONION, 3), line(MINCE, 1, "kg")]
    rule = DeliveryRule(Decimal(50), Decimal("7.50"))
    built = await async_build_proposal(
        gw, Memory(), "sainsburys", lines,
        slot_id="fake-2026-12-10-08", slot_price=Decimal(4), delivery_rule=rule,
    )

    saved = json.loads(json.dumps(built.as_dict()))
    loaded = Proposal.from_dict(saved)
    assert saved["delivery"] == "7.50"
    assert (loaded.slot_price, loaded.delivery, loaded.fingerprint) == (
        Decimal(4), Decimal("7.50"), built.fingerprint,
    )
    # The same rule keeps the basket as it is (and its fingerprint); the rule is not saved.
    assert loaded.delivery_rule is None
    assert loaded.with_delivery_rule(rule) == built
    # Changed numbers that change the charge change the fingerprint, to the one a build under
    # them would have; and back again.
    other = DeliveryRule(Decimal(50), Decimal("8"))
    rebased = loaded.with_delivery_rule(other)
    assert (rebased.delivery, rebased.delivery_rule) == (Decimal(8), other)
    assert rebased.fingerprint != built.fingerprint
    assert rebased.fingerprint == (
        await async_build_proposal(
            gw, Memory(), "sainsburys", lines,
            slot_id="fake-2026-12-10-08", slot_price=Decimal(4), delivery_rule=other,
        )
    ).fingerprint
    assert rebased.with_delivery_rule(rule).fingerprint == built.fingerprint
    # A change of the basket keeps the rule it was built under.
    assert rebased.changed().fingerprint == rebased.fingerprint
    # Saved before the rule existed: the listed price was the charge, and its fingerprint holds.
    legacy = {k: v for k, v in saved.items() if k != "delivery"} | {
        "fingerprint": old_fingerprint(replace(built, delivery=Decimal(4)))
    }
    old = Proposal.from_dict(legacy)
    assert (old.delivery, old.fingerprint) == (Decimal(4), legacy["fingerprint"])
    assert old.with_delivery_rule(None).fingerprint == legacy["fingerprint"]
    assert old.with_delivery_rule(rule).delivery == Decimal("7.50")
    assert old.with_delivery_rule(rule).fingerprint == built.fingerprint


async def test_the_prepare_body(gateway: FakeGateway, gw: GatewayClient) -> None:
    memory = Memory({("fake", EGGS.id): remembered("fake-eggs-6", quantity=2)})
    proposal = await build(
        gw,
        [line(ONION, 3), line(MINCE, 250, "g"), line(BEEF_MINCE, 200, "g"), line(EGGS, 6),
         line(FREE_RANGE_EGGS, 6), line(MILK, 2, "l"), line(FLOUR, 120, "kg")],
        memory,
    )

    body = proposal.prepare_body("c1-test-0001", "dry", Decimal(150))

    uids = [x["product_uid"] for x in body["lines"]]
    assert len(uids) == len(set(uids)) == len(proposal.lines)
    assert all(1 <= x["qty"] <= 99 for x in body["lines"])
    assert body["approval"] == {
        "id": "c1-test-0001", "fingerprint": proposal.fingerprint,
        "approved_total": float(proposal.total), "limit": 150.0,
    }
    assert {x["product_uid"]: x["price"] for x in body["lines"]} == {
        x.product_uid: float(x.unit_price) for x in proposal.lines
    }
    # 120 kg of flour is 80 bags: allowed (up to 99), but flagged.
    flour = next(x for x in proposal.lines if x.product_uid == "fake-plain-flour-1500g")
    assert flour.qty == 80
    assert Flag.MANY_PACKS in flour.flags

    # The fake gateway checks it the way the real one does, and prepares it.
    job = await gw.wait_job((await gw.prepare(body)).job_id, interval=0)
    result = PrepareResult.from_api(job.result or {})
    assert result.repriced_total == proposal.total
    assert result.fingerprint == proposal.fingerprint


async def test_an_empty_basket_has_nothing_to_prepare(
    gateway: FakeGateway, gw: GatewayClient
) -> None:
    proposal = await build(gw, [line(UNICORN, 1)])

    with pytest.raises(ValueError):
        proposal.prepare_body("c1-test-0001", "dry", 150)


# -- saved and read back ----------------------------------------------------------------------


async def test_a_proposal_saved_as_json_and_read_back(
    gateway: FakeGateway, gw: GatewayClient
) -> None:
    memory = Memory({("fake", EGGS.id): remembered("fake-eggs-6", quantity=2)})
    gateway.products["fake-eggs-6"]["in_stock"] = None
    proposal = await build(
        gw,
        [line(ONION, 3), line(MINCE, 250, "g"), line(BEEF_MINCE, 200, "g"), line(EGGS, 6),
         line(MILK, 2, "l"), line(FLOUR, 120, "kg"), line(UNICORN, 1),
         line(CHEDDAR, 1, checked=True), line(GARLIC, 2, have=3)],
        memory,
        slot_id="fake-2026-12-10-08",
        pack_choice=PackChoice.LEAST_LEFT_OVER,
    )
    assert proposal.unmatched and proposal.left_out  # every part is there

    saved = json.loads(json.dumps(proposal.as_dict()))  # as Home Assistant's storage keeps it
    again = Proposal.from_dict(saved)

    assert again.as_dict() == saved
    assert again.total == proposal.total
    assert again.fingerprint == proposal.fingerprint
    assert again.slot_id == "fake-2026-12-10-08"
    assert again.prepare_body("c1", "dry", 150) == proposal.prepare_body("c1", "dry", 150)
    for before, after in zip(proposal.lines, again.lines, strict=True):
        assert after.product == before.product
        assert (after.qty, after.unit_price, after.source) == (
            before.qty, before.unit_price, before.source
        )
        assert after.flags == before.flags
        assert after.pack_choice is PackChoice.LEAST_LEFT_OVER
        assert after.food_names == before.food_names
        assert after.alternatives == before.alternatives  # from the sourcing kept with it
    assert any(x.alternatives for x in again.lines)
    # What it was built from is kept, so the card's actions can change it after a restart.
    assert again.editable
    assert again.sourcing == proposal.sourcing
    assert again.decisions == proposal.decisions
    assert [(x.food, x.need, x.unit) for x in again.shopping] == [
        (x.food, x.need, x.unit) for x in proposal.shopping
    ]
    assert again.changed().fingerprint == proposal.fingerprint
    eggs = next(x for x in again.lines if x.product_uid == "fake-eggs-6")
    assert eggs.source == "memory"
    assert eggs.product.in_stock is None
    assert [(x.line.food, x.reason) for x in again.left_out] == [
        (x.line.food, x.reason) for x in proposal.left_out
    ]
    assert [(x.line.food.name, x.reason, x.message) for x in again.unmatched] == [
        ("unicorn", "nothing_found", 'Nothing found for "unicorn"')
    ]
    # A shopping line keeps its food and amounts, not the Tandoor entries behind it.
    garlic = next(x.line for x in again.left_out if x.line.food == GARLIC)
    assert (garlic.need, garlic.have, garlic.buy, garlic.unit) == (2, 3, 0, "piece")
    assert garlic.entries == ()


@pytest.mark.parametrize(
    "change",
    [
        lambda d: d.pop("total"),
        lambda d: d["lines"][0].update(source="guess"),
        lambda d: d["lines"][0].update(flags=["shiny"]),
        lambda d: d["lines"][0].update(unit_price="cheap"),
        lambda d: d["left_out"].append({"line": d["lines"][0]["lines"][0], "reason": "bored"}),
    ],
    ids=["no total", "source", "flag", "price", "reason"],
)
async def test_a_saved_proposal_that_doesnt_fit_is_refused(
    gateway: FakeGateway, gw: GatewayClient, change: Callable[[dict], object]
) -> None:
    saved = (await build(gw, [line(ONION, 3)])).as_dict()
    change(saved)

    with pytest.raises((KeyError, TypeError, ValueError, ArithmeticError)):
        Proposal.from_dict(saved)
