"""Building the basket in Home Assistant (PLAN.md 5.2 to 5.4): the button, the action, the selects.

``BasketRunner`` holds one config entry's basket:

- **the shop** it is built for: the options' ``retailer`` to start with; a choice made with the
  retailer select is kept until the options name another shop;
- **the delivery slot**: none, or one of the shop's available slots. The slots are read again
  when the shop changes and before each build. A slot read that fails leaves no slot, with the
  reason in ``slots_error``; a chosen slot that is no longer offered is dropped;
- **the last basket** (``proposal``), when it was built, and **the status**: ``idle`` (none yet),
  ``building``, ``review`` (built, and something needs a look: ``Proposal.to_check``),
  ``ready`` (built, nothing to check; new products don't count, as approving confirms them) or
  ``failed``, with the error in plain words ("Sainsbury's needs a new login"). Approving (C3,
  below) adds ``approved``, ``filling``, ``dry_run_done``, ``needs_reapproval``, ``blocked``,
  ``cancelled`` and ``expired``;

A build reads Tandoor's shopping list and Pantry again, then takes the lines the to-do list shows
(shopping/items.py ``current_items``), the product memory, the shop, the slot, the options'
pack choice (a food's own choice wins) and skip list (foods that are never shopping are left out
as ``skipped``, not searched), and asks the gateway for prices (builder.py). Nothing
is ever prepared, filled or booked here: that is C3. One build runs at a time; a second is
refused with an error.

**The card's actions** (C2, PLAN.md 5.2 and 5.3) change the last basket, each naming a food:

- ``async_choose_product``: one of its line's other products, or any product id the gateway
  can look up at the basket's shop; remembered for the food, confirmed;
- ``async_confirm_line``: the line's product remembered as confirmed, for each of its foods;
- ``async_forget_product``: the remembered product forgotten, and the food searched again;
- ``async_set_line_quantity``: the line's number of packs, in this basket only;
- ``async_resolve_unit_mismatch``: a "check units" food bought anyway (looked up or searched
  now) or left out as have enough;
- ``async_drop_line`` ("Just this week"): the food left out of this basket; Tandoor is
  untouched;
- ``async_set_search_words``: the food's search words saved (empty clears them), its
  remembered product forgotten, and the food searched again with them;
- ``async_food_on_hand``: "We have it" (writer.py) went through, so the food is left out.

A search here asks ``search_batch`` for that one food, scored and counted as in a build. Each
change puts the basket together again (builder.py ``Proposal.changed``: the totals, the counts
and the fingerprint follow), sets ``review`` or ``ready`` (a failed build's status stays), saves
and tells the listeners. Changes are made one at a time, never during a build: one asked for
meanwhile is refused. "We have it" during a build applies to the basket shown and to the one
being built. A new build keeps "Just this week", the packs and the "check units" decisions,
until the basket is cancelled or expires; what was remembered stays.
A basket saved by version 0.1 can't be changed: build it again.

**The AI check** (optional, basket/ai_check.py). When the options name an AI entity, a build that
ends starts a check of the products a search chose, as a follow-up step: the basket is shown and
saved first, and ``ai_status`` is ``checking`` while the check runs, then ``done`` or
``unavailable`` (with ``ai_reason``); ``off`` when no entity is chosen. The check never raises
into the build, and an unavailable one blocks nothing. Approve is refused (``ai_checking``) only
while it runs, which is never longer than the options' time limit. The "Basket ready"
notification waits for it (``async_wait_check``). A new build, or giving the basket up, drops a
check that is still running.

All of it is saved in ``.storage/tandoor_groceries.<entry id>.basket``, so the basket, the
choices and the approval outlive a restart. Its version is 1.4: 1.1 (0.1) kept no shopping
lines, sourcing or decisions, and ``migrate`` reads it as a basket that can be shown but not
changed; 1.2 kept no approval; 1.3 kept no AI check. An approval found ``approved`` or
``filling`` after a restart is ``failed`` (nothing was written); ``dry_run_done`` keeps its
timer, or is ``expired``. A check found ``checking`` after a restart is ``unavailable`` (it was
cut short). The AI verdicts are remembered by shop, food and product (``ai_cache``), so a
product that was judged once is not asked about again; older versions read 1.4 as it is.
"""

from __future__ import annotations

import asyncio
import secrets
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine, Iterable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, tzinfo
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from typing import Any, Literal

from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_track_point_in_utc_time
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from ..const import (
    DEFAULT_AI_TIMEOUT,
    DEFAULT_APPROVAL_EXPIRY,
    DEFAULT_LIMIT,
    DEFAULT_SKIP_FOODS,
    DOMAIN,
    LOGGER,
)
from ..gateway.api import (
    GatewayAuthError,
    GatewayBusy,
    GatewayClient,
    GatewayConflict,
    GatewayConnectionError,
    GatewayError,
    GatewayModeCapped,
    GatewayNotSupported,
    GatewayOverLimit,
    GatewayRequestError,
    GatewayTimeout,
    GatewayUpstreamError,
)
from ..gateway.models import PrepareResult, Product, Slot
from ..shopping.merge import ShoppingLine
from ..tandoor.models import Food
from ..options import Approver, notify_name
from .ai_check import AiReason, AiStatus, AiVerdict, AskLine, CheckResult, async_check
from .approval import (
    Approval,
    DryRunResult,
    low_basket_text,
    plural,
    pounds,
    would_fill_text,
)
from .builder import (
    Decisions,
    Proposal,
    ProposalLine,
    Sourcing,
    UnitDecision,
    async_build_proposal,
    async_source,
    available,
)
from .delivery import DeliveryRule, delivery_charge
from .matching import Flag, PackChoice
from .memory import ProductMemory, Remembered, RememberedProduct, search_text

STORAGE_VERSION = 1
STORAGE_MINOR_VERSION = 4
AI_CACHE_LIMIT = 500
"""How many verdicts are remembered; the oldest go first."""

# Translation keys of the errors raised here (strings.json "exceptions").
BUILD_RUNNING = "build_running"
AI_CHECKING = "ai_checking"
BUILD_FAILED = "build_failed"
SLOT_NOT_AVAILABLE = "slot_not_available"
NO_BASKET = "no_basket"
BASKET_OUTDATED = "basket_outdated"
FOOD_NOT_IN_BASKET = "food_not_in_basket"
FOOD_ON_SEVERAL_LINES = "food_on_several_lines"
NO_UNIT_MISMATCH = "no_unit_mismatch"
PRODUCT_NOT_AVAILABLE = "product_not_available"
CHANGE_FAILED = "change_failed"
BASKET_CLOSED = "basket_closed"
APPROVAL_RUNNING = "approval_running"
NOT_AN_APPROVER = "not_an_approver"
NO_APPROVERS = "no_approvers"
STALE_FINGERPRINT = "stale_fingerprint"
NEEDS_A_LOOK = "needs_a_look"
NOT_READY = "not_ready"
ALREADY_APPROVED = "already_approved"
EMPTY_BASKET = "empty_basket"
SLOT_PRICE_UNKNOWN = "slot_price_unknown"
OVER_LIMIT = "over_limit"
MODE_REFUSED = "mode_refused"
GATEWAY_OVER_LIMIT = "gateway_over_limit"
GATEWAY_BUSY = "gateway_busy"
APPROVE_FAILED = "approve_failed"
NOTHING_TO_CANCEL = "nothing_to_cancel"

MAX_LINE_QUANTITY = 20
"""The most packs a line can be set to on the card."""

# The shops' names in errors, when the gateway's health hasn't given one.
LABELS = {"fake": "Fake shop", "tesco": "Tesco", "sainsburys": "Sainsbury's", "ocado": "Ocado"}


def _price(value: Any) -> Decimal | None:
    """A saved price; None for none, or anything that isn't one."""
    try:
        return Decimal(str(value)) if value is not None else None
    except InvalidOperation:
        return None


def storage_key(entry_id: str) -> str:
    """The storage key for a config entry's basket."""
    return f"{DOMAIN}.{entry_id}.basket"


def basket_signal(entry_id: str) -> str:
    """The dispatcher signal sent after every change to a config entry's basket."""
    return f"{DOMAIN}_basket_changed_{entry_id}"


def event_signal(entry_id: str) -> str:
    """The dispatcher signal sent with a ``BasketEvent`` when the basket became ready, or an
    approval came to a result."""
    return f"{DOMAIN}_basket_event_{entry_id}"


