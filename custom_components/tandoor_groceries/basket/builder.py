"""The basket proposal: the open shopping lines turned into shop products (PLAN.md 5.2 to 5.4).

``async_build_proposal`` takes the merged shopping lines (shopping/merge.py) and asks the
gateway twice at most: one ``lookup`` for the remembered products, one ``search_batch`` for
everything else.

- **Left out, and listed:** ticked lines; covered lines ("have enough": the Pantry holds all
  of it); "check units" lines, unless their food is in ``buy_anyway`` (then the whole need is
  bought, the Pantry ignored); and **skipped** lines, whose food matches one of the options'
  ``skip_foods`` (skip.py: recipe water and the like). A skipped food is never searched or
  priced, doesn't hold the basket in review, and leaves Tandoor alone. The patterns a basket was
  built with are kept with it (``Proposal.skip``), so changing it later puts it together the
  same way. Decisions made on the card leave out more (below).
- **Remembered foods** are re-priced by product id. A product that is gone, out of stock or
  without a price is searched for instead, flagged "usual product unavailable". A fixed
  quantity rule wins over the pack count.
- **Other foods** are searched for (5 candidates each), by the food's search words if it has
  some (memory.py), else the remembered product's search hint if there is one, else the food's
  name. A failed query leaves its lines unmatched, with the reason; if the whole search fails,
  the gateway's error is raised.
- **The pack choice** ("cheapest" or "least left over", matching.py) is the food's own, saved
  in the memory, else the basket's ``pack_choice``.
- **Two foods on one product** become one line (and, until confirmed, are flagged
  ``shared_product``). When all their needs are in the same kind of
  unit and the packs can be counted, the packs are counted again for the combined need;
  otherwise their quantities are added. The first food's pack choice is the line's.

The result is a ``Proposal``. Its ``fingerprint`` is a SHA-256 over the retailer, the slot and
its delivery price, and every line's foods, product, quantity and unit price: any change to the
basket changes it, so does a change to the slot's price. ``Proposal.spend`` is what the spending
limit is held against: the goods plus the delivery charge that counts (``Proposal.delivery``,
worked out by ``delivery.delivery_charge``: the slot's listed price, or at Sainsbury's below the
free-delivery threshold the low-basket charge). When that charge is not the listed price it is in
the fingerprint too, so approving or a notification made under other options is refused; for every
other basket the fingerprint is what it was before the rule.
``Proposal.prepare_body`` gives the exact /v1/prepare body.

**Doubting a match.** A product a search chose is held against its food's name by
``similarity.match_doubts``; a line it looks wrong for is flagged ``unlikely_match`` and each
food's reason is kept on the line (``ProposalLine.doubts``). A line with several foods is
checked once for each food, and flagged ``shared_product`` as well, until all its foods have the
product confirmed. Neither flag is raised for a product that was remembered or chosen on the
card (the user already decided), for a food the user gave search words (or that has a remembered
search hint), or for a line confirmed on the card in this basket. Both need a look before
approval, like the other review flags, and confirming the line settles them.

**Changing a basket** (the card's actions, runner.py). A proposal keeps what it was built from:
the shopping lines, each food's ``Sourcing`` (its remembered product as looked up, or the
search's query and candidates) and the ``Decisions`` made on the card. An action changes one
food's sourcing (another product, a new search) or a decision, and ``Proposal.changed`` puts the
basket together again with ``assemble``, as a build does but without asking the gateway: the
lines, the totals, the flags and the fingerprint all follow. The decisions:

- a "check units" food bought anyway, or left out as ``have_enough``;
- a food left out ``this_week`` ("Just this week"; Tandoor is untouched), or ``on_hand`` ("We
  have it": on hand in Tandoor, and its lines there are gone);
- a line's number of packs, for this basket only. It settles "check quantity", "many packs"
  and "sold by weight", and holds for the line's product and foods: it lapses when either
  changes;
- a line's product confirmed. It settles "new", "usual product unavailable", "stock
  unknown", "unlikely match" and "shared product".

**A line with several foods.** The actions name a food. Confirming a line and setting its
packs act on the whole line holding the food. The others change that food only (choosing its
product, forgetting it, its search words, leaving it out, a "check units" decision): a line it
shared is counted again, and priced, for the foods left on it.

``Proposal.as_dict`` and ``from_dict`` save it as JSON and read it back (runner.py keeps it in
Home Assistant's storage, so the basket outlives a restart). Kept: what the basket shows and
approves (each line's product, quantity, unit price, flags and source, and for each shopping
line its food, unit, need, have and buy), and what it was built from (the shopping lines, each
food's sourcing, so also the other products a line can switch to, and the decisions). Not
kept: the Tandoor entries behind a line. A basket saved before (version 0.1) has no
``shopping``: it is shown as it was, and can't be changed (``editable``).

No Home Assistant imports: the memory is anything with ``get(retailer, food_id)``,
``pack_choice(food_id)`` and ``search_words(food_id)``.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from decimal import Decimal
from typing import Any, Literal

from ..gateway.api import GatewayClient, PrepareLine, clean_query, prepare_body
from ..gateway.models import LookupResult, Product, QueryError, UnitPrice
from ..shopping.merge import ShoppingLine
from ..tandoor.models import Food
from .delivery import LOW_BASKET, DeliveryRule, delivery_charge
from .matching import (
    MANY_PACKS,
    MAX_QTY,
    Flag,
    Match,
    Need,
    PackChoice,
    PackCount,
    choose,
    match,
    need_for,
    pack_count,
    per_pack,
    rank,
)
from .ai_check import MAX_OTHERS, AiVerdict, AskLine, Candidate
from .memory import Remembered
from .similarity import DOUBT_REASONS, DoubtReason, match_doubts
from .skip import is_skipped, skip_pattern

SEARCH_CANDIDATES = 5

REVIEW_FLAGS = frozenset(
    {
        Flag.CHECK_QUANTITY,
        Flag.MANY_PACKS,
        Flag.USUAL_UNAVAILABLE,
        Flag.STOCK_UNKNOWN,
        Flag.SOLD_BY_WEIGHT,
        Flag.UNLIKELY_MATCH,
        Flag.SHARED_PRODUCT,
        Flag.AI_DOUBT,
    }
)
"""The flags that need a look before approval. NEW doesn't: approving confirms new products."""

