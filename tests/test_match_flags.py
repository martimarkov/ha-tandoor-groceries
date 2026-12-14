"""The flags for a product that looks wrong and for a product two foods share (PLAN.md 4.22).

Most of these put a basket together from what searches found (``assemble``, which asks nobody),
with the foods and products of the first real dry build at Sainsbury's.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Iterable
from decimal import Decimal

import pytest
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from custom_components.tandoor_groceries.basket.builder import (
    CONFIRM_FLAGS,
    REVIEW_FLAGS,
    Decisions,
    Doubt,
    Proposal,
    ProposalLine,
    Sourcing,
    assemble,
    async_build_proposal,
    async_source,
)
from custom_components.tandoor_groceries.basket.matching import Flag
from custom_components.tandoor_groceries.basket.memory import RememberedProduct
from custom_components.tandoor_groceries.const import DEFAULT_SKIP_FOODS
from custom_components.tandoor_groceries.gateway.api import GatewayClient
from custom_components.tandoor_groceries.gateway.models import Product
from custom_components.tandoor_groceries.shopping.merge import ShoppingLine
from custom_components.tandoor_groceries.tandoor.models import Food

from .fake_gateway import GATEWAY_TOKEN, GATEWAY_URL, FakeGateway, product as fake_product
from .test_builder import Memory, line

SHOP = "sainsburys"

CREME_FRAICHE = Food(id=1, name="Creme Fraiche")
GARLIC_CLOVE = Food(id=2, name="Garlic Clove")
DILL = Food(id=3, name="(es) Dill")
STOCK_PASTE = Food(id=4, name="Vegetable Stock Paste")
SAMBAL = Food(id=5, name="Sambal Paste")
TOMATO_PUREE = Food(id=6, name="Tomato Puree")
WILD_ROCKET = Food(id=7, name="Wild Rocket")
ONION = Food(id=8, name="Onion")
BABY_LEAF = Food(id=9, name="Baby Leaf Mix")
WATER_FOR_THE_RICE = Food(id=10, name="Water for the Rice")


def prod(uid: str, name: str, price: str = "1.50") -> Product:
    return Product(uid, name, Decimal(price), in_stock=True)


RISOTTO = prod("risotto", "Sainsbury's 600g Mushroom & Crème Fraiche Risotto, Taste the Difference")
GRANULES = prod("granules", "Sainsbury's Garlic Granules 58g")
GHERKINS = prod("gherkins", "Mrs Elswood Dill Speared Gherkins 670g (360g*)")
CUBES = prod("cubes", "Sainsbury's Vegetable Stock Cubes 10 x 10g")
PUREE = prod("puree", "Sainsbury's Tomato Puree, Double Concentrate 200g")
ROCKET = prod("rocket", "Sainsbury's Wild Rocket 120g")
ONIONS = prod("onions", "Sainsbury's Onions 1kg")
SPINACH = prod("spinach", "Sainsbury's Baby Leaf Spinach 120g")
HAIR_MASK = prod(
    "mask", "Garnier Ultimate Blends Rice Water Infusion & Starch Hair Remedy Mask For Long Hair 380ml"
)


def found(food: Food, *candidates: Product, **kwargs: object) -> Sourcing:
    """What a search for the food found."""
    return Sourcing(food.id, food.name, candidates=candidates, **kwargs)  # type: ignore[arg-type]


def used(food: Food, chosen: Product, *, confirmed: bool = False) -> Sourcing:
    """The food's product used as is: remembered (confirmed or not), or chosen on the card."""
    return Sourcing(food.id, food.name, product=chosen, confirmed=confirmed)


def basket(
    shopping: Iterable[ShoppingLine],
    sourcing: Iterable[Sourcing],
    decisions: Decisions | None = None,
    skip: Iterable[str] = (),
) -> Proposal:
    return assemble(
        SHOP,
        None,
        shopping,
        {each.food_id: each for each in sourcing},
        decisions or Decisions(),
        skip=skip,
    )


def want(food: Food, **kwargs: object) -> ShoppingLine:
    """A shopping line typed with no amount: one pack, with nothing to count against."""
    return line(food, 0, **kwargs)  # type: ignore[arg-type]


def only(proposal: Proposal) -> ProposalLine:
    (one,) = proposal.lines
    return one


