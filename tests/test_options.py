"""The basket's options as the integration reads them, and the mode the gateway allows."""

from __future__ import annotations

from decimal import Decimal

import pytest

from custom_components.tandoor_groceries.basket.matching import PackChoice
from custom_components.tandoor_groceries.options import (
    Approver,
    GroceriesOptions,
    effective_mode,
    notify_name,
)


def test_defaults_for_an_entry_saved_before_the_basket() -> None:
    options = GroceriesOptions.from_options({"count_unit": "piece"})

    assert options == GroceriesOptions("dry", "fake", PackChoice.CHEAPEST)
    assert options.limit == Decimal(120)
    assert options.approvers == ()
    assert options.approval_expiry == 30
    assert options.as_options() == {
        "mode": "dry",
        "retailer": "fake",
        "pack_choice": "cheapest",
        "limit": 120.0,
        "approvers": [],
        "approval_expiry": 30,
    }


def test_saved_values_are_read() -> None:
    saved = {
        "mode": "live",
        "retailer": "sainsburys",
        "pack_choice": "least_left_over",
        "limit": 85.5,
        "approvers": [
            {"user_id": "user-a", "notify": "mobile_app_phone_a"},
            {"user_id": "user-b", "notify": None},
        ],
        "approval_expiry": 45,
    }

    options = GroceriesOptions.from_options(saved)

    assert options == GroceriesOptions(
        "live",
        "sainsburys",
        PackChoice.LEAST_LEFT_OVER,
        Decimal("85.5"),
        (Approver("user-a", "mobile_app_phone_a"), Approver("user-b")),
        45,
    )
    assert options.as_options() == saved


def test_approvers_are_read_with_care() -> None:
    saved = {
        "approvers": [
            {"user_id": "user-a", "notify": "notify.mobile_app_phone_a"},
            {"user_id": "user-a", "notify": "mobile_app_other"},  # a user once
            {"user_id": "", "notify": "mobile_app_phone_b"},
            {"notify": "mobile_app_phone_b"},
            "user-b",
            {"user_id": "user-c", "notify": "  "},
        ]
    }

    assert GroceriesOptions.from_options(saved).approvers == (
        Approver("user-a", "mobile_app_phone_a"),
        Approver("user-c", None),
    )
    assert GroceriesOptions.from_options({"approvers": "user-a"}).approvers == ()
    assert notify_name("notify.mobile_app_phone_a") == "mobile_app_phone_a"


@pytest.mark.parametrize(
    "saved",
    [
        {"mode": "pay", "retailer": "", "pack_choice": "dearest", "limit": 0},
        {"mode": None, "retailer": None, "pack_choice": None, "limit": None},
        {"mode": 3, "retailer": 7, "pack_choice": [], "limit": "lots", "approval_expiry": True},
        {"limit": 100000, "approval_expiry": 1},
        {"limit": -5, "approval_expiry": "soon", "approvers": None},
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