@dataclass(frozen=True, slots=True)
class BasketEvent:
    """What the notifications (C3b) listen for, sent with ``event_signal``.

    - ``kind`` ``ready``: a build or a change left the basket ``ready`` (nothing needs a look;
      it can be approved). Also sent when a change gives an already ready basket a new
      fingerprint; a notification about the old one is refused from then on;
    - ``kind`` ``approval``: an approval came to a result, or the basket was given up: ``status``
      is ``dry_run_done``, ``needs_reapproval``, ``blocked``, ``failed``, ``expired`` or
      ``cancelled``; ``approval`` is the record (who approved, the result, ``message`` in plain
      words) when there is one.
    """

    kind: Literal["ready", "approval"]
    status: Status
    fingerprint: str | None
    """The basket's full fingerprint."""
    approval: Approval | None = None
    message: str | None = None
    """Why, in plain words, for ``needs_reapproval``, ``blocked`` and ``failed``."""


@dataclass(frozen=True, slots=True)
class Refusal:
    """Why the basket can't be approved now: a translation key (strings.json "exceptions") with
    its placeholders, and the numbers behind it for the card."""

    key: str
    placeholders: dict[str, str] = field(default_factory=dict)
    over_by: Decimal | None = None

    def error(self) -> ServiceValidationError:
        """The error to raise."""
        return ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key=self.key,
            translation_placeholders=self.placeholders,
        )


def migrate(major: int, minor: int, data: Any) -> Any:
    """Read an older basket store: 1.1 (version 0.1), 1.2 (0.2) and 1.3 (0.3) become 1.4.

    1.1 kept no shopping lines, sourcing or decisions, so its basket is marked as one that
    can be shown but not changed (``Proposal.editable``). 1.2 kept no approval, no "closed"
    mark and no slot price: none was approved, and the slot's price is read again with the
    next slot read. 1.3 kept no AI check: no verdicts and nothing remembered of them. Anything
    newer is read as it is.
    """
    if major == 1 and minor < 4 and isinstance(data, dict):
        if minor < 3:
            if minor < 2:
                proposal = data.get("proposal")
                if isinstance(proposal, dict):
                    data = {
                        **data,
                        "proposal": {
                            "shopping": None, "sourcing": [], "decisions": {}, **proposal
                        },
                    }
            data = {"approval": None, "closed": False, **data}
        data = {"ai": None, "ai_cache": [], **data}
    return data


class _BasketStore(Store[dict[str, Any]]):
    """The basket's store, which reads older versions (``migrate``)."""

    async def _async_migrate_func(
        self, old_major_version: int, old_minor_version: int, old_data: dict[str, Any]
    ) -> dict[str, Any]:
        return migrate(old_major_version, old_minor_version, old_data)


class Status(StrEnum):
    """Where the basket is (PLAN.md 5.4).

    ``idle`` to ``failed`` are the basket's own. After ``ready``, Approve (C3) moves it
    ``approved``, ``filling`` and on to ``dry_run_done`` or one of the side exits; C4 adds the
    states after them (``booking_slot``, ``awaiting_payment``, ...).
    """

    IDLE = "idle"
    BUILDING = "building"
    REVIEW = "review"
    """Built, and something needs a look (``Proposal.needs_review``)."""
    READY = "ready"
    """Built, and nothing needs a look."""
    FAILED = "failed"
    """A build, or an approval, went wrong: ``error`` says what, in plain words."""
    APPROVED = "approved"
    """Approve was accepted: the dry run is about to start. Nothing can change the basket."""
    FILLING = "filling"
    """The gateway is pricing the basket (a dry run writes nothing)."""
    DRY_RUN_DONE = "dry_run_done"
    """The dry run priced the basket: nothing was written, and the approval holds until it
    expires."""
    NEEDS_REAPPROVAL = "needs_reapproval"
    """Prices or stock moved too far since the basket was built: build it again."""
    BLOCKED = "blocked"
    """The shop's trolley isn't empty, or an order is being amended: nothing was done."""
    CANCELLED = "cancelled"
    EXPIRED = "expired"
    """The approval ran out before anything came of it."""


APPROVING = frozenset({Status.APPROVED, Status.FILLING})
"""While an approval is running nothing may change the basket, and no other can be approved."""

AFTER_APPROVAL = frozenset({Status.DRY_RUN_DONE, Status.NEEDS_REAPPROVAL, Status.BLOCKED})
"""Approval is over, and the basket can still be changed: a change makes it review or ready."""

CLOSED = frozenset({Status.CANCELLED, Status.EXPIRED})
"""The basket was given up: it can't be changed, and the next build starts without its choices."""

RESTARTED = (
    "Home Assistant restarted while the basket was being approved. "
    "Nothing was written at the shop. Build the basket again"
)


def review_status(proposal: Proposal) -> Status:
    """``review`` while something in the basket needs a look, else ``ready``."""
    return Status.REVIEW if proposal.needs_review else Status.READY


@dataclass(frozen=True, slots=True)
class SlotChoice:
    """A delivery slot as the slot select offers it."""

    slot_id: str
    label: str
    price: Decimal | None = None
    """The slot's listed price; None when the shop gave none (approving is then refused). The
    charge that counts against the limit may be higher (``delivery_charge``)."""


class _Failed(Exception):
    """A build can't go on; the message is in plain words."""


class _Refused(Exception):
    """The gateway refused the dry run before it started: the basket stays as it was."""

    def __init__(self, error: ServiceValidationError) -> None:
        super().__init__(str(error))
        self.error = error


class _Ended(Exception):
    """The approval came to an end other than a clean dry run: ``blocked`` (the trolley or an
    order), ``needs_reapproval`` (a total now over the gateway's limit) or ``failed``."""

    def __init__(
        self, status: Status, message: str, fails: bool, cause: Exception | None = None
    ) -> None:
        super().__init__(message)
        self.status = status
        self.message = message
        self.fails = fails
        """Home Assistant raises an error for it, as for a failed build."""
        self.cause = cause


def _is_fingerprint_of(proposal: Proposal, fingerprint: str) -> bool:
    """The basket's fingerprint, in full or its first characters (8 at least)."""
    text = fingerprint.strip().lower()
    return len(text) >= 8 and proposal.fingerprint.startswith(text)


def _reapproval_text(result: DryRunResult, limit: Decimal) -> str:
    """Why the dry run needs approving again, in plain words."""
    parts: list[str] = []
    reasons = set(result.reasons)
    if "drift" in reasons:
        change = f", {result.drift_pct:+.1f}%" if result.drift_pct is not None else ""
        parts.append(
            f"Prices moved: {pounds(result.approved_total)} is now {pounds(result.total)}{change}"
        )
    if "missing" in reasons:
        parts.append(f"{plural(len(result.missing), 'line')} can't be bought now")
    if "price_unknown" in reasons:
        parts.append("A price is unknown now")
    if "over_limit" in reasons:
        parts.append(
            f"With delivery it comes to {pounds(result.spend)}, over your {pounds(limit)} limit"
        )
    return ". ".join(parts) or "Prices or stock changed since the basket was built"


# -- plain words ------------------------------------------------------------------------------


def plain_error(err: GatewayError, shop: str) -> str:
    """What went wrong, in words for the basket card and the notification."""
    if isinstance(err, GatewayAuthError):
        return "The gateway refused Home Assistant's token. Enter its new token in Home Assistant"
    if isinstance(err, GatewayConnectionError):
        return "Can't reach the groceries gateway"
    if isinstance(err, GatewayUpstreamError):
        match err.kind:
            case "auth":
                return f"{shop} needs a new login"
            case "waf":
                return f"{shop} is blocking automated access right now"
            case "changed":
                return f"{shop}'s website has changed, so the gateway needs an update"
        return f"{shop} isn't answering properly right now"
    if isinstance(err, GatewayBusy):
        return f"The gateway is busy with {shop} right now. Try again in a minute"
    if isinstance(err, GatewayNotSupported):
        return f"{shop} is switched off at the gateway, or can't do this"
    if isinstance(err, GatewayTimeout):
        return "The gateway took too long to answer"
    if isinstance(err, GatewayRequestError):
        return f"The gateway refused the request: {err}"
    return f"The gateway failed: {err}"


# -- the basket, compact ------------------------------------------------------------------------


def basket_lists(proposal: Proposal) -> dict[str, list[dict[str, Any]]]:
    """The basket's lines, left-out lines and unmatched lines, compact, for a Markdown card."""
    return {
        "lines": [
            {
                "food": ", ".join(line.food_names),
                "product": line.product.name,
                "qty": line.qty,
                "line_total": float(line.line_total),
                "flags": sorted(line.flags),
                "source": line.source,
            }
            for line in proposal.lines
        ],
        "left_out": [
            {"food": item.line.food.name, "reason": item.reason} for item in proposal.left_out
        ],
        "unmatched": [
            {"food": item.line.food.name, "reason": item.reason, "message": item.message}
            for item in proposal.unmatched
        ],
    }