# -- a product that looks wrong -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("food", "chosen", "reason"),
    [
        (CREME_FRAICHE, RISOTTO, "ready_meal"),
        (GARLIC_CLOVE, GRANULES, "different_form"),
        (DILL, GHERKINS, "different_form"),
        (STOCK_PASTE, CUBES, "different_form"),
        (WATER_FOR_THE_RICE, HAIR_MASK, "not_food"),
        (SAMBAL, PUREE, "no_common_word"),
    ],
)
def test_a_product_that_looks_wrong_is_flagged_and_needs_a_look(
    food: Food, chosen: Product, reason: str
) -> None:
    proposal = basket([want(food)], [found(food, chosen)])

    wrong = only(proposal)
    assert wrong.flags == {Flag.NEW, Flag.UNLIKELY_MATCH}
    assert wrong.doubts == (Doubt(food.id, food.name, reason),)  # type: ignore[arg-type]
    assert wrong.needs_review
    assert (proposal.to_check, proposal.needs_review) == (1, True)


@pytest.mark.parametrize(
    ("food", "chosen"),
    [
        (WILD_ROCKET, ROCKET),
        (ONION, ONIONS),
        (BABY_LEAF, SPINACH),  # close enough
    ],
)
def test_a_product_that_looks_right_is_only_new(food: Food, chosen: Product) -> None:
    proposal = basket([want(food)], [found(food, chosen)])

    right = only(proposal)
    assert (right.flags, right.doubts) == (frozenset({Flag.NEW}), ())
    assert (proposal.to_check, proposal.needs_review) == (0, False)


def test_every_line_of_a_basket_is_judged_alone() -> None:
    foods = [CREME_FRAICHE, WILD_ROCKET, GARLIC_CLOVE, ONION]
    chosen = [RISOTTO, ROCKET, GRANULES, ONIONS]

    proposal = basket([want(f) for f in foods], [found(f, p) for f, p in zip(foods, chosen)])

    assert [(x.food_names, Flag.UNLIKELY_MATCH in x.flags) for x in proposal.lines] == [
        (("Creme Fraiche",), True), (("Wild Rocket",), False),
        (("Garlic Clove",), True), (("Onion",), False),
    ]
    assert proposal.to_check == 2


def test_the_better_product_among_the_candidates_is_judged_not_the_first_one() -> None:
    # The search lists the risotto first; the one that fits the food's words is chosen, so it is fine.
    plain = prod("plain", "Sainsbury's Creme Fraiche 300ml", "1.00")

    proposal = basket([want(CREME_FRAICHE)], [found(CREME_FRAICHE, RISOTTO, plain)])

    assert only(proposal).product_uid == "plain"
    assert only(proposal).flags == {Flag.NEW}


def test_quantities_and_the_other_flags_are_kept_beside_it() -> None:
    cup = line(GARLIC_CLOVE, 1, "cup")  # a cup can't be counted against a jar

    wrong = only(basket([cup], [found(GARLIC_CLOVE, GRANULES)]))

    assert wrong.flags == {Flag.NEW, Flag.CHECK_QUANTITY, Flag.UNLIKELY_MATCH}


# -- not when the user decided -----------------------------------------------------------------


@pytest.mark.parametrize("confirmed", [False, True])
def test_a_remembered_product_is_not_doubted(confirmed: bool) -> None:
    proposal = basket([want(GARLIC_CLOVE)], [used(GARLIC_CLOVE, GRANULES, confirmed=confirmed)])

    assert (only(proposal).flags, only(proposal).doubts) == (frozenset(), ())
    assert only(proposal).source == "memory"


def test_a_food_with_its_own_search_words_is_not_doubted() -> None:
    proposal = basket(
        [want(GARLIC_CLOVE)], [found(GARLIC_CLOVE, GRANULES, own_words=True)]
    )

    assert (only(proposal).flags, only(proposal).doubts) == (frozenset({Flag.NEW}), ())


def test_a_line_confirmed_on_the_card_is_not_doubted() -> None:
    wrong = basket([want(CREME_FRAICHE)], [found(CREME_FRAICHE, RISOTTO)])
    assert only(wrong).flags == {Flag.NEW, Flag.UNLIKELY_MATCH}

    # In this basket only (the card's decision), and in the way ``confirm_line`` makes it.
    by_decision = wrong.changed(decisions=Decisions(confirmed={CREME_FRAICHE.id: RISOTTO.product_uid}))
    by_action = wrong.changed(
        sourcing={CREME_FRAICHE.id: wrong.sourcing[CREME_FRAICHE.id].using(RISOTTO)},
        decisions=Decisions(confirmed={CREME_FRAICHE.id: RISOTTO.product_uid}),
    )

    for confirmed in (by_decision, by_action):
        assert (only(confirmed).flags, only(confirmed).doubts) == (frozenset(), ())
        assert not confirmed.needs_review
        assert confirmed.fingerprint == wrong.fingerprint  # the same product, packs and price


