"""Choosing a product for a food, and how many packs to buy (PLAN.md 5.2 and 5.3).

Pure: no Home Assistant imports and no I/O.

**Choosing.** Candidates explicitly out of stock (``in_stock: false``) or without a price are
dropped; unknown stock (``null``) is kept and flagged. The rest are ranked by:

1. word overlap with the query (the food's name, or its search hint): the share of the
   query's words found in the product's name, with simple plurals folded ("onion" matches
   "Onions", "tomato" matches "Tomatoes");
2. how little would be left over at the needed amount, to the nearest 5% of the need, so
   that labels such as "1.13L" and "1.136L" for the same 2-pint bottle don't decide it (a
   candidate whose packs can't be counted against the need comes after every one that can);
3. price per unit of the need (per g, ml, piece or item; per pack content when the amount is 0);
4. the shop's own order.

The best is chosen and flagged NEW; the rest are kept as alternatives.

**Counting packs.** The need is the line's amount and unit:

- g/kg, ml/l or pieces against a pack of the same kind: ``ceil(need ÷ pack)``. g↔kg and ml↔l
  are the only conversions;
- the count unit and no unit mean pieces, which a counted pack ("6 Pack", "2 Pack 300g",
  loose or "each") can meet; a need in tins or jars counts the items in a pack ("4 x 400g" is 4);
- anything else: 1 pack, flagged "check quantity";
- more than 6 packs: flagged;
- an amount of 0 (typed "milk"): 1 pack.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum
from typing import Literal

from ..gateway.models import Product
from .packs import Pack, parse_pack

type NeedKind = Literal["mass", "volume", "pieces", "items", "other"]

MAX_QTY = 99
"""The gateway takes at most 99 of one product."""
MANY_PACKS = 6
"""More packs than this are flagged."""

# Need units the pack count understands, by kind and factor to g or ml.
_NEED_UNITS: dict[str, tuple[NeedKind, float]] = {
    "g": ("mass", 1.0),
    "gram": ("mass", 1.0),
    "grams": ("mass", 1.0),
    "kg": ("mass", 1000.0),
    "kilogram": ("mass", 1000.0),
    "kilograms": ("mass", 1000.0),
    "ml": ("volume", 1.0),
    "millilitre": ("volume", 1.0),
    "millilitres": ("volume", 1.0),
    "milliliter": ("volume", 1.0),
    "milliliters": ("volume", 1.0),
    "l": ("volume", 1000.0),
    "litre": ("volume", 1000.0),
    "litres": ("volume", 1000.0),
    "liter": ("volume", 1000.0),
    "liters": ("volume", 1000.0),
    "piece": ("pieces", 1.0),
    "pieces": ("pieces", 1.0),
    "tin": ("items", 1.0),
    "tins": ("items", 1.0),
    "can": ("items", 1.0),
    "cans": ("items", 1.0),
    "jar": ("items", 1.0),
    "jars": ("items", 1.0),
}

# Words that say nothing about the product.
_STOPWORDS = frozenset({"a", "and", "in", "of", "the", "with"})
_WORD = re.compile(r"[a-z0-9]+")
# Pack counts are worked out to this many decimals, so float noise can't add a pack.
_PLACES = 6
# Leftovers are ranked in steps of this share of the need.
_LEFTOVER_STEP = 0.05


class Flag(StrEnum):
    """Why a basket line needs a look before approval."""

    NEW = "new"
    """Chosen by search: not a remembered product."""
    CHECK_QUANTITY = "check_quantity"
    """The packs couldn't be counted against the need, so 1 was taken."""
    MANY_PACKS = "many_packs"
    """More than 6 packs."""
    STOCK_UNKNOWN = "stock_unknown"
    """The shop doesn't say whether it is in stock."""
    USUAL_UNAVAILABLE = "usual_unavailable"
    """The remembered product is gone, out of stock or has no price; this one was searched."""


@dataclass(frozen=True, slots=True)
class Need:
    """How much of a food a line needs: in g, ml, pieces or items (tins, jars), or other."""

    amount: float
    """In g, ml, pieces or items; for "other", in the line's own unit. 0: typed with no amount."""
    kind: NeedKind
    unit: str
    """The unit as the line has it."""


def need_for(amount: float, unit: str | None, *, is_count_unit: bool = False) -> Need:
    """Return the need for an amount in a Tandoor unit; no unit or the count unit is pieces."""
    name = (unit or "").strip()
    if is_count_unit or not name:
        return Need(max(0.0, amount), "pieces", name or "piece")
    kind, factor = _NEED_UNITS.get(name.casefold(), ("other", 1.0))
    return Need(max(0.0, amount) * factor, kind, name)


@dataclass(frozen=True, slots=True)
class PackCount:
    """How many packs to buy, what would be left over, and any flags."""

    qty: int
    leftover: float | None
    """In the need's unit (g, ml, pieces or items); None when the packs couldn't be counted."""
    flags: frozenset[Flag] = frozenset()


