"""The integration's actions (``tandoor_groceries.*``), registered once in ``async_setup``.

- ``refresh``: read the whole shopping list (as after a change from Home Assistant) and the
  Pantry with its places and Tandoor's units, for one config entry or, without
  ``config_entry_id``, for every loaded one.
- ``have_it`` ("We have it", PLAN.md 3.6): an open item (``item_id``, such as ``food-12``) or a
  food (``food_id``). Its open entries on the list are deleted, the food is set on hand in
  Tandoor, and Home Assistant remembers it (onhand.py).
- ``set_on_hand``: a food (``food_id``, or ``food`` by name) set on hand or, with ``on_hand``
  false ("Need it again"), cleared.
- ``book_in`` (PLAN.md 3.8): one Pantry entry for a food (``food_id``, or ``food`` by name),
  ``amount`` above 0, in ``unit`` (the count unit by default), at ``location`` (one of our
  household's places, by id or name; the options' default place otherwise), with ``expires``
  and ``note``. With a note, nothing is created if the food already has an entry with that
  note. It answers ``{"created": bool, "entry_id": int}`` when asked for a response.

- ``build_basket`` (C1b, needs a gateway): builds the basket now (basket/runner.py), as the
  "Build basket" button does, optionally for another shop (``retailer``, by the gateway's id)
  and a delivery slot (``slot_id``), which then become the selects' choices. The shop must be
  one the shop select would offer (gateway/models.py ``listed_retailers``): a switched-on shop
  that has never been logged in on the gateway, or whose login it hasn't checked yet, is
  refused. It answers the total, the counts and the lines when asked for a response. Nothing is
  filled or booked.
- ``set_pack_choice`` (needs a gateway): a food's own pack choice (``food_id``, or ``food`` by
  name): ``cheapest``, ``least_left_over``, or ``default`` to follow the options again. It holds
  at every shop, from the next build.

Approving (C3, needs a gateway; nothing is ever put in a trolley yet):

- ``approve_basket`` (``fingerprint``, the basket's, in full or its first 8 or more
  characters): approves the basket as the user who called it, who must be on the approvers list
  in the options. An automation or script has no user and is refused. Refused too: a basket that
  changed since (another fingerprint), that something needs a look at, that is over the spending
  limit (goods plus the delivery charge that counts), whose slot has no price, or one already being
  approved. Otherwise the gateway is asked for a dry run (``prepare`` in mode ``dry``), which
  prices everything and writes nothing, and the status becomes ``dry_run_done``,
  ``needs_reapproval``, ``blocked`` or ``failed`` (basket/runner.py ``async_approve_as``).
  It answers the status, the approval's id, approver and times, and the dry run's summary
  ("Would fill 23 items, £64.20, and book ...") when asked for a response.
- ``cancel_basket``: gives the basket up, as an approver (``cancelled``); the next build starts
  without the card's choices.

The basket card's actions (C2, need a gateway) change the last basket now (basket/runner.py).
Each names a food (``food_id``); a food the basket has no line for that the action can change
is refused, as is a basket being built or none at all:

- ``choose_product`` (``product_uid``): one of the line's other products, or any product the
  gateway finds at the basket's shop; remembered for the food, confirmed;
- ``confirm_line``: the line's product remembered as confirmed for each of its foods;
- ``forget_product``: the food's remembered product forgotten, and the food searched again;
- ``set_line_quantity`` (``quantity``, 1 to 20): the line's packs, in this basket only;
- ``resolve_unit_mismatch`` (``decision``): a "check units" food bought anyway
  (``buy_anyway``) or left out as covered (``have_enough``);
- ``drop_line`` ("Just this week"): the food left out of this basket; Tandoor is untouched;
- ``set_search_words`` (``words``; leaving them out or empty clears them): searched instead of
  the food's name from now on, at every shop; the remembered product is forgotten and the food
  searched again now.

``confirm_line`` and ``set_line_quantity`` act on the line holding the food, with all its
foods; ``product_uid`` says which line when the food is on two. The others change that food
only. "We have it" on the card is ``have_it``: the basket then leaves the food out as on hand.

All but ``refresh`` act on one config entry: the one named, or the only one there is. The
Tandoor ones run through the writer (writer.py), one change at a time, under the same rules as
edits from the to-do list.
"""