def test_another_product_chosen_on_the_card_is_not_doubted() -> None:
    plain = prod("plain", "Sainsbury's Creme Fraiche 300ml", "1.80")
    other = prod("other", "Sainsbury's Sour Cream Pot 300ml", "1.20")
    wrong = basket([want(CREME_FRAICHE)], [found(CREME_FRAICHE, RISOTTO, plain, other)])

    chosen = wrong.changed(
        sourcing={CREME_FRAICHE.id: wrong.sourcing[CREME_FRAICHE.id].using(other)}
    )

    assert only(chosen).product_uid == "other"  # nothing in common with "creme fraiche", but chosen
    assert (only(chosen).flags, only(chosen).doubts) == (frozenset(), ())


def test_the_quantity_set_on_the_card_doesnt_settle_a_doubt() -> None:
    wrong = basket([want(CREME_FRAICHE)], [found(CREME_FRAICHE, RISOTTO)])
    packs = wrong.changed(decisions=Decisions(quantities={only(wrong).key: 2}))

    assert Flag.UNLIKELY_MATCH in only(packs).flags
    assert packs.needs_review


# -- a product two foods share --------------------------------------------------------------------


def test_two_foods_on_one_product_are_flagged_and_each_is_checked_against_it() -> None:
    sambal, puree = want(SAMBAL), want(TOMATO_PUREE)

    proposal = basket([sambal, puree], [found(SAMBAL, PUREE), found(TOMATO_PUREE, PUREE)])

    shared = only(proposal)
    assert shared.food_names == ("Sambal Paste", "Tomato Puree")
    assert shared.flags == {Flag.NEW, Flag.SHARED_PRODUCT, Flag.UNLIKELY_MATCH}
    # Only the food the product doesn't look like is doubted.
    assert shared.doubts == (Doubt(SAMBAL.id, "Sambal Paste", "no_common_word"),)
    assert (proposal.to_check, proposal.needs_review) == (1, True)


def test_two_foods_that_both_fit_one_product_are_shared_but_not_doubted() -> None:
    red = Food(id=21, name="Red Onion")
    plain = prod("onions", "Sainsbury's Red Onions 3 Pack")

    proposal = basket([want(ONION), want(red)], [found(ONION, plain), found(red, plain)])

    shared = only(proposal)
    assert shared.food_ids == (ONION.id, red.id)
    assert shared.flags == {Flag.NEW, Flag.SHARED_PRODUCT}
    assert shared.doubts == ()
    assert proposal.needs_review


def test_each_food_of_a_line_of_three_is_checked() -> None:
    sauce = Food(id=22, name="Chilli Sauce")
    foods = [SAMBAL, TOMATO_PUREE, sauce]

    shared = only(basket([want(f) for f in foods], [found(f, PUREE) for f in foods]))

    assert shared.food_names == ("Sambal Paste", "Tomato Puree", "Chilli Sauce")
    assert [(d.food, d.reason) for d in shared.doubts] == [
        ("Sambal Paste", "no_common_word"), ("Chilli Sauce", "no_common_word"),
    ]


def test_one_food_with_two_lines_is_not_a_shared_product() -> None:
    proposal = basket([want(ONION), line(ONION, 300, "g")], [found(ONION, ONIONS)])

    assert Flag.SHARED_PRODUCT not in only(proposal).flags


def test_confirming_a_shared_line_confirms_each_food_and_settles_everything() -> None:
    proposal = basket(
        [want(SAMBAL), want(TOMATO_PUREE)], [found(SAMBAL, PUREE), found(TOMATO_PUREE, PUREE)]
    )
    both = {SAMBAL.id: PUREE.product_uid, TOMATO_PUREE.id: PUREE.product_uid}

    confirmed = proposal.changed(
        sourcing={f: proposal.sourcing[f].using(PUREE) for f in both},
        decisions=Decisions(confirmed=both),
    )

    assert (only(confirmed).flags, only(confirmed).doubts) == (frozenset(), ())
    assert confirmed.is_confirmed(only(confirmed))
    assert not confirmed.needs_review