def basket_counts(proposal: Proposal) -> dict[str, int]:
    """How many lines; how many new (chosen by search), to check, left out and unmatched.

    ``flagged_count`` is ``Proposal.to_check``: flagged lines (NEW doesn't count), "check units"
    foods not decided yet, and foods not found. It is the count the status follows.
    ``skipped_count`` is how many of the left-out lines (``left_out_count``) are skipped foods.
    """
    return {
        "line_count": len(proposal.lines),
        "new_count": sum(Flag.NEW in line.flags for line in proposal.lines),
        "flagged_count": proposal.to_check,
        "left_out_count": len(proposal.left_out),
        "skipped_count": sum(item.reason == "skipped" for item in proposal.left_out),
        "unmatched_count": len(proposal.unmatched),
    }


# -- slots ------------------------------------------------------------------------------------


def _when(text: str | None, tz: tzinfo) -> datetime | None:
    """An ISO time with a zone, in Home Assistant's zone; None for anything else ("18:00")."""
    if not text:
        return None
    try:
        value = datetime.fromisoformat(text)
    except ValueError:
        return None
    return value.astimezone(tz) if value.tzinfo is not None else None


def slot_label(slot: Slot, tz: tzinfo) -> str:
    """A slot as the select shows it: "Fri 12 Dec 18:00–19:00, £3.50".

    Tesco's and the fake shop's times are ISO times; Sainsbury's are "18:00" with a date such
    as "Friday 12 Dec", shown as they come.
    """
    start, end = _when(slot.start_time, tz), _when(slot.end_time, tz)
    if start is not None:
        text = f"{start:%a} {start.day} {start:%b} {start:%H:%M}"
        if end is not None:
            text += f"–{end:%H:%M}"
    else:
        times = "–".join(t for t in (slot.start_time, slot.end_time) if t)
        text = " ".join(part for part in (slot.date, times) if part) or str(slot.slot_id)
    if slot.price is not None:
        text += f", £{slot.price:.2f}"
    return text


def slot_choices(slots: Iterable[Slot], tz: tzinfo) -> tuple[SlotChoice, ...]:
    """The available slots with an id, each with a label of its own."""
    choices: list[SlotChoice] = []
    seen: set[str] = set()
    for slot in slots:
        if not slot.available or slot.slot_id is None:
            continue
        label = slot_label(slot, tz)
        if label in seen:
            label = f"{label} ({slot.slot_id})"
        seen.add(label)
        choices.append(SlotChoice(slot.slot_id, label, slot.price))
    return tuple(choices)


def _saved_approval(data: Any, proposal: Proposal | None) -> Approval | None:
    """The saved approval, if it can be read and is the approval of this basket."""
    if not isinstance(data, dict) or proposal is None:
        return None
    try:
        approval = Approval.from_dict(data)
    except (KeyError, TypeError, ValueError, ArithmeticError) as err:
        LOGGER.warning("The saved approval couldn't be read, so it is left out: %r", err)
        return None
    return approval if approval.fingerprint == proposal.fingerprint else None


def _carried(decisions: Decisions) -> Decisions:
    """The card's choices that carry over to the next build (answer 44): "Just this week",
    the number of packs, and the "check units" decisions. "We have it" is in Tandoor, and the
    confirmed products are in the product memory."""
    return Decisions(
        units=decisions.units, this_week=decisions.this_week, quantities=decisions.quantities
    )


# -- the runner -------------------------------------------------------------------------------


