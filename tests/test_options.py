"""The basket's options as the integration reads them, and the mode the gateway allows."""

from __future__ import annotations

from decimal import Decimal

import pytest

from custom_components.tandoor_groceries.basket.delivery import DeliveryRule
from custom_components.tandoor_groceries.basket.matching import PackChoice
from custom_components.tandoor_groceries.options import (
    SKIP_ERRORS,
    Approver,
    GroceriesOptions,
    SkipFoodsError,
    effective_mode,
    notify_name,
    parse_skip_foods,
)


def test_defaults_for_an_entry_saved_before_the_basket() -> None:
    options = GroceriesOptions.from_options({"count_unit": "piece"})

    assert options == GroceriesOptions("dry", "fake", PackChoice.CHEAPEST)
    assert options.limit == Decimal(120)
    assert options.approvers == ()
    assert options.approval_expiry == 30
    assert (options.low_basket_threshold, options.low_basket_charge) == (
        Decimal(50), Decimal("7.50"),
    )
    assert options.delivery_rule == DeliveryRule(Decimal(50), Decimal("7.50"))
    assert options.as_options() == {
        "mode": "dry",
        "retailer": "fake",
        "pack_choice": "cheapest",
        "limit": 120.0,
        "approvers": [],
        "approval_expiry": 30,
        "low_basket_threshold": 50.0,
        "low_basket_charge": 7.5,
        "skip_foods": ["water", "water for *", "reserved *water"],
        "ai_entity": None,
        "ai_timeout": 60,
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
        "low_basket_threshold": 35.5,
        "low_basket_charge": 6.25,
        "skip_foods": ["salt", "* ice"],
        "ai_entity": "ai_task.some_model",
        "ai_timeout": 90,
    }

    options = GroceriesOptions.from_options(saved)

    assert options == GroceriesOptions(
        "live",
        "sainsburys",
        PackChoice.LEAST_LEFT_OVER,
        Decimal("85.5"),
        (Approver("user-a", "mobile_app_phone_a"), Approver("user-b")),
        45,
        Decimal("35.5"),
        Decimal("6.25"),
        ("salt", "* ice"),
        "ai_task.some_model",
        90,
    )
    assert options.delivery_rule == DeliveryRule(Decimal("35.5"), Decimal("6.25"))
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
        {"low_basket_threshold": -1, "low_basket_charge": -0.01},
        {"low_basket_threshold": 1000.01, "low_basket_charge": 50.01},
        {"low_basket_threshold": "lots", "low_basket_charge": None},
        {"low_basket_threshold": True, "low_basket_charge": []},
        {"low_basket_threshold": float("nan"), "low_basket_charge": float("inf")},
        {"skip_foods": None},
        {"skip_foods": "water"},
        {"skip_foods": {"water": True}},
        {"skip_foods": 7},
        {"ai_entity": "", "ai_timeout": None},
        {"ai_entity": 7, "ai_timeout": "soon"},
        {"ai_entity": "conversation.some_agent", "ai_timeout": True},
        {"ai_entity": "ai_task.", "ai_timeout": 9},
        {"ai_entity": ["ai_task.some_model"], "ai_timeout": 301},
        {"ai_timeout": float("nan")},
        {"ai_timeout": float("inf")},
    ],
)
def test_values_that_dont_fit_read_as_the_defaults(saved: dict) -> None:
    assert GroceriesOptions.from_options(saved) == GroceriesOptions()


@pytest.mark.parametrize(
    ("saved", "threshold", "charge"),
    [
        # The edges are allowed: zero switches the rule off, the top is the form's maximum.
        ({"low_basket_threshold": 0, "low_basket_charge": 0}, "0.00", "0.00"),
        ({"low_basket_threshold": 1000, "low_basket_charge": 50}, "1000.00", "50.00"),
        # Pounds and pence; anything finer is rounded to the penny.
        ({"low_basket_threshold": "42.5", "low_basket_charge": 7.499}, "42.50", "7.50"),
        ({"low_basket_threshold": 30}, "30.00", "7.50"),
        ({"low_basket_charge": 9}, "50.00", "9.00"),
    ],
)
def test_the_low_basket_numbers_are_non_negative_pounds_and_pence(
    saved: dict, threshold: str, charge: str
) -> None:
    options = GroceriesOptions.from_options(saved)

    assert (options.low_basket_threshold, options.low_basket_charge) == (
        Decimal(threshold), Decimal(charge),
    )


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


# -- the foods to skip ----------------------------------------------------------------------------


