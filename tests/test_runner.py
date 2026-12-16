"""The basket runner's pure parts: slot labels and errors in plain words."""

from __future__ import annotations

from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from custom_components.tandoor_groceries.basket.runner import (
    SlotChoice,
    migrate,
    plain_error,
    slot_choices,
    slot_label,
)
from custom_components.tandoor_groceries.gateway.api import (
    GatewayAuthError,
    GatewayConnectionError,
    GatewayError,
    GatewayJobLost,
    GatewayUpstreamError,
)
from custom_components.tandoor_groceries.gateway.models import Slot

LONDON = ZoneInfo("Europe/London")


def slot(
    slot_id: str | None = "s1",
    *,
    date: str | None = None,
    start: str | None = None,
    end: str | None = None,
    price: str | None = "3.50",
    available: bool = True,
) -> Slot:
    return Slot(slot_id, date, start, end, Decimal(price) if price else None, available)


@pytest.mark.parametrize(
    ("given", "label"),
    [
        pytest.param(
            slot(start="2026-12-12T18:00:00.000Z", end="2026-12-12T19:00:00.000Z"),
            "Sat 12 Dec 18:00–19:00, £3.50",
            id="fake shop, winter",
        ),
        pytest.param(
            slot(start="2026-06-12T17:00:00Z", end="2026-06-12T18:00:00Z", price="0"),
            "Fri 12 Jun 18:00–19:00, £0.00",
            id="summer time",
        ),
        pytest.param(
            slot(start="2026-12-12T18:00:00+00:00", end=None, price=None),
            "Sat 12 Dec 18:00",
            id="no end, no price",
        ),
        pytest.param(
            slot(date="Friday 12 Dec", start="18:00", end="19:00", price="4.5"),
            "Friday 12 Dec 18:00–19:00, £4.50",
            id="Sainsbury's",
        ),
        pytest.param(slot("s9", price=None), "s9", id="nothing but an id"),
    ],
)
def test_slot_labels(given: Slot, label: str) -> None:
    assert slot_label(given, LONDON) == label


def test_slot_choices_are_the_available_ones_each_labelled_once() -> None:
    same = {"start": "2026-12-12T18:00:00Z", "end": "2026-12-12T19:00:00Z"}
    slots = [
        slot("a", **same),
        slot("b", **same),
        slot("c", **same, available=False),
        slot(None, **same),
    ]

    assert slot_choices(slots, LONDON) == (
        SlotChoice("a", "Sat 12 Dec 18:00–19:00, £3.50", Decimal("3.5")),
        SlotChoice("b", "Sat 12 Dec 18:00–19:00, £3.50 (b)", Decimal("3.5")),
    )


def test_the_store_migrates_from_1_3_1_2_and_1_1_to_1_4() -> None:
    old = {"status": "ready", "proposal": {"retailer": "fake", "lines": []}}
    no_ai = {"ai": None, "ai_cache": []}

    assert migrate(1, 3, old) == {**no_ai, **old}  # 0.3: no AI check yet
    assert migrate(1, 2, old) == {"approval": None, "closed": False, **no_ai, **old}
    assert migrate(1, 4, old) is old  # already as it is now
    assert migrate(1, 5, old) is old  # a newer one is read as it is
    from_0_1 = migrate(1, 1, old)
    assert from_0_1["approval"] is None and from_0_1["ai"] is None
    assert from_0_1["proposal"]["shopping"] is None
    assert migrate(1, 2, "not a dict") == "not a dict"
    # What is saved already is kept.
    assert migrate(1, 2, {"approval": {"x": 1}, "closed": True})["closed"] is True
    saved = {"ai": {"status": "done", "reason": None}, "ai_cache": [{"food_id": 1}]}
    assert migrate(1, 3, saved) == saved


@pytest.mark.parametrize(
    ("err", "words"),
    [
        (
            GatewayAuthError("no"),
            "The gateway refused Home Assistant's token. Enter its new token in Home Assistant",
        ),
        (GatewayConnectionError("refused"), "Can't reach the groceries gateway"),
        (GatewayUpstreamError("x", details={"kind": "auth"}), "Tesco needs a new login"),
        (GatewayUpstreamError("x"), "Tesco isn't answering properly right now"),
        (GatewayJobLost("gone"), "The gateway failed: gone"),
        (GatewayError("odd"), "The gateway failed: odd"),
    ],
)
def test_errors_in_plain_words(err: GatewayError, words: str) -> None:
    assert plain_error(err, "Tesco") == words
