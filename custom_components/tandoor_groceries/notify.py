"""Phone notifications for the basket (C3b, PLAN.md 5.8): "Basket ready", Approve, the result.

``async_setup_notifications`` is called once for a config entry with a gateway. It listens for

- the runner's ``BasketEvent`` (``event_signal``): ``ready`` sends the basket to every approver's
  phone, ``approval`` sends how the approval ended and clears the Approve button;
- Home Assistant's ``mobile_app_notification_action`` event: a tap on Approve.

Every message to a phone carries the tag ``groceries-basket``, so a newer one replaces the older
on each phone. Only the approvers' phones are written to (``Approver.notify``). A notify service
that doesn't exist, or fails, is logged once at warning level; it never stops the basket.

The Approve action is ``GROCERIES_APPROVE_<first 8 characters of the fingerprint>`` and asks for
the phone's own unlock (``authenticationRequired``). It is offered only when
``BasketRunner.approve_refusal()`` finds nothing against approving: a flagged basket, a basket
over the limit or one with an unknown delivery price gets Open only, with the reason in the text.
"Basket ready" waits until the build, and the AI check of the matches that follows it, are over
(``BasketRunner.async_wait_check``); lines the check flagged count with the other flagged lines.
The runner checks again when the button is pressed (``async_approve_as``); this module only finds
out who pressed it.

Who pressed (the one assumption): the event's field names are NOT verified against a real phone
(PLAN 5.8: check Developer tools, Events, ``mobile_app_notification_action``). ``phone_service``
is the one function that reads them, and it accepts these shapes:

- ``device_id``: the Home Assistant device of the phone; its registered name, slugified, gives
  the notify service ``mobile_app_<slug>`` (what the mobile app itself does);
- ``device_name``, ``sourceDeviceName`` or ``name``: the phone's name as sent, slugified the
  same way.

The phone's service must be one of the approvers' ``notify`` services (safeguard 1); otherwise
the tap is refused and logged. Nothing else in the event is trusted.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import Any

from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.util import slugify

from .basket.approval import plural, pounds
from .basket.runner import BasketEvent, BasketRunner, Status, event_signal
from .const import LOGGER
from .options import Approver, notify_name

TAG = "groceries-basket"
REPLY_TAG = "groceries-basket-reply"
"""Refusals use their own tag, so they never replace the basket's notification."""
APPROVE_PREFIX = "GROCERIES_APPROVE_"
ACTION_EVENT = "mobile_app_notification_action"
OPEN_URL = "/"
"""Where Open leads: Home Assistant's front page, which loads the basket card's dashboards. The
integration can't know which dashboard holds the card."""

# Plain-English text for the refusals a phone can get (the keys are strings.json "exceptions";
# the runner's own text is the fallback for any other).
REFUSALS = {
    "not_an_approver": "This phone is not one of the basket's approvers, so nothing was approved.",
    "stale_fingerprint": "This basket changed, so nothing was approved. Open the new basket.",
    "already_approved": "This basket was approved already and its dry run is done.",
    "approval_running": "The basket is being approved right now.",
    "ai_checking": "The AI is still checking the basket's matches. Try again in a minute.",
    "basket_closed": "This basket was cancelled or its approval ran out.",
    "no_basket": "There is no basket to approve.",
    "empty_basket": "The basket is empty, so nothing was approved.",
    "needs_a_look": "{count} things in the basket need a look first.",
    "not_ready": "The basket can't be approved while it is {status}.",
    "slot_price_unknown": "The price of the {slot} slot isn't known, so it can't be approved.",
    "over_limit": "It comes to {total} with delivery, {over_by} over your {limit} limit.",
}

TITLES = {
    Status.DRY_RUN_DONE: "Basket approved",
    Status.NEEDS_REAPPROVAL: "Basket needs approving again",
    Status.BLOCKED: "Basket blocked",
    Status.FAILED: "Approval failed",
    Status.EXPIRED: "Approval expired",
    Status.CANCELLED: "Basket cancelled",
}
OUTCOMES = {
    Status.EXPIRED: "The approval ran out before anything was bought. Build the basket again.",
    Status.CANCELLED: "The basket was cancelled.",
    Status.NEEDS_REAPPROVAL: "Prices or stock moved. Build the basket again.",
    Status.BLOCKED: "The shop's trolley isn't empty, so nothing was done.",
    Status.FAILED: "Approving the basket failed.",
}


