"""The basket's options as the integration reads them, and the mode the gateway allows."""

from __future__ import annotations

import pytest

from custom_components.tandoor_groceries.basket.matching import PackChoice
from custom_components.tandoor_groceries.options import GroceriesOptions, effective_mode


def test_defaults_for_an_entry_saved_before_the_basket() -> None:
    options = GroceriesOptions.from_options({"count_unit": "piece"})

    assert options == GroceriesOptions("dry", "fake", PackChoice.CHEAPEST)
    assert options.as_options() == {"mode": "dry", "retailer": "fake", "pack_choice": "cheapest"}


def test_saved_values_are_read() -> None:
    saved = {"mode": "live", "retailer": "sainsburys", "pack_choice": "least_left_over"}

    options = GroceriesOptions.from_options(saved)

    assert options == GroceriesOptions("live", "sainsburys", PackChoice.LEAST_LEFT_OVER)
    assert options.as_options() == saved


@pytest.mark.parametrize(
    "saved",
    [
        {"mode": "pay", "retailer": "", "pack_choice": "dearest"},
        {"mode": None, "retailer": None, "pack_choice": None},
        {"mode": 3, "retailer": 7, "pack_choice": []},
    ],
)
def test_values_that_dont_fit_read_as_the_defaults(saved: dict) -> None:
    assert GroceriesOptions.from_options(saved) == GroceriesOptions()


@pytest.mark.parametrize(
    ("mode", "cap", "expected"),
    [
        ("dry", "trolley", "dry"),
        ("trolley", "trolley", "trolley"),
        ("live", "trolley", "trolley"),
        ("live", "pay", "live"),
        ("trolley", "dry", "dry"),
        ("live", None, "dry"),
        ("live", "everything", "dry"),
    ],
)
def test_the_lower_of_the_mode_and_the_gateways_cap(
    mode: str, cap: str | None, expected: str
) -> None:
    assert effective_mode(mode, cap) == expected
