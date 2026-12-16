"""The basket card's websocket (C2): the whole basket at once, and again after every change.

The card subscribes with ``tandoor_groceries/basket/subscribe``::

    {"id": 7, "type": "tandoor_groceries/basket/subscribe", "entry_id": "<config entry id>"}

``entry_id`` can be left out when there is one Tandoor Groceries entry, or of several, one set
up with a gateway. An entry that doesn't exist is refused (``not_found``), as is leaving it out
when that doesn't say which (``invalid_format``). Any user can subscribe, as any user can read
the basket's sensors.

The answer is a result, then an event with the whole basket, and another after every change: a
build starting and ending, each of the card's actions (services.py) and "We have it", a shop or
slot chosen, the gateway's health read again (the mode), and the entry set up again (after a
reload or a restart, so a card that subscribed before the entry was set up gets its basket). An
event is sent only when something in it changed. After the entry is unloaded, nothing more is
sent until it is set up again.

**The event**, version 2. C3 added the approval states and the fields under "Approving"; every
field of version 1 is still there, with the same meaning. Amounts and money are numbers (money in
pounds), times are ISO 8601, and anything unknown is null. Fields may be added; a change that
breaks the card raises ``version``. Version 0.3.1 added ``delivery_listed``, ``delivery_note``
and ``delivery_threshold``, and ``delivery`` became the charge that counts (it was the slot's
price, which is the same unless ``delivery_note`` says otherwise): the version stays 2. Version
0.3.3 added the skipped foods (``skipped``, ``counts.skipped`` and the ``skipped`` reason in
``left_out``) and, on a line, ``doubts`` and ``shared_foods`` with the new flags
``unlikely_match`` and ``shared_product``: the version stays 2. Version 0.4.0 added the AI check
of the matches (``ai``, and ``ai`` on a line, with the new flag ``ai_doubt`` and the refusal
``ai_checking``): the version stays 2.

- ``version``: 2.
- ``entry_id``: the config entry.
- ``available``: false while the entry isn't set up, or has no gateway. Every field after it is
  then null, false, 0 or empty.
- ``status``: ``idle``, ``building``, ``review`` (something needs a look), ``ready``,
  ``failed``, and after Approve ``approved``, ``filling``, ``dry_run_done``,
  ``needs_reapproval``, ``blocked``, ``cancelled`` or ``expired``, as
  ``sensor.groceries_basket_status``.
- ``error``: why the last build failed, in plain words; else null.
- ``editable``: the card's actions can change the basket now: there is one, built by this
  version (a basket built by 0.1 can't be changed), no build is running, it wasn't cancelled or
  expired, and it isn't being approved.
- ``retailer``, ``shop``: the basket's shop, its id and name. Without a basket: the shop the
  next one is built for.
- ``slot_id``, ``slot``: the basket's delivery slot, and its label when it was built. Without a
  basket: the slot chosen for the next one. Null for none.
- ``mode``: ``dry``, ``trolley`` or ``live``, as ``sensor.groceries_mode``; null while the
  gateway doesn't answer.
- ``total``: the basket's total. ``fingerprint``: its first 8 characters, new after any change
  to what is bought. ``built_at``: when it was built. All three null before the first build.
- ``counts``: ``lines``; ``new`` (lines chosen by search); ``to_check`` (what needs a look: the
  status is ``ready`` at 0); ``left_out`` (every need left out, the skipped ones too);
  ``skipped`` (how many of those are skipped); ``unmatched``.
- ``ai``: the AI check of the matches (the options' ``ai_entity``), as ``{status, reason,
  checked, doubts}``. ``status`` is ``off`` (no AI model chosen, or no basket), ``checking`` (it
  runs now; Approve waits for it, never longer than the options' time limit), ``done`` or
  ``unavailable`` (``reason`` says why, by key: ``no_entity``, ``entity_missing``, ``timeout``,
  ``error`` or ``bad_answer``; else null). An unavailable check blocks nothing. ``checked``: how
  many lines carry a verdict (``ai`` on the line); ``doubts``: how many of them the AI doubts
  and nobody has settled yet (the lines with ``ai_doubt``, counted in ``counts.to_check``).
- ``lines``: what is bought, one line per product (below).
- ``left_out``: the shopping lines not bought, each a *need* with its ``reason``: ``ticked``
  (ticked in Tandoor), ``on_hand`` ("We have it"), ``covered`` (the Pantry holds all of it),
  ``this_week`` ("Just this week"), ``check_units`` (in units the Pantry doesn't match, to be
  decided with ``resolve_unit_mismatch``), ``have_enough`` (decided so) or ``skipped`` (the food
  matches a pattern of the ``skip_foods`` option, such as recipe water: never searched or priced,
  and not something to check).
- ``skipped``: the foods left out as ``skipped``, each once, as ``{food_id, food, pattern}``:
  the pattern of the option that matched, as written. Empty when nothing was skipped.
- ``unmatched``: the shopping lines no product was found for, each a *need* with its
  ``reason`` (``search_failed``, ``nothing_found`` or ``none_available``), ``message`` (in
  plain words), ``query`` (what was searched) and ``flags`` (``usual_unavailable`` when the
  remembered product had gone too).

**Approving** (version 2). Money is in pounds.

- ``limit``: the spending limit from the options. ``delivery``: the delivery charge that counts
  against it, null for no slot or a slot without a price. It is the slot's own price, except at
  Sainsbury's for a basket under the free-delivery threshold (``low_basket_threshold``), where
  it is the low-basket charge (``low_basket_charge``) when that is higher. ``delivery_listed``:
  the slot's own price from the slot list (what a basket at the threshold or over pays), null
  when ``delivery`` is. ``delivery_note``: ``low_basket`` when ``delivery`` is the low-basket
  charge, not ``delivery_listed``; else null. ``delivery_threshold``: the threshold in pounds
  that note is about, null without the note. ``spend``: the goods plus ``delivery``, null
  without a basket. ``over_by``: how far ``spend`` is over ``limit``, 0 when it isn't, null
  without a basket.
- ``can_approve``: Approve would be accepted now, from anyone on the approvers list. When false,
  ``approve_reason`` says why, by the key of the refusal (strings.json "exceptions"):
  ``build_running``, ``ai_checking`` (the AI check of the matches is running), ``no_basket``,
  ``basket_closed``, ``approval_running``, ``basket_outdated``,
  ``no_approvers``, ``needs_a_look``, ``already_approved``, ``not_ready``, ``empty_basket``,
  ``slot_price_unknown`` or ``over_limit``; else null.
- ``approvers``: the user ids that may approve and cancel (the card shows the buttons to them).
- ``approval``: null before Approve and after a new build; else ``{id, approver, approver_name,
  approved_at, expires_at, message}``: who approved, when, when it runs out, and in plain words
  why it needs approving again, is blocked or failed (else null). It stays, with the status
  ``cancelled`` or ``expired``, until the next build.
- ``result``: null until a dry run answered; else the dry run's answer: ``summary`` ("Would fill
  23 items, £64.20, and book ..."), ``items`` and ``lines`` it would fill, ``total`` (the goods at
  today's prices), ``approved_total``, ``delivery`` (the charge that counts at today's goods
  total), ``spend`` (``total`` plus ``delivery``),
  ``difference`` and ``drift_pct`` (from the approved total), ``reasons`` (``drift`` over 10%,
  ``missing``, ``price_unknown``, ``over_limit``), ``moved`` (lines that moved over 25%) and
  ``missing`` (lines that can't be bought now), the lists as the gateway gives them.

A *need* is one shopping line: ``food_id``; ``food`` (its name); ``unit``; ``need`` (what the
list asks for), ``have`` (what the Pantry holds, taken off) and ``buy`` (what is left), all in
``unit``; ``check_units`` (the Pantry has the food only in other units: on a line, that means
it is bought anyway); and ``search_words`` (the food's own, from ``set_search_words``; else
null).

A *line*:

- ``food_ids``, ``foods``: the foods it buys for, ids and names in the same order (two or more
  when foods share a product);
- ``needs``: one *need* for each shopping line it buys for;
- ``product``: a *product*; ``qty``: how many packs; ``line_total``;
- ``flags``: sorted, of ``new`` (chosen by search), ``check_quantity``, ``many_packs``,
  ``usual_unavailable``, ``stock_unknown``, ``sold_by_weight``, ``unlikely_match`` (the product
  looks unlikely for one of its foods), ``shared_product`` (two or more foods ended on it, and
  it isn't confirmed for all of them) and ``ai_doubt`` (the AI check says it is wrong, or can't
  tell, for one of its foods). ``needs_review``: a flag other than ``new`` is on it;
- ``doubts``: why ``unlikely_match`` is there, one ``{food_id, food, reason}`` for each food the
  product looks unlikely for; empty without the flag. ``reason`` is a key, never words:
  ``no_common_word`` (no word of the food is in the product's name), ``not_food`` (it looks like
  something that isn't food), ``ready_meal`` (it looks like a ready meal or prepared dish) or
  ``different_form`` (it looks like another form of the food, such as granules, flakes, cubes or
  pickled). The card words them;
- ``shared_foods``: the names of the foods that share the product, one for each of ``food_ids``
  in that order, when there are two or more; else empty. ``shared_product`` says it still needs
  a look;
- ``ai``: what the AI check said about the line's product, null when it wasn't asked (a product
  that is remembered or chosen on the card, a food with its own search words, a line confirmed
  here, or no check): ``{food_id, verdict, reason, better}``. ``verdict`` is ``right``, ``wrong``
  or ``unsure``, for the food ``food_id`` (the most doubtful of the line's foods, when it has
  several); ``reason`` is one plain sentence from the model, text to be shown as it is and never
  as markup, at most 140 characters, possibly empty; ``better`` is null, or ``{uid, name}`` of
  one of the line's ``alternatives`` that the AI finds a better match (never any other product;
  ``choose_product`` for ``food_id`` switches to it). Only ``wrong`` and ``unsure`` carry
  ``ai_doubt`` in ``flags``; ``right`` is only a note that it was checked. Nothing is ever
  switched by the AI;
- ``source``: ``memory`` (a product used as is: remembered, or chosen on the card) or
  ``search``. ``query``: what was searched, for a line found by search; else null;
- ``confirmed``: each of its foods has this product confirmed (``confirm_line``,
  ``choose_product``);
- ``quantity_set``: its packs were set on the card (``set_line_quantity``);
- ``pack_choice``: ``cheapest`` or ``least_left_over``;
- ``alternatives``: the other products ``choose_product`` can switch it to, best first, each
  ``{product, qty, line_total, flags}``: a *product*, the packs it would take for its food's
  need, what they cost, and its flags.

A *product*: ``uid``; ``name``; ``size`` (null at shops that put it in the name); ``price`` (of
one pack); ``unit_price`` (``{measure, price}``, such as per kg, or null); ``in_stock`` (null
when the shop doesn't say).
"""

