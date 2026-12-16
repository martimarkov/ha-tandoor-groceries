"""What the AI check asks about a basket: which foods, which recipes, which other products.

The foods and products are those of the first real dry build at Sainsbury's (PLAN.md 4.22), put
together with ``assemble`` as in test_match_flags.py, from entries that came from recipes.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal

from custom_components.tandoor_groceries.basket.ai_check import AskLine, Candidate
from custom_components.tandoor_groceries.basket.builder import Decisions, Proposal, Sourcing, assemble
from custom_components.tandoor_groceries.gateway.models import Product
from custom_components.tandoor_groceries.shopping.merge import ShoppingLine, merge
from custom_components.tandoor_groceries.tandoor.models import Food, Meal, ShoppingEntry

SHOP = "sainsburys"
DILL = Food(id=3, name="(es) Dill")
CREME_FRAICHE = Food(id=1, name="Creme Fraiche")
SAMBAL = Food(id=5, name="Sambal Paste")
TOMATO_PUREE = Food(id=6, name="Tomato Puree")

STEW = "Harissa Sweet Potato and Butter Bean Stew with Bell Pepper, Dill and Garlic Ciabatta Dippers"
BAKE = "Salmon Pasta Bake"


def prod(uid: str, name: str, size: str | None = None, **kwargs: object) -> Product:
    return Product(uid, name, Decimal("1.50"), size=size, in_stock=True, **kwargs)  # type: ignore[arg-type]


GHERKINS = prod("gherkins", "Mrs Elswood Dill Speared Gherkins 670g (360g*)", "670g")
FRESH_DILL = prod("dill-fresh", "Sainsbury's Dill 25g", "25g")
DRIED_DILL = prod("dill-dried", "Sainsbury's Dill, Dried 7g")
DILL_SEED = prod("dill-seed", "Schwartz Dill Seed 30g")
RISOTTO = prod("risotto", "Sainsbury's 600g Mushroom & Crème Fraiche Risotto, Taste the Difference")
CREME = prod("creme", "Sainsbury's Half Fat Crème Fraîche 300ml")
PUREE = prod("puree", "Sainsbury's Tomato Puree, Double Concentrate 200g")


def entry(
    entry_id: int, food: Food, recipe: str | None, amount: float = 1.0, day: int | None = None
) -> ShoppingEntry:
    return ShoppingEntry(
        id=entry_id, food=food, unit=None, amount=amount, checked=False, updated_at=None,
        meal=Meal(recipe, datetime(2026, 12, day, 18, 30, tzinfo=UTC) if day else None)
        if recipe
        else None,
    )


def lines(*entries: ShoppingEntry) -> list[ShoppingLine]:
    return merge(entries, [], today=date(2026, 12, 8))


def basket(
    shopping: list[ShoppingLine], sourcing: list[Sourcing], decisions: Decisions | None = None
) -> Proposal:
    return assemble(
        SHOP, None, shopping, {each.food_id: each for each in sourcing}, decisions or Decisions()
    )


def found(food: Food, *candidates: Product, **kwargs: object) -> Sourcing:
    return Sourcing(food.id, food.name, candidates=candidates, **kwargs)  # type: ignore[arg-type]


def test_a_food_the_search_chose_for_is_asked_with_its_recipes_and_the_other_products() -> None:
    proposal = basket(
        lines(entry(1, DILL, STEW, day=14)),
        [found(DILL, GHERKINS, FRESH_DILL, DRIED_DILL, DILL_SEED)],
    )

    (ask,) = proposal.ai_asks()

    # The other products come best first, as the card's drop-down has them.
    assert ask.others == tuple(
        Candidate(other.product.product_uid, other.product.name)
        for other in proposal.lines[0].alternatives
    )
    assert ask == AskLine(
        food_id=3,
        food="(es) Dill",
        recipes=(STEW,),
        product_uid="gherkins",
        product="Mrs Elswood Dill Speared Gherkins 670g (360g*)",
        size="670g",
        others=ask.others,
    )
    assert {other.name for other in ask.others} == {
        "Sainsbury's Dill 25g", "Sainsbury's Dill, Dried 7g", "Schwartz Dill Seed 30g",
    }


def test_the_recipes_are_those_of_the_list_earliest_meal_first_each_once() -> None:
    proposal = basket(
        lines(
            entry(1, CREME_FRAICHE, "Dal", day=16),
            entry(2, CREME_FRAICHE, BAKE, day=14),
            entry(3, CREME_FRAICHE, BAKE, day=14),
            entry(4, CREME_FRAICHE, None),  # typed in by hand
        ),
        [found(CREME_FRAICHE, RISOTTO, CREME)],
    )

    (ask,) = proposal.ai_asks()

    assert ask.recipes == (BAKE, "Dal")


def test_a_food_with_no_recipe_is_asked_without_one() -> None:
    proposal = basket(lines(entry(1, CREME_FRAICHE, None)), [found(CREME_FRAICHE, RISOTTO, CREME)])

    (ask,) = proposal.ai_asks()

    assert ask.recipes == ()


def test_at_most_five_other_products_and_only_ones_that_can_be_bought() -> None:
    many = [prod(f"dill-{n}", f"Dill {n}") for n in range(8)]
    out_of_stock = Product("dill-gone", "Dill Gone", Decimal("1.00"), in_stock=False)
    unpriced = Product("dill-free", "Dill Free", None, in_stock=True)
    proposal = basket(
        lines(entry(1, DILL, STEW)), [found(DILL, GHERKINS, out_of_stock, unpriced, *many)]
    )

    (ask,) = proposal.ai_asks()

    assert len(ask.others) == 5
    assert ask.product_uid == "gherkins" and "gherkins" not in {o.uid for o in ask.others}
    assert not {o.uid for o in ask.others} & {"dill-gone", "dill-free"}


def test_only_the_foods_own_search_results_are_offered_when_two_foods_share_a_product() -> None:
    proposal = basket(
        lines(entry(1, SAMBAL, "Nasi Goreng"), entry(2, TOMATO_PUREE, "Spaghetti Sauce")),
        [found(SAMBAL, PUREE, prod("other", "Other Thing 50g", "50g")), found(TOMATO_PUREE, PUREE)],
    )
    assert len(proposal.lines) == 1  # both foods ended on the one product

    asks = {ask.food_id: ask for ask in proposal.ai_asks()}

    assert set(asks) == {5, 6}
    assert [o.uid for o in asks[5].others] == ["other"]
    assert asks[6].others == ()
    assert asks[5].recipes == ("Nasi Goreng",) and asks[6].recipes == ("Spaghetti Sauce",)
    assert asks[5].product_uid == asks[6].product_uid == "puree"


def test_a_product_used_as_is_is_not_asked_about() -> None:
    for confirmed in (True, False):
        proposal = basket(
            lines(entry(1, DILL, STEW)),
            [Sourcing(3, "(es) Dill", product=FRESH_DILL, confirmed=confirmed)],
        )

        assert proposal.ai_asks() == ()  # remembered, or chosen on the card


def test_a_product_confirmed_in_this_basket_is_not_asked_about() -> None:
    proposal = basket(
        lines(entry(1, DILL, STEW)),
        [found(DILL, GHERKINS, FRESH_DILL)],
        Decisions(confirmed={3: "gherkins"}),
    )

    assert proposal.ai_asks() == ()


def test_a_food_with_its_own_search_words_is_not_asked_about() -> None:
    proposal = basket(
        lines(entry(1, DILL, STEW)), [found(DILL, GHERKINS, FRESH_DILL, own_words=True)]
    )

    assert proposal.ai_asks() == ()


def test_a_food_nothing_was_found_for_is_not_asked_about() -> None:
    proposal = basket(lines(entry(1, DILL, STEW)), [found(DILL)])

    assert proposal.lines == () and proposal.ai_asks() == ()


def test_a_food_on_two_lines_with_different_products_is_asked_about_once() -> None:
    first = ShoppingLine(
        DILL, "g", False, False, 20.0, 0.0, 20.0, False, ()
    )
    second = ShoppingLine(DILL, "tbsp", False, False, 2.0, 0.0, 2.0, False, ())
    proposal = basket([first, second], [found(DILL, GHERKINS, FRESH_DILL)])

    asks = proposal.ai_asks()

    assert [ask.food_id for ask in asks] == [3]