from __future__ import annotations

import probatio
from homeassistant.const import ATTR_CONFIG_ENTRY_ID
from homeassistant.core import DOMAIN as HOMEASSISTANT_DOMAIN
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
    callback,
)
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import service
from homeassistant.helpers.selector import ConfigEntrySelector

from .basket.builder import UNIT_DECISIONS
from .basket.matching import PackChoice
from .basket.runner import MAX_LINE_QUANTITY, BasketRunner, basket_counts, basket_lists
from .const import DOMAIN
from .coordinator import GatewayData, TandoorConfigEntry
from .gateway.models import listed_retailers

SERVICE_REFRESH = "refresh"
SERVICE_HAVE_IT = "have_it"
SERVICE_SET_ON_HAND = "set_on_hand"
SERVICE_BOOK_IN = "book_in"
SERVICE_BUILD_BASKET = "build_basket"
SERVICE_SET_PACK_CHOICE = "set_pack_choice"
SERVICE_CHOOSE_PRODUCT = "choose_product"
SERVICE_CONFIRM_LINE = "confirm_line"
SERVICE_FORGET_PRODUCT = "forget_product"
SERVICE_SET_LINE_QUANTITY = "set_line_quantity"
SERVICE_RESOLVE_UNIT_MISMATCH = "resolve_unit_mismatch"
SERVICE_DROP_LINE = "drop_line"
SERVICE_SET_SEARCH_WORDS = "set_search_words"
SERVICE_APPROVE_BASKET = "approve_basket"
SERVICE_CANCEL_BASKET = "cancel_basket"

ATTR_ITEM_ID = "item_id"
ATTR_FOOD_ID = "food_id"
ATTR_FOOD = "food"
ATTR_ON_HAND = "on_hand"
ATTR_AMOUNT = "amount"
ATTR_UNIT = "unit"
ATTR_LOCATION = "location"
ATTR_EXPIRES = "expires"
ATTR_NOTE = "note"
ATTR_RETAILER = "retailer"
ATTR_SLOT_ID = "slot_id"
ATTR_CHOICE = "choice"
ATTR_PRODUCT_UID = "product_uid"
ATTR_QUANTITY = "quantity"
ATTR_DECISION = "decision"
ATTR_WORDS = "words"
ATTR_FINGERPRINT = "fingerprint"
DEFAULT_CHOICE = "default"

# Tandoor keeps at most 256 characters of a Pantry entry's note.
NOTE_LENGTH = 256

_ENTRY = {probatio.Optional(ATTR_CONFIG_ENTRY_ID): ConfigEntrySelector({"integration": DOMAIN})}
_FOOD_ID = probatio.All(probatio.Coerce(int), probatio.Range(min=1))
_NAME = probatio.All(cv.string, probatio.Strip, probatio.Length(min=1))

REFRESH_SCHEMA = probatio.Schema(_ENTRY)

HAVE_IT_SCHEMA = probatio.All(
    probatio.Schema(
        {
            **_ENTRY,
            probatio.Optional(ATTR_ITEM_ID): _NAME,
            probatio.Optional(ATTR_FOOD_ID): _FOOD_ID,
        }
    ),
    probatio.ExactlyOne(ATTR_ITEM_ID, ATTR_FOOD_ID),
)

SET_ON_HAND_SCHEMA = probatio.All(
    probatio.Schema(
        {
            **_ENTRY,
            probatio.Optional(ATTR_FOOD_ID): _FOOD_ID,
            probatio.Optional(ATTR_FOOD): _NAME,
            probatio.Required(ATTR_ON_HAND): cv.boolean,
        }
    ),
    probatio.ExactlyOne(ATTR_FOOD_ID, ATTR_FOOD),
)