def test_a_shared_product_confirmed_for_every_food_in_the_memory_is_not_flagged_again() -> None:
    # The next build: both foods now have this product remembered, confirmed.
    proposal = basket(
        [want(SAMBAL), want(TOMATO_PUREE)],
        [used(SAMBAL, PUREE, confirmed=True), used(TOMATO_PUREE, PUREE, confirmed=True)],
    )

    shared = only(proposal)
    assert shared.food_names == ("Sambal Paste", "Tomato Puree")
    assert (shared.flags, shared.doubts) == (frozenset(), ())
    assert not proposal.needs_review


def test_a_shared_product_with_one_food_not_confirmed_is_still_flagged() -> None:
    proposal = basket(
        [want(SAMBAL), want(TOMATO_PUREE)],
        [used(SAMBAL, PUREE), used(TOMATO_PUREE, PUREE, confirmed=True)],
    )

    assert only(proposal).flags == {Flag.SHARED_PRODUCT}
    assert only(proposal).doubts == ()  # a remembered product isn't doubted


def test_a_shared_line_of_a_remembered_and_a_searched_food_checks_only_the_searched_one() -> None:
    proposal = basket(
        [want(SAMBAL), want(TOMATO_PUREE)],
        [used(SAMBAL, PUREE, confirmed=True), found(TOMATO_PUREE, PUREE)],
    )

    assert only(proposal).flags == {Flag.NEW, Flag.SHARED_PRODUCT}
    assert only(proposal).doubts == ()  # tomato puree fits; the sambal's choice was its own


def test_another_product_for_the_food_that_didnt_fit_ends_the_sharing() -> None:
    sambal_jar = prod("sambal", "Sainsbury's Sambal Oelek Paste 200g", "2.10")
    proposal = basket(
        [want(SAMBAL), want(TOMATO_PUREE)],
        [found(SAMBAL, PUREE, sambal_jar), found(TOMATO_PUREE, PUREE)],
    )
    # The search picks by words, so sambal already prefers its own jar: share it by force.
    assert [x.product_uid for x in proposal.lines] == ["sambal", "puree"]
    forced = proposal.changed(sourcing={**proposal.sourcing, SAMBAL.id: used(SAMBAL, PUREE)})
    assert only(forced).flags == {Flag.NEW, Flag.SHARED_PRODUCT}

    apart = forced.changed(sourcing={**forced.sourcing, SAMBAL.id: used(SAMBAL, sambal_jar)})

    assert [(x.food_names, x.flags) for x in apart.lines] == [
        (("Sambal Paste",), frozenset()), (("Tomato Puree",), frozenset({Flag.NEW})),
    ]
    assert not apart.needs_review


def test_the_new_flags_are_for_review_and_settled_by_confirming() -> None:
    assert {Flag.UNLIKELY_MATCH, Flag.SHARED_PRODUCT} <= REVIEW_FLAGS
    assert {Flag.UNLIKELY_MATCH, Flag.SHARED_PRODUCT} <= CONFIRM_FLAGS
    assert Flag.NEW not in REVIEW_FLAGS  # approving still confirms new products


def test_a_left_out_or_skipped_food_is_never_judged() -> None:
    proposal = basket(
        [want(WATER_FOR_THE_RICE), want(CREME_FRAICHE, checked=True)],
        [found(CREME_FRAICHE, RISOTTO)],
        skip=DEFAULT_SKIP_FOODS,
    )

    assert proposal.lines == ()
    assert [x.reason for x in proposal.left_out] == ["skipped", "ticked"]
    assert proposal.to_check == 0


# -- kept with the basket ---------------------------------------------------------------------------


def test_the_flags_and_the_reasons_are_saved_and_read_back() -> None:
    proposal = basket(
        [want(SAMBAL), want(TOMATO_PUREE), want(CREME_FRAICHE)],
        [found(SAMBAL, PUREE), found(TOMATO_PUREE, PUREE), found(CREME_FRAICHE, RISOTTO)],
    )

    saved = json.loads(json.dumps(proposal.as_dict()))
    loaded = Proposal.from_dict(saved)

    assert saved["lines"][0]["doubts"] == [
        {"food_id": SAMBAL.id, "food": "Sambal Paste", "reason": "no_common_word"}
    ]
    assert saved["lines"][0]["flags"] == ["new", "shared_product", "unlikely_match"]
    assert loaded.lines == proposal.lines
    assert loaded.as_dict() == saved
    assert loaded.to_check == 2
    # Changing it again reaches the same answer: the sourcing, with what steered it, was kept.
    assert loaded.changed().lines == proposal.lines


