"""What the AI check's verdicts do to a basket: the ``ai_doubt`` flag, and when it goes away.

The basket is put together from what searches found (``assemble``), with the foods and products
of the first real dry build at Sainsbury's (PLAN.md 4.22) as in test_match_flags.py. The verdicts
are given, as the check would have read them.
"""

from __future__ import annotations

import pytest

from custom_components.tandoor_groceries.basket.ai_check import AiVerdict
from custom_components.tandoor_groceries.basket.builder import (
    CONFIRM_FLAGS,
    REVIEW_FLAGS,
    Decisions,
    Proposal,
    ProposalLine,
)
from custom_components.tandoor_groceries.basket.matching import Flag
from custom_components.tandoor_groceries.tandoor.models import Food

from .test_match_flags import (
    CREME_FRAICHE,
    DILL,
    GARLIC_CLOVE,
    GHERKINS,
    GRANULES,
    RISOTTO,
    SAMBAL,
    TOMATO_PUREE,
    PUREE,
    basket,
    found,
    only,
    prod,
    used,
    want,
)

FRESH_DILL = prod("dill-fresh", "Sainsbury's Dill 25g", "0.80")
DRIED_DILL = prod("dill-dried", "Sainsbury's Dill, Dried 7g", "0.90")
GARLIC_BULB = prod("garlic-bulb", "Sainsbury's Garlic 4 Pack", "0.75")
CREME = prod("creme", "Sainsbury's Half Fat Crème Fraîche 300ml", "1.10")
SOUR_CREAM = prod("sour", "Sainsbury's Soured Cream 300ml", "0.90")


def say(food: Food, product_uid: str, verdict: str, reason: str = "Because.", better: str | None = None) -> AiVerdict:
    return AiVerdict(food.id, product_uid, verdict, reason, better)


def dill_basket(*verdicts: AiVerdict, decisions: Decisions | None = None) -> Proposal:
    """Dill, searched, with fresh dill chosen and dried dill the other product."""
    proposal = basket(
        [want(DILL)], [found(DILL, FRESH_DILL, DRIED_DILL)], decisions
    )
    return proposal.changed(ai={each.food_id: each for each in verdicts})


# -- what a verdict does --------------------------------------------------------------------------


@pytest.mark.parametrize("verdict", ["wrong", "unsure"])
def test_a_doubtful_verdict_flags_the_line_for_a_look(verdict: str) -> None:
    flagged = dill_basket(say(DILL, "dill-fresh", verdict, "The recipe needs dried dill.", "dill-dried"))

    line = only(flagged)
    assert Flag.AI_DOUBT in line.flags and line.needs_review
    assert flagged.needs_review and flagged.to_check == 1
    assert (flagged.ai_checked, flagged.ai_doubts) == (1, 1)
    assert line.ai == (say(DILL, "dill-fresh", verdict, "The recipe needs dried dill.", "dill-dried"),)
    assert line.ai_verdict is line.ai[0]
    assert Flag.NEW in line.flags  # as before: a product chosen by search


def test_a_right_verdict_adds_a_note_and_no_flag() -> None:
    checked = dill_basket(say(DILL, "dill-fresh", "right", "Fine."))

    line = only(checked)
    assert Flag.AI_DOUBT not in line.flags and not line.needs_review
    assert not checked.needs_review and checked.to_check == 0
    assert (checked.ai_checked, checked.ai_doubts) == (1, 0)
    assert line.ai_verdict.verdict == "right"


def test_a_basket_nobody_checked_is_as_it_was() -> None:
    plain = dill_basket()

    assert only(plain).ai == () and only(plain).ai_verdict is None
    assert (plain.ai_checked, plain.ai_doubts) == (0, 0)
    assert plain == basket([want(DILL)], [found(DILL, FRESH_DILL, DRIED_DILL)])


def test_the_verdicts_never_change_what_is_bought_or_the_fingerprint() -> None:
    plain = dill_basket()
    flagged = dill_basket(say(DILL, "dill-fresh", "wrong", "No.", "dill-dried"))

    assert flagged.fingerprint == plain.fingerprint
    assert flagged.total == plain.total
    assert [(x.product_uid, x.qty, x.unit_price) for x in flagged.lines] == [
        (x.product_uid, x.qty, x.unit_price) for x in plain.lines
    ]


