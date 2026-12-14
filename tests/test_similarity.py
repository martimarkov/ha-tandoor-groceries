"""Does the product a search picked look like the food? (PLAN.md 4.22, basket/similarity.py)

The examples are from the first real dry build at Sainsbury's: the foods and the products its
search picked.
"""

from __future__ import annotations

import pytest

from custom_components.tandoor_groceries.basket.similarity import (
    DOUBT_REASONS,
    FORMS,
    NON_FOOD,
    PREPARED,
    match_doubts,
)

# (food, the product the search picked, why it looks wrong)
WRONG = [
    (
        "Water for the Rice",
        "Garnier Ultimate Blends Rice Water Infusion & Starch Hair Remedy Mask For Long Hair 380ml",
        "not_food",
    ),
    (
        "Creme Fraiche",
        "Sainsbury's 600g Mushroom & Crème Fraiche Risotto, Taste the Difference",
        "ready_meal",
    ),
    ("Garlic Clove", "Sainsbury's Garlic Granules 58g", "different_form"),
    ("(es) Dill", "Mrs Elswood Dill Speared Gherkins 670g (360g*)", "different_form"),
    ("Vegetable Stock Paste", "Sainsbury's Vegetable Stock Cubes 10 x 10g", "different_form"),
    # The food that was swallowed by another food's product: "Sambal Paste, Tomato Puree".
    ("Sambal Paste", "Sainsbury's Tomato Puree, Double Concentrate 200g", "no_common_word"),
]

# What the same week got right, and must not be flagged.
RIGHT = [
    ("Wild Rocket", "Sainsbury's Wild Rocket 120g"),
    ("Mushrooms", "Sainsbury's Chestnut Super Mushrooms 300g"),
    ("Onion", "Sainsbury's Onions 1kg"),
    ("Chipotle Paste", "Capsicana 60g Mexican Smoky Chipotle Burrito Paste"),
    ("Tomato Passata", "Napolina Tomato Passata 690g"),
    ("Soy Sauce", "Sainsbury's Light Soy Sauce 150ml"),
    ("Firm Tofu", "Sainsbury's SO Organic Super Firm Tofu 300g"),
    ("Plain Naans", "Sainsbury's Plain Naan x 2 260g"),
    ("Green Beans", "Sainsbury's Green Beans 300g"),
    ("Sweet Potato", "Sainsbury's Sweet Potato 1.25kg"),
    ("Coleslaw Mix", "Sainsbury's Coleslaw, Taste the Difference 180g"),
    ("Hard Italian Style Cheese", "Stamford Street Co. Italian Hard Cheese 200g"),
    # Close enough: baby spinach for a baby leaf mix is a fair choice.
    ("Baby Leaf Mix", "Sainsbury's Baby Leaf Spinach 120g"),
    # The food that was found: the other food on that tomato puree line is right.
    ("Tomato Puree", "Sainsbury's Tomato Puree, Double Concentrate 200g"),
]


@pytest.mark.parametrize(("food", "product", "reason"), WRONG)
def test_the_wrong_matches_of_the_real_week_say_why(food: str, product: str, reason: str) -> None:
    assert match_doubts(food, product) == reason


@pytest.mark.parametrize(("food", "product"), RIGHT)
def test_the_right_matches_of_the_real_week_are_not_flagged(food: str, product: str) -> None:
    assert match_doubts(food, product) is None


def test_every_reason_is_met_by_an_example() -> None:
    assert {reason for _, _, reason in WRONG} == set(DOUBT_REASONS)


# Not flagged by these rules, and not meant to be: the skip list is what keeps recipe water out.
@pytest.mark.parametrize(
    ("food", "product"),
    [
        ("Water for the Sauce", "Sainsbury's Tomato & Herb Bolognese Pasta Sauce 500g"),
        ("Reserved Potato Water", "Stamford Street Co. Potatoes in Water 540g"),
    ],
)
def test_recipe_water_found_in_a_sauce_or_tinned_potatoes_looks_fine_to_the_rules(
    food: str, product: str
) -> None:
    assert match_doubts(food, product) is None


# -- how the names are read -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("food", "product"),
    [
        ("onion", "ONIONS"),
        ("Onions", "Onion"),
        ("tomatoes", "Tomato Passata"),
        ("Cherry Tomato", "Cherry Tomatoes 250g"),
        ("Berries", "Berry Mix"),
        ("Bay Leaves", "Bay Leaf"),
        ("Creme Fraiche", "Crème Fraîche 300ml"),
        ("Crème Fraîche", "Creme Fraiche"),
        ("Jalapeño", "Jalapeno Peppers"),
        ("Plain flour", "Plain flour; 1.5kg"),
        ("Mac & Cheese Sauce", "Mac and Cheese Sauce"),
        ("Sainsbury's Butter", "Butter 250g"),
    ],
)
def test_case_accents_punctuation_and_simple_plurals_make_no_difference(
    food: str, product: str
) -> None:
    assert match_doubts(food, product) is None


@pytest.mark.parametrize(
    "product",
    [
        "Onions 1kg",
        "Onions 1.25kg",
        "Onions 10 x 10g",
        "Onions x 2 260g",
        "Onions 500 ml",
        "Onions 6 pack",
        "Onions, 12 Pack",
        "Sainsbury's Onions",
        "Stamford Street Co. Onions",
        "Sainsbury's Onions, Taste the Difference",
        "Sainsbury's SO Organic Onions",
        "Sainsbury's Basics Onions",
    ],
)
def test_pack_sizes_and_shop_names_are_not_words(product: str) -> None:
    assert match_doubts("Onion", product) is None


