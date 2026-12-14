"""Does the product the search picked look like the food? (PLAN.md 4.22)

Pure: no Home Assistant imports. A search for "Creme Fraiche" can end on a mushroom risotto and
one for "Garlic Clove" on garlic granules, and nothing in the search says so. ``match_doubts`` is
the one small test of a food against the product a search chose: it returns why the pair looks
unlikely, or None when nothing looks wrong. It is a prompt to look, never a refusal.

Both names are put through the same steps: accents folded ("Crème" is "creme"), lower case,
punctuation and apostrophes taken out, then split into words. Dropped before any comparing are
the words that say nothing about the food: stop words ("for", "the", "of", "and", "es"), pack
sizes ("500g", "1.25kg", "10 x 10g"), and shop and range names ("Sainsbury's", "Stamford
Street Co.", "Taste the Difference"). Simple plurals are folded, so "naans" is "naan". The
tests, in this order, the first that holds wins:

1. ``no_common_word``: no word of the food is in the product's name;
2. ``not_food``: the product's name has a word of ``NON_FOOD`` that the food's name lacks (a hair
   mask found for "Water for the Rice");
3. ``ready_meal``: it has a word of ``PREPARED`` that the food's name lacks (a risotto found for
   "Creme Fraiche");
4. ``different_form``: it has a word of ``FORMS`` that the food's name lacks (granules found for
   "Garlic Clove", gherkins for "Dill").

A word the food's name has itself is never held against the product: "Chilli Powder" may be
found for "Chilli Powder".
"""

from __future__ import annotations

import re
import unicodedata
from typing import Final, Literal

type DoubtReason = Literal["no_common_word", "not_food", "ready_meal", "different_form"]
NO_COMMON_WORD: Final = "no_common_word"
NOT_FOOD: Final = "not_food"
READY_MEAL: Final = "ready_meal"
DIFFERENT_FORM: Final = "different_form"
DOUBT_REASONS: Final[tuple[DoubtReason, ...]] = (
    NO_COMMON_WORD,
    NOT_FOOD,
    READY_MEAL,
    DIFFERENT_FORM,
)
"""Every reason ``match_doubts`` gives; the card has a sentence for each (the card's DOUBTS)."""

# A first cut, made from one real week at Sainsbury's (PLAN.md 4.22), not a finished list: add to
# it when a wrong match gets through, and take from it when a right one is flagged.

NON_FOOD: Final = frozenset(
    "hair shampoo conditioner mask lotion soap cleaner detergent bleach toothpaste deodorant "
    "shower moisturiser fabric nappy pet dog cat".split()
)
"""Words of things that are not food (singular; a plural counts too)."""

PREPARED: Final = frozenset(
    "risotto lasagne lasagna curry soup pie pizza sandwich ready meal bake kit casserole stew "
    "quiche pasty burger".split()
)
"""Words of ready meals and prepared dishes, which the food wasn't asking for."""

FORMS: Final = frozenset(
    "granule powder flake cube pickled pickle gherkin brine dried dehydrated seasoning".split()
)
"""Words of another form of the food: dried, ground, pickled, in cubes (singular)."""

# Words that carry no meaning about the food, as ``_stem`` leaves them (singular).
_STOP: Final = frozenset("a an and or the of for in with to from on by at per es".split())
_UNITS: Final = frozenset(
    "g kg mg ml cl l lt ltr litre liter pint oz lb x pack pk pc pcs each".split()
)
_SHOP: Final = frozenset("sainsbury stamford street co basic organic".split())
_PHRASES: Final = ("taste the difference", "so organic", "ready salted", "be good to yourself")
"""Ranges and flavours that would read as other words: "Ready Salted" crisps aren't a ready meal."""
_NOISE: Final = _STOP | _UNITS | _SHOP

_NOT_WORD = re.compile(r"[^a-z0-9 ]+")
_IRREGULAR = {"leaves": "leaf", "loaves": "loaf", "halves": "half"}


def _stem(word: str) -> str:
    """Fold simple English plurals: onions → onion, tomatoes → tomato, berries → berry."""
    if word in _IRREGULAR:
        return _IRREGULAR[word]
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 4 and word.endswith("oes"):
        return word[:-2]
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        return word[:-1]
    return word


def _tokens(name: str) -> frozenset[str]:
    """The words of a name that say something about the food, plurals folded."""
    folded = unicodedata.normalize("NFKD", name.casefold())
    text = "".join(char for char in folded if not unicodedata.combining(char))
    text = _NOT_WORD.sub(" ", text.replace("'", "").replace("\u2019", ""))
    text = f" {' '.join(text.split())} "
    for phrase in _PHRASES:
        text = text.replace(f" {phrase} ", " ")
    stems = (_stem(word) for word in text.split() if len(word) > 1 and not word[0].isdigit())
    return frozenset(stem for stem in stems if stem not in _NOISE)


_NON_FOOD: Final = frozenset(_stem(word) for word in NON_FOOD)
_PREPARED: Final = frozenset(_stem(word) for word in PREPARED)
_FORMS: Final = frozenset(_stem(word) for word in FORMS)


def match_doubts(food_name: str, product_name: str) -> DoubtReason | None:
    """Why the product doesn't look like the food (see the module notes), or None.

    Nothing is said when either name has no words left once the noise is taken out.
    """
    food = _tokens(food_name)
    product = _tokens(product_name)
    if not food or not product:
        return None
    if food.isdisjoint(product):
        return NO_COMMON_WORD
    if (product & _NON_FOOD) - food:
        return NOT_FOOD
    if (product & _PREPARED) - food:
        return READY_MEAL
    if (product & _FORMS) - food:
        return DIFFERENT_FORM
    return None
