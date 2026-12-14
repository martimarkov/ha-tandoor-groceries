"""The foods that are never shopping: which names the skip patterns match (PLAN.md 4.22)."""

from __future__ import annotations

import pytest

from custom_components.tandoor_groceries.basket.skip import is_skipped, skip_pattern
from custom_components.tandoor_groceries.const import DEFAULT_SKIP_FOODS
from custom_components.tandoor_groceries.tandoor.models import Food

DEFAULT = DEFAULT_SKIP_FOODS


def food(name: str, plural: str | None = None) -> Food:
    return Food(id=1, name=name, plural_name=plural)


@pytest.mark.parametrize(
    "name",
    [
        "Water",
        "water",
        "WATER",
        "  water ",
        "Water for the Rice",
        "Water for the Sauce",
        "water for pasta",
        "Water  for   the Rice",
        "Reserved Potato Water",
        "reserved water",
        "Reserved Pasta Water",
    ],
)
def test_recipe_water_is_skipped_by_default(name: str) -> None:
    assert is_skipped(food(name), DEFAULT)


@pytest.mark.parametrize(
    "name",
    [
        "Coconut Water",
        "Water Chestnuts",
        "Tonic Water",
        "Sparkling Water",
        "Rose Water",
        "Watermelon",
        "Waterproof plasters",
        "Watercress",
        "Bottled water",
        "Potato",
        "Rice",
        "Reserved Potatoes",  # "reserved *water" needs the water at the end
        "Forwater",
        "",
    ],
)
def test_other_foods_with_water_in_them_are_not_skipped(name: str) -> None:
    assert not is_skipped(food(name), DEFAULT)


def test_the_pattern_that_matched_is_the_one_as_written() -> None:
    assert skip_pattern(food("Water for the Rice"), DEFAULT) == "water for *"
    assert skip_pattern(food("Reserved Potato Water"), DEFAULT) == "reserved *water"
    assert skip_pattern(food("Water"), DEFAULT) == "water"
    assert skip_pattern(food("Rice"), DEFAULT) is None
    assert skip_pattern(food("Salt"), ["  Sea SALT ", "Salt"]) == "Salt"


def test_the_plural_name_matches_too() -> None:
    assert is_skipped(food("Ice cube", "Ice cubes"), ["ice cubes"])
    assert is_skipped(food("Ice cube", "Ice cubes"), ["ice cube"])
    assert not is_skipped(food("Ice cube", "Ice cubes"), ["ice"])
    assert not is_skipped(food("Ice cube", None), ["ice cubes"])


def test_wildcards_stand_for_any_text_and_case_is_ignored() -> None:
    assert is_skipped(food("Sea Salt"), ["*SALT"])
    assert is_skipped(food("Salt and Pepper"), ["salt*"])
    assert is_skipped(food("Table salt flakes"), ["*salt*"])
    assert is_skipped(food("Fish"), ["f?sh"])
    assert not is_skipped(food("Fresh"), ["f?sh"])
    assert not is_skipped(food("Sea Salt"), ["salt"])  # the whole name, not part of it


def test_no_patterns_skip_nothing_and_blank_ones_are_ignored() -> None:
    assert not is_skipped(food("Water"), [])
    assert not is_skipped(food("Water"), ())
    assert not is_skipped(food("Water"), ["", "   "])
    assert not is_skipped(food(""), ["", "*x"])


def test_any_pattern_is_enough() -> None:
    assert is_skipped(food("Salt"), ["pepper", "oil", "salt"])
    assert not is_skipped(food("Salt"), ["pepper", "oil"])