from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal
from typing import Any

import probatio
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect

from .basket.ai_check import AiStatus
from .basket.builder import Proposal, ProposalLine
from .basket.matching import Flag, Match
from .basket.runner import BasketRunner, basket_counts, basket_signal
from .const import DOMAIN
from .coordinator import GatewayData, TandoorConfigEntry
from .gateway.models import Product
from .options import GroceriesOptions, effective_mode
from .shopping.merge import ShoppingLine

SUBSCRIBE = f"{DOMAIN}/basket/subscribe"
MESSAGE_VERSION = 2

_NO_COUNTS = {"lines": 0, "new": 0, "to_check": 0, "left_out": 0, "skipped": 0, "unmatched": 0}

type _Words = Callable[[int], str | None]


@callback
def async_setup_websocket(hass: HomeAssistant) -> None:
    """Register the card's command (once, from ``async_setup``)."""
    websocket_api.async_register_command(hass, ws_subscribe_basket)


@callback
@websocket_api.websocket_command(
    {probatio.Required("type"): SUBSCRIBE, probatio.Optional("entry_id"): str}
)
def ws_subscribe_basket(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Send the basket now, and again whenever it changes."""
    entry = _entry(hass, connection, msg)
    if entry is None:
        return
    last: dict[str, Any] | None = None

    @callback
    def send() -> None:
        nonlocal last
        message = basket_message(entry)
        if message != last:
            last = message
            connection.send_event(msg["id"], message)

    connection.subscriptions[msg["id"]] = async_dispatcher_connect(
        hass, basket_signal(entry.entry_id), send
    )
    connection.send_result(msg["id"])
    send()


def _entry(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> TandoorConfigEntry | None:
    """The entry named, or the only one (with a gateway); else say why there is none."""
    if (entry_id := msg.get("entry_id")) is not None:
        entry = hass.config_entries.async_get_entry(entry_id)
        if entry is None or entry.domain != DOMAIN:
            connection.send_error(
                msg["id"], websocket_api.ERR_NOT_FOUND, f"No Tandoor Groceries entry {entry_id}"
            )
            return None
        return entry
    entries = hass.config_entries.async_entries(
        DOMAIN, include_ignore=False, include_disabled=False
    )
    if not entries:
        connection.send_error(
            msg["id"], websocket_api.ERR_NOT_FOUND, "Tandoor Groceries isn't set up"
        )
        return None
    if len(entries) > 1:
        entries = [entry for entry in entries if _gateway(entry) is not None]
    if len(entries) != 1:
        connection.send_error(
            msg["id"],
            websocket_api.ERR_INVALID_FORMAT,
            "There are several Tandoor Groceries entries: say which with entry_id",
        )
        return None
    return entries[0]


def _gateway(entry: TandoorConfigEntry) -> GatewayData | None:
    """The entry's gateway while it is set up."""
    data = getattr(entry, "runtime_data", None)
    return data.gateway if data is not None else None


# -- the message --------------------------------------------------------------------------------


def basket_message(entry: TandoorConfigEntry) -> dict[str, Any]:
    """The event the card gets: the whole basket of the entry (see the module's docstring)."""
    gateway = _gateway(entry)
    if gateway is None:
        return {
            "version": MESSAGE_VERSION,
            "entry_id": entry.entry_id,
            "available": False,
            "status": None,
            "error": None,
            "editable": False,
            "retailer": None,
            "shop": None,
            "slot_id": None,
            "slot": None,
            "mode": None,
            "total": None,
            "fingerprint": None,
            "built_at": None,
            "counts": dict(_NO_COUNTS),
            "ai": _ai(None),
            "lines": [],
            "left_out": [],
            "skipped": [],
            "unmatched": [],
            **_approving(None),
        }
    runner = gateway.basket
    proposal = runner.proposal
    retailer, slot_id, slot = _shop_and_slot(runner)
    return {
        "version": MESSAGE_VERSION,
        "entry_id": entry.entry_id,
        "available": True,
        "status": runner.status.value,
        "error": runner.error,
        "editable": runner.editable,
        "retailer": retailer,
        "shop": runner.shop(retailer),
        "slot_id": slot_id,
        "slot": slot,
        "mode": _mode(entry, gateway),
        "total": _number(proposal.total) if proposal is not None else None,
        "fingerprint": proposal.short_fingerprint if proposal is not None else None,
        "built_at": runner.built_at.isoformat()
        if proposal is not None and runner.built_at is not None
        else None,
        "counts": _counts(proposal) if proposal is not None else dict(_NO_COUNTS),
        "ai": _ai(runner),
        **_lists(proposal, gateway.memory.search_words),
        **_approving(runner),
    }


def _ai(runner: BasketRunner | None) -> dict[str, Any]:
    """The event's ``ai``: where the AI check of the matches is, and what it found."""
    if runner is None:
        return {"status": AiStatus.OFF.value, "reason": None, "checked": 0, "doubts": 0}
    proposal = runner.proposal
    return {
        "status": runner.ai_status.value,
        "reason": runner.ai_reason.value if runner.ai_reason is not None else None,
        "checked": proposal.ai_checked if proposal is not None else 0,
        "doubts": proposal.ai_doubts if proposal is not None else 0,
    }


def _line_ai(line: ProposalLine) -> dict[str, Any] | None:
    """A line's ``ai``: its most doubtful verdict, and the better product if it is on offer."""
    verdict = line.ai_verdict
    if verdict is None:
        return None
    better = None
    for other in line.alternatives:
        if verdict.better is not None and other.product.product_uid == verdict.better:
            better = {"uid": other.product.product_uid, "name": other.product.name}
            break
    return {
        "food_id": verdict.food_id,
        "verdict": verdict.verdict,
        "reason": verdict.reason,
        "better": better,
    }


def _approving(runner: BasketRunner | None) -> dict[str, Any]:
    """The event's fields about approving (``limit`` to ``result``)."""
    if runner is None:
        return {
            "limit": None,
            "delivery": None,
            "delivery_listed": None,
            "delivery_note": None,
            "delivery_threshold": None,
            "spend": None,
            "over_by": None,
            "can_approve": False,
            "approve_reason": None,
            "approvers": [],
            "approval": None,
            "result": None,
        }
    proposal = runner.proposal
    refusal = runner.approve_refusal()
    approval = runner.approval
    result = approval.result if approval is not None else None
    return {
        "limit": _number(runner.limit),
        "delivery": _number(proposal.delivery) if proposal is not None else None,
        "delivery_listed": _number(proposal.slot_price) if proposal is not None else None,
        "delivery_note": proposal.delivery_note if proposal is not None else None,
        "delivery_threshold": _number(runner.delivery_rule.threshold)
        if proposal is not None and proposal.delivery_note is not None
        else None,
        "spend": _number(proposal.spend) if proposal is not None else None,
        "over_by": _number(max(proposal.spend - runner.limit, Decimal(0)))
        if proposal is not None
        else None,
        "can_approve": refusal is None,
        "approve_reason": refusal.key if refusal is not None else None,
        "approvers": [approver.user_id for approver in runner.approvers],
        "approval": {
            "id": approval.approval_id,
            "approver": approval.approver,
            "approver_name": approval.approver_name,
            "approved_at": approval.approved_at.isoformat(),
            "expires_at": approval.expires_at.isoformat(),
            "message": approval.message,
        }
        if approval is not None
        else None,
        "result": {
            "summary": result.summary,
            "items": result.items,
            "lines": result.lines,
            "total": _number(result.total),
            "approved_total": _number(result.approved_total),
            "delivery": _number(result.delivery),
            "spend": _number(result.spend),
            "difference": _number(result.difference),
            "drift_pct": _number(result.drift_pct),
            "reasons": list(result.reasons),
            "moved": [dict(item) for item in result.moved],
            "missing": [dict(item) for item in result.missing],
        }
        if result is not None
        else None,
    }


def _shop_and_slot(runner: BasketRunner) -> tuple[str, str | None, str | None]:
    """The basket's shop and slot; without a basket, those chosen for the next one."""
    if (proposal := runner.proposal) is not None:
        return proposal.retailer, proposal.slot_id, runner.slot_label
    if runner.slot is None:
        return runner.retailer, None, None
    return runner.retailer, runner.slot.slot_id, runner.slot.label


def _mode(entry: TandoorConfigEntry, gateway: GatewayData) -> str | None:
    """The mode as ``sensor.groceries_mode`` shows it; None while the gateway doesn't answer."""
    coordinator = gateway.coordinator
    if not coordinator.last_update_success or coordinator.data is None:
        return None
    chosen = GroceriesOptions.from_options(entry.options).mode
    return effective_mode(chosen, coordinator.data.mode_cap)


def _counts(proposal: Proposal) -> dict[str, int]:
    counts = basket_counts(proposal)
    return {
        "lines": counts["line_count"],
        "new": counts["new_count"],
        "to_check": counts["flagged_count"],
        "left_out": counts["left_out_count"],
        "skipped": counts["skipped_count"],
        "unmatched": counts["unmatched_count"],
    }


def _lists(proposal: Proposal | None, words: _Words) -> dict[str, list[dict[str, Any]]]:
    """The lines, the left-out lines, the skipped foods and the unmatched lines."""
    if proposal is None:
        return {"lines": [], "left_out": [], "skipped": [], "unmatched": []}
    return {
        "lines": [_line(proposal, line, words) for line in proposal.lines],
        "left_out": [
            {**_need(item.line, words), "reason": item.reason} for item in proposal.left_out
        ],
        "skipped": [
            {"food_id": food.id, "food": food.name, "pattern": pattern}
            for food, pattern in proposal.skipped_foods()
        ],
        "unmatched": [
            {
                **_need(item.line, words),
                "reason": item.reason,
                "message": item.message,
                "query": item.query,
                "flags": _flags(item.flags),
            }
            for item in proposal.unmatched
        ],
    }


def _line(proposal: Proposal, line: ProposalLine, words: _Words) -> dict[str, Any]:
    return {
        "food_ids": list(line.food_ids),
        "foods": list(line.food_names),
        "needs": [_need(shopping, words) for shopping in line.lines],
        "product": _product(line.product),
        "qty": line.qty,
        "line_total": _number(line.line_total),
        "flags": _flags(line.flags),
        "needs_review": line.needs_review,
        "doubts": [
            {"food_id": doubt.food_id, "food": doubt.food, "reason": doubt.reason}
            for doubt in line.doubts
        ],
        "shared_foods": _shared_foods(line),
        "ai": _line_ai(line),
        "source": line.source,
        "query": line.query,
        "confirmed": proposal.is_confirmed(line),
        "quantity_set": proposal.quantity_set(line),
        "pack_choice": line.pack_choice.value,
        "alternatives": [_alternative(other) for other in line.alternatives],
    }


def _shared_foods(line: ProposalLine) -> list[str]:
    """A name for each food of a line with two or more, in the order of ``food_ids``."""
    if len(line.food_ids) < 2:
        return []
    names = {shopping.food.id: shopping.food.name for shopping in line.lines}
    return [names[food_id] for food_id in line.food_ids]


def _need(line: ShoppingLine, words: _Words) -> dict[str, Any]:
    return {
        "food_id": line.food.id,
        "food": line.food.name,
        "unit": line.unit,
        "need": line.need,
        "have": line.have,
        "buy": line.buy,
        "check_units": line.check_units,
        "search_words": words(line.food.id),
    }


def _alternative(other: Match) -> dict[str, Any]:
    return {
        "product": _product(other.product),
        "qty": other.qty,
        "line_total": _number(other.line_total),
        "flags": _flags(other.flags),
    }


def _product(product: Product) -> dict[str, Any]:
    unit_price = product.unit_price
    return {
        "uid": product.product_uid,
        "name": product.name,
        "size": product.size,
        "price": _number(product.price),
        "unit_price": {"measure": unit_price.measure, "price": _number(unit_price.price)}
        if unit_price is not None
        else None,
        "in_stock": product.in_stock,
    }


def _flags(flags: frozenset[Flag]) -> list[str]:
    return sorted(flag.value for flag in flags)


def _number(value: Decimal | None) -> float | None:
    return float(value) if value is not None else None