def test_the_word_rules_are_unchanged_and_an_ai_right_does_not_clear_them() -> None:
    # The word rules doubt a ready meal for cream, and the AI check can only add to them.
    shopping = [want(CREME_FRAICHE)]
    sourcing = [found(CREME_FRAICHE, RISOTTO, CREME)]
    plain = basket(shopping, sourcing)
    assert Flag.UNLIKELY_MATCH in only(plain).flags

    liked = plain.changed(ai={1: say(CREME_FRAICHE, "risotto", "right", "Fine.")})
    doubted = plain.changed(ai={1: say(CREME_FRAICHE, "risotto", "wrong", "A ready meal.", "creme")})

    assert only(liked).flags == only(plain).flags
    assert only(doubted).flags == only(plain).flags | {Flag.AI_DOUBT}
    assert only(doubted).doubts == only(plain).doubts


def test_the_real_examples_with_the_verdicts_a_model_gives() -> None:
    proposal = basket(
        [want(DILL), want(CREME_FRAICHE), want(GARLIC_CLOVE)],
        [
            found(DILL, GHERKINS, FRESH_DILL),
            found(CREME_FRAICHE, RISOTTO, CREME),
            found(GARLIC_CLOVE, GRANULES, GARLIC_BULB),
        ],
    ).changed(
        ai={
            3: say(DILL, "gherkins", "wrong", "Pickled gherkins, not fresh dill.", "dill-fresh"),
            1: say(CREME_FRAICHE, "risotto", "wrong", "A ready meal.", "creme"),
            2: say(GARLIC_CLOVE, "granules", "unsure", "Granules, not a clove.", "garlic-bulb"),
        }
    )

    assert all(Flag.AI_DOUBT in line.flags for line in proposal.lines)
    assert (proposal.ai_checked, proposal.ai_doubts, proposal.to_check) == (3, 3, 3)


# -- which verdicts hold --------------------------------------------------------------------------


def test_a_verdict_given_for_another_product_is_not_about_this_line() -> None:
    other = dill_basket(say(DILL, "dill-dried", "wrong", "No."))  # given for the fresh dill

    assert only(other).ai == () and Flag.AI_DOUBT not in only(other).flags
    assert other.ai == {3: say(DILL, "dill-dried", "wrong", "No.")}  # kept for when it is chosen


def test_a_verdict_for_a_food_that_is_not_in_the_basket_is_ignored() -> None:
    stray = dill_basket(say(Food(id=999, name="Stray"), "dill-fresh", "wrong", "No."))

    assert only(stray).ai == () and not stray.needs_review


def test_confirming_the_product_settles_the_doubt() -> None:
    doubted = say(DILL, "dill-fresh", "wrong", "No.", "dill-dried")

    confirmed = dill_basket(doubted, decisions=Decisions(confirmed={DILL.id: "dill-fresh"}))

    line = only(confirmed)
    assert Flag.AI_DOUBT not in line.flags and line.ai == () and not confirmed.needs_review
    assert confirmed.is_confirmed(line)
    assert confirmed.ai == {3: doubted}  # remembered, but about a line nobody doubts now


def test_choosing_another_product_settles_the_doubt() -> None:
    doubted = say(DILL, "dill-fresh", "wrong", "No.", "dill-dried")
    proposal = dill_basket(doubted)
    assert Flag.AI_DOUBT in only(proposal).flags

    chosen = proposal.changed(sourcing={**proposal.sourcing, 3: used(DILL, DRIED_DILL)})

    line = only(chosen)
    assert line.product_uid == "dill-dried"
    assert Flag.AI_DOUBT not in line.flags and line.ai == ()


