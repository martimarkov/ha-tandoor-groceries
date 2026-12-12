"""The basket engine on a real Sainsbury's search answer (PLAN.md 4.11, answers 32 and 35).

``fixtures/sainsburys_search_2026_12_11.json`` is the gateway's real answer to a search for
four foods at Sainsbury's on 11 December 2026: public product names and prices only.
Sainsbury's sends no ``size``, so every pack is read from the name, and its unit prices are per
"ltr", "kg" or "ea".
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from custom_components.tandoor_groceries.basket.builder import async_build_proposal
from custom_components.tandoor_groceries.basket.matching import (
    Flag,
    Need,
    PackChoice,
    choose,
    need_for,
)
from custom_components.tandoor_groceries.basket.packs import (
    Pack,
    measure_dimension,
    parse_pack,
    sold_by_weight,
)
from custom_components.tandoor_groceries.gateway.api import GatewayClient
from custom_components.tandoor_groceries.gateway.models import Product
from custom_components.tandoor_groceries.shopping.merge import ShoppingLine
from custom_components.tandoor_groceries.tandoor.models import Food

from .fake_gateway import GATEWAY_TOKEN, GATEWAY_URL, FakeGateway

FIXTURE = json.loads(
    (Path(__file__).parent / "fixtures" / "sainsburys_search_2026_12_11.json").read_text()
)
RESULTS: dict[str, list[dict[str, Any]]] = {
    r["query"]: r["candidates"] for r in FIXTURE["response"]["results"]
}
MILK = "semi skimmed milk"
ONIONS = "brown onions"
TOMATOES = "chopped tomatoes"
FLOUR = "plain flour"


def candidates(query: str) -> list[Product]:
    return [Product.from_api(c) for c in RESULTS[query]]


def pieces(amount: float) -> Need:
    return need_for(amount, "piece", is_count_unit=True)


def volume(litres: float) -> Pack:
    return Pack(1, litres * 1000, "volume")


def grams(amount: float) -> Pack:
    return Pack(1, amount, "mass")


# Every product in the answer, and the pack its name gives.
PACKS: dict[str, Pack | None] = {
    "Sainsbury's British Semi Skimmed Milk, SO Organic 2.27L (4 pint)": volume(2.27),
    "Sainsbury's British Semi Skimmed Milk 2.27L (4 pint)": volume(2.27),
    "Sainsbury's British Semi Skimmed Milk 1.13L (2 pint)": volume(1.13),
    "Cravendale Filtered Fresh Semi Skimmed Milk 2L Fresher for Longer": volume(2),
    "Sainsbury's British Semi Skimmed Milk 3.4L (6 pint)": volume(3.4),
    "Sainsbury's Brown Onions x3": Pack(3, None, "count", counted=True),
    "Sainsbury's Extra Large Brown Onions x2": Pack(2, None, "count", counted=True),
    "Sainsbury's Spring Onions Bunch 100g": grams(100),
    "Sainsbury's Onions Loose": None,  # £0.95 per kg: sold by weight
    "Sainsbury's Onions 1kg": grams(1000),
    "Sainsbury's Chopped Tomatoes Can 400g": grams(400),
    "Mutti Finely Chopped Tomatoes 400g": grams(400),
    "Sainsbury's Italian Chopped Tomatoes 4×400g": Pack(4, 400.0, "mass", counted=True),
    "Napolina Chopped Tomatoes 4x400g": Pack(4, 400.0, "mass", counted=True),
    "Napolina Chopped Tomatoes 400g": grams(400),
    "Sainsbury's Plain Flour 1.5kg": grams(1500),
    "Sainsbury's Plain Flour 500g": grams(500),
    "McDougalls 1.1kg Pre-Sifted Plain Flour": grams(1100),
    "Homepride Plain Pre Sieved Flour 1.5kg": grams(1500),
    "McDougalls 500g Pre-Sifted Plain Flour": grams(500),
}


def test_the_fixture_is_the_saved_answer() -> None:
    assert list(RESULTS) == [MILK, ONIONS, TOMATOES, FLOUR]
    products = [p for query in RESULTS for p in candidates(query)]
    assert len(products) == 20
    assert {p.name for p in products} == set(PACKS)
    assert all(p.size is None and p.in_stock is True and p.price for p in products)
    assert {p.unit_price.measure for p in products if p.unit_price} == {"ltr", "kg", "ea"}


@pytest.mark.parametrize("name", list(PACKS))
def test_every_name_parses(name: str) -> None:
    product = next(p for q in RESULTS for p in candidates(q) if p.name == name)

    assert parse_pack(product.size, product.name, product.unit_price) == PACKS[name]


def test_every_measure_is_known() -> None:
    assert measure_dimension("ltr") == "volume"
    assert measure_dimension("kg") == "mass"
    assert measure_dimension("ea") == "count"


def test_onions_loose_is_sold_by_weight() -> None:
    (loose,) = [p for p in candidates(ONIONS) if p.name == "Sainsbury's Onions Loose"]

    assert loose.unit_price is not None
    assert (loose.price, loose.unit_price.price, loose.unit_price.measure) == (
        Decimal("0.95"), Decimal("0.95"), "kg",
    )
    assert sold_by_weight(loose.name, loose.unit_price)


# -- cheapest, the default (answer 35) ----------------------------------------------------------


@pytest.mark.parametrize(
    ("query", "need", "uid", "qty", "total"),
    [
        pytest.param(FLOUR, need_for(1, "kg"), "3629", 1, "0.70", id="1 kg plain flour"),
        pytest.param(MILK, need_for(2, "l"), "357937", 1, "1.75", id="2 l semi-skimmed milk"),
        pytest.param(TOMATOES, need_for(2, "tins"), "6365335", 2, "0.90",
                     id="2 tins of chopped tomatoes"),
        pytest.param(ONIONS, pieces(3), "131544", 1, "1.10", id="3 brown onions"),
    ],
)
def test_cheapest(query: str, need: Need, uid: str, qty: int, total: str) -> None:
    chosen, alternatives = choose(query, need, candidates(query))

    assert chosen is not None
    assert (chosen.product.product_uid, chosen.qty, chosen.line_total) == (
        uid, qty, Decimal(total),
    )
    assert chosen.flags == {Flag.NEW}
    assert len(alternatives) == 4


def test_cheapest_flour_in_full() -> None:
    _, alternatives = choose(FLOUR, need_for(1, "kg"), candidates(FLOUR))

    # Then by line total: 2 x 500 g (£0.90), Homepride (£1.50), McDougalls 1.1 kg (£1.65),
    # 2 x McDougalls 500 g (£2.70).
    assert [(m.product.product_uid, m.qty, m.line_total) for m in alternatives] == [
        ("88862", 2, Decimal("0.90")),
        ("8187600", 1, Decimal("1.50")),
        ("7935697", 1, Decimal("1.65")),
        ("2045528", 2, Decimal("2.70")),
    ]


@pytest.mark.parametrize("choice", list(PackChoice))
@pytest.mark.parametrize("query", ["onion", ONIONS])
def test_onions_loose_is_never_chosen_for_a_count(choice: PackChoice, query: str) -> None:
    chosen, alternatives = choose(query, pieces(3), candidates(ONIONS), pack_choice=choice)

    assert chosen is not None
    assert chosen.product.product_uid == "131544"
    loose = next(m for m in alternatives if m.product.name == "Sainsbury's Onions Loose")
    assert loose.flags == {Flag.CHECK_QUANTITY, Flag.SOLD_BY_WEIGHT}
    assert (loose.pack, loose.qty) == (None, 1)
    # Every product that can be counted in onions comes before it.
    countable = [m for m in alternatives if m.leftover is not None]
    assert alternatives.index(loose) > max(alternatives.index(m) for m in countable)


# -- least left over keeps the old answers ------------------------------------------------------


@pytest.mark.parametrize(
    ("query", "need", "uid", "qty", "total"),
    [
        pytest.param(FLOUR, need_for(1, "kg"), "88862", 2, "0.90", id="2 x 500 g flour"),
        pytest.param(MILK, need_for(2, "l"), "3216620", 1, "2.65", id="the Cravendale 2 L"),
        pytest.param(TOMATOES, need_for(2, "tins"), "6365335", 2, "0.90", id="2 single tins"),
        pytest.param(ONIONS, pieces(3), "131544", 1, "1.10", id="the 3 onions"),
    ],
)
def test_least_left_over(query: str, need: Need, uid: str, qty: int, total: str) -> None:
    chosen, _ = choose(query, need, candidates(query), pack_choice=PackChoice.LEAST_LEFT_OVER)

    assert chosen is not None
    assert (chosen.product.product_uid, chosen.qty, chosen.line_total) == (
        uid, qty, Decimal(total),
    )


# -- the whole basket, through the builder ------------------------------------------------------


class SainsburysGateway(FakeGateway):
    """The fake gateway answering searches with the saved Sainsbury's answer."""

    def search(self, query: str, limit: int) -> list[dict[str, Any]]:
        return RESULTS.get(query, [])[:limit]