@pytest.mark.parametrize(
    "food",
    ["For the", "Sainsbury's", "Taste the Difference", "500g", "es", "and of", "", "  ", "&"],
)
def test_a_food_with_no_words_left_cant_be_doubted(food: str) -> None:
    assert match_doubts(food, "Sainsbury's Tomato Soup 400g") is None


@pytest.mark.parametrize("product", ["", "  ", "500g", "Sainsbury's 1kg"])
def test_a_product_with_no_words_left_cant_be_doubted(product: str) -> None:
    assert match_doubts("Onion", product) is None


def test_shop_names_and_stop_words_dont_count_as_a_word_in_common() -> None:
    # "for", "the", "of" and "Sainsbury's" are in both names; nothing else is.
    assert match_doubts("Pinch of the Salt for Sainsbury's", "Sainsbury's Tomato for the Soup") == (
        "no_common_word"
    )
    assert match_doubts("Taste the Difference Cream", "Sainsbury's Taste the Difference Beans") == (
        "no_common_word"
    )


# -- the tests, in order --------------------------------------------------------------------------


def test_no_word_in_common_comes_before_the_lists() -> None:
    assert match_doubts("Pasta", "Dog Shampoo") == "no_common_word"
    assert match_doubts("Sambal", "Chicken Curry Ready Meal Kit") == "no_common_word"


def test_one_word_in_common_is_enough_to_go_on_to_the_lists() -> None:
    assert match_doubts("Mushroom Soup", "Mushroom Stroganoff") is None
    assert match_doubts("Dog Biscuits", "Sainsbury's Dog Biscuits") is None


@pytest.mark.parametrize(
    "product",
    [
        "Hair Mask Rice",
        "Rice Shampoo",
        "Rice Hair Conditioner",
        "Rice Body Lotion",
        "Rice Soap Bar",
        "Rice Kitchen Cleaner",
        "Rice Washing Detergent",
        "Rice Pet Treats",
        "Rice Dog Food",
        "Cat Rice Mix",
        "Rice Shampoos",
    ],
)
def test_a_product_that_isnt_food_is_flagged_for_a_food_that_isnt_that(product: str) -> None:
    assert match_doubts("Rice", product) == "not_food"


@pytest.mark.parametrize(
    "product",
    [
        "Mushroom Risotto Rice",
        "Rice Lasagne",
        "Rice Curry",
        "Rice Soup",
        "Rice Pie",
        "Rice Pizza",
        "Rice Sandwich",
        "Ready Rice",
        "Rice Meal for 2",
        "Rice Bake",
        "Rice Kit",
        "Rice Pies",
    ],
)
def test_a_ready_meal_is_flagged_for_a_food_that_isnt_one(product: str) -> None:
    assert match_doubts("Rice", product) == "ready_meal"


@pytest.mark.parametrize(
    "product",
    [
        "Rice Granules",
        "Rice Powder",
        "Rice Flakes",
        "Rice Cubes",
        "Pickled Rice",
        "Rice Pickle",
        "Rice Gherkins",
        "Rice in Brine",
        "Dried Rice",
        "Rice Seasoning",
        "Dehydrated Rice",
    ],
)
def test_another_form_of_the_food_is_flagged(product: str) -> None:
    assert match_doubts("Rice", product) == "different_form"


@pytest.mark.parametrize(
    ("food", "product"),
    [
        ("Chilli Powder", "Sainsbury's Chilli Powder 40g"),
        ("Dried Apricots", "Sainsbury's Dried Apricots 250g"),
        ("Pickled Onions", "Pickled Onions 440g"),
        ("Garlic Granules", "Garlic Granules 58g"),
        ("Stock Cubes", "Vegetable Stock Cubes 10 x 10g"),
        ("Curry Paste", "Thai Green Curry Paste 120g"),
        ("Tomato Soup", "Tomato Soup 400g"),
        ("Pizza Dough", "Pizza Dough Mix 500g"),
        ("Pet Food", "Pet Food Chicken 400g"),
        ("Hair Gel", "Strong Hold Hair Gel"),
        ("Rice Flakes", "Rice Flakes 500g"),
        ("Cubes of Ice", "Ice Cubes"),
    ],
)
def test_a_word_the_food_has_itself_is_not_held_against_the_product(
    food: str, product: str
) -> None:
    assert match_doubts(food, product) is None


def test_ready_salted_crisps_are_not_a_ready_meal() -> None:
    assert match_doubts("Crisps", "Sainsbury's Ready Salted Crisps 6 x 25g") is None
    assert match_doubts("Crisps", "Ready Meal Crisps") == "ready_meal"


def test_the_first_test_that_holds_wins() -> None:
    # Not food, a ready meal and another form: not_food is told first, then a meal, then a form.
    assert match_doubts("Rice", "Dog Rice Pie Powder") == "not_food"
    assert match_doubts("Rice", "Rice Pie Powder") == "ready_meal"
    assert match_doubts("Rice", "Rice Powder") == "different_form"


def test_the_lists_are_lower_case_single_words_without_overlap() -> None:
    for words in (NON_FOOD, PREPARED, FORMS):
        assert all(word == word.lower() and word.isalpha() for word in words)
    assert not NON_FOOD & PREPARED
    assert not NON_FOOD & FORMS
    assert not PREPARED & FORMS