def test_setting_search_words_settles_the_doubt() -> None:
    proposal = dill_basket(say(DILL, "dill-fresh", "wrong", "No.", "dill-dried"))
    steered = proposal.sourcing[3].__class__(
        3, "fresh dill", candidates=(FRESH_DILL, DRIED_DILL), own_words=True
    )

    again = proposal.changed(sourcing={**proposal.sourcing, 3: steered})

    assert Flag.AI_DOUBT not in only(again).flags and only(again).ai == ()


def test_a_product_used_as_is_is_not_doubted() -> None:
    remembered = basket([want(DILL)], [used(DILL, FRESH_DILL, confirmed=True)])

    flagged = remembered.changed(ai={3: say(DILL, "dill-fresh", "wrong", "No.")})

    assert Flag.AI_DOUBT not in only(flagged).flags and only(flagged).ai == ()


def test_a_verdict_stays_through_the_cards_other_changes() -> None:
    doubted = say(DILL, "dill-fresh", "wrong", "No.", "dill-dried")
    proposal = dill_basket(doubted)

    again = proposal.changed(decisions=Decisions(on_hand=frozenset({999})))

    assert again.ai == proposal.ai and Flag.AI_DOUBT in only(again).flags


def test_a_line_of_two_foods_shows_the_most_doubtful_verdict() -> None:
    both = basket(
        [want(SAMBAL), want(TOMATO_PUREE)], [found(SAMBAL, PUREE), found(TOMATO_PUREE, PUREE)]
    )
    line = only(both)
    assert len(line.food_ids) == 2

    mixed = both.changed(
        ai={
            5: say(SAMBAL, "puree", "right", "Fine."),
            6: say(TOMATO_PUREE, "puree", "unsure", "Maybe."),
        }
    )

    assert only(mixed).ai_verdict.verdict == "unsure" and Flag.AI_DOUBT in only(mixed).flags
    worse = mixed.changed(
        ai={
            5: say(SAMBAL, "puree", "wrong", "No."),
            6: say(TOMATO_PUREE, "puree", "unsure", "Maybe."),
        }
    )
    assert only(worse).ai_verdict.verdict == "wrong"
    allright = mixed.changed(
        ai={5: say(SAMBAL, "puree", "right", "."), 6: say(TOMATO_PUREE, "puree", "right", ".")}
    )
    assert Flag.AI_DOUBT not in only(allright).flags and only(allright).ai_verdict.verdict == "right"


def test_the_flag_is_one_that_needs_a_look_and_that_confirming_settles() -> None:
    assert Flag.AI_DOUBT in REVIEW_FLAGS and Flag.AI_DOUBT in CONFIRM_FLAGS


# -- saving ---------------------------------------------------------------------------------------


def test_the_verdicts_are_saved_with_the_basket_and_read_back() -> None:
    proposal = dill_basket(say(DILL, "dill-fresh", "wrong", "The recipe needs dried dill.", "dill-dried"))

    again = Proposal.from_dict(proposal.as_dict())

    assert again.ai == proposal.ai
    assert only(again).ai == only(proposal).ai and only(again).flags == only(proposal).flags
    assert again.changed(decisions=again.decisions).lines == proposal.lines


def test_a_basket_saved_before_the_check_existed_reads_as_one_nobody_checked() -> None:
    saved = dill_basket().as_dict()
    del saved["ai"]
    for each in saved["lines"]:
        del each["ai"]

    again = Proposal.from_dict(saved)

    assert again.ai == {} and only(again).ai == ()


def test_a_verdict_that_cant_be_read_is_left_out() -> None:
    saved = dill_basket(say(DILL, "dill-fresh", "wrong", "No.")).as_dict()
    saved["ai"] += [{"verdict": "maybe"}, {"food_id": "x"}, "text", None, 4]
    saved["lines"][0]["ai"] += [{"verdict": "wrong", "food_id": None}, [1]]

    again = Proposal.from_dict(saved)

    assert list(again.ai) == [3] and len(only(again).ai) == 1


def test_a_line_saved_with_the_flag_reads_it_back() -> None:
    saved = ProposalLine.from_dict(only(dill_basket(say(DILL, "dill-fresh", "unsure", "?"))).as_dict())

    assert Flag.AI_DOUBT in saved.flags and saved.ai_verdict.verdict == "unsure"
