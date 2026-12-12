"""The basket proposal: the open shopping lines turned into shop products (PLAN.md 5.2 to 5.4).

``async_build_proposal`` takes the merged shopping lines (shopping/merge.py) and asks the
gateway twice at most: one ``lookup`` for the remembered products, one ``search_batch`` for
everything else.

- **Left out, and listed:** ticked lines; covered lines ("have enough": the Pantry holds all
  of it); "check units" lines, unless their food is in ``buy_anyway`` (then the whole need is
  bought, the Pantry ignored).
- **Remembered foods** are re-priced by product id. A product that is gone, out of stock or
  without a price is searched for instead, flagged "usual product unavailable". A fixed
  quantity rule wins over the pack count.
- **Other foods** are searched for (5 candidates each), by the food's search words if it has
  some (memory.py), else the remembered product's search hint if there is one, else the food's
  name. A failed query leaves its lines unmatched, with the reason; if the whole search fails,
  the gateway's error is raised.
- **The pack choice** ("cheapest" or "least left over", matching.py) is the food's own, saved
  in the memory, else the basket's ``pack_choice``.
- **Two foods on one product** become one line. When all their needs are in the same kind of
  unit and the packs can be counted, the packs are counted again for the combined need;
  otherwise their quantities are added. The first food's pack choice is the line's.

The result is a ``Proposal``. Its ``fingerprint`` is a SHA-256 over the retailer, the slot and
every line's foods, product, quantity and unit price: any change to the basket changes it.
``Proposal.prepare_body`` gives the exact /v1/prepare body.

``Proposal.as_dict`` and ``from_dict`` save it as JSON and read it back (runner.py keeps it in
Home Assistant's storage, so the basket outlives a restart). What is kept is what the basket
shows and approves: each line's product, quantity, unit price, flags and source, and for each
shopping line its food, unit, need, have and buy. Not kept: the Tandoor entries behind a line,
and the other candidates a line could switch to.

No Home Assistant imports: the memory is anything with ``get(retailer, food_id)``,
``pack_choice(food_id)`` and ``search_words(food_id)``.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Literal

from ..gateway.api import GatewayClient, PrepareLine, clean_query, prepare_body
from ..gateway.models import LookupResult, Product, QueryError, UnitPrice
from ..shopping.merge import ShoppingLine
from ..tandoor.models import Food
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
)
from .memory import Remembered

SEARCH_CANDIDATES = 5

REVIEW_FLAGS = frozenset(
    {
        Flag.CHECK_QUANTITY,
        Flag.MANY_PACKS,
        Flag.USUAL_UNAVAILABLE,
        Flag.STOCK_UNKNOWN,
        Flag.SOLD_BY_WEIGHT,
    }
)
"""The flags that need a look before approval. NEW doesn't: approving confirms new products."""

type Source = Literal["memory", "search"]
type LeftOutReason = Literal["ticked", "covered", "check_units"]
type UnmatchedReason = Literal["search_failed", "nothing_found", "none_available"]