def refusal_text(err: HomeAssistantError) -> str:
    """A refusal in plain words for a phone."""
    key = getattr(err, "translation_key", None)
    template = REFUSALS.get(key or "")
    if template is None:
        return str(err)
    try:
        return template.format(**(getattr(err, "translation_placeholders", None) or {}))
    except (KeyError, IndexError):
        return str(err)


def phone_service(hass: HomeAssistant, data: Mapping[str, Any]) -> str | None:
    """The notify service name (``mobile_app_<name>``) of the phone that pressed the button.

    The event's field names are unverified (see the module notes): ``device_id`` is looked up
    in the device registry, then ``device_name``, ``sourceDeviceName`` and ``name`` are
    tried; the phone's name is slugified as the mobile app does for its notify service.
    Returns None when the event says nothing usable.
    """
    names: list[str] = []
    device_id = data.get("device_id")
    if isinstance(device_id, str) and device_id:
        device = dr.async_get(hass).async_get(device_id)
        if device is not None and device.name:
            names.append(device.name)
    for field in ("device_name", "sourceDeviceName", "name"):
        value = data.get(field)
        if isinstance(value, str) and value:
            names.append(value)
    for name in names:
        if slug := slugify(name):
            return f"mobile_app_{slug}"
    return None


class BasketNotifier:
    """Sends the basket's notifications and handles the Approve tap."""

    def __init__(self, hass: HomeAssistant, runner: BasketRunner) -> None:
        self._hass = hass
        self._runner = runner
        self._sent_ready: str | None = None
        self._warned: set[str] = set()

    # -- sending ---------------------------------------------------------------------------

    def _phones(self) -> list[Approver]:
        return [approver for approver in self._runner.approvers if approver.notify]

    async def _send(self, service: str, title: str, message: str, data: dict[str, Any]) -> None:
        """Send to one phone; a service that is missing or fails is warned about once."""
        if not self._hass.services.has_service("notify", service):
            self._warn(service, "doesn't exist")
            return
        try:
            await self._hass.services.async_call(
                "notify",
                service,
                {"title": title, "message": message, "data": data},
                blocking=True,
            )
        except Exception as err:  # noqa: BLE001 - a phone must never stop the basket
            self._warn(service, f"failed: {err}")

    def _warn(self, service: str, what: str) -> None:
        if service not in self._warned:
            self._warned.add(service)
            LOGGER.warning(
                "The notify service notify.%s %s; no basket notifications go to it", service, what
            )

    async def _send_all(
        self, title: str, message: str, data: dict[str, Any], *, skip: str | None = None
    ) -> None:
        for approver in self._phones():
            if approver.notify != skip:
                await self._send(str(approver.notify), title, message, data)

    async def _clear(self, services: list[str]) -> None:
        for service in services:
            await self._send(service, "", "clear_notification", {"tag": TAG})

    # -- the basket's events ---------------------------------------------------------------

    async def async_handle_event(self, event: BasketEvent) -> None:
        """Tell the phones about a ready basket, or how an approval ended."""
        if not self._phones():
            return
        if event.kind == "ready":
            await self._ready(event)
        else:
            await self._approval(event)

    async def _ready(self, event: BasketEvent) -> None:
        runner, proposal = self._runner, self._runner.proposal
        if (
            proposal is None
            or event.fingerprint != proposal.fingerprint  # it changed since
            or event.fingerprint == self._sent_ready
        ):
            return
        # The event is sent while the build is finishing, and a build in progress would refuse.
        for _ in range(100):
            if not runner.building:
                break
            await asyncio.sleep(0)
        # The AI check of the matches, if one runs, may flag lines: the notification says what
        # the basket is like after it. It is over within the options' time limit.
        await runner.async_wait_check()
        proposal = runner.proposal  # the check may have added its verdicts to it
        if (
            proposal is None
            or event.fingerprint != proposal.fingerprint
            or event.fingerprint == self._sent_ready
        ):
            return
        self._sent_ready = event.fingerprint
        refusal = runner.approve_refusal()
        items = sum(line.qty for line in proposal.lines)
        covered = sum(item.reason == "covered" for item in proposal.left_out)
        parts = [runner.slot_label or "No slot chosen", plural(items, "item")]
        if proposal.delivery_note is not None and proposal.delivery is not None:
            threshold = runner.delivery_rule.threshold
            parts.insert(
                1, f"{pounds(proposal.delivery)} delivery as it is under {pounds(threshold)}"
            )
        if covered:
            parts.append(f"{covered} covered by the Pantry")
        message = " \u00b7 ".join(parts)
        actions: list[dict[str, Any]] = []
        if refusal is None:
            actions.append(
                {
                    "action": APPROVE_PREFIX + proposal.short_fingerprint,
                    "title": "Approve",
                    "authenticationRequired": True,
                }
            )
        else:
            message += f". Can't be approved from here: {refusal_text(refusal.error())}"
        actions.append({"action": "URI", "title": "Open", "uri": OPEN_URL})
        await self._send_all(
            f"Basket ready: {pounds(proposal.spend)} at {runner.shop()}",
            message,
            {"tag": TAG, "url": OPEN_URL, "clickAction": OPEN_URL, "actions": actions},
        )

    async def _approval(self, event: BasketEvent) -> None:
        """An approval ended: every phone gets the outcome (replacing the basket's notification).

        The phones that did not approve first get ``clear_notification``, so the old Approve
        button is gone before the result takes its place.
        """
        if event.status in (Status.CANCELLED, Status.EXPIRED):
            self._sent_ready = None
        approval = event.approval
        text = event.message or OUTCOMES.get(event.status, "")
        if event.status is Status.DRY_RUN_DONE and approval and approval.result:
            summary = approval.result.summary
            text = f"Dry run: {summary[:1].lower()}{summary[1:]}"
        winner = self._runner.find_approver(approval.approver) if approval is not None else None
        if winner is not None and event.status not in (Status.CANCELLED, Status.EXPIRED):
            # Somebody approved: the other phones' Approve buttons go first.
            await self._clear([a.notify for a in self._phones() if a.notify != winner.notify])
        await self._send_all(
            TITLES.get(event.status, "Basket"),
            text,
            {"tag": TAG, "url": OPEN_URL, "clickAction": OPEN_URL},
        )

    # -- the Approve tap -------------------------------------------------------------------

    async def async_handle_action(self, event: Event) -> None:
        """A notification button was pressed: only Approve is ours."""
        data = event.data
        action = data.get("action")
        if not isinstance(action, str) or not action.startswith(APPROVE_PREFIX):
            return
        fingerprint = action.removeprefix(APPROVE_PREFIX)
        phone = phone_service(self._hass, data)
        approver = self._runner.find_approver(phone)
        if phone is None or approver is None or approver.notify != notify_name(phone):
            LOGGER.warning(
                "Refused an Approve tap from %s: not an approver's phone",
                phone or "an unknown phone",
            )
            return
        try:
            await self._runner.async_approve_as(phone, fingerprint)
        except ServiceValidationError as err:
            # A refusal: this phone is told why. A stale tap leaves the new notification alone.
            await self._send(phone, "Not approved", refusal_text(err), {"tag": REPLY_TAG})
        except HomeAssistantError as err:  # the dry run failed; the approval event tells everyone
            LOGGER.warning("Approving from %s failed: %s", phone, err)


@callback
def async_setup_notifications(
    hass: HomeAssistant, runner: BasketRunner, entry_id: str, create_task: Any
) -> CALLBACK_TYPE:
    """Start the notifications of an entry's basket; return the function that stops them.

    ``create_task(coro, name)`` runs a coroutine as the entry's background task.
    """
    notifier = BasketNotifier(hass, runner)

    @callback
    def on_event(event: BasketEvent) -> None:
        create_task(notifier.async_handle_event(event), "tandoor_groceries notify")

    @callback
    def on_action(event: Event) -> None:
        create_task(notifier.async_handle_action(event), "tandoor_groceries notify action")

    stops = [
        async_dispatcher_connect(hass, event_signal(entry_id), on_event),
        hass.bus.async_listen(ACTION_EVENT, on_action),
    ]

    @callback
    def stop() -> None:
        for undo in stops:
            undo()

    return stop