def per_pack(need: Need, pack: Pack | None) -> float | None:
    """How much of the need one pack meets, in the need's unit; None if it can't be counted."""
    if pack is None:
        return None
    match need.kind:
        case "mass" | "volume" if pack.dimension == need.kind:
            return pack.total
        case "pieces" if pack.dimension == "count" or pack.counted:
            return float(pack.items)
        case "items":
            return float(pack.items)
    return None


def pack_count(need: Need, pack: Pack | None) -> PackCount:
    """Return how many packs meet the need (PLAN.md 5.3)."""
    if need.amount <= 0:
        return PackCount(1, 0.0)
    each = per_pack(need, pack)
    if not each:
        return PackCount(1, None, frozenset({Flag.CHECK_QUANTITY}))
    exact = round(need.amount / each, _PLACES)
    qty = max(1, math.ceil(exact))
    flags: set[Flag] = set()
    if qty > MAX_QTY:
        qty = MAX_QTY
        flags.add(Flag.CHECK_QUANTITY)
    if qty > MANY_PACKS:
        flags.add(Flag.MANY_PACKS)
    leftover = max(0.0, round(qty * each - need.amount, _PLACES))
    return PackCount(qty, leftover, frozenset(flags))


# -- choosing ---------------------------------------------------------------------------------


def _stem(word: str) -> str:
    """Fold simple English plurals: onions → onion, tomatoes → tomato, berries → berry."""
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 4 and word.endswith("oes"):
        return word[:-2]
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        return word[:-1]
    return word


def words(text: str) -> frozenset[str]:
    """The text's words, lower case, plurals folded, without words like "and" or "of"."""
    return frozenset(
        _stem(w) for w in _WORD.findall(text.casefold()) if w not in _STOPWORDS
    )


def overlap(query: str, name: str) -> float:
    """The share of the query's words found in the product's name, from 0 to 1."""
    wanted = words(query)
    if not wanted:
        return 0.0
    return len(wanted & words(name)) / len(wanted)


def usable(product: Product) -> bool:
    """A candidate can be chosen unless it is explicitly out of stock or has no price."""
    return product.in_stock is not False and product.price is not None


@dataclass(frozen=True, slots=True)
class Match:
    """A product considered for a need: how many packs, and how well it fits."""

    product: Product
    pack: Pack | None
    qty: int
    leftover: float | None
    score: float
    """Word overlap with the query, 0 to 1."""
    flags: frozenset[Flag] = field(default_factory=frozenset)

    @property
    def unit_price(self) -> Decimal:
        """The price of one pack (always known: candidates without a price are dropped)."""
        if self.product.price is None:
            raise ValueError(f"{self.product.product_uid} has no price")
        return self.product.price

    @property
    def line_total(self) -> Decimal:
        """What ``qty`` packs cost."""
        return self.unit_price * self.qty


def match(
    product: Product, need: Need, query: str, *, quantity: int | None = None
) -> Match:
    """Count packs of ``product`` for ``need``; ``quantity`` (a fixed rule) wins over the count."""
    pack = parse_pack(product.size, product.name, product.unit_price)
    if quantity is not None:
        count = PackCount(max(1, min(MAX_QTY, quantity)), None)
    else:
        count = pack_count(need, pack)
    flags = set(count.flags)
    if product.in_stock is None:
        flags.add(Flag.STOCK_UNKNOWN)
    return Match(
        product=product,
        pack=pack,
        qty=count.qty,
        leftover=count.leftover,
        score=overlap(query, product.name),
        flags=frozenset(flags),
    )


def _unit_cost(m: Match, need: Need) -> float:
    """Price per unit of the need, or per unit of the pack's content when that can't be said."""
    price = float(m.unit_price)
    if need.amount > 0 and (each := per_pack(need, m.pack)):
        return price / each
    if m.pack is not None:
        if m.pack.total:
            return price / m.pack.total
        return price / m.pack.items
    if m.product.unit_price is not None and m.product.unit_price.price is not None:
        return float(m.product.unit_price.price)
    return price


def _leftover_rank(m: Match, need: Need) -> tuple[bool, int]:
    """Countable before uncountable, then the leftover in steps of 5% of the need."""
    if m.leftover is None:
        return True, 0
    if need.amount <= 0:
        return False, 0
    return False, round(m.leftover / need.amount / _LEFTOVER_STEP)


def rank(query: str, need: Need, candidates: Iterable[Product]) -> list[Match]:
    """Return the usable candidates as matches, best first."""
    matches = [(i, match(p, need, query)) for i, p in enumerate(candidates) if usable(p)]
    matches.sort(
        key=lambda im: (
            -im[1].score,
            _leftover_rank(im[1], need),
            _unit_cost(im[1], need),
            im[0],
        )
    )
    return [m for _, m in matches]


def choose(
    query: str, need: Need, candidates: Iterable[Product]
) -> tuple[Match | None, tuple[Match, ...]]:
    """Return the best candidate, flagged NEW, and the rest as alternatives (best first)."""
    ranked = rank(query, need, candidates)
    if not ranked:
        return None, ()
    best = ranked[0]
    chosen = Match(
        product=best.product,
        pack=best.pack,
        qty=best.qty,
        leftover=best.leftover,
        score=best.score,
        flags=best.flags | {Flag.NEW},
    )
    return chosen, tuple(ranked[1:])