class BasketRunner:
    """One config entry's basket: its shop, slot, last build and status."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry_id: str,
        client: GatewayClient,
        memory: ProductMemory,
        *,
        default_retailer: str,
        pack_choice: PackChoice,
        limit: Decimal = Decimal(DEFAULT_LIMIT),
        delivery_rule: DeliveryRule = DeliveryRule(),
        skip_foods: tuple[str, ...] = DEFAULT_SKIP_FOODS,
        ai_entity: str | None = None,
        ai_timeout: float = DEFAULT_AI_TIMEOUT,
        create_task: Callable[[Coroutine[Any, Any, None], str], asyncio.Task[None]] | None = None,
        approvers: tuple[Approver, ...] = (),
        approval_expiry: timedelta = timedelta(minutes=DEFAULT_APPROVAL_EXPIRY),
        lines: Callable[[], Iterable[ShoppingLine]],
        read_tandoor: Callable[[], Awaitable[str | None]],
        label: Callable[[str], str | None] = lambda _: None,
        refused: Callable[[], None] = lambda: None,
    ) -> None:
        """Build with these; ``read_tandoor`` reads the list and Pantry again before a build.

        ``read_tandoor`` answers None, or what went wrong in plain words.

        ``label`` names a shop (from the gateway's health); ``refused`` is called when the
        gateway refuses its token, to ask for the new one.

        ``ai_entity`` is the ``ai_task`` entity that checks the matches (None: no check) and
        ``ai_timeout`` the seconds one check may take; ``create_task(coro, name)`` runs the check
        as a background task (the config entry's, so unloading stops it).
        """
        self._hass = hass
        self._entry_id = entry_id
        self._store: Store[dict[str, Any]] = _BasketStore(
            hass, STORAGE_VERSION, storage_key(entry_id), minor_version=STORAGE_MINOR_VERSION
        )
        self._client = client
        self._memory = memory
        self._default_retailer = default_retailer
        self._pack_choice = pack_choice
        self._limit = limit
        self._delivery_rule = delivery_rule
        self._skip_foods = skip_foods
        self._ai_entity = ai_entity
        self._ai_timeout = ai_timeout
        self._create_task = create_task or (
            lambda coro, name: hass.async_create_background_task(coro, name, eager_start=False)
        )
        self._ai_task: asyncio.Task[None] | None = None
        """The check that is running now."""
        self._ai_generation = 0
        """Raised by every build and every giving up, so a check of an older basket is dropped."""
        self._approvers = approvers
        self._approval_expiry = approval_expiry
        self._expiry: CALLBACK_TYPE | None = None
        """Cancels the timer that ends the approval."""
        self._lines = lines
        self._read_tandoor = read_tandoor
        self._label = label
        self._refused = refused
        self._lock = asyncio.Lock()
        """Held by a build or a change, so they run one at a time."""
        self._building = False
        self._on_hand_meanwhile: set[int] = set()
        """Foods "We have it" was used on during the build running."""
        self._on_hand_during_approval: set[int] = set()
        """Foods "We have it" was used on while the basket was being approved."""
        self._listeners: list[Callable[[], None]] = []

        self.retailer = default_retailer
        """The shop the next basket is built for."""
        self.slot: SlotChoice | None = None
        """The delivery slot chosen for the next basket."""
        self.slots: tuple[SlotChoice, ...] = ()
        """The shop's available slots at the last read."""
        self.slots_error: str | None = None
        """Why the last slot read failed."""
        self.status = Status.IDLE
        self.error: str | None = None
        """Why the last build failed."""
        self.proposal: Proposal | None = None
        self.built_at: datetime | None = None
        self.slot_label: str | None = None
        """The label of the basket's slot when it was built."""
        self.approval: Approval | None = None
        """What was approved, by whom, and what came of it; None until Approve."""
        self.closed = False
        """The basket was cancelled, or its approval expired: the next build starts afresh."""
        self.ai_status = AiStatus.OFF
        """Where the AI check of the basket is: ``off`` when none was made."""
        self.ai_reason: AiReason | None = None
        """Why the check was ``unavailable``."""
        self.ai_verdicts: dict[int, AiVerdict] = {}
        """What the check said about this basket, by food id (also what was remembered)."""
        self._ai_cache: dict[tuple[str, int, str], AiVerdict] = {}
        """Every verdict kept, by shop, food and product, oldest first (``AI_CACHE_LIMIT``)."""

    # -- state --------------------------------------------------------------------------------

    @property
    def building(self) -> bool:
        """Whether a build is running (or waiting for a change to the basket to finish)."""
        return self._building

    @property
    def ai_checking(self) -> bool:
        """Whether the AI check is running (Approve is refused until it is over)."""
        return self.ai_status is AiStatus.CHECKING

    @property
    def editable(self) -> bool:
        """The card's actions can change the basket now (``_editable`` says why not)."""
        proposal = self.proposal
        return (
            proposal is not None
            and proposal.editable
            and not self._building
            and not self.closed
            and self.status not in APPROVING
        )

    @property
    def limit(self) -> Decimal:
        """What goods plus the delivery charge that counts may come to, from the options."""
        return self._limit

    @property
    def delivery_rule(self) -> DeliveryRule:
        """The low-basket threshold and charge, from the options (``delivery_charge``)."""
        return self._delivery_rule

    @property
    def skip_foods(self) -> tuple[str, ...]:
        """The patterns of the foods a new build leaves out as skipped, from the options."""
        return self._skip_foods

    @property
    def approvers(self) -> tuple[Approver, ...]:
        """The users who may approve or cancel, with their phones, from the options."""
        return self._approvers

    @property
    def short_fingerprint(self) -> str | None:
        """The basket's fingerprint, first 8 characters; None without a basket."""
        return self.proposal.short_fingerprint if self.proposal is not None else None

    def shop(self, retailer: str | None = None) -> str:
        """A shop's name, for errors."""
        retailer = retailer or self.retailer
        return self._label(retailer) or LABELS.get(retailer, retailer)

    @callback
    def async_add_listener(self, listener: Callable[[], None]) -> CALLBACK_TYPE:
        """Call ``listener`` after every change; return a function that stops it."""
        self._listeners.append(listener)

        @callback
        def remove() -> None:
            self._listeners.remove(listener)

        return remove

    @callback
    def _changed(self) -> None:
        for listener in list(self._listeners):
            listener()
        async_dispatcher_send(self._hass, basket_signal(self._entry_id))

    async def async_load(self) -> None:
        """Read the saved basket and choices. Anything that can't be read is left out."""
        data = await self._store.async_load() or {}
        if not isinstance(data, dict):
            data = {}
        # A shop chosen with the select holds until the options name another one.
        retailer = data.get("retailer")
        if isinstance(retailer, str) and data.get("retailer_option") == self._default_retailer:
            self.retailer = retailer
        slot = data.get("slot")
        if isinstance(slot, dict) and self.retailer == retailer:
            try:
                self.slot = SlotChoice(
                    str(slot["slot_id"]), str(slot["label"]), _price(slot.get("price"))
                )
            except KeyError:
                self.slot = None
        proposal = data.get("proposal")
        rebased = False
        if isinstance(proposal, dict):
            try:
                loaded = Proposal.from_dict(proposal)
                # Under today's options: a changed delivery charge is a new fingerprint, so an
                # approval or a notification made under the old ones is refused.
                self.proposal = loaded.with_delivery_rule(self._delivery_rule)
                rebased = self.proposal.fingerprint != loaded.fingerprint
                built_at = data.get("built_at")
                self.built_at = dt_util.parse_datetime(built_at) if built_at else None
                self.slot_label = data.get("slot_label")
            except (KeyError, TypeError, ValueError, ArithmeticError) as err:
                LOGGER.warning("The saved basket couldn't be read, so it is left out: %r", err)
                self.proposal = None
        try:
            status = Status(data.get("status"))
        except ValueError:
            status = Status.IDLE
        self.closed = data.get("closed") is True
        self._load_ai(data)
        self.approval = _saved_approval(data.get("approval"), self.proposal)
        self.error = None
        if status is Status.FAILED:
            self.error = data.get("error")
        elif self.proposal is None:
            status = Status.IDLE
        elif status in APPROVING:
            # An approval cut short by a restart: the dry run may or may not have run, and
            # nothing was written either way.
            status, self.error = Status.FAILED, RESTARTED
        elif status in CLOSED and self.closed:
            pass
        elif status in AFTER_APPROVAL and self.approval is not None:
            if status is Status.DRY_RUN_DONE and self.approval.expires_at <= dt_util.utcnow():
                status, self.closed = Status.EXPIRED, True
                self.status = status
                await self._save()
        else:
            # Also a build cut short by a restart: show the last basket, if any.
            status = review_status(self.proposal)
        self.status = status
        if status is Status.DRY_RUN_DONE and self.approval is not None:
            self._arm_expiry(self.approval)
        if rebased and self.proposal is not None:
            LOGGER.debug(
                "The delivery options changed: basket %s is now %s",
                loaded.short_fingerprint,
                self.proposal.short_fingerprint,
            )
            await self._save()

    def _load_ai(self, data: dict[str, Any]) -> None:
        """Read the AI check's state and the verdicts kept. Anything that can't be read is left
        out. A check cut short by a restart didn't finish, so it is ``unavailable``; without an AI
        entity in the options there is no check."""
        self._ai_cache = {}
        kept = data.get("ai_cache")
        for item in kept if isinstance(kept, list) else ():
            try:
                verdict = AiVerdict.from_dict(item)
                self._ai_cache[(str(item["retailer"]), verdict.food_id, verdict.product_uid)] = (
                    verdict
                )
            except (KeyError, TypeError, ValueError, AttributeError):
                continue
        while len(self._ai_cache) > AI_CACHE_LIMIT:
            del self._ai_cache[next(iter(self._ai_cache))]
        self.ai_status, self.ai_reason = AiStatus.OFF, None
        saved = data.get("ai")
        if self._ai_entity and isinstance(saved, dict) and self.proposal is not None:
            try:
                status = AiStatus(saved.get("status"))
                reason = AiReason(saved["reason"]) if saved.get("reason") else None
            except ValueError:
                return
            if status is AiStatus.CHECKING:
                status, reason = AiStatus.UNAVAILABLE, AiReason.ERROR
            self.ai_status, self.ai_reason = status, reason
        if self.proposal is not None:
            self.ai_verdicts = dict(self.proposal.ai)

    async def _save(self) -> None:
        await self._store.async_save(
            {
                "retailer": self.retailer,
                "retailer_option": self._default_retailer,
                "slot": {
                    "slot_id": self.slot.slot_id,
                    "label": self.slot.label,
                    "price": str(self.slot.price) if self.slot.price is not None else None,
                }
                if self.slot
                else None,
                "status": self.status.value,
                "error": self.error,
                "proposal": self.proposal.as_dict() if self.proposal else None,
                "built_at": self.built_at.isoformat() if self.built_at else None,
                "slot_label": self.slot_label,
                "approval": self.approval.as_dict() if self.approval else None,
                "closed": self.closed,
                "ai": {
                    "status": self.ai_status.value,
                    "reason": self.ai_reason.value if self.ai_reason else None,
                },
                "ai_cache": [
                    {"retailer": retailer, **verdict.as_dict()}
                    for (retailer, _, _), verdict in self._ai_cache.items()
                ],
            }
        )

    @callback
    def async_stop(self) -> None:
        """The config entry is being unloaded: stop the timer that ends an approval, and the AI
        check."""
        self._disarm_expiry()
        self._cancel_check()

    async def async_remove(self) -> None:
        """Delete the saved basket (the config entry was removed)."""
        await self._store.async_remove()

    # -- choices ------------------------------------------------------------------------------

    async def async_set_retailer(self, retailer: str) -> None:
        """Build for another shop from now on; its slots are read, and no slot is chosen."""
        if retailer == self.retailer:
            return
        self.retailer = retailer
        self.slot = None
        self.slots = ()
        self.slots_error = None
        await self._save()
        self._changed()
        await self.async_refresh_slots()

    async def async_set_slot(self, slot_id: str | None) -> None:
        """Choose one of the available slots, or none."""
        if slot_id is None:
            self.slot = None
        else:
            choice = next((c for c in self.slots if c.slot_id == slot_id), None)
            if choice is None:
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key=SLOT_NOT_AVAILABLE,
                    translation_placeholders={"slot": slot_id, "shop": self.shop()},
                )
            self.slot = choice
        await self._save()
        self._changed()

    async def async_refresh_slots(self) -> None:
        """Read the shop's slots again. A failed read leaves none, with the reason."""
        retailer = self.retailer
        try:
            answer = await self._client.slots(retailer)
        except GatewayError as err:
            if isinstance(err, GatewayAuthError):
                self._refused()
            LOGGER.debug("Reading %s's slots failed: %s", retailer, err)
            if retailer != self.retailer:
                return  # the shop changed meanwhile
            self.slots = ()
            self.slots_error = plain_error(err, self.shop(retailer))
            self.slot = None
        else:
            if retailer != self.retailer:
                return
            self.slots = slot_choices(answer.slots, dt_util.get_default_time_zone())
            self.slots_error = None
            if self.slot is not None:
                # The slot as the shop offers it now, with its price as it is now.
                offered = {c.slot_id: c for c in self.slots}.get(self.slot.slot_id)
                if offered is None:
                    LOGGER.debug("Slot %s is no longer offered; none chosen", self.slot.slot_id)
                self.slot = offered
        await self._save()
        self._changed()

    # -- building -----------------------------------------------------------------------------

    async def async_build(
        self, *, retailer: str | None = None, slot_id: str | None = None
    ) -> Proposal:
        """Build the basket (for this shop and slot, which become the chosen ones)."""
        if self._building:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key=BUILD_RUNNING)
        if self.status in APPROVING:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key=APPROVAL_RUNNING
            )
        self._building = True
        self._on_hand_meanwhile.clear()
        try:
            async with self._lock:  # a change to the basket being made finishes first
                return await self._build(retailer, slot_id)
        finally:
            self._building = False
            self._on_hand_meanwhile.clear()
            # Told once the build is over, so the basket can be changed again (``building``).
            self._changed()

    async def _build(self, retailer: str | None, slot_id: str | None) -> Proposal:
        if self.status in APPROVING:  # an approval got in first
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key=APPROVAL_RUNNING
            )
        before = (self.status, self.error)
        self.status, self.error = Status.BUILDING, None
        self._changed()
        try:
            if retailer is not None and retailer != self.retailer:
                self.retailer, self.slot, self.slots = retailer, None, ()
            await self.async_refresh_slots()
            if slot_id is not None:
                await self.async_set_slot(slot_id)
            if (problem := await self._read_tandoor()) is not None:
                raise _Failed(problem)
            proposal = await async_build_proposal(
                self._client,
                self._memory,
                self.retailer,
                list(self._lines()),
                slot_id=self.slot.slot_id if self.slot else None,
                slot_price=self.slot.price if self.slot else None,
                delivery_rule=self._delivery_rule,
                pack_choice=self._pack_choice,
                decisions=self._carry_over(),
                skip_foods=self._skip_foods,
            )
        except ServiceValidationError:
            self.status, self.error = before
            await self._save()
            raise
        except (GatewayError, _Failed) as err:
            if isinstance(err, GatewayAuthError):
                self._refused()
            if isinstance(err, GatewayError):
                message = plain_error(err, self.shop())
            else:
                message = str(err)
            await self._failed(message)
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key=BUILD_FAILED,
                translation_placeholders={"error": message},
            ) from err
        except Exception as err:
            await self._failed(f"Unexpected error: {err!r}")
            raise
        if self._on_hand_meanwhile:
            decisions = proposal.decisions
            on_hand = decisions.on_hand | (self._on_hand_meanwhile & set(proposal.foods()))
            proposal = proposal.changed(decisions=replace(decisions, on_hand=on_hand))
        # The AI verdicts remembered from earlier builds count at once; what is new is asked after.
        proposal, asks = self._ai_start(proposal)
        # The new basket is shown from here, so "We have it" from now on changes it directly.
        self.proposal = proposal
        self.built_at = dt_util.now()
        self.slot_label = self.slot.label if self.slot else None
        self.status, self.error = review_status(proposal), None
        self.closed = False
        self._drop_approval()
        await self._save()
        LOGGER.debug(
            "Built a basket at %s: %d lines, £%s, %s",
            self.retailer,
            len(proposal.lines),
            proposal.total,
            proposal.short_fingerprint,
        )
        if self.ai_checking:
            # After the basket is shown and saved. The notification waits for it; Approve can't.
            self._ai_task = self._create_task(
                self._run_check(self._ai_generation, asks), "tandoor_groceries AI check"
            )
        if self.status is Status.READY:
            self._announce("ready")
        return proposal

    def _carry_over(self) -> Decisions | None:
        """The last basket's card choices that carry over (answer 44), unless it was given up."""
        if self.proposal is None or self.closed:
            return None
        return _carried(self.proposal.decisions)

    # -- the AI check -------------------------------------------------------------------------

    def _ai_start(self, proposal: Proposal) -> tuple[Proposal, tuple[AskLine, ...]]:
        """A basket was built: drop the check of the one before, and say what this one gets.

        Without an AI entity the check is ``off`` and nothing is added. Otherwise the verdicts
        remembered for this basket's products are applied, and what is left to ask is returned:
        ``checking`` when there is any (the caller starts the check), ``done`` when there is
        none.
        """
        self._cancel_check()
        self.ai_reason, self.ai_verdicts = None, {}
        if not self._ai_entity:
            self.ai_status = AiStatus.OFF
            return proposal, ()
        known: dict[int, AiVerdict] = {}
        pending: list[AskLine] = []
        for ask in proposal.ai_asks():
            remembered = self._ai_cache.get((proposal.retailer, ask.food_id, ask.product_uid))
            if remembered is None:
                pending.append(ask)
            else:
                known[ask.food_id] = remembered.offered(ask.others)
        self.ai_verdicts = known
        if known and proposal.editable:
            proposal = proposal.changed(ai=known)
        self.ai_status = AiStatus.CHECKING if pending else AiStatus.DONE
        return proposal, tuple(pending)

    def _remember_verdicts(self, retailer: str, verdicts: Iterable[AiVerdict]) -> None:
        """Keep the verdicts for the next builds, the newest last."""
        for verdict in verdicts:
            key = (retailer, verdict.food_id, verdict.product_uid)
            self._ai_cache.pop(key, None)
            self._ai_cache[key] = verdict
        while len(self._ai_cache) > AI_CACHE_LIMIT:
            del self._ai_cache[next(iter(self._ai_cache))]

    def _cancel_check(self) -> None:
        """Give up a check that is running (a new basket, a basket given up, or an unload)."""
        self._ai_generation += 1
        task, self._ai_task = self._ai_task, None
        if task is not None and not task.done():
            task.cancel()
        if self.ai_status is AiStatus.CHECKING:
            self.ai_status, self.ai_reason = AiStatus.OFF, None

    async def _run_check(self, generation: int, asks: tuple[AskLine, ...]) -> None:
        """Ask, then (once the lock is free) record how it went and tell the listeners."""
        try:
            result = await async_check(self._hass, self._ai_entity, asks, self._ai_timeout)
        except Exception as err:  # noqa: BLE001 - never into the build: it answers, it doesn't raise
            LOGGER.warning("The AI check failed in a way it didn't expect: %r", err)
            result = CheckResult(AiStatus.UNAVAILABLE, AiReason.ERROR)
        async with self._lock:
            if generation != self._ai_generation:
                return  # another basket since
            self._ai_task = None
            self.ai_status, self.ai_reason = result.status, result.reason
            proposal = self.proposal
            if proposal is not None:
                self._remember_verdicts(proposal.retailer, result.verdicts.values())
            self.ai_verdicts = {**self.ai_verdicts, **result.verdicts}
            LOGGER.debug(
                "The AI check ended %s%s: %d of %d lines",
                result.status.value,
                f" ({result.reason.value})" if result.reason else "",
                len(result.verdicts),
                len(asks),
            )
            if proposal is not None and proposal.editable and result.verdicts:
                # What changed in the basket meanwhile stays: it is put together from its parts.
                self.proposal = proposal.changed(ai=self.ai_verdicts)
                if self.status in (Status.REVIEW, Status.READY):
                    self.status = review_status(self.proposal)
            await self._save()
            self._changed()

    async def async_wait_check(self) -> None:
        """Wait until no AI check is running. It ends within the options' time limit."""
        while (task := self._ai_task) is not None:
            await asyncio.wait({task})
            if self._ai_task is task:  # ended without clearing itself (cancelled from outside)
                self._ai_task = None

    # -- the approval's time limit ----------------------------------------------------------------

    def _arm_expiry(self, approval: Approval) -> None:
        """End the approval when its time is up."""
        self._disarm_expiry()
        self._expiry = async_track_point_in_utc_time(
            self._hass, self._async_expire, approval.expires_at
        )

    def _disarm_expiry(self) -> None:
        if self._expiry is not None:
            self._expiry()
            self._expiry = None

    def _drop_approval(self) -> None:
        """Forget the approval (the basket was built again or changed)."""
        self._disarm_expiry()
        self.approval = None

    async def _async_expire(self, _now: datetime) -> None:
        """The approval's time is up: a dry run that is done becomes ``expired``."""
        self._expiry = None
        async with self._lock:  # an approval still running finishes first
            approval = self.approval
            if (
                approval is None
                or self.status is not Status.DRY_RUN_DONE
                or approval.expires_at > dt_util.utcnow()
            ):
                return
            LOGGER.debug("The approval of basket %s expired", self.short_fingerprint)
            self.status, self.closed = Status.EXPIRED, True
            await self._save()
            self._changed()
            self._announce("approval")

    async def _failed(self, message: str) -> None:
        self.status, self.error = Status.FAILED, message
        await self._save()

    # -- approving (C3) -----------------------------------------------------------------------

    def find_approver(self, who: str | None) -> Approver | None:
        """The approver a Home Assistant user id, or a phone's notify service name, belongs to."""
        if not who:
            return None
        phone = notify_name(who)
        for approver in self._approvers:
            if approver.user_id == who or (phone is not None and approver.notify == phone):
                return approver
        return None

    def approve_refusal(self) -> Refusal | None:
        """Why the basket can't be approved now, whoever asks; None when it can.

        The one place the card's ``can_approve`` and Approve itself ask. In this order: a build
        is running, the AI check is running (never longer than its time limit), there is no
        basket, it was given up or can't be changed, an approval is running, nobody may approve, something needs a look, it was approved already, it isn't
        ready, it holds nothing, its slot has no price, it is over the spending limit.
        """
        return self._structural_refusal() or self._content_refusal()

    def _structural_refusal(self) -> Refusal | None:
        if self._building:
            return Refusal(BUILD_RUNNING)
        if self.ai_checking:
            return Refusal(AI_CHECKING)
        if self.proposal is None:
            return Refusal(NO_BASKET)
        if self.closed:
            return Refusal(BASKET_CLOSED)
        if self.status in APPROVING:
            return Refusal(APPROVAL_RUNNING)
        if not self.proposal.editable:
            return Refusal(BASKET_OUTDATED)
        return None

    def _content_refusal(self) -> Refusal | None:
        proposal = self.proposal
        if proposal is None:
            return Refusal(NO_BASKET)
        if not self._approvers:
            return Refusal(NO_APPROVERS)
        if self.status is Status.REVIEW or proposal.needs_review:
            return Refusal(NEEDS_A_LOOK, {"count": str(proposal.to_check)})
        if self.status is Status.DRY_RUN_DONE:
            return Refusal(ALREADY_APPROVED)
        if self.status is not Status.READY:
            return Refusal(NOT_READY, {"status": self.status.value})
        if not proposal.lines:
            return Refusal(EMPTY_BASKET)
        if proposal.slot_id is not None and proposal.slot_price is None:
            return Refusal(SLOT_PRICE_UNKNOWN, {"slot": self.slot_label or proposal.slot_id})
        over_by = proposal.spend - self._limit
        if over_by > 0:
            return Refusal(
                OVER_LIMIT,
                {
                    "total": pounds(proposal.spend),
                    "limit": pounds(self._limit),
                    "over_by": pounds(over_by),
                },
                over_by,
            )
        return None

    async def async_approve_as(self, approver: str | None, fingerprint: str) -> Approval:
        """Approve the basket for this approver (a user id, or a phone's notify service name).

        The one way in, for the ``approve_basket`` action (which passes the calling user's id;
        an automation has none, and is refused) and for the notification's Approve button (C3b,
        which passes the phone). ``fingerprint`` is the basket's, in full or its first 8 to 64
        characters; an old basket's is refused. All the checks run in the lock, so they hold
        when the dry run starts.

        Then, in the lock: the lines' products are remembered as confirmed, the status goes
        ``approved`` and ``filling``, and a dry ``prepare`` is sent through the gateway client
        and waited for. Nothing is written at the shop. The answer decides the status:
        ``dry_run_done``, or ``needs_reapproval`` for drift, a missing or unpriced line or a
        total now over the limit; a 409 is ``blocked``; a gateway or shop failure is
        ``failed``. Returns the approval record, which holds the result; raises
        ``ServiceValidationError`` for a refusal (the status stays as it was) and
        ``HomeAssistantError`` for a failure (the status is ``failed``).
        """
        who = self.find_approver(approver)
        if who is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key=NOT_AN_APPROVER
            )
        if self.status in APPROVING:  # refused at once, rather than after the dry run
            raise Refusal(APPROVAL_RUNNING).error()
        async with self._lock:
            if (refusal := self._structural_refusal()) is not None:
                raise refusal.error()
            proposal = self.proposal
            assert proposal is not None  # _structural_refusal has seen to it
            if not _is_fingerprint_of(proposal, fingerprint):
                raise Refusal(STALE_FINGERPRINT).error()
            if (refusal := self._content_refusal()) is not None:
                raise refusal.error()
            try:
                return await self._approve(who, proposal)
            finally:
                await self._apply_on_hand_meanwhile()

    async def _approve(self, who: Approver, proposal: Proposal) -> Approval:
        before = (self.status, self.error)
        now = dt_util.utcnow()
        user = await self._hass.auth.async_get_user(who.user_id)
        approval = Approval(
            approval_id=f"c3-{secrets.token_hex(8)}",
            approver=who.user_id,
            approver_name=user.name if user is not None else None,
            fingerprint=proposal.fingerprint,
            approved_at=now,
            expires_at=now + self._approval_expiry,
        )
        self.approval = approval
        self.status, self.error = Status.APPROVED, None
        self._changed()
        try:
            await self._confirm_lines(proposal)
            await self._save()
        except Exception:
            self.approval, (self.status, self.error) = None, before
            await self._save()
            self._changed()
            raise
        LOGGER.debug("Basket %s approved by %s", proposal.short_fingerprint, who.user_id)

        self.status = Status.FILLING
        self._changed()
        try:
            result = await self._dry_run(proposal, approval)
        except _Refused as refused:  # nothing was started: the basket stays as it was
            self.approval, (self.status, self.error) = None, before
            await self._save()
            self._changed()
            raise refused.error from None
        except _Ended as ended:
            self.approval = replace(approval, message=ended.message)
            self.status = ended.status
            self.error = ended.message if ended.fails else None
            await self._save()
            self._changed()
            self._announce("approval")
            if ended.fails:
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key=APPROVE_FAILED,
                    translation_placeholders={"error": ended.message},
                ) from ended.cause
            return self.approval
        self.approval = result
        needs = bool(result.result and result.result.reasons) or result.message is not None
        self.status = Status.NEEDS_REAPPROVAL if needs else Status.DRY_RUN_DONE
        if self.status is Status.DRY_RUN_DONE:
            if result.expires_at <= dt_util.utcnow():  # the dry run took longer than the approval
                self.status, self.closed = Status.EXPIRED, True
            else:
                self._arm_expiry(result)
        await self._save()
        self._changed()
        self._announce("approval")
        return result

    async def _confirm_lines(self, proposal: Proposal) -> None:
        """Remember each line's product as confirmed (PLAN.md 5.2), for each of its foods."""
        using: dict[int, tuple[Product, int | None]] = {}
        for line in proposal.lines:
            if proposal.is_confirmed(line):
                continue
            for food_id in line.food_ids:
                fixed = await self._remember(proposal.retailer, food_id, line.product)
                using[food_id] = (line.product, fixed)
        if not using:
            return
        confirmed = _using(proposal, using)
        if confirmed.fingerprint != proposal.fingerprint:
            # Not expected: confirming keeps the products and packs. Never approve another basket.
            raise Refusal(STALE_FINGERPRINT).error()
        self.proposal = confirmed

    async def _dry_run(self, proposal: Proposal, approval: Approval) -> Approval:
        """Send the dry ``prepare``, wait for it, and read its answer (see ``async_approve_as``).

        The limit the gateway holds the approved goods total to is Home Assistant's limit less
        the delivery charge that counts (``delivery_charge``), which only Home Assistant knows;
        ``approved_total`` stays the goods total, so the 10% drift test isn't skewed.
        """
        charge = proposal.delivery or Decimal(0)
        limit = max(self._limit - charge, Decimal("0.01"))
        body = proposal.prepare_body(approval.approval_id, "dry", limit)
        shop = self.shop(proposal.retailer)
        try:
            started = await self._client.prepare(body)
        except GatewayError as err:
            raise self._stopped(err, shop, started=False) from err
        try:
            job = await self._client.wait_job(started.job_id)
            answer = PrepareResult.from_api(job.result or {})
        except GatewayError as err:
            raise self._stopped(err, shop, started=True) from err
        except (KeyError, TypeError, ValueError, ArithmeticError) as err:
            raise _Ended(
                Status.FAILED, f"{shop}'s dry run answered in a way Home Assistant can't read", True
            ) from err
        return self._dry_run_result(proposal, approval, answer)

    def _stopped(self, err: GatewayError, shop: str, *, started: bool) -> Exception:
        """What a gateway error means for the approval: a refusal before anything started
        (412, 422, 423), ``blocked`` (409), a total now over the gateway's limit
        (``needs_reapproval``), or ``failed``."""
        if isinstance(err, GatewayAuthError):
            self._refused()
        if not started:
            if isinstance(err, GatewayModeCapped):
                return _Refused(
                    ServiceValidationError(
                        translation_domain=DOMAIN,
                        translation_key=MODE_REFUSED,
                        translation_placeholders={"cap": err.mode_cap or "dry"},
                    )
                )
            if isinstance(err, GatewayOverLimit):
                return _Refused(
                    ServiceValidationError(
                        translation_domain=DOMAIN,
                        translation_key=GATEWAY_OVER_LIMIT,
                        translation_placeholders={
                            "total": pounds(err.total) if err.total is not None else "?",
                            "limit": pounds(err.limit) if err.limit is not None else "?",
                        },
                    )
                )
            if isinstance(err, GatewayBusy):
                return _Refused(
                    ServiceValidationError(
                        translation_domain=DOMAIN,
                        translation_key=GATEWAY_BUSY,
                        translation_placeholders={"shop": shop},
                    )
                )
        if isinstance(err, GatewayConflict):
            if err.code == "order_amend":
                text = (
                    f"A {shop} order is being amended, so the gateway won't touch the trolley. "
                    "Finish or cancel the amendment, then build the basket again"
                )
            elif err.code == "trolley_not_empty":
                text = (
                    f"There are already items in the {shop} trolley. "
                    "Empty it, then build the basket again"
                )
            else:
                text = f"{shop}'s trolley isn't in a state the gateway will use: {err}"
            return _Ended(Status.BLOCKED, text, False, err)
        if isinstance(err, GatewayOverLimit):  # the prices rose past the limit during the dry run
            total = pounds(err.total) if err.total is not None else "more"
            limit = pounds(err.limit) if err.limit is not None else "the limit"
            return _Ended(
                Status.NEEDS_REAPPROVAL,
                f"The basket now prices at {total}, over the gateway's limit of {limit}",
                False,
                err,
            )
        return _Ended(Status.FAILED, plain_error(err, shop), True, err)

    def _dry_run_result(
        self, proposal: Proposal, approval: Approval, answer: PrepareResult
    ) -> Approval:
        """The approval with the dry run's answer in it, and a message when it needs approving
        again. The gateway's reasons (``drift``, ``missing``, ``price_unknown``) are kept; a
        total that with the delivery charge is now over the limit adds ``over_limit``."""
        if answer.mode != "dry" or answer.written or answer.fingerprint != proposal.fingerprint:
            raise _Ended(
                Status.FAILED,
                "The gateway answered for another basket, so nothing was approved",
                True,
            )
        goods = answer.repriced_total if answer.repriced_total is not None else proposal.total
        # At today's prices: a basket that fell under the threshold pays the low-basket charge.
        charge = delivery_charge(self._delivery_rule, proposal.retailer, goods, proposal.slot_price)
        delivery = charge.counted
        reasons = list(answer.reasons)
        if answer.needs_reapproval and not reasons:
            reasons.append("drift")
        if goods + (delivery or Decimal(0)) > self._limit:
            reasons.append("over_limit")
        items = (answer.would_fill or {}).get("items")
        if not isinstance(items, int) or isinstance(items, bool):
            items = sum(line.qty for line in proposal.lines)
        lines = (answer.would_fill or {}).get("lines")
        if not isinstance(lines, int) or isinstance(lines, bool):
            lines = len(proposal.lines)
        label = self.slot_label if proposal.slot_id is not None else None
        result = DryRunResult(
            items=items,
            lines=lines,
            total=goods,
            approved_total=proposal.total,
            delivery=delivery,
            drift_pct=answer.drift_pct,
            difference=answer.difference,
            reasons=tuple(reasons),
            moved=tuple(dict(x) for x in answer.moved),
            missing=tuple(dict(x) for x in answer.missing),
            summary=would_fill_text(
                items,
                goods,
                label,
                low_basket_text(charge, self._delivery_rule.threshold),
            ),
        )
        message = _reapproval_text(result, self._limit) if reasons else None
        return replace(approval, result=result, message=message)

    # -- cancelling ---------------------------------------------------------------------------

    async def async_cancel_as(self, approver: str | None) -> None:
        """Give the basket up (an approver, as for ``async_approve_as``): ``cancelled``.

        Its approval ends, and the next build starts without the card's choices. A basket
        being approved right now finishes that first (a dry run writes nothing), then is
        cancelled. Refused when there is nothing to cancel.
        """
        if self.find_approver(approver) is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key=NOT_AN_APPROVER
            )
        async with self._lock:
            if self._building:
                raise Refusal(BUILD_RUNNING).error()
            if self.proposal is None or self.closed or self.status is Status.IDLE:
                raise Refusal(NOTHING_TO_CANCEL).error()
            self._disarm_expiry()
            self._cancel_check()
            self.status, self.error, self.closed = Status.CANCELLED, None, True
            LOGGER.debug("Basket %s cancelled", self.proposal.short_fingerprint)
            await self._save()
            self._changed()
            self._announce("approval")

    # -- telling the notifications --------------------------------------------------------------

    @callback
    def _announce(self, kind: Literal["ready", "approval"]) -> None:
        """Send a ``BasketEvent`` for the basket as it is now (see ``event_signal``)."""
        message = self.approval.message if self.approval is not None else None
        async_dispatcher_send(
            self._hass,
            event_signal(self._entry_id),
            BasketEvent(
                kind,
                self.status,
                self.proposal.fingerprint if self.proposal is not None else None,
                self.approval if kind == "approval" else None,
                (self.error or message) if kind == "approval" else None,
            ),
        )

    async def _apply_on_hand_meanwhile(self) -> None:
        """"We have it" during the approval is applied now it is over (it voids the dry run)."""
        foods, self._on_hand_during_approval = self._on_hand_during_approval, set()
        for food_id in sorted(foods):
            await self.async_food_on_hand(food_id)

    # -- changing the basket (the card's actions) ---------------------------------------------

    async def async_choose_product(self, food_id: int, product_uid: str) -> None:
        """Use this product for the food now, and remember it for the food, confirmed.

        One of its line's other products, or any product id the gateway can look up at the
        basket's shop (refused when it is gone, out of stock or has no price).
        """
        async with self._changing() as proposal:
            _wanted_food(proposal, food_id)
            product = _known_product(proposal, food_id, product_uid)
            if product is None:
                try:
                    looked_up = await self._client.lookup(proposal.retailer, [product_uid])
                except GatewayError as err:
                    raise self._change_failed(err, proposal.retailer) from err
                product = available(looked_up.get(product_uid))
                if product is None:
                    raise ServiceValidationError(
                        translation_domain=DOMAIN,
                        translation_key=PRODUCT_NOT_AVAILABLE,
                        translation_placeholders={
                            "product": product_uid,
                            "shop": self.shop(proposal.retailer),
                        },
                    )
            fixed = await self._remember(proposal.retailer, food_id, product)
            LOGGER.debug("Basket: food %s now buys %s", food_id, product.product_uid)
            await self._apply(lambda p: _using(p, {food_id: (product, fixed)}))

    async def async_confirm_line(self, food_id: int, product_uid: str | None = None) -> None:
        """Remember the product of the line holding the food as confirmed, for all its foods.

        ``product_uid`` says which line when the food is on more than one.
        """
        async with self._changing() as proposal:
            line = _line(proposal, food_id, product_uid)
            using: dict[int, tuple[Product, int | None]] = {}
            for each in line.food_ids:
                fixed = await self._remember(proposal.retailer, each, line.product)
                using[each] = (line.product, fixed)
            LOGGER.debug("Basket: %s confirmed for foods %s", line.product_uid, line.food_ids)
            await self._apply(lambda p: _using(p, using))

    async def async_forget_product(self, food_id: int) -> None:
        """Forget the food's remembered product at the basket's shop, and search for it again."""
        async with self._changing() as proposal:
            food = _wanted_food(proposal, food_id)
            sourcing = await self._search(proposal, food, _Forgetting(self._memory, food_id))
            await self._memory.forget(proposal.retailer, food_id)
            LOGGER.debug("Basket: food %s forgotten and searched again", food_id)
            await self._apply(lambda p: _searched(p, sourcing))

    async def async_set_line_quantity(
        self, food_id: int, quantity: int, product_uid: str | None = None
    ) -> None:
        """Buy this many packs on the line holding the food, in this basket only."""
        if not 1 <= quantity <= MAX_LINE_QUANTITY:
            raise ValueError(f"A line holds 1 to {MAX_LINE_QUANTITY} packs, not {quantity}")
        async with self._changing() as proposal:
            line = _line(proposal, food_id, product_uid)
            LOGGER.debug("Basket: %d of %s", quantity, line.product_uid)

            def change(p: Proposal) -> Proposal:
                quantities = {**p.decisions.quantities, line.key: quantity}
                return p.changed(decisions=replace(p.decisions, quantities=quantities))

            await self._apply(change)

    async def async_resolve_unit_mismatch(self, food_id: int, decision: UnitDecision) -> None:
        """Decide a "check units" food: buy its whole need anyway, or have enough (left out).

        Bought anyway, a food not priced yet is looked up or searched for now.
        """
        async with self._changing() as proposal:
            food = proposal.foods().get(food_id)
            if food is None:
                raise _not_in_basket(food_id)
            if not any(
                line.food.id == food_id and line.check_units and not line.checked
                for line in proposal.shopping or ()
            ):
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key=NO_UNIT_MISMATCH,
                    translation_placeholders={"food": food.name},
                )
            sourcing: Sourcing | None = None
            if decision == "buy_anyway" and food_id not in proposal.sourcing:
                sourcing = await self._search(proposal, food, self._memory)
            LOGGER.debug("Basket: food %s, %s", food_id, decision)

            def change(p: Proposal) -> Proposal:
                units = {**p.decisions.units, food_id: decision}
                found = {**p.sourcing, food_id: sourcing} if sourcing is not None else None
                return p.changed(sourcing=found, decisions=replace(p.decisions, units=units))

            await self._apply(change)

    async def async_drop_line(self, food_id: int) -> None:
        """"Just this week": leave the food out of this basket. Tandoor is untouched."""
        async with self._changing() as proposal:
            if food_id not in _droppable(proposal):
                raise _not_in_basket(food_id)
            LOGGER.debug("Basket: food %s left out this week", food_id)
            await self._apply(
                lambda p: p.changed(
                    decisions=replace(p.decisions, this_week=p.decisions.this_week | {food_id})
                )
            )

    async def async_set_search_words(self, food_id: int, words: str | None) -> None:
        """Save the food's search words (empty clears them), forget its remembered product at
        the basket's shop, and search for it again with them (or its name)."""
        async with self._changing() as proposal:
            food = _wanted_food(proposal, food_id)
            text = search_text(words)
            sourcing = await self._search(
                proposal, food, _Forgetting(self._memory, food_id, words={food_id: text})
            )
            await self._memory.async_set_search_words(food_id, text)
            await self._memory.forget(proposal.retailer, food_id)
            LOGGER.debug("Basket: food %s searched for as %r", food_id, sourcing.query)
            await self._apply(lambda p: _searched(p, sourcing))

    async def async_food_on_hand(self, food_id: int) -> None:
        """"We have it" went through (writer.py): leave the food out, as on hand.

        Nothing to do when the basket doesn't list the food or can't be changed. During a build
        the basket shown changes now, and the one being built when it is done.
        """
        if self._building:
            self._on_hand_meanwhile.add(food_id)
        if self.status in APPROVING:  # applied once the approval is over
            self._on_hand_during_approval.add(food_id)
            return
        proposal = self.proposal
        if (
            proposal is None
            or not proposal.editable
            or food_id in proposal.decisions.on_hand
            or food_id not in proposal.foods()
        ):
            return
        LOGGER.debug("Basket: food %s is on hand", food_id)
        await self._apply(
            lambda p: p.changed(
                decisions=replace(p.decisions, on_hand=p.decisions.on_hand | {food_id})
            )
        )

    def _editable(self) -> Proposal:
        """The basket the card's actions change: refused during a build, or if it can't be."""
        if self._building:
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key=BUILD_RUNNING)
        if self.proposal is None:
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key=NO_BASKET)
        if self.closed:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key=BASKET_CLOSED
            )
        if self.status in APPROVING:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key=APPROVAL_RUNNING
            )
        if not self.proposal.editable:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key=BASKET_OUTDATED
            )
        return self.proposal

    @asynccontextmanager
    async def _changing(self) -> AsyncIterator[Proposal]:
        """One change at a time, never during a build; yields the basket to change."""
        self._editable()  # refused at once, rather than after a build
        async with self._lock:
            yield self._editable()

    async def _apply(self, change: Callable[[Proposal], Proposal]) -> None:
        """Change the basket now: put it together again, follow its status, save, tell."""
        proposal = self.proposal
        if proposal is None or not proposal.editable:
            return
        was = (self.status, proposal.fingerprint)
        self.proposal = change(proposal)
        if self.status in (Status.REVIEW, Status.READY):
            self.status = review_status(self.proposal)
        elif self.status in AFTER_APPROVAL or (self.status is Status.FAILED and self.approval):
            # The basket is not the one that was approved any more.
            self._drop_approval()
            self.status, self.error = review_status(self.proposal), None
        await self._save()
        self._changed()
        if self.status is Status.READY and was != (Status.READY, self.proposal.fingerprint):
            self._announce("ready")

    async def _remember(self, retailer: str, food_id: int, product: Product) -> int | None:
        """Remember the product for the food, confirmed; return its fixed number of packs.

        A record for the same product keeps its quantity rule; any record's Pantry place and
        search hint are kept.
        """
        old = self._memory.get(retailer, food_id)
        same = old is not None and old.product_uid == product.product_uid
        quantity = old.quantity if old is not None and same else "auto"
        await self._memory.remember(
            retailer,
            food_id,
            RememberedProduct.from_product(
                product,
                confirmed=True,
                quantity=quantity,
                location_id=old.location_id if old is not None else None,
                hint=old.hint if old is not None else None,
            ),
        )
        return quantity if isinstance(quantity, int) else None

    async def _search(self, proposal: Proposal, food: Food, memory: Remembered) -> Sourcing:
        """Look up or search for one food at the basket's shop, as a build would."""
        try:
            found = await async_source(
                self._client, memory, proposal.retailer, [food], pack_choice=self._pack_choice
            )
        except GatewayError as err:
            raise self._change_failed(err, proposal.retailer) from err
        return found[food.id]

    def _change_failed(self, err: GatewayError, retailer: str) -> HomeAssistantError:
        if isinstance(err, GatewayAuthError):
            self._refused()
        LOGGER.debug("Changing the basket failed: %s", err)
        return HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key=CHANGE_FAILED,
            translation_placeholders={"error": plain_error(err, self.shop(retailer))},
        )


