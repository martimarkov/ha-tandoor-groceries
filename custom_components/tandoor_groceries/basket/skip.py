"""The foods that are never shopping: recipe water and the like (PLAN.md 4.22).

Pure: no Home Assistant imports. The options' ``skip_foods`` are patterns, matched against a
food's name and its plural with ``fnmatch`` rules (``*`` stands for anything, ``?`` for one
character) and without regard to case or to extra spaces. The whole name has to match, so
"water" skips a food called "Water" and not "Coconut Water", and "water for *" skips "Water for
the Rice".
"""

from __future__ import annotations

from collections.abc import Iterable
from fnmatch import fnmatchcase

from ..tandoor.models import Food


def _folded(text: str) -> str:
    """Lower case, with runs of spaces made one."""
    return " ".join(text.casefold().split())


def skip_pattern(food: Food, patterns: Iterable[str]) -> str | None:
    """The first pattern the food's name or plural matches, as it was written; else None."""
    names = [_folded(name) for name in (food.name, food.plural_name) if name]
    for pattern in patterns:
        folded = _folded(pattern)
        if folded and any(fnmatchcase(name, folded) for name in names):
            return pattern
    return None


def is_skipped(food: Food, patterns: Iterable[str]) -> bool:
    """The food matches one of the patterns, so it is left out of the basket."""
    return skip_pattern(food, patterns) is not None
