"""The approval record and the dry run's answer (PLAN.md 5.4 to 5.6, C3).

Pure: no Home Assistant imports. The runner (runner.py) keeps one ``Approval`` for the basket
that was approved, saves it with the basket, and reads it back after a restart.

An ``Approval`` is what was approved and by whom, until when it holds, and what came of it:

- ``approval_id``: the id sent to the gateway with the prepare (it ties the gateway's audit
  lines to this approval);
- ``approver``, ``approver_name``: the Home Assistant user who approved (their id, and their
  name when it was approved);
- ``fingerprint``: the full fingerprint of the basket that was approved;
- ``approved_at`` and ``expires_at``: the Approve tap, and the end of the approval's validity;
- ``result``: the dry run's answer, once there is one (``DryRunResult``);
- ``message``: in plain words, why the approval ended without a clean dry run (a trolley that
  isn't empty, prices that moved, a failure), else None.

A ``DryRunResult`` is the gateway's answer to the dry prepare, kept as numbers and words the
card can show: how many items and lines it would fill and for how much, the delivery charge
HA knows (the gateway never sees it), how far the prices moved from those approved, the lines
that moved more than 25% or went missing, the reasons re-approval is needed, and the summary
HA builds ("Would fill 23 items, £64.20, and book Thu 10 Dec 08:00–09:00, £1.50"; a small
Sainsbury's basket adds "Delivery counts as £7.50, not £4.00, because the basket is under £50").
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any

from .delivery import LOW_BASKET, DeliveryCharge


def pounds(value: Decimal | float | int) -> str:
    """Money as the card shows it: £64.20."""
    return f"£{Decimal(str(value)):.2f}"


def plural(count: int, noun: str) -> str:
    """"1 item", "23 items"."""
    return f"{count} {noun}{'' if count == 1 else 's'}"


def _decimal(value: Any) -> Decimal | None:
    return Decimal(str(value)) if value is not None else None


def _dicts(value: Any) -> tuple[dict[str, Any], ...]:
    return tuple(dict(item) for item in value or () if isinstance(item, Mapping))


@dataclass(frozen=True, slots=True)
class DryRunResult:
    """The dry prepare's answer as the basket card shows it."""

    items: int
    """How many things it would put in the trolley (packs, not lines)."""
    lines: int
    total: Decimal
    """The goods at today's prices (the gateway's ``repriced_total``)."""
    approved_total: Decimal
    """The goods at the prices that were approved."""
    delivery: Decimal | None
    """The delivery charge that counts at today's prices (``delivery_charge``), known to Home
    Assistant only; None for no slot or no price."""
    drift_pct: Decimal | None
    difference: Decimal | None
    reasons: tuple[str, ...]
    """Why the gateway wants re-approval: ``drift``, ``missing``, ``price_unknown``; and
    ``over_limit`` when the goods and the delivery charge now come to more than the limit."""
    moved: tuple[dict[str, Any], ...]
    """The lines whose price moved more than 25%."""
    missing: tuple[dict[str, Any], ...]
    """The lines that can't be bought now (gone, out of stock)."""
    summary: str
    """"Would fill 23 items, £64.20, and book Thu 10 Dec 08:00–09:00, £1.50"."""

    @property
    def spend(self) -> Decimal:
        """What counts against the spending limit now: today's goods and the delivery charge."""
        return self.total + (self.delivery or Decimal(0))

    def as_dict(self) -> dict[str, Any]:
        """As JSON for the saved basket."""
        return {
            "items": self.items,
            "lines": self.lines,
            "total": str(self.total),
            "approved_total": str(self.approved_total),
            "delivery": str(self.delivery) if self.delivery is not None else None,
            "drift_pct": str(self.drift_pct) if self.drift_pct is not None else None,
            "difference": str(self.difference) if self.difference is not None else None,
            "reasons": list(self.reasons),
            "moved": [dict(item) for item in self.moved],
            "missing": [dict(item) for item in self.missing],
            "summary": self.summary,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> DryRunResult:
        """Read what ``as_dict`` saved; raises KeyError, TypeError, ValueError, ArithmeticError."""
        return cls(
            items=int(data["items"]),
            lines=int(data["lines"]),
            total=Decimal(str(data["total"])),
            approved_total=Decimal(str(data["approved_total"])),
            delivery=_decimal(data.get("delivery")),
            drift_pct=_decimal(data.get("drift_pct")),
            difference=_decimal(data.get("difference")),
            reasons=tuple(str(reason) for reason in data.get("reasons") or ()),
            moved=_dicts(data.get("moved")),
            missing=_dicts(data.get("missing")),
            summary=str(data["summary"]),
        )


def low_basket_text(charge: DeliveryCharge, threshold: Decimal) -> str | None:
    """"Delivery counts as £7.50, not £4.00, because the basket is under £50"; None when the
    delivery charge is the slot's own price."""
    if charge.note != LOW_BASKET or charge.counted is None or charge.listed is None:
        return None
    return (
        f"Delivery counts as {pounds(charge.counted)}, not {pounds(charge.listed)}, "
        f"because the basket is under {pounds(threshold)}"
    )


def would_fill_text(
    items: int, total: Decimal, slot_label: str | None, delivery_note: str | None = None
) -> str:
    """"Would fill 23 items, £64.20, and book Thu 10 Dec 08:00–09:00, £1.50"; a delivery
    charge that isn't the slot's listed price is explained after it (``low_basket_text``)."""
    text = f"Would fill {plural(items, 'item')}, {pounds(total)}"
    if slot_label:
        text = f"{text}, and book {slot_label}"
    return f"{text}. {delivery_note}" if delivery_note else text


@dataclass(frozen=True, slots=True)
class Approval:
    """A basket that was approved (see the module notes)."""

    approval_id: str
    approver: str
    approver_name: str | None
    fingerprint: str
    approved_at: datetime
    expires_at: datetime
    result: DryRunResult | None = None
    message: str | None = None

    def as_dict(self) -> dict[str, Any]:
        """As JSON for the saved basket."""
        return {
            "approval_id": self.approval_id,
            "approver": self.approver,
            "approver_name": self.approver_name,
            "fingerprint": self.fingerprint,
            "approved_at": self.approved_at.isoformat(),
            "expires_at": self.expires_at.isoformat(),
            "result": self.result.as_dict() if self.result is not None else None,
            "message": self.message,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Approval:
        """Read what ``as_dict`` saved; raises KeyError, TypeError, ValueError, ArithmeticError."""
        result = data.get("result")
        name = data.get("approver_name")
        message = data.get("message")
        approved_at = datetime.fromisoformat(str(data["approved_at"]))
        expires_at = datetime.fromisoformat(str(data["expires_at"]))
        if approved_at.tzinfo is None or expires_at.tzinfo is None:
            raise ValueError("An approval's times have a time zone")
        return cls(
            approval_id=str(data["approval_id"]),
            approver=str(data["approver"]),
            approver_name=str(name) if name is not None else None,
            fingerprint=str(data["fingerprint"]),
            approved_at=approved_at,
            expires_at=expires_at,
            result=DryRunResult.from_dict(result) if isinstance(result, Mapping) else None,
            message=str(message) if message is not None else None,
        )