def test_a_line_saved_before_doubts_reads_without_any() -> None:
    saved = basket([want(ONION)], [found(ONION, ONIONS)]).as_dict()
    for each in saved["lines"]:
        del each["doubts"]
    for each in saved["sourcing"]:
        del each["own_words"]

    old = Proposal.from_dict(saved)

    assert only(old).doubts == ()
    assert old.sourcing[ONION.id].own_words is False


def test_a_doubt_with_a_reason_nobody_knows_is_refused() -> None:
    saved = basket([want(CREME_FRAICHE)], [found(CREME_FRAICHE, RISOTTO)]).as_dict()
    saved["lines"][0]["doubts"][0]["reason"] = "looks_odd"

    with pytest.raises(ValueError, match="looks_odd"):
        Proposal.from_dict(saved)


def test_what_steered_a_search_is_saved() -> None:
    steered = found(GARLIC_CLOVE, GRANULES, own_words=True)

    assert Sourcing.from_dict(json.loads(json.dumps(steered.as_dict()))) == steered
    assert Sourcing.from_dict(steered.as_dict()).own_words is True


# -- what steers a search (the sourcing of a build) -----------------------------------------------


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


async def test_a_search_by_the_foods_own_words_is_marked_as_steered(
    gateway: FakeGateway, gw: GatewayClient
) -> None:
    memory = Memory(words={ONION.id: "brown onion"})

    sourced = await async_source(gw, memory, "fake", [ONION, GARLIC_CLOVE])

    assert sourced[ONION.id].query == "brown onion"
    assert sourced[ONION.id].own_words is True
    assert sourced[GARLIC_CLOVE.id].own_words is False


async def test_a_search_by_a_remembered_hint_is_marked_as_steered(
    gateway: FakeGateway, gw: GatewayClient
) -> None:
    # The remembered product is out of stock, so the food is searched for by its hint.
    gateway.products["fake-onions-3"]["in_stock"] = False
    onions = Product.from_api(gateway.products["fake-onions-3"])
    record = RememberedProduct.from_product(onions, hint="loose onion")
    memory = Memory({("fake", ONION.id): record})

    sourced = await async_source(gw, memory, "fake", [ONION])

    assert (sourced[ONION.id].query, sourced[ONION.id].usual_unavailable) == ("loose onion", True)
    assert sourced[ONION.id].own_words is True


async def test_a_build_flags_the_search_hit_and_leaves_a_remembered_choice_alone(
    gateway: FakeGateway, gw: GatewayClient
) -> None:
    gateway.products["fake-garlic-granules"] = fake_product(
        "fake-garlic-granules", "Fake Garlic Granules 58g", 1.10, "58g", "kg", 18.9
    )
    gateway.products["fake-garlic-4"]["in_stock"] = False
    clove = Food(id=61, name="garlic granules")
    cloves = Food(id=62, name="garlic")

    # Granules are what "garlic" finds once the 4 pack is out of stock: the shop's only garlic.
    built = await async_build_proposal(gw, Memory(), "fake", [want(cloves)])
    assert only(built).product_uid == "fake-garlic-granules"
    assert only(built).flags == {Flag.NEW, Flag.UNLIKELY_MATCH}
    assert only(built).doubts == (Doubt(62, "garlic", "different_form"),)

    # The user's own words or a remembered choice, and the same product is left alone.
    steered = await async_build_proposal(gw, Memory(words={62: "garlic"}), "fake", [want(cloves)])
    assert only(steered).flags == {Flag.NEW}
    granules = Product.from_api(gateway.products["fake-garlic-granules"])
    kept = Memory({("fake", 62): RememberedProduct.from_product(granules, confirmed=False)})
    remembered_choice = await async_build_proposal(gw, kept, "fake", [want(cloves)])
    assert only(remembered_choice).flags == frozenset()
    # And a food that asks for granules gets them without a word.
    wanted = await async_build_proposal(gw, Memory(), "fake", [want(clove)])
    assert only(wanted).flags == {Flag.NEW}
