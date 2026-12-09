"""Choosing a product and counting packs (PLAN.md 5.2 and 5.3), on the fake shop's catalogue."""

from __future__ import annotations

from decimal import Decimal

import pytest

from custom_components.tandoor_groceries.basket.matching import (
    Flag,
    Need,
    choose,
    match,
    need_for,
    overlap,
    pack_count,
    rank,
    words,
)
from custom_components.tandoor_groceries.basket.packs import Pack
from custom_components.tandoor_groceries.gateway.models import Product

from .fake_gateway import CATALOGUE, FakeGateway

PRODUCTS = {p["product_uid"]: Product.from_api(p) for p in CATALOGUE}


def search(query: str) -> list[Product]:
    """What the fake shop's search returns for ``query`` (5 candidates)."""
    return [Product.from_api(p) for p in FakeGateway().search(query, 5)]


def pieces(amount: float) -> Need:
    return need_for(amount, "piece", is_count_unit=True)


# -- the plan's cases -------------------------------------------------------------------------


def test_3_onions_are_3_loose_onions() -> None:
    chosen, alternatives = choose("onion", pieces(3), search("onion"))

    assert chosen is not None
    assert chosen.product.product_uid == "fake-onion-loose"
    assert chosen.qty == 3
    assert chosen.flags == {Flag.NEW}
    assert chosen.line_total == Decimal("0.54")
    # Then by price per onion; the 1 kg bag can't be counted in onions, so it comes last.
    assert [m.product.product_uid for m in alternatives] == [
        "fake-onions-3", "fake-red-onions-3", "fake-onions-1kg",
    ]
    assert alternatives[-1].flags == {Flag.CHECK_QUANTITY}


def test_1_kg_mince_is_2_x_500_g() -> None:
    chosen, alternatives = choose("mince", need_for(1, "kg"), search("mince"))

    assert chosen is not None
    assert (chosen.product.product_uid, chosen.qty) == ("fake-mince-500g", 2)
    assert chosen.leftover == 0
    assert chosen.line_total == Decimal("7.98")
    # 2 x 750 g would leave 500 g over and cost £11.00.
    other = alternatives[0]
    assert (other.product.product_uid, other.qty, other.leftover) == ("fake-mince-750g", 2, 500)
    assert other.line_total == Decimal("11.00")


def test_2_tins_of_tomatoes_are_1_four_pack() -> None:
    four_pack = match(PRODUCTS["fake-tomatoes-4x400g"], need_for(2, "tin"), "tomatoes")

    assert four_pack.qty == 1
    assert four_pack.leftover == 2
    assert not four_pack.flags


def test_tins_choose_by_leftover_then_price_per_tin() -> None:
    # 2 tins: two single tins (£1.10, none left over) beat the 4-pack (£1.90, 2 left over).
    chosen, _ = choose("chopped tomatoes", need_for(2, "tin"), search("chopped tomatoes"))
    assert chosen is not None
    assert (chosen.product.product_uid, chosen.qty) == ("fake-tomatoes-400g", 2)

    # 4 tins: neither leaves any over, and the 4-pack is cheaper per tin.
    chosen, _ = choose("chopped tomatoes", need_for(4, "tins"), search("chopped tomatoes"))
    assert chosen is not None
    assert (chosen.product.product_uid, chosen.qty) == ("fake-tomatoes-4x400g", 1)


def test_6_garlic_cloves_are_1_pack_to_check() -> None:
    chosen, _ = choose("garlic", need_for(6, "clove"), search("garlic"))

    assert chosen is not None
    assert (chosen.product.product_uid, chosen.qty) == ("fake-garlic-4", 1)
    assert chosen.flags == {Flag.NEW, Flag.CHECK_QUANTITY}
    assert chosen.leftover is None