class _Forgetting:
    """The memory as it is about to be: one food's product forgotten, maybe with new words.

    The search is made with it before the memory changes, so a failed search changes nothing.
    """

    def __init__(
        self, memory: Remembered, food_id: int, *, words: Mapping[int, str | None] | None = None
    ) -> None:
        self._memory = memory
        self._food_id = food_id
        self._words = words or {}

    def get(self, retailer: str, food_id: int) -> RememberedProduct | None:
        return None if food_id == self._food_id else self._memory.get(retailer, food_id)

    def pack_choice(self, food_id: int) -> PackChoice | None:
        return self._memory.pack_choice(food_id)

    def search_words(self, food_id: int) -> str | None:
        if food_id in self._words:
            return self._words[food_id]
        return self._memory.search_words(food_id)


def _not_in_basket(food_id: int) -> ServiceValidationError:
    return ServiceValidationError(
        translation_domain=DOMAIN,
        translation_key=FOOD_NOT_IN_BASKET,
        translation_placeholders={"food_id": str(food_id)},
    )


def _wanted_food(proposal: Proposal, food_id: int) -> Food:
    """The food, if the basket buys it or didn't find it."""
    for line in proposal.lines:
        for shopping in line.lines:
            if shopping.food.id == food_id:
                return shopping.food
    for item in proposal.unmatched:
        if item.line.food.id == food_id:
            return item.line.food
    raise _not_in_basket(food_id)