QUANTITY_FLAGS = frozenset({Flag.CHECK_QUANTITY, Flag.MANY_PACKS, Flag.SOLD_BY_WEIGHT})
"""What a number of packs set on the card settles."""

CONFIRM_FLAGS = frozenset(
    {
        Flag.NEW,
        Flag.USUAL_UNAVAILABLE,
        Flag.STOCK_UNKNOWN,
        Flag.UNLIKELY_MATCH,
        Flag.SHARED_PRODUCT,
        Flag.AI_DOUBT,
    }
)
"""What confirming a line's product on the card settles."""

_AI_ORDER = ("right", "unsure", "wrong")
"""The AI check's verdicts, the least doubtful first."""

NO_NAME = "There is no name to search for"

type Source = Literal["memory", "search"]
type LeftOutReason = Literal[
    "ticked", "on_hand", "covered", "this_week", "check_units", "have_enough", "skipped"
]
LEFT_OUT_REASONS: tuple[LeftOutReason, ...] = (
    "ticked",
    "on_hand",
    "covered",
    "this_week",
    "check_units",
    "have_enough",
    "skipped",
)
type UnmatchedReason = Literal["search_failed", "nothing_found", "none_available"]
UNMATCHED_REASONS: tuple[UnmatchedReason, ...] = (
    "search_failed",
    "nothing_found",
    "none_available",
)
type UnitDecision = Literal["buy_anyway", "have_enough"]
UNIT_DECISIONS: tuple[UnitDecision, ...] = ("buy_anyway", "have_enough")


@dataclass(frozen=True, slots=True)
class LeftOut:
    """A shopping line not in the basket, and why.

    ``ticked`` in Tandoor; ``on_hand`` ("We have it"); ``covered`` (the Pantry holds all of it);
    ``this_week`` ("Just this week"); ``check_units`` (in units the Pantry doesn't match, not
    decided yet); ``have_enough`` (decided so); ``skipped`` (the food matches the options'
    ``skip_foods``: never shopping).
    """

    line: ShoppingLine
    reason: LeftOutReason


@dataclass(frozen=True, slots=True)
class Unmatched:
    """A shopping line no product was found for."""

    line: ShoppingLine
    query: str
    reason: UnmatchedReason
    message: str
    error: QueryError | None = None
    """The gateway's error for a failed search."""
    flags: frozenset[Flag] = frozenset()
    """USUAL_UNAVAILABLE when a remembered product was gone and the search found nothing."""


@dataclass(frozen=True, slots=True)
class Doubt:
    """Why one food of a line looks unlikely to want the line's product (``match_doubts``)."""

    food_id: int
    food: str
    reason: DoubtReason

    def as_dict(self) -> dict[str, Any]:
        """The doubt as JSON."""
        return {"food_id": self.food_id, "food": self.food, "reason": self.reason}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Doubt:
        """Read a doubt saved by ``as_dict``."""
        if data["reason"] not in DOUBT_REASONS:
            raise ValueError(f"Unknown reason {data['reason']!r}")
        return cls(int(data["food_id"]), str(data["food"]), data["reason"])