@dataclass(frozen=True, slots=True)
class LeftOut:
    """A shopping line not in the basket, and why."""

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
class ProposalLine:
    """One product in the basket, for one or more foods."""

    lines: tuple[ShoppingLine, ...]
    """The shopping lines it buys for."""
    product: Product
    qty: int
    unit_price: Decimal
    source: Source
    """memory: the remembered product; search: chosen by search (also when merged with one)."""
    flags: frozenset[Flag] = frozenset()
    alternatives: tuple[Match, ...] = ()
    query: str | None = None
    """What was searched, for lines found by search."""
    pack_choice: PackChoice = PackChoice.CHEAPEST
    """How the product was chosen: the first food's own pack choice, else the basket's."""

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
    def line_total(self) -> Decimal:
        """What ``qty`` packs cost."""
        return self.unit_price * self.qty

    @property
    def needs_review(self) -> bool:
        """A flag other than NEW is on it (``REVIEW_FLAGS``)."""
        return bool(self.flags & REVIEW_FLAGS)

    def as_dict(self) -> dict[str, Any]:
        """The line as JSON (without its alternatives)."""
        return {
            "lines": [_shopping_line_dict(line) for line in self.lines],
            "product": _product_dict(self.product),
            "qty": self.qty,
            "unit_price": str(self.unit_price),
            "source": self.source,
            "flags": sorted(self.flags),
            "query": self.query,
            "pack_choice": self.pack_choice.value,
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

    @property
    def short_fingerprint(self) -> str:
        """The fingerprint's first 8 characters, shown on the card and in the notification."""
        return self.fingerprint[:8]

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
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Proposal:
        """Read a basket saved by ``as_dict``. Raises KeyError, TypeError or ValueError."""
        left_out = []
        for item in data.get("left_out", ()):
            if item["reason"] not in ("ticked", "covered", "check_units"):
                raise ValueError(f"Unknown reason {item['reason']!r}")
            left_out.append(LeftOut(_shopping_line(item["line"]), item["reason"]))
        unmatched = []
        for item in data.get("unmatched", ()):
            if item["reason"] not in ("search_failed", "nothing_found", "none_available"):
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
        slot_id = data.get("slot_id")
        return cls(
            retailer=str(data["retailer"]),
            slot_id=str(slot_id) if slot_id is not None else None,
            lines=tuple(ProposalLine.from_dict(line) for line in data["lines"]),
            left_out=tuple(left_out),
            unmatched=tuple(unmatched),
            total=Decimal(data["total"]),
            fingerprint=str(data["fingerprint"]),
        )


def _shopping_line_dict(line: ShoppingLine) -> dict[str, Any]:
    return {
        "food_id": line.food.id,
        "food": line.food.name,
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
    return ShoppingLine(
        food=Food(id=int(data["food_id"]), name=str(data["food"])),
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


def fingerprint(retailer: str, slot_id: str | None, lines: Iterable[ProposalLine]) -> str:
    """SHA-256 over the retailer, the slot and every line's foods, product, qty and unit price."""
    payload = {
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


@dataclass(slots=True)
class _Part:
    """One shopping line's product, before lines on the same product are merged."""

    line: ShoppingLine
    need: Need
    match: Match
    source: Source
    fixed: bool
    pack_choice: PackChoice
    alternatives: tuple[Match, ...] = ()
    query: str | None = None


async def async_build_proposal(
    client: GatewayClient,
    memory: Remembered,
    retailer: str,
    lines: Iterable[ShoppingLine],
    *,
    buy_anyway: Collection[int] = frozenset(),
    slot_id: str | None = None,
    pack_choice: PackChoice = PackChoice.CHEAPEST,
) -> Proposal:
    """Build the basket for ``retailer`` from the shopping lines (see the module notes)."""
    left_out: list[LeftOut] = []
    wanted: list[ShoppingLine] = []
    for line in lines:
        if line.checked:
            left_out.append(LeftOut(line, "ticked"))
        elif line.check_units and line.food.id not in buy_anyway:
            left_out.append(LeftOut(line, "check_units"))
        elif is_covered(line):
            left_out.append(LeftOut(line, "covered"))
        else:
            wanted.append(line)

    remembered = {line.food.id: memory.get(retailer, line.food.id) for line in wanted}
    uids = [rec.product_uid for rec in remembered.values() if rec is not None]
    looked_up = await client.lookup(retailer, uids) if uids else {}

    parts: list[_Part] = []
    unmatched: list[Unmatched] = []
    to_search: list[tuple[ShoppingLine, str, bool]] = []  # line, query, usual unavailable
    choices = {line.food.id: memory.pack_choice(line.food.id) or pack_choice for line in wanted}
    for line in wanted:
        need = line_need(line)
        rec = remembered[line.food.id]
        words = memory.search_words(line.food.id)
        if rec is not None:
            product = _available(looked_up.get(rec.product_uid))
            if product is not None:
                fixed = rec.quantity if isinstance(rec.quantity, int) else None
                found = match(product, need, words or rec.hint or line.food.name, quantity=fixed)
                parts.append(
                    _Part(line, need, found, "memory", fixed is not None, choices[line.food.id])
                )
                continue
        text = words or (rec.hint if rec is not None and rec.hint else None) or line.food.name
        extra = frozenset({Flag.USUAL_UNAVAILABLE}) if rec is not None else frozenset()
        try:
            to_search.append((line, clean_query(text), rec is not None))
        except ValueError:
            unmatched.append(
                Unmatched(line, text, "nothing_found", "There is no name to search for", None,
                          extra)
            )

    if to_search:
        queries = list(dict.fromkeys(query for _, query, _ in to_search))
        results = await client.search_batch(retailer, queries, limit=SEARCH_CANDIDATES)
        by_query = dict(zip(queries, results, strict=True))
        for line, query, usual_gone in to_search:
            extra = frozenset({Flag.USUAL_UNAVAILABLE}) if usual_gone else frozenset()
            result = by_query[query]
            if result.error is not None:
                unmatched.append(
                    Unmatched(line, query, "search_failed", result.error.message, result.error,
                              extra)
                )
                continue
            need = line_need(line)
            choice = choices[line.food.id]
            chosen, alternatives = choose(query, need, result.candidates, pack_choice=choice)
            if chosen is None:
                reason: UnmatchedReason = "none_available" if result.candidates else "nothing_found"
                message = (
                    f'Nothing found for "{query}"'
                    if reason == "nothing_found"
                    else f'Nothing for "{query}" is in stock with a price'
                )
                unmatched.append(Unmatched(line, query, reason, message, None, extra))
                continue
            chosen = _with_flags(chosen, extra)
            parts.append(_Part(line, need, chosen, "search", False, choice, alternatives, query))

    proposal_lines = _merge(parts)
    total = sum((line.line_total for line in proposal_lines), Decimal(0))
    return Proposal(
        retailer=retailer,
        slot_id=slot_id,
        lines=tuple(proposal_lines),
        left_out=tuple(left_out),
        unmatched=tuple(unmatched),
        total=total,
        fingerprint=fingerprint(retailer, slot_id, proposal_lines),
    )


def _available(result: LookupResult | None) -> Product | None:
    """The looked-up product, if it can still be bought: found, not out of stock, priced."""
    if result is None or not result.found or result.product is None:
        return None
    product = result.product
    if product.in_stock is False or product.price is None:
        return None
    return product


def _with_flags(m: Match, extra: frozenset[Flag]) -> Match:
    if not extra:
        return m
    return Match(m.product, m.pack, m.qty, m.leftover, m.score, m.flags | extra)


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
        alternatives: dict[str, Match] = {}
        for part in group:
            for alt in part.alternatives:
                if alt.product.product_uid != product.product_uid:
                    alternatives.setdefault(alt.product.product_uid, alt)
        source: Source = "memory" if all(p.source == "memory" for p in group) else "search"
        out.append(
            ProposalLine(
                lines=tuple(p.line for p in group),
                product=product,
                qty=qty,
                unit_price=product.price,
                source=source,
                flags=frozenset(flags),
                alternatives=tuple(alternatives.values()),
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
