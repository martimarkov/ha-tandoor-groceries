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

All but ``refresh`` act on one config entry: the one named, or the only one there is. They run
through the writer (writer.py), one change at a time, under the same rules as edits from the
to-do list.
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

from .const import DOMAIN
from .coordinator import TandoorConfigEntry

SERVICE_REFRESH = "refresh"
SERVICE_HAVE_IT = "have_it"
SERVICE_SET_ON_HAND = "set_on_hand"
SERVICE_BOOK_IN = "book_in"

ATTR_ITEM_ID = "item_id"
ATTR_FOOD_ID = "food_id"
ATTR_FOOD = "food"
ATTR_ON_HAND = "on_hand"
ATTR_AMOUNT = "amount"
ATTR_UNIT = "unit"
ATTR_LOCATION = "location"
ATTR_EXPIRES = "expires"
ATTR_NOTE = "note"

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


def _one_entry(hass: HomeAssistant, call: ServiceCall) -> TandoorConfigEntry:
    """The config entry named in the call, or the only loaded one."""
    return service.async_get_config_entry(hass, DOMAIN, call.data.get(ATTR_CONFIG_ENTRY_ID))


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