def test_2_chicken_breasts_are_1_two_pack() -> None:
    chosen, _ = choose("chicken breast", pieces(2), search("chicken breast"))

    assert chosen is not None
    assert (chosen.product.product_uid, chosen.qty) == ("fake-chicken-breast-2", 1)
    assert chosen.pack == Pack(2, 150.0, "mass", counted=True)
    assert Flag.CHECK_QUANTITY not in chosen.flags


def test_mature_cheddar_out_of_stock_gives_mild() -> None:
    candidates = search("cheddar")
    assert [p.product_uid for p in candidates] == ["fake-cheddar-400g", "fake-mild-cheddar-400g"]
    assert candidates[0].in_stock is False

    chosen, alternatives = choose("mature cheddar", need_for(400, "g"), candidates)

    assert chosen is not None
    assert chosen.product.product_uid == "fake-mild-cheddar-400g"
    assert chosen.score == 0.5
    assert alternatives == ()


def test_olive_oil_with_unknown_stock_is_kept() -> None:
    candidates = search("olive oil")
    assert candidates[1].in_stock is None

    # 1 litre: both leave nothing over; the 1 L bottle is cheaper per litre.
    chosen, alternatives = choose("olive oil", need_for(1, "l"), candidates)
    assert chosen is not None
    assert (chosen.product.product_uid, chosen.qty) == ("fake-olive-oil-1l", 1)
    assert chosen.flags == {Flag.NEW, Flag.STOCK_UNKNOWN}
    assert [(m.product.product_uid, m.qty) for m in alternatives] == [("fake-olive-oil-500ml", 2)]

    # 500 ml: the 500 ml bottle leaves nothing over.
    chosen, alternatives = choose("olive oil", need_for(500, "ml"), candidates)
    assert chosen is not None
    assert chosen.product.product_uid == "fake-olive-oil-500ml"
    assert alternatives[0].product.product_uid == "fake-olive-oil-1l"


def test_an_amount_of_0_is_1_pack() -> None:
    chosen, _ = choose("milk", pieces(0), search("milk"))

    assert chosen is not None
    # Cheapest per litre: the 4 pints.
    assert (chosen.product.product_uid, chosen.qty) == ("fake-milk-4pt", 1)
    assert chosen.flags == {Flag.NEW}


def test_near_equal_leftovers_go_by_price_per_unit() -> None:
    # 2 litres: the 4 pints leave 272 ml over; two "1.13L" whole milks would leave 260 ml.
    # That 12 ml is label noise, so the cheapest per litre wins.
    chosen, alternatives = choose("milk", need_for(2, "l"), search("milk"))

    assert chosen is not None
    assert (chosen.product.product_uid, chosen.qty) == ("fake-milk-4pt", 1)
    assert [(m.product.product_uid, m.qty) for m in alternatives] == [
        ("fake-milk-2pt", 2), ("fake-whole-milk-2pt", 2), ("fake-milk-1pt", 4),
    ]


def test_more_than_6_packs_is_flagged() -> None:
    chosen, _ = choose("butter", need_for(2, "kg"), search("butter"))

    assert chosen is not None
    assert chosen.qty == 8
    assert chosen.flags == {Flag.NEW, Flag.MANY_PACKS}


