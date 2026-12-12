"""Building the basket in Home Assistant (PLAN.md 5.2 to 5.4): the button, the action, the selects.

``BasketRunner`` holds one config entry's basket:

- **the shop** it is built for: the options' ``retailer`` to start with; a choice made with the
  retailer select is kept until the options name another shop;
- **the delivery slot**: none, or one of the shop's available slots. The slots are read again
  when the shop changes and before each build. A slot read that fails leaves no slot, with the
  reason in ``slots_error``; a chosen slot that is no longer offered is dropped;
- **the last basket** (``proposal``), when it was built, and **the status**: ``idle`` (none yet),
  ``building``, ``review`` (built, and something needs a look: ``Proposal.to_check``),
  ``ready`` (built, nothing to check; new products don't count, as approving confirms them; C3
  adds approving it) or ``failed``, with the error in plain words ("Sainsbury's needs a new
  login").

A build reads Tandoor's shopping list and Pantry again, then takes the lines the to-do list shows
(shopping/items.py ``current_items``), the product memory, the shop, the slot and the options'
pack choice (a food's own choice wins), and asks the gateway for prices (builder.py). Nothing
is ever prepared, filled or booked here: that is C3. One build runs at a time; a second is
refused with an error.

All of it is saved in ``.storage/tandoor_groceries.<entry id>.basket``, so the basket and the
choices outlive a restart.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, tzinfo
from enum import StrEnum
from typing import Any

from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from ..const import DOMAIN, LOGGER
from ..gateway.api import (
    GatewayAuthError,
    GatewayBusy,
    GatewayClient,
    GatewayConnectionError,
    GatewayError,
    GatewayNotSupported,
    GatewayRequestError,
    GatewayTimeout,
    GatewayUpstreamError,
)
from ..gateway.models import Slot
from ..shopping.merge import ShoppingLine
from .builder import Proposal, async_build_proposal
from .matching import Flag, PackChoice
from .memory import Remembered

STORAGE_VERSION = 1

# Translation keys of the errors raised here (strings.json "exceptions").
BUILD_RUNNING = "build_running"
BUILD_FAILED = "build_failed"
SLOT_NOT_AVAILABLE = "slot_not_available"

# The shops' names in errors, when the gateway's health hasn't given one.
LABELS = {"fake": "Fake shop", "tesco": "Tesco", "sainsburys": "Sainsbury's", "ocado": "Ocado"}


def storage_key(entry_id: str) -> str:
    """The storage key for a config entry's basket."""
    return f"{DOMAIN}.{entry_id}.basket"


class Status(StrEnum):
    """Where the basket is (PLAN.md 5.4; C3 adds the states after ready)."""

    IDLE = "idle"
    BUILDING = "building"
    REVIEW = "review"
    """Built, and something needs a look (``Proposal.needs_review``)."""
    READY = "ready"
    """Built, and nothing needs a look."""
    FAILED = "failed"


def review_status(proposal: Proposal) -> Status:
    """``review`` while something in the basket needs a look, else ``ready``."""
    return Status.REVIEW if proposal.needs_review else Status.READY


@dataclass(frozen=True, slots=True)
class SlotChoice:
    """A delivery slot as the slot select offers it."""

    slot_id: str
    label: str


class _Failed(Exception):
    """A build can't go on; the message is in plain words."""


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
    """
    return {
        "line_count": len(proposal.lines),
        "new_count": sum(Flag.NEW in line.flags for line in proposal.lines),
        "flagged_count": proposal.to_check,
        "left_out_count": len(proposal.left_out),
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
        choices.append(SlotChoice(slot.slot_id, label))
    return tuple(choices)


# -- the runner -------------------------------------------------------------------------------


class BasketRunner:
    """One config entry's basket: its shop, slot, last build and status."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry_id: str,
        client: GatewayClient,
        memory: Remembered,
        *,
        default_retailer: str,
        pack_choice: PackChoice,
        lines: Callable[[], Iterable[ShoppingLine]],
        read_tandoor: Callable[[], Awaitable[str | None]],
        label: Callable[[str], str | None] = lambda _: None,
        refused: Callable[[], None] = lambda: None,
    ) -> None:
        """Build with these; ``read_tandoor`` reads the list and Pantry again before a build.

        ``read_tandoor`` answers None, or what went wrong in plain words.

        ``label`` names a shop (from the gateway's health); ``refused`` is called when the
        gateway refuses its token, to ask for the new one.
        """
        self._hass = hass
        self._store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, storage_key(entry_id))
        self._client = client
        self._memory = memory
        self._default_retailer = default_retailer
        self._pack_choice = pack_choice
        self._lines = lines
        self._read_tandoor = read_tandoor
        self._label = label
        self._refused = refused
        self._lock = asyncio.Lock()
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

    # -- state --------------------------------------------------------------------------------

    @property
    def building(self) -> bool:
        """Whether a build is running."""
        return self._lock.locked()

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
                self.slot = SlotChoice(str(slot["slot_id"]), str(slot["label"]))
            except KeyError:
                self.slot = None
        proposal = data.get("proposal")
        if isinstance(proposal, dict):
            try:
                self.proposal = Proposal.from_dict(proposal)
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
        if status is not Status.FAILED:
            # Also a build cut short by a restart: show the last basket, if any.
            status = review_status(self.proposal) if self.proposal is not None else Status.IDLE
        self.status = status
        self.error = data.get("error") if status is Status.FAILED else None

    async def _save(self) -> None:
        await self._store.async_save(
            {
                "retailer": self.retailer,
                "retailer_option": self._default_retailer,
                "slot": {"slot_id": self.slot.slot_id, "label": self.slot.label}
                if self.slot
                else None,
                "status": self.status.value,
                "error": self.error,
                "proposal": self.proposal.as_dict() if self.proposal else None,
                "built_at": self.built_at.isoformat() if self.built_at else None,
                "slot_label": self.slot_label,
            }
        )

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
            if self.slot is not None and self.slot.slot_id not in {c.slot_id for c in self.slots}:
                LOGGER.debug("Slot %s is no longer offered; no slot is chosen", self.slot.slot_id)
                self.slot = None
        await self._save()
        self._changed()

    # -- building -----------------------------------------------------------------------------

    async def async_build(
        self, *, retailer: str | None = None, slot_id: str | None = None
    ) -> Proposal:
        """Build the basket (for this shop and slot, which become the chosen ones)."""
        if self._lock.locked():
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key=BUILD_RUNNING)
        async with self._lock:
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
                    pack_choice=self._pack_choice,
                )
            except ServiceValidationError:
                self.status, self.error = before
                await self._save()
                self._changed()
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
            self.proposal = proposal
            self.built_at = dt_util.now()
            self.slot_label = self.slot.label if self.slot else None
            self.status, self.error = review_status(proposal), None
            await self._save()
            self._changed()
            LOGGER.debug(
                "Built a basket at %s: %d lines, £%s, %s",
                self.retailer,
                len(proposal.lines),
                proposal.total,
                proposal.short_fingerprint,
            )
            return proposal

    async def _failed(self, message: str) -> None:
        self.status, self.error = Status.FAILED, message
        await self._save()
        self._changed()