BOOK_IN_SCHEMA = probatio.All(
    probatio.Schema(
        {
            **_ENTRY,
            probatio.Optional(ATTR_FOOD_ID): _FOOD_ID,
            probatio.Optional(ATTR_FOOD): _NAME,
            probatio.Required(ATTR_AMOUNT): probatio.All(
                probatio.Coerce(float), probatio.Range(min=0, min_included=False)
            ),
            probatio.Optional(ATTR_UNIT): _NAME,
            probatio.Optional(ATTR_LOCATION): _NAME,
            probatio.Optional(ATTR_EXPIRES): cv.date,
            probatio.Optional(ATTR_NOTE): probatio.All(
                cv.string, probatio.Strip, probatio.Length(min=1, max=NOTE_LENGTH)
            ),
        }
    ),
    probatio.ExactlyOne(ATTR_FOOD_ID, ATTR_FOOD),
)


BUILD_BASKET_SCHEMA = probatio.Schema(
    {
        **_ENTRY,
        probatio.Optional(ATTR_RETAILER): _NAME,
        probatio.Optional(ATTR_SLOT_ID): _NAME,
    }
)

SET_PACK_CHOICE_SCHEMA = probatio.All(
    probatio.Schema(
        {
            **_ENTRY,
            probatio.Optional(ATTR_FOOD_ID): _FOOD_ID,
            probatio.Optional(ATTR_FOOD): _NAME,
            probatio.Required(ATTR_CHOICE): probatio.In(
                [*(choice.value for choice in PackChoice), DEFAULT_CHOICE]
            ),
        }
    ),
    probatio.ExactlyOne(ATTR_FOOD_ID, ATTR_FOOD),
)


_ONE_FOOD = {**_ENTRY, probatio.Required(ATTR_FOOD_ID): _FOOD_ID}

CHOOSE_PRODUCT_SCHEMA = probatio.Schema(
    {**_ONE_FOOD, probatio.Required(ATTR_PRODUCT_UID): _NAME}
)

CONFIRM_LINE_SCHEMA = probatio.Schema(
    {**_ONE_FOOD, probatio.Optional(ATTR_PRODUCT_UID): _NAME}
)

FORGET_PRODUCT_SCHEMA = probatio.Schema(_ONE_FOOD)

SET_LINE_QUANTITY_SCHEMA = probatio.Schema(
    {
        **_ONE_FOOD,
        probatio.Required(ATTR_QUANTITY): probatio.All(
            probatio.Coerce(int), probatio.Range(min=1, max=MAX_LINE_QUANTITY)
        ),
        probatio.Optional(ATTR_PRODUCT_UID): _NAME,
    }
)

RESOLVE_UNIT_MISMATCH_SCHEMA = probatio.Schema(
    {**_ONE_FOOD, probatio.Required(ATTR_DECISION): probatio.In(UNIT_DECISIONS)}
)

DROP_LINE_SCHEMA = probatio.Schema(_ONE_FOOD)

SET_SEARCH_WORDS_SCHEMA = probatio.Schema(
    {**_ONE_FOOD, probatio.Optional(ATTR_WORDS, default=""): probatio.Any(None, cv.string)}
)

APPROVE_BASKET_SCHEMA = probatio.Schema(
    {
        **_ENTRY,
        probatio.Required(ATTR_FINGERPRINT): probatio.All(
            cv.string, probatio.Strip, probatio.Match(r"^[0-9a-fA-F]{8,64}$")
        ),
    }
)

CANCEL_BASKET_SCHEMA = probatio.Schema(_ENTRY)


def _one_entry(hass: HomeAssistant, call: ServiceCall) -> TandoorConfigEntry:
    """The config entry named in the call, or the only loaded one."""
    return service.async_get_config_entry(hass, DOMAIN, call.data.get(ATTR_CONFIG_ENTRY_ID))