def _droppable(proposal: Proposal) -> set[int]:
    """The foods "Just this week" can leave out: bought, not found, or still to decide."""
    return {
        *(food_id for line in proposal.lines for food_id in line.food_ids),
        *(item.line.food.id for item in proposal.unmatched),
        *(
            item.line.food.id
            for item in proposal.left_out
            if item.reason in ("check_units", "have_enough", "this_week")
        ),
    }


def _line(proposal: Proposal, food_id: int, product_uid: str | None) -> ProposalLine:
    """The line holding the food (with this product, if given)."""
    lines = [
        line
        for line in proposal.lines
        if food_id in line.food_ids and product_uid in (None, line.product_uid)
    ]
    if not lines:
        raise _not_in_basket(food_id)
    if len(lines) > 1:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key=FOOD_ON_SEVERAL_LINES,
            translation_placeholders={"food": proposal.foods()[food_id].name},
        )
    return lines[0]


def _known_product(proposal: Proposal, food_id: int, product_uid: str) -> Product | None:
    """The product, if the basket already has it: on the food's lines or among their choices."""
    for line in proposal.lines:
        if food_id not in line.food_ids:
            continue
        if line.product_uid == product_uid:
            return line.product
        for other in line.alternatives:
            if other.product.product_uid == product_uid:
                return other.product
    sourcing = proposal.sourcing.get(food_id)
    for candidate in sourcing.candidates if sourcing is not None else ():
        if candidate.product_uid == product_uid and candidate.price is not None and (
            candidate.in_stock is not False
        ):
            return candidate
    return None


def _using(proposal: Proposal, using: Mapping[int, tuple[Product, int | None]]) -> Proposal:
    """Each food uses its product as is from now on, confirmed in this basket too."""
    sourcing = dict(proposal.sourcing)
    for food_id, (product, fixed) in using.items():
        old = sourcing.get(food_id) or Sourcing(food_id, product.name)
        sourcing[food_id] = old.using(product, fixed=fixed)
    confirmed = {
        **proposal.decisions.confirmed,
        **{food_id: product.product_uid for food_id, (product, _) in using.items()},
    }
    return proposal.changed(
        sourcing=sourcing, decisions=replace(proposal.decisions, confirmed=confirmed)
    )


def _searched(proposal: Proposal, found: Sourcing) -> Proposal:
    """The food sourced anew (searched again): nothing about it is confirmed any more."""
    confirmed = {k: v for k, v in proposal.decisions.confirmed.items() if k != found.food_id}
    return proposal.changed(
        sourcing={**proposal.sourcing, found.food_id: found},
        decisions=replace(proposal.decisions, confirmed=confirmed),
    )