class Memory:
    def __init__(self, pack_choices: dict[int, PackChoice] | None = None) -> None:
        self.pack_choices = pack_choices or {}

    def get(self, retailer: str, food_id: int) -> None:
        return None

    def pack_choice(self, food_id: int) -> PackChoice | None:
        return self.pack_choices.get(food_id)

    def search_words(self, food_id: int) -> None:
        return None


def line(food: Food, need: float, unit: str | None = None) -> ShoppingLine:
    return ShoppingLine(
        food=food, unit=unit or "piece", is_count_unit=unit is None, checked=False, need=need,
        have=0.0, buy=need, check_units=False, entries=(),
    )


@pytest.fixture
async def gw(aioclient_mock: AiohttpClientMocker) -> AsyncIterator[GatewayClient]:
    SainsburysGateway().register(aioclient_mock)
    session = aioclient_mock.create_session(asyncio.get_running_loop())
    try:
        yield GatewayClient(session, GATEWAY_URL, GATEWAY_TOKEN)
    finally:
        await session.close()


async def test_the_basket_at_sainsburys(gw: GatewayClient) -> None:
    flour = Food(id=40, name=FLOUR)
    milk = Food(id=80, name=MILK)
    lines = [
        line(Food(id=8, name=ONIONS), 3),
        line(flour, 1, "kg"),
        line(Food(id=30, name=TOMATOES), 2, "tins"),
        line(milk, 2, "l"),
    ]

    cheapest = await async_build_proposal(gw, Memory(), "sainsburys", lines)
    assert [(x.product_uid, x.qty) for x in cheapest.lines] == [
        ("131544", 1), ("3629", 1), ("6365335", 2), ("357937", 1),
    ]
    assert cheapest.total == Decimal("4.45")

    # Fresh milk and flour set to "least left over" for themselves.
    memory = Memory({milk.id: PackChoice.LEAST_LEFT_OVER, flour.id: PackChoice.LEAST_LEFT_OVER})
    own = await async_build_proposal(gw, memory, "sainsburys", lines)
    assert [(x.product_uid, x.qty) for x in own.lines] == [
        ("131544", 1), ("88862", 2), ("6365335", 2), ("3216620", 1),
    ]
    assert own.total == Decimal("5.55")