def test_the_default_skip_list_is_recipe_water() -> None:
    assert GroceriesOptions().skip_foods == ("water", "water for *", "reserved *water")
    assert GroceriesOptions.from_options({}).skip_foods == GroceriesOptions().skip_foods


def test_an_empty_skip_list_is_kept_and_skips_nothing() -> None:
    options = GroceriesOptions.from_options({"skip_foods": []})

    assert options.skip_foods == ()
    assert options.as_options()["skip_foods"] == []


def test_saved_skip_patterns_are_read_with_care() -> None:
    saved = {
        "skip_foods": [
            "  Water   for *  ",
            "water for *",  # twice, in another case below
            "WATER FOR *",
            "",
            "   ",
            "*",  # nothing to match on
            7,
            None,
            ["water"],
            "x" * 101,
            "salt",
        ]
    }

    assert GroceriesOptions.from_options(saved).skip_foods == ("Water for *", "salt")
    assert GroceriesOptions.from_options({"skip_foods": ("a", "b")}).skip_foods == ("a", "b")


def test_only_the_most_patterns_are_read() -> None:
    saved = {"skip_foods": [f"food {n}" for n in range(150)]}

    assert GroceriesOptions.from_options(saved).skip_foods == tuple(f"food {n}" for n in range(100))


@pytest.mark.parametrize(
    ("typed", "patterns"),
    [
        ("", []),
        (None, []),
        ("   \n\n  \r\n", []),
        ("water", ["water"]),
        ("  Water for *  \nreserved *water\n", ["Water for *", "reserved *water"]),
        ("a\r\nb\rc\nd", ["a", "b", "c", "d"]),
        ("salt  and\t pepper", ["salt and pepper"]),
        ("Water\nwater\nWATER", ["Water"]),
        ("x" * 100, ["x" * 100]),
        ("*water*", ["*water*"]),
        ("[ab]c ?at", ["[ab]c ?at"]),
    ],
)
def test_the_skip_list_typed_in_the_form_is_trimmed_one_pattern_a_line(
    typed: str | None, patterns: list[str]
) -> None:
    assert parse_skip_foods(typed) == patterns


@pytest.mark.parametrize(
    ("typed", "key"),
    [
        ("x" * 101, "skip_foods_too_long"),
        ("fine\n" + "x" * 101, "skip_foods_too_long"),
        ("*", "skip_foods_no_text"),
        ("water\n * ? \n", "skip_foods_no_text"),
        ("\n".join(f"food {n}" for n in range(101)), "skip_foods_too_many"),
    ],
)
def test_a_skip_list_that_doesnt_fit_says_why(typed: str, key: str) -> None:
    with pytest.raises(SkipFoodsError) as raised:
        parse_skip_foods(typed)

    assert raised.value.key == key
    assert key in SKIP_ERRORS


def test_repeats_are_not_counted_against_the_most_patterns() -> None:
    typed = "\n".join(f"food {n % 100}" for n in range(250))

    assert len(parse_skip_foods(typed)) == 100


# -- the AI check -------------------------------------------------------------------------------


def test_the_ai_check_is_off_until_an_entity_is_chosen() -> None:
    options = GroceriesOptions.from_options({})

    assert options.ai_entity is None
    assert options.ai_timeout == 60
    assert GroceriesOptions.from_options({"ai_entity": None}).ai_entity is None
    assert GroceriesOptions.from_options({"ai_entity": ""}).ai_entity is None
    assert GroceriesOptions.from_options({"ai_entity": "   "}).ai_entity is None


@pytest.mark.parametrize(
    ("saved", "entity"),
    [
        ("ai_task.some_model", "ai_task.some_model"),
        ("  AI_Task.Some_Model  ", "ai_task.some_model"),
        # An entity that doesn't exist (yet) is kept: the check says it is unavailable.
        ("ai_task.not_there_9", "ai_task.not_there_9"),
        # Not an ai_task entity id: read as no check.
        ("conversation.some_model", None),
        ("some_model", None),
        ("ai_task.some model", None),
        ("ai_task.", None),
    ],
)
def test_the_ai_entity_is_an_ai_task_entity_id(saved: str, entity: str | None) -> None:
    assert GroceriesOptions.from_options({"ai_entity": saved}).ai_entity == entity


@pytest.mark.parametrize(
    ("saved", "seconds"),
    [(10, 10), (300, 300), (45, 45), (45.9, 45), (9, 60), (301, 60), (0, 60), (-5, 60)],
)
def test_the_ai_time_limit_is_10_to_300_seconds(saved: float, seconds: int) -> None:
    assert GroceriesOptions.from_options({"ai_timeout": saved}).ai_timeout == seconds