@dataclass(frozen=True, slots=True)
class ProposalLine:
    """One product in the basket, for one or more foods."""

    lines: tuple[ShoppingLine, ...]
    """The shopping lines it buys for."""
    product: Product
    qty: int
    unit_price: Decimal
    source: Source
    """memory: a product used as is (remembered, or chosen on the card); search: chosen by
    search (also when merged with one)."""
    flags: frozenset[Flag] = frozenset()
    alternatives: tuple[Match, ...] = ()
    """The other products its foods' searches found, usable, each once, best first."""
    query: str | None = None
    """What was searched, for lines found by search."""
    pack_choice: PackChoice = PackChoice.CHEAPEST
    """How the product was chosen: the first food's own pack choice, else the basket's."""
    doubts: tuple[Doubt, ...] = ()
    """The foods the product looks unlikely for, and why (with ``UNLIKELY_MATCH`` in ``flags``)."""
    ai: tuple[AiVerdict, ...] = ()
    """What the AI check said about this product for the line's foods, one for each food it was
    asked about (``AI_DOUBT`` in ``flags`` when one of them doubts it)."""

    @property
    def ai_verdict(self) -> AiVerdict | None:
        """The verdict the card shows for the line: the most doubtful of its foods'."""
        return max(self.ai, key=lambda verdict: _AI_ORDER.index(verdict.verdict), default=None)

    @property
    def product_uid(self) -> str:
        """The shop's product id."""
        return self.product.product_uid

    @property
    def food_ids(self) -> tuple[int, ...]:
        """The Tandoor foods it buys for, each once."""
        return tuple(dict.fromkeys(line.food.id for line in self.lines))

    @property
    def food_names(self) -> tuple[str, ...]:
        """The foods' names, each once."""
        return tuple(dict.fromkeys(line.food.name for line in self.lines))

    @property
    def key(self) -> tuple[str, frozenset[int]]:
        """Its product and foods: what a number of packs set on the card is kept for."""
        return self.product_uid, frozenset(self.food_ids)

    @property
    def line_total(self) -> Decimal:
        """What ``qty`` packs cost."""
        return self.unit_price * self.qty

    @property
    def needs_review(self) -> bool:
        """A flag other than NEW is on it (``REVIEW_FLAGS``)."""
        return bool(self.flags & REVIEW_FLAGS)

    def as_dict(self) -> dict[str, Any]:
        """The line as JSON (its alternatives come from the proposal's sourcing)."""
        return {
            "lines": [_shopping_line_dict(line) for line in self.lines],
            "product": _product_dict(self.product),
            "qty": self.qty,
            "unit_price": str(self.unit_price),
            "source": self.source,
            "flags": sorted(self.flags),
            "query": self.query,
            "pack_choice": self.pack_choice.value,
            "doubts": [doubt.as_dict() for doubt in self.doubts],
            "ai": [verdict.as_dict() for verdict in self.ai],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ProposalLine:
        """Read a line saved by ``as_dict``."""
        source = data["source"]
        if source not in ("memory", "search"):
            raise ValueError(f"Unknown source {source!r}")
        return cls(
            lines=tuple(_shopping_line(line) for line in data["lines"]),
            product=_product(data["product"]),
            qty=int(data["qty"]),
            unit_price=Decimal(data["unit_price"]),
            source=source,
            flags=frozenset(Flag(flag) for flag in data.get("flags", ())),
            query=data.get("query"),
            pack_choice=PackChoice(data.get("pack_choice", PackChoice.CHEAPEST)),
            doubts=tuple(Doubt.from_dict(doubt) for doubt in data.get("doubts") or ()),
            ai=_saved_verdicts(data.get("ai")),
        )


@dataclass(frozen=True, slots=True)
class Sourcing:
    """Where one food's product comes from; kept so the basket can be put together again.

    Either a product used as is, whatever the food's lines need (``product``: the remembered
    one as looked up, or one chosen on the card), or else what the search for ``query`` found
    (``candidates``, at most 5), the best of which is chosen for each of the food's lines. The
    candidates stay when a product is chosen: they are the line's other choices.
    """

    food_id: int
    query: str
    """What was searched for; for a product used as is, what its name is scored against."""
    pack_choice: PackChoice = PackChoice.CHEAPEST
    """The food's own pack choice, else the basket's."""
    product: Product | None = None
    fixed: int | None = None
    """The remembered product's fixed number of packs, if it has one."""
    confirmed: bool = False
    """``product`` is confirmed in the memory."""
    candidates: tuple[Product, ...] = ()
    error: QueryError | None = None
    """Why the search failed."""
    searched: bool = True
    """False when there was nothing to search for (a blank name)."""
    usual_unavailable: bool = False
    """The remembered product was gone, out of stock or without a price, so it was searched."""
    own_words: bool = False
    """``query`` is the food's own search words, or its remembered search hint: the user steered
    the search, so what it finds isn't doubted."""

    @property
    def source(self) -> Source:
        """memory: a product used as is; search: chosen from the candidates."""
        return "memory" if self.product is not None else "search"

    def using(self, product: Product, *, fixed: int | None = None) -> Sourcing:
        """Use ``product`` as is from now on, confirmed (it was chosen or confirmed)."""
        return replace(
            self,
            product=product,
            fixed=fixed,
            confirmed=True,
            error=None,
            searched=True,
            usual_unavailable=False,
        )

    def as_dict(self) -> dict[str, Any]:
        """The sourcing as JSON."""
        return {
            "food_id": self.food_id,
            "query": self.query,
            "pack_choice": self.pack_choice.value,
            "product": _product_dict(self.product) if self.product is not None else None,
            "fixed": self.fixed,
            "confirmed": self.confirmed,
            "candidates": [_product_dict(product) for product in self.candidates],
            "error": _query_error_dict(self.error) if self.error is not None else None,
            "searched": self.searched,
            "usual_unavailable": self.usual_unavailable,
            "own_words": self.own_words,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Sourcing:
        """Read a sourcing saved by ``as_dict``."""
        fixed = data.get("fixed")
        if fixed is not None and (
            not isinstance(fixed, int) or isinstance(fixed, bool) or not 1 <= fixed <= MAX_QTY
        ):
            raise ValueError(f"Not a number of packs: {fixed!r}")
        product = data.get("product")
        error = data.get("error")
        return cls(
            food_id=int(data["food_id"]),
            query=str(data["query"]),
            pack_choice=PackChoice(data.get("pack_choice", PackChoice.CHEAPEST)),
            product=_product(product) if product is not None else None,
            fixed=fixed,
            confirmed=data.get("confirmed") is True,
            candidates=tuple(_product(candidate) for candidate in data.get("candidates", ())),
            error=_query_error(error) if error is not None else None,
            searched=data.get("searched", True) is not False,
            usual_unavailable=data.get("usual_unavailable") is True,
            own_words=data.get("own_words") is True,
        )


@dataclass(frozen=True, slots=True)
class Decisions:
    """What was decided on the card for this basket. A new build starts with none."""

    units: Mapping[int, UnitDecision] = field(default_factory=dict)
    """A "check units" food bought anyway (its whole need, the Pantry ignored), or have enough."""
    this_week: frozenset[int] = frozenset()
    """Foods left out of this basket only ("Just this week")."""
    on_hand: frozenset[int] = frozenset()
    """Foods set on hand in Tandoor ("We have it")."""
    quantities: Mapping[tuple[str, frozenset[int]], int] = field(default_factory=dict)
    """A line's number of packs, by its product and foods (``ProposalLine.key``)."""
    confirmed: Mapping[int, str] = field(default_factory=dict)
    """A food's product confirmed on the card, by product id."""

    def as_dict(self) -> dict[str, Any]:
        """The decisions as JSON."""
        return {
            "units": {str(food_id): units for food_id, units in sorted(self.units.items())},
            "this_week": sorted(self.this_week),
            "on_hand": sorted(self.on_hand),
            "quantities": [
                {"product_uid": uid, "food_ids": sorted(foods), "qty": qty}
                for (uid, foods), qty in sorted(
                    self.quantities.items(), key=lambda item: (item[0][0], sorted(item[0][1]))
                )
            ],
            "confirmed": {str(food_id): uid for food_id, uid in sorted(self.confirmed.items())},
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Decisions:
        """Read decisions saved by ``as_dict``."""
        units: dict[int, UnitDecision] = {}
        for food_id, decision in (data.get("units") or {}).items():
            if decision not in UNIT_DECISIONS:
                raise ValueError(f"Unknown decision {decision!r}")
            units[int(food_id)] = decision
        quantities: dict[tuple[str, frozenset[int]], int] = {}
        for item in data.get("quantities") or ():
            qty = item["qty"]
            if not isinstance(qty, int) or isinstance(qty, bool) or not 1 <= qty <= MAX_QTY:
                raise ValueError(f"Not a number of packs: {qty!r}")
            foods = frozenset(int(food_id) for food_id in item["food_ids"])
            quantities[(str(item["product_uid"]), foods)] = qty
        return cls(
            units=units,
            this_week=frozenset(int(food_id) for food_id in data.get("this_week") or ()),
            on_hand=frozenset(int(food_id) for food_id in data.get("on_hand") or ()),
            quantities=quantities,
            confirmed={
                int(food_id): str(uid) for food_id, uid in (data.get("confirmed") or {}).items()
            },
        )


@dataclass(frozen=True, slots=True)
class Proposal:
    """A basket to approve."""

    retailer: str
    slot_id: str | None
    lines: tuple[ProposalLine, ...]
    left_out: tuple[LeftOut, ...] = ()
    unmatched: tuple[Unmatched, ...] = ()
    total: Decimal = Decimal(0)
    fingerprint: str = field(default="")
    shopping: tuple[ShoppingLine, ...] | None = None
    """The shopping lines it was built from; None for a basket saved by 0.1."""
    sourcing: Mapping[int, Sourcing] = field(default_factory=dict)
    """Each food's sourcing: every food it buys or didn't find, and any sourced since."""
    decisions: Decisions = field(default_factory=Decisions)
    slot_price: Decimal | None = None
    """The slot's delivery price as the slot list gave it when the basket was built; None for no
    slot, or one without a price."""
    delivery: Decimal | None = None
    """The delivery charge that counts against the limit (``delivery_charge``): ``slot_price``,
    or more for a small basket at Sainsbury's; None for no slot, or one without a price."""
    delivery_rule: DeliveryRule | None = None
    """The low-basket numbers ``delivery`` was worked out with (the options; not saved)."""
    skip: tuple[str, ...] = ()
    """The patterns of the foods left out as ``skipped`` (the options when it was built; saved)."""
    ai: Mapping[int, AiVerdict] = field(default_factory=dict)
    """What the AI check said, by food id (basket/ai_check.py): kept across the card's changes. A
    verdict shows on a line only while the line still has the product it was given for, and
    nobody has settled that product (``_ai_verdicts``)."""

    @property
    def spend(self) -> Decimal:
        """What the spending limit is held against: the goods plus the delivery charge."""
        return self.total + (self.delivery or Decimal(0))

    @property
    def delivery_note(self) -> Literal["low_basket"] | None:
        """``low_basket`` when the delivery charge counted is the low-basket charge, not the
        slot's listed price."""
        if self.delivery is not None and self.slot_price is not None:
            return LOW_BASKET if self.delivery > self.slot_price else None
        return None

    @property
    def short_fingerprint(self) -> str:
        """The fingerprint's first 8 characters, shown on the card and in the notification."""
        return self.fingerprint[:8]

    @property
    def editable(self) -> bool:
        """It knows what it was built from, so the card's actions can change it."""
        return self.shopping is not None

    @property
    def to_check(self) -> int:
        """How many things need a look before approval (the one count of them).

        Each line with a flag other than NEW, each food whose "check units" line is not decided
        yet, and each food not found. NEW lines don't count: approving confirms them.
        """
        return (
            sum(line.needs_review for line in self.lines)
            + len({item.line.food.id for item in self.left_out if item.reason == "check_units"})
            + len({item.line.food.id for item in self.unmatched})
        )

    @property
    def needs_review(self) -> bool:
        """Something needs a look before approval: the basket is "review", not "ready"."""
        return self.to_check > 0

    @property
    def ai_checked(self) -> int:
        """How many lines carry a verdict of the AI check."""
        return sum(bool(line.ai) for line in self.lines)

    @property
    def ai_doubts(self) -> int:
        """How many lines the AI check doubts and nobody has settled."""
        return sum(Flag.AI_DOUBT in line.flags for line in self.lines)

    def foods(self) -> dict[int, Food]:
        """Every food the basket lists (bought, left out or not found), by id."""
        if self.shopping is not None:
            listed: Iterable[ShoppingLine] = self.shopping
        else:
            listed = [
                *(shopping for line in self.lines for shopping in line.lines),
                *(item.line for item in self.left_out),
                *(item.line for item in self.unmatched),
            ]
        foods: dict[int, Food] = {}
        for line in listed:
            foods.setdefault(line.food.id, line.food)
        return foods

    def is_confirmed(self, line: ProposalLine) -> bool:
        """Every food on the line has its product confirmed: in the memory, or on the card."""
        return all(
            _confirmed(food_id, line.product_uid, self.sourcing, self.decisions)
            for food_id in line.food_ids
        )

    def quantity_set(self, line: ProposalLine) -> bool:
        """Its number of packs was set on the card."""
        return line.key in self.decisions.quantities

    def ai_asks(self) -> tuple[AskLine, ...]:
        """What the AI check would ask about this basket: one entry for each food whose product a
        search chose and nobody has settled yet (basket/ai_check.py).

        Not a food whose product is used as is (remembered, or chosen or confirmed on the card),
        nor one the user steered with search words, nor one confirmed in this basket: the user
        has seen those, and the word rules leave them alone too. A food on two lines with
        different products is asked about once, for the first line. Each entry carries the
        recipes the food is for and up to five other products its search found.
        """
        asks: dict[int, AskLine] = {}
        for line in self.lines:
            for food_id in line.food_ids:
                source = self.sourcing.get(food_id)
                if (
                    food_id in asks
                    or source is None
                    or source.product is not None
                    or source.own_words
                    or self.decisions.confirmed.get(food_id) == line.product_uid
                ):
                    continue
                mine = [shopping for shopping in line.lines if shopping.food.id == food_id]
                recipes = dict.fromkeys(name for shopping in mine for name in shopping.recipe_names)
                others = _alternatives(mine, line.product_uid, self.sourcing)
                asks[food_id] = AskLine(
                    food_id=food_id,
                    food=mine[0].food.name,
                    recipes=tuple(recipes),
                    product_uid=line.product_uid,
                    product=line.product.name,
                    size=line.product.size,
                    others=tuple(
                        Candidate(other.product.product_uid, other.product.name)
                        for other in others[:MAX_OTHERS]
                    ),
                )
        return tuple(asks.values())

    def changed(
        self,
        *,
        sourcing: Mapping[int, Sourcing] | None = None,
        decisions: Decisions | None = None,
        ai: Mapping[int, AiVerdict] | None = None,
    ) -> Proposal:
        """The basket put together again with new sourcing, decisions or AI verdicts
        (``assemble``)."""
        if self.shopping is None:
            raise ValueError("A basket saved by version 0.1 can't be changed")
        return assemble(
            self.retailer,
            self.slot_id,
            self.shopping,
            self.sourcing if sourcing is None else sourcing,
            self.decisions if decisions is None else decisions,
            slot_price=self.slot_price,
            delivery_rule=self.delivery_rule,
            skip=self.skip,
            ai=self.ai if ai is None else ai,
        )

    def skipped_foods(self) -> tuple[tuple[Food, str], ...]:
        """The foods left out as ``skipped``, each once, with the pattern it matched."""
        found: dict[int, tuple[Food, str]] = {}
        for item in self.left_out:
            if item.reason == "skipped" and (pattern := skip_pattern(item.line.food, self.skip)):
                found.setdefault(item.line.food.id, (item.line.food, pattern))
        return tuple(found.values())

    def with_delivery_rule(self, rule: DeliveryRule | None) -> Proposal:
        """The basket under these low-basket numbers (the options, which may have changed since
        it was saved). A different delivery charge gives a new fingerprint; the same one keeps
        it, so a basket saved by an older version keeps its own."""
        charge = delivery_charge(rule, self.retailer, self.total, self.slot_price).counted
        if charge == self.delivery:
            return replace(self, delivery_rule=rule)
        return replace(
            self,
            delivery=charge,
            delivery_rule=rule,
            fingerprint=fingerprint(
                self.retailer, self.slot_id, self.lines, self.slot_price, charge
            ),
        )

    def prepare_body(
        self, approval_id: str, mode: str, limit: Decimal | int | float
    ) -> dict[str, Any]:
        """Return the exact /v1/prepare body for this basket, with each approved unit price."""
        return prepare_body(
            self.retailer,
            approval_id=approval_id,
            fingerprint=self.fingerprint,
            approved_total=self.total,
            limit=limit,
            lines=[PrepareLine(line.product_uid, line.qty, line.unit_price) for line in self.lines],
            mode=mode,
        )

    def as_dict(self) -> dict[str, Any]:
        """The basket as JSON; ``from_dict`` reads it back."""
        return {
            "retailer": self.retailer,
            "slot_id": self.slot_id,
            "slot_price": _money_text(self.slot_price),
            "delivery": _money_text(self.delivery),
            "total": str(self.total),
            "fingerprint": self.fingerprint,
            "lines": [line.as_dict() for line in self.lines],
            "left_out": [
                {"line": _shopping_line_dict(item.line), "reason": item.reason}
                for item in self.left_out
            ],
            "unmatched": [
                {
                    "line": _shopping_line_dict(item.line),
                    "query": item.query,
                    "reason": item.reason,
                    "message": item.message,
                    "flags": sorted(item.flags),
                }
                for item in self.unmatched
            ],
            "shopping": [_shopping_line_dict(line) for line in self.shopping]
            if self.shopping is not None
            else None,
            "sourcing": [sourcing.as_dict() for sourcing in self.sourcing.values()],
            "decisions": self.decisions.as_dict(),
            "skip_foods": list(self.skip),
            "ai": [verdict.as_dict() for verdict in self.ai.values()],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Proposal:
        """Read a basket saved by ``as_dict``. Raises KeyError, TypeError or ValueError.

        A basket saved by 0.1 has no shopping lines, sourcing or decisions: it reads, but it
        can't be changed.
        """
        left_out = []
        for item in data.get("left_out", ()):
            if item["reason"] not in LEFT_OUT_REASONS:
                raise ValueError(f"Unknown reason {item['reason']!r}")
            left_out.append(LeftOut(_shopping_line(item["line"]), item["reason"]))
        unmatched = []
        for item in data.get("unmatched", ()):
            if item["reason"] not in UNMATCHED_REASONS:
                raise ValueError(f"Unknown reason {item['reason']!r}")
            unmatched.append(
                Unmatched(
                    line=_shopping_line(item["line"]),
                    query=str(item["query"]),
                    reason=item["reason"],
                    message=str(item["message"]),
                    flags=frozenset(Flag(flag) for flag in item.get("flags", ())),
                )
            )
        shopping = data.get("shopping")
        sourcing: dict[int, Sourcing] = {}
        for item in data.get("sourcing") or ():
            found = Sourcing.from_dict(item)
            sourcing[found.food_id] = found
        lines = tuple(ProposalLine.from_dict(line) for line in data["lines"])
        if sourcing:
            lines = tuple(
                replace(line, alternatives=_alternatives(line.lines, line.product_uid, sourcing))
                for line in lines
            )
        slot_id = data.get("slot_id")
        slot_price = _money(data.get("slot_price"))
        return cls(
            retailer=str(data["retailer"]),
            slot_id=str(slot_id) if slot_id is not None else None,
            lines=lines,
            left_out=tuple(left_out),
            unmatched=tuple(unmatched),
            total=Decimal(data["total"]),
            fingerprint=str(data["fingerprint"]),
            shopping=tuple(_shopping_line(line) for line in shopping)
            if shopping is not None
            else None,
            sourcing=sourcing,
            decisions=Decisions.from_dict(data.get("decisions") or {}),
            slot_price=slot_price,
            # Saved before the rule existed: the listed price was what counted.
            delivery=_money(data["delivery"]) if "delivery" in data else slot_price,
            # Saved before the skip list existed: nothing was skipped.
            skip=tuple(str(pattern) for pattern in data.get("skip_foods") or ()),
            # Saved before the AI check existed: none was made.
            ai={verdict.food_id: verdict for verdict in _saved_verdicts(data.get("ai"))},
        )


def _saved_verdicts(data: Any) -> tuple[AiVerdict, ...]:
    """The AI verdicts of a saved basket; one that can't be read is left out."""
    verdicts: list[AiVerdict] = []
    for item in data if isinstance(data, list) else ():
        try:
            verdicts.append(AiVerdict.from_dict(item))
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
    return tuple(verdicts)


def _shopping_line_dict(line: ShoppingLine) -> dict[str, Any]:
    return {
        "food_id": line.food.id,
        "food": line.food.name,
        "plural_name": line.food.plural_name,
        "unit": line.unit,
        "is_count_unit": line.is_count_unit,
        "checked": line.checked,
        "need": line.need,
        "have": line.have,
        "buy": line.buy,
        "check_units": line.check_units,
    }


def _shopping_line(data: dict[str, Any]) -> ShoppingLine:
    """A saved shopping line: its food and amounts, without the Tandoor entries behind it."""
    plural = data.get("plural_name")
    return ShoppingLine(
        food=Food(
            id=int(data["food_id"]),
            name=str(data["food"]),
            plural_name=plural if isinstance(plural, str) else None,
        ),
        unit=str(data["unit"]),
        is_count_unit=bool(data["is_count_unit"]),
        checked=bool(data["checked"]),
        need=float(data["need"]),
        have=float(data["have"]),
        buy=float(data["buy"]),
        check_units=bool(data["check_units"]),
        entries=(),
    )


def _money_text(value: Decimal | None) -> str | None:
    return str(value) if value is not None else None


def _money(value: Any) -> Decimal | None:
    return Decimal(value) if value is not None else None


def _product_dict(product: Product) -> dict[str, Any]:
    return {
        "product_uid": product.product_uid,
        "name": product.name,
        "price": _money_text(product.price),
        "currency": product.currency,
        "unit_price": {
            "measure": product.unit_price.measure,
            "price": _money_text(product.unit_price.price),
        }
        if product.unit_price is not None
        else None,
        "size": product.size,
        "in_stock": product.in_stock,
        "gtin": product.gtin,
        "shelf_life_days": product.shelf_life_days,
    }


def _product(data: dict[str, Any]) -> Product:
    unit_price = data.get("unit_price")
    return Product(
        product_uid=str(data["product_uid"]),
        name=str(data["name"]),
        price=_money(data.get("price")),
        currency=str(data.get("currency") or "GBP"),
        unit_price=UnitPrice(str(unit_price["measure"]), _money(unit_price.get("price")))
        if unit_price is not None
        else None,
        size=data.get("size"),
        in_stock=data.get("in_stock"),
        gtin=data.get("gtin"),
        shelf_life_days=data.get("shelf_life_days"),
    )


def _query_error_dict(error: QueryError) -> dict[str, Any]:
    return {
        "status": error.status,
        "code": error.code,
        "kind": error.kind,
        "message": error.message,
    }


def _query_error(data: dict[str, Any]) -> QueryError:
    status = data.get("status")
    return QueryError(
        status=status if isinstance(status, int) and not isinstance(status, bool) else None,
        code=data.get("code") if isinstance(data.get("code"), str) else None,
        kind=data.get("kind") if isinstance(data.get("kind"), str) else None,
        message=str(data["message"]),
    )


def fingerprint(
    retailer: str,
    slot_id: str | None,
    lines: Iterable[ProposalLine],
    slot_price: Decimal | None = None,
    delivery: Decimal | None = None,
) -> str:
    """SHA-256 over the retailer, the slot (and its price) and every line's foods, product, qty
    and unit price. A basket without a slot has the fingerprint it always had; so does one whose
    delivery charge is the slot's price. A different charge (``delivery_charge``) is hashed too."""
    payload: dict[str, Any] = {
        "retailer": retailer,
        "slot": slot_id,
        "lines": sorted(
            (
                {
                    "foods": sorted(line.food_ids),
                    "product": line.product_uid,
                    "qty": line.qty,
                    "unit_price": f"{line.unit_price:.2f}",
                }
                for line in lines
            ),
            key=lambda x: (x["product"], x["foods"]),
        ),
    }
    if slot_id is not None:
        payload["slot_price"] = f"{slot_price:.2f}" if slot_price is not None else None
        if delivery is not None and slot_price is not None and delivery != slot_price:
            payload["delivery"] = f"{delivery:.2f}"
    text = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(text.encode()).hexdigest()


# -- building ---------------------------------------------------------------------------------


def is_covered(line: ShoppingLine) -> bool:
    """The Pantry holds all of an open line's need ("have enough")."""
    return not line.checked and not line.check_units and line.need > 0 and line.buy <= 0


def line_need(line: ShoppingLine) -> Need:
    """What a line asks for: ``buy``, or the whole need on a "check units" line bought anyway."""
    amount = line.need if line.check_units else line.buy
    return need_for(amount, line.unit, is_count_unit=line.is_count_unit)


def available(result: LookupResult | None) -> Product | None:
    """The looked-up product, if it can still be bought: found, not out of stock, priced."""
    if result is None or not result.found or result.product is None:
        return None
    product = result.product
    if product.in_stock is False or product.price is None:
        return None
    return product


@dataclass(slots=True)
class _Part:
    """One shopping line's product, before lines on the same product are merged."""

    line: ShoppingLine
    need: Need
    match: Match
    source: Source
    fixed: bool
    pack_choice: PackChoice
    query: str | None = None


async def async_build_proposal(
    client: GatewayClient,
    memory: Remembered,
    retailer: str,
    lines: Iterable[ShoppingLine],
    *,
    buy_anyway: Collection[int] = frozenset(),
    slot_id: str | None = None,
    slot_price: Decimal | None = None,
    delivery_rule: DeliveryRule | None = None,
    pack_choice: PackChoice = PackChoice.CHEAPEST,
    decisions: Decisions | None = None,
    skip_foods: Iterable[str] = (),
) -> Proposal:
    """Build the basket for ``retailer`` from the shopping lines (see the module notes).

    ``decisions`` are the card's choices carried over from the basket before (runner.py); a
    "buy anyway" food in ``buy_anyway`` is added to them. ``delivery_rule`` is the low-basket
    numbers from the options; without it the slot's listed price is the delivery charge.
    ``skip_foods`` are the options' patterns for foods that are never shopping; none skips
    nothing.
    """
    skip = tuple(skip_foods)
    shopping = tuple(lines)
    decisions = decisions if decisions is not None else Decisions()
    if buy_anyway:
        decisions = replace(
            decisions, units={**decisions.units, **{food: "buy_anyway" for food in buy_anyway}}
        )
    _, wanted = classify(shopping, decisions, skip)
    sourcing = await async_source(
        client, memory, retailer, (line.food for line in wanted), pack_choice=pack_choice
    )
    return assemble(
        retailer,
        slot_id,
        shopping,
        sourcing,
        decisions,
        slot_price=slot_price,
        delivery_rule=delivery_rule,
        skip=skip,
    )


def classify(
    shopping: Iterable[ShoppingLine], decisions: Decisions, skip: Iterable[str] = ()
) -> tuple[list[LeftOut], list[ShoppingLine]]:
    """The lines left out, each with why, and the lines to buy."""
    left_out: list[LeftOut] = []
    wanted: list[ShoppingLine] = []
    patterns = tuple(skip)
    for line in shopping:
        reason = _left_out_reason(line, decisions, patterns)
        if reason is None:
            wanted.append(line)
        else:
            left_out.append(LeftOut(line, reason))
    return left_out, wanted


def _left_out_reason(
    line: ShoppingLine, decisions: Decisions, skip: tuple[str, ...]
) -> LeftOutReason | None:
    food_id = line.food.id
    if line.checked:
        return "ticked"
    if food_id in decisions.on_hand:
        return "on_hand"
    if is_skipped(line.food, skip):
        return "skipped"
    if is_covered(line):
        return "covered"
    if food_id in decisions.this_week:
        return "this_week"
    if line.check_units:
        decision = decisions.units.get(food_id)
        if decision == "buy_anyway":
            return None
        return "have_enough" if decision == "have_enough" else "check_units"
    return None


async def async_source(
    client: GatewayClient,
    memory: Remembered,
    retailer: str,
    foods: Iterable[Food],
    *,
    pack_choice: PackChoice = PackChoice.CHEAPEST,
) -> dict[int, Sourcing]:
    """Find each food's product: one ``lookup`` for the remembered ones, one ``search_batch``.

    A remembered product that can still be bought is used as is. The others are searched for
    by the food's search words, else the remembered hint, else the food's name; a failed query
    is kept in its food's sourcing. Raises the gateway's error when a whole call fails.
    """
    unique: dict[int, Food] = {}
    for food in foods:
        unique.setdefault(food.id, food)
    remembered = {food_id: memory.get(retailer, food_id) for food_id in unique}
    uids = [rec.product_uid for rec in remembered.values() if rec is not None]
    looked_up = await client.lookup(retailer, uids) if uids else {}

    found: dict[int, Sourcing] = {}
    to_search: list[int] = []
    for food_id, food in unique.items():
        rec = remembered[food_id]
        choice = memory.pack_choice(food_id) or pack_choice
        words = memory.search_words(food_id)
        hint = rec.hint if rec is not None and rec.hint else None
        text = words or hint or food.name
        steered = bool(words or hint)
        if rec is not None and (product := available(looked_up.get(rec.product_uid))):
            found[food_id] = Sourcing(
                food_id,
                text,
                choice,
                product=product,
                fixed=rec.quantity if isinstance(rec.quantity, int) else None,
                confirmed=rec.confirmed,
            )
            continue
        gone = rec is not None
        try:
            query = clean_query(text)
        except ValueError:
            found[food_id] = Sourcing(
                food_id, text, choice, searched=False, usual_unavailable=gone, own_words=steered
            )
            continue
        found[food_id] = Sourcing(
            food_id, query, choice, usual_unavailable=gone, own_words=steered
        )
        to_search.append(food_id)

    if to_search:
        queries = list(dict.fromkeys(found[food_id].query for food_id in to_search))
        results = await client.search_batch(retailer, queries, limit=SEARCH_CANDIDATES)
        by_query = dict(zip(queries, results, strict=True))
        for food_id in to_search:
            result = by_query[found[food_id].query]
            found[food_id] = replace(
                found[food_id], candidates=tuple(result.candidates), error=result.error
            )
    return found


def assemble(
    retailer: str,
    slot_id: str | None,
    shopping: Iterable[ShoppingLine],
    sourcing: Mapping[int, Sourcing],
    decisions: Decisions,
    *,
    slot_price: Decimal | None = None,
    delivery_rule: DeliveryRule | None = None,
    skip: Iterable[str] = (),
    ai: Mapping[int, AiVerdict] | None = None,
) -> Proposal:
    """Put the basket together from its shopping lines, its foods' sourcing and the decisions.

    Pure: the gateway isn't asked. Every food to buy must have its sourcing; a food that
    matches a ``skip`` pattern is left out and needs none. Products used as is come first, then
    those chosen by search, each in the order of the shopping lines. ``ai`` is what the AI check
    said, by food id: it only ever adds a flag (``AI_DOUBT``) and a note to a line.
    """
    ai = dict(ai or {})
    shopping = tuple(shopping)
    skip = tuple(skip)
    left_out, wanted = classify(shopping, decisions, skip)
    used: list[_Part] = []
    searched: list[_Part] = []
    no_name: list[Unmatched] = []
    not_found: list[Unmatched] = []
    for line in wanted:
        source = sourcing[line.food.id]
        need = line_need(line)
        if source.product is not None:
            found = match(source.product, need, source.query, quantity=source.fixed)
            used.append(
                _Part(line, need, found, "memory", source.fixed is not None, source.pack_choice)
            )
            continue
        extra = frozenset({Flag.USUAL_UNAVAILABLE}) if source.usual_unavailable else frozenset()
        query = source.query
        if not source.searched:
            no_name.append(Unmatched(line, query, "nothing_found", NO_NAME, None, extra))
            continue
        if source.error is not None:
            not_found.append(
                Unmatched(line, query, "search_failed", source.error.message, source.error, extra)
            )
            continue
        chosen, _ = choose(query, need, source.candidates, pack_choice=source.pack_choice)
        if chosen is None:
            reason: UnmatchedReason = "none_available" if source.candidates else "nothing_found"
            message = (
                f'Nothing found for "{query}"'
                if reason == "nothing_found"
                else f'Nothing for "{query}" is in stock with a price'
            )
            not_found.append(Unmatched(line, query, reason, message, None, extra))
            continue
        chosen = _with_flags(chosen, extra)
        searched.append(_Part(line, need, chosen, "search", False, source.pack_choice, query))

    lines = tuple(_decided(line, sourcing, decisions, ai) for line in _merge([*used, *searched]))
    total = sum((line.line_total for line in lines), Decimal(0))
    delivery = delivery_charge(delivery_rule, retailer, total, slot_price).counted
    return Proposal(
        retailer=retailer,
        slot_id=slot_id,
        lines=lines,
        left_out=tuple(left_out),
        unmatched=(*no_name, *not_found),
        total=total,
        fingerprint=fingerprint(retailer, slot_id, lines, slot_price, delivery),
        shopping=shopping,
        sourcing=dict(sourcing),
        decisions=decisions,
        slot_price=slot_price,
        delivery=delivery,
        delivery_rule=delivery_rule,
        skip=skip,
        ai=ai,
    )


def _with_flags(m: Match, extra: frozenset[Flag]) -> Match:
    if not extra:
        return m
    return Match(m.product, m.pack, m.qty, m.leftover, m.score, m.flags | extra)


def _confirmed(
    food_id: int, product_uid: str, sourcing: Mapping[int, Sourcing], decisions: Decisions
) -> bool:
    """The food has this product confirmed: on the card in this basket, or in the memory."""
    if decisions.confirmed.get(food_id) == product_uid:
        return True
    source = sourcing.get(food_id)
    return (
        source is not None
        and source.confirmed
        and source.product is not None
        and source.product.product_uid == product_uid
    )


def _doubts(
    line: ProposalLine, sourcing: Mapping[int, Sourcing], decisions: Decisions
) -> tuple[Doubt, ...]:
    """The foods of the line whose product a search chose and looks unlikely for them.

    Not a food whose product is used as is (remembered, or chosen or confirmed on the card), nor
    one the user steered with search words, nor one confirmed in this basket.
    """
    doubts: list[Doubt] = []
    foods = {shopping.food.id: shopping.food for shopping in line.lines}
    for food_id, food in foods.items():
        source = sourcing.get(food_id)
        if (
            source is None
            or source.product is not None
            or source.own_words
            or decisions.confirmed.get(food_id) == line.product_uid
        ):
            continue
        if (reason := match_doubts(food.name, line.product.name)) is not None:
            doubts.append(Doubt(food_id, food.name, reason))
    return tuple(doubts)


def _ai_verdicts(
    line: ProposalLine,
    sourcing: Mapping[int, Sourcing],
    decisions: Decisions,
    ai: Mapping[int, AiVerdict],
) -> tuple[AiVerdict, ...]:
    """The AI check's verdicts that hold for the line: for its foods, on the product it has.

    The same foods ``_doubts`` looks at: not a food whose product is used as is (remembered, or
    chosen or confirmed on the card), nor one the user steered with search words, nor one
    confirmed in this basket. A verdict given for another product is no longer about this line.
    """
    verdicts: list[AiVerdict] = []
    for food_id in line.food_ids:
        verdict = ai.get(food_id)
        source = sourcing.get(food_id)
        if (
            verdict is None
            or verdict.product_uid != line.product_uid
            or source is None
            or source.product is not None
            or source.own_words
            or decisions.confirmed.get(food_id) == line.product_uid
        ):
            continue
        verdicts.append(verdict)
    return tuple(verdicts)


def _decided(
    line: ProposalLine,
    sourcing: Mapping[int, Sourcing],
    decisions: Decisions,
    ai: Mapping[int, AiVerdict],
) -> ProposalLine:
    """The line with its other choices, and with what was decided for it on the card.

    Also what is doubted about it: an unlikely match for a food, a product shared by foods that
    aren't all confirmed for it, and what the AI check said (``ai``).
    """
    flags = set(line.flags)
    qty = line.qty
    if (packs := decisions.quantities.get(line.key)) is not None:
        qty = packs
        flags -= QUANTITY_FLAGS
    doubts = _doubts(line, sourcing, decisions)
    if doubts:
        flags.add(Flag.UNLIKELY_MATCH)
    verdicts = _ai_verdicts(line, sourcing, decisions, ai)
    if any(verdict.doubtful for verdict in verdicts):
        flags.add(Flag.AI_DOUBT)
    if len(line.food_ids) > 1 and not all(
        _confirmed(food_id, line.product_uid, sourcing, decisions) for food_id in line.food_ids
    ):
        flags.add(Flag.SHARED_PRODUCT)
    if all(decisions.confirmed.get(food_id) == line.product_uid for food_id in line.food_ids):
        flags -= CONFIRM_FLAGS
    return replace(
        line,
        qty=qty,
        flags=frozenset(flags),
        alternatives=_alternatives(line.lines, line.product_uid, sourcing),
        doubts=doubts,
        ai=verdicts,
    )


def _alternatives(
    lines: Iterable[ShoppingLine], product_uid: str, sourcing: Mapping[int, Sourcing]
) -> tuple[Match, ...]:
    """The other usable candidates of the line's foods, each once, best first for each line."""
    others: dict[str, Match] = {}
    for line in lines:
        source = sourcing.get(line.food.id)
        if source is None or not source.candidates:
            continue
        ranked = rank(
            source.query, line_need(line), source.candidates, pack_choice=source.pack_choice
        )
        for candidate in ranked:
            if candidate.product.product_uid != product_uid:
                others.setdefault(candidate.product.product_uid, candidate)
    return tuple(others.values())


def _merge(parts: Sequence[_Part]) -> list[ProposalLine]:
    """One line per product: parts on the same product are merged, in first-seen order."""
    groups: dict[str, list[_Part]] = {}
    for part in parts:
        groups.setdefault(part.match.product.product_uid, []).append(part)

    out: list[ProposalLine] = []
    for group in groups.values():
        first = group[0]
        product = first.match.product
        if product.price is None:  # never: lookups and searches both drop unpriced products
            continue
        flags: set[Flag] = set()
        for part in group:
            flags |= part.match.flags
        qty = first.match.qty
        if len(group) > 1:
            recount = _recount(group)
            if recount is not None:
                qty = recount.qty
                flags = (flags - {Flag.CHECK_QUANTITY, Flag.MANY_PACKS}) | recount.flags
            else:
                qty = sum(part.match.qty for part in group)
                if qty > MAX_QTY:
                    qty = MAX_QTY
                    flags.add(Flag.CHECK_QUANTITY)
                if qty > MANY_PACKS:
                    flags.add(Flag.MANY_PACKS)
        source: Source = "memory" if all(p.source == "memory" for p in group) else "search"
        out.append(
            ProposalLine(
                lines=tuple(p.line for p in group),
                product=product,
                qty=qty,
                unit_price=product.price,
                source=source,
                flags=frozenset(flags),
                query=next((p.query for p in group if p.query), None),
                pack_choice=first.pack_choice,
            )
        )
    return out


def _recount(group: Sequence[_Part]) -> PackCount | None:
    """Count packs again for the combined need of several lines on one product.

    Only when every line counts packs ("auto", not a fixed rule), all needs are of one kind and
    above 0, and the pack can be counted against them; otherwise None (the quantities are added).
    """
    first = group[0]
    if (
        any(part.fixed for part in group)
        or len({part.need.kind for part in group}) != 1
        or not all(part.need.amount > 0 for part in group)
        or not per_pack(first.need, first.match.pack)
    ):
        return None
    combined = Need(sum(p.need.amount for p in group), first.need.kind, first.need.unit)
    return pack_count(combined, first.match.pack)