def _gateway(entry: TandoorConfigEntry) -> GatewayData:
    """The entry's gateway; refused when none is set."""
    gateway = entry.runtime_data.gateway
    if gateway is None:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="no_gateway",
            translation_placeholders={"entry": entry.title},
        )
    return gateway


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register the integration's actions."""

    async def refresh(call: ServiceCall) -> None:
        entries: list[TandoorConfigEntry]
        if (entry_id := call.data.get(ATTR_CONFIG_ENTRY_ID)) is not None:
            entries = [service.async_get_config_entry(hass, DOMAIN, entry_id)]
        else:
            entries = hass.config_entries.async_loaded_entries(DOMAIN)
            if not entries:
                raise ServiceValidationError(
                    translation_domain=HOMEASSISTANT_DOMAIN,
                    translation_key="service_found_no_config_entry_for_domain",
                    translation_placeholders={"domain": DOMAIN},
                )

        for entry in entries:
            data = entry.runtime_data
            await data.shopping.async_full_refresh()
            await data.pantry.async_full_refresh()
            for coordinator in (data.shopping, data.pantry):
                if not coordinator.last_update_success:
                    raise HomeAssistantError(
                        translation_domain=DOMAIN,
                        translation_key="update_failed",
                        translation_placeholders={"error": str(coordinator.last_exception)},
                    )

    async def have_it(call: ServiceCall) -> None:
        entry = _one_entry(hass, call)
        await entry.runtime_data.writer.async_have_it(
            item_id=call.data.get(ATTR_ITEM_ID), food_id=call.data.get(ATTR_FOOD_ID)
        )

    async def set_on_hand(call: ServiceCall) -> None:
        entry = _one_entry(hass, call)
        await entry.runtime_data.writer.async_set_on_hand(
            on_hand=call.data[ATTR_ON_HAND],
            food_id=call.data.get(ATTR_FOOD_ID),
            food_name=call.data.get(ATTR_FOOD),
        )

    async def book_in(call: ServiceCall) -> ServiceResponse:
        entry = _one_entry(hass, call)
        booking = await entry.runtime_data.writer.async_book_in(
            food_id=call.data.get(ATTR_FOOD_ID),
            food_name=call.data.get(ATTR_FOOD),
            amount=call.data[ATTR_AMOUNT],
            unit=call.data.get(ATTR_UNIT),
            location=call.data.get(ATTR_LOCATION),
            expires=call.data.get(ATTR_EXPIRES),
            note=call.data.get(ATTR_NOTE),
        )
        return {"created": booking.created, "entry_id": booking.entry_id}

    async def build_basket(call: ServiceCall) -> ServiceResponse:
        gateway = _gateway(_one_entry(hass, call))
        retailer = call.data.get(ATTR_RETAILER)
        health = gateway.coordinator.data
        if retailer is not None and health is not None:
            listed = listed_retailers(health)
            shops = ", ".join(listed)
            status = health.retailers.get(retailer)
            if retailer in listed:
                pass
            elif status is None or not status.enabled:
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="unknown_retailer",
                    translation_placeholders={"retailer": retailer, "shops": shops},
                )
            elif status.login == "missing":
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="retailer_never_logged_in",
                    translation_placeholders={"shop": status.label, "shops": shops},
                )
            else:  # None: the gateway hasn't checked its login since it started
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="retailer_login_not_checked",
                    translation_placeholders={"shop": status.label, "shops": shops},
                )
        basket = gateway.basket
        proposal = await basket.async_build(retailer=retailer, slot_id=call.data.get(ATTR_SLOT_ID))
        return {
            "retailer": proposal.retailer,
            "slot_id": proposal.slot_id,
            "slot": basket.slot_label,
            "total": float(proposal.total),
            "short_fingerprint": proposal.short_fingerprint,
            **basket_counts(proposal),
            **basket_lists(proposal),
        }

    async def set_pack_choice(call: ServiceCall) -> None:
        entry = _one_entry(hass, call)
        gateway = _gateway(entry)
        food = await entry.runtime_data.writer.async_food(
            call.data.get(ATTR_FOOD_ID), call.data.get(ATTR_FOOD)
        )
        choice = call.data[ATTR_CHOICE]
        await gateway.memory.async_set_pack_choice(
            food.id, None if choice == DEFAULT_CHOICE else PackChoice(choice)
        )

    def basket(call: ServiceCall) -> BasketRunner:
        return _gateway(_one_entry(hass, call)).basket

    async def choose_product(call: ServiceCall) -> None:
        await basket(call).async_choose_product(
            call.data[ATTR_FOOD_ID], call.data[ATTR_PRODUCT_UID]
        )

    async def confirm_line(call: ServiceCall) -> None:
        await basket(call).async_confirm_line(
            call.data[ATTR_FOOD_ID], call.data.get(ATTR_PRODUCT_UID)
        )

    async def forget_product(call: ServiceCall) -> None:
        await basket(call).async_forget_product(call.data[ATTR_FOOD_ID])

    async def set_line_quantity(call: ServiceCall) -> None:
        await basket(call).async_set_line_quantity(
            call.data[ATTR_FOOD_ID], call.data[ATTR_QUANTITY], call.data.get(ATTR_PRODUCT_UID)
        )

    async def resolve_unit_mismatch(call: ServiceCall) -> None:
        await basket(call).async_resolve_unit_mismatch(
            call.data[ATTR_FOOD_ID], call.data[ATTR_DECISION]
        )

    async def drop_line(call: ServiceCall) -> None:
        await basket(call).async_drop_line(call.data[ATTR_FOOD_ID])

    async def set_search_words(call: ServiceCall) -> None:
        await basket(call).async_set_search_words(call.data[ATTR_FOOD_ID], call.data[ATTR_WORDS])

    async def approve_basket(call: ServiceCall) -> ServiceResponse:
        # Only a person, signed in as an approver: an automation or a script has no user.
        approval = await basket(call).async_approve_as(
            call.context.user_id, call.data[ATTR_FINGERPRINT]
        )
        result = approval.result
        return {
            "status": basket(call).status.value,
            "approval_id": approval.approval_id,
            "approver": approval.approver,
            "approved_at": approval.approved_at.isoformat(),
            "expires_at": approval.expires_at.isoformat(),
            "summary": result.summary if result is not None else None,
            "message": approval.message,
        }

    async def cancel_basket(call: ServiceCall) -> None:
        await basket(call).async_cancel_as(call.context.user_id)

    hass.services.async_register(DOMAIN, SERVICE_REFRESH, refresh, schema=REFRESH_SCHEMA)
    hass.services.async_register(DOMAIN, SERVICE_HAVE_IT, have_it, schema=HAVE_IT_SCHEMA)
    hass.services.async_register(
        DOMAIN, SERVICE_SET_ON_HAND, set_on_hand, schema=SET_ON_HAND_SCHEMA
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_BOOK_IN,
        book_in,
        schema=BOOK_IN_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_BUILD_BASKET,
        build_basket,
        schema=BUILD_BASKET_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN, SERVICE_SET_PACK_CHOICE, set_pack_choice, schema=SET_PACK_CHOICE_SCHEMA
    )
    for name, handler, schema in (
        (SERVICE_CHOOSE_PRODUCT, choose_product, CHOOSE_PRODUCT_SCHEMA),
        (SERVICE_CONFIRM_LINE, confirm_line, CONFIRM_LINE_SCHEMA),
        (SERVICE_FORGET_PRODUCT, forget_product, FORGET_PRODUCT_SCHEMA),
        (SERVICE_SET_LINE_QUANTITY, set_line_quantity, SET_LINE_QUANTITY_SCHEMA),
        (SERVICE_RESOLVE_UNIT_MISMATCH, resolve_unit_mismatch, RESOLVE_UNIT_MISMATCH_SCHEMA),
        (SERVICE_DROP_LINE, drop_line, DROP_LINE_SCHEMA),
        (SERVICE_SET_SEARCH_WORDS, set_search_words, SET_SEARCH_WORDS_SCHEMA),
    ):
        hass.services.async_register(DOMAIN, name, handler, schema=schema)
    hass.services.async_register(
        DOMAIN,
        SERVICE_APPROVE_BASKET,
        approve_basket,
        schema=APPROVE_BASKET_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN, SERVICE_CANCEL_BASKET, cancel_basket, schema=CANCEL_BASKET_SCHEMA
    )