# -- pack counts -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("need", "pack", "qty", "leftover", "flags"),
    [
        (need_for(1.5, "kg"), Pack(1, 1500.0, "mass"), 1, 0, set()),
        (need_for(2, "kg"), Pack(1, 1500.0, "mass"), 2, 1000, set()),
        (need_for(1, "l"), Pack(1, 568.0, "volume"), 2, 136, set()),
        (need_for(2, "litre"), Pack(1, 2272.0, "volume"), 1, 272, set()),
        (need_for(500, "ml"), Pack(1, 500.0, "mass"), 1, None, {Flag.CHECK_QUANTITY}),
        (need_for(500, "g"), Pack(6, None, "count", counted=True), 1, None,
         {Flag.CHECK_QUANTITY}),
        (pieces(7), Pack(6, None, "count", counted=True), 2, 5, set()),
        (pieces(1.5), Pack(1, None, "count", counted=True), 2, 0.5, set()),
        (pieces(2), Pack(1, 500.0, "mass"), 1, None, {Flag.CHECK_QUANTITY}),
        (need_for(2, "tin"), Pack(1, 400.0, "mass"), 2, 0, set()),
        (need_for(3, "jar"), Pack(4, 400.0, "mass", counted=True), 1, 1, set()),
        (need_for(2, "cup"), Pack(1, 500.0, "mass"), 1, None, {Flag.CHECK_QUANTITY}),
        (need_for(3, "piece"), None, 1, None, {Flag.CHECK_QUANTITY}),
        (need_for(0, "g"), Pack(1, 500.0, "mass"), 1, 0, set()),
        (need_for(0, "clove"), None, 1, 0, set()),
        (need_for(100, "kg"), Pack(1, 1000.0, "mass"), 99, 0, {Flag.CHECK_QUANTITY,
                                                              Flag.MANY_PACKS}),
    ],
)
def test_pack_count(
    need: Need, pack: Pack | None, qty: int, leftover: float | None, flags: set[Flag]
) -> None:
    count = pack_count(need, pack)

    assert count.qty == qty
    if leftover is None:
        assert count.leftover is None
    else:
        assert count.leftover == pytest.approx(leftover)
    assert count.flags == flags


def test_needs() -> None:
    assert need_for(3, "piece", is_count_unit=True) == Need(3, "pieces", "piece")
    assert need_for(3, None) == Need(3, "pieces", "piece")
    assert need_for(1.5, "kg") == Need(1500, "mass", "kg")
    assert need_for(2, "L") == Need(2000, "volume", "L")
    assert need_for(2, "tins") == Need(2, "items", "tins")
    assert need_for(6, "clove") == Need(6, "other", "clove")
    assert need_for(-1, "g") == Need(0, "mass", "g")


def test_a_fixed_quantity_wins_over_the_count() -> None:
    m = match(PRODUCTS["fake-onions-1kg"], pieces(3), "onion", quantity=2)

    assert m.qty == 2
    assert m.flags == frozenset()


# -- ranking -----------------------------------------------------------------------------------


def test_word_overlap_comes_first() -> None:
    ranked = rank("red onion", pieces(3), search("onion"))

    assert ranked[0].product.product_uid == "fake-red-onions-3"
    assert ranked[0].score == 1.0
    assert ranked[1].score == 0.5


def test_no_price_and_out_of_stock_are_dropped() -> None:
    unpriced = Product("fake-x", "Fake Onion Loose", None, unit_price=None)
    gone = Product("fake-y", "Fake Onion Loose", Decimal("0.10"), in_stock=False)
    kept = Product("fake-z", "Fake Onion Loose", Decimal("0.20"), in_stock=None)

    assert [m.product.product_uid for m in rank("onion", pieces(1), [unpriced, gone, kept])] == [
        "fake-z"
    ]
    assert choose("onion", pieces(1), [unpriced, gone]) == (None, ())


def test_ties_keep_the_shops_order() -> None:
    a = Product("fake-a", "Fake Thing 500g", Decimal("1.00"))
    b = Product("fake-b", "Fake Thing 500g", Decimal("1.00"))

    assert [m.product.product_uid for m in rank("thing", need_for(1, "kg"), [a, b])] == [
        "fake-a", "fake-b",
    ]


def test_words_and_overlap() -> None:
    assert words("Chopped Tomatoes, onions & berries in a glass") == {
        "chopped", "tomato", "onion", "berry", "glass",
    }
    assert overlap("tomato", "Fake Chopped Tomatoes 400g") == 1.0
    assert overlap("loose brown onions", "Fake Brown Onion Loose") == 1.0
    assert overlap("", "anything") == 0.0
