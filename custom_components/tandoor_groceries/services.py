"""The ``tandoor_groceries.refresh`` action: read Tandoor now instead of at the next poll.

It reads the whole shopping list (as after a change from Home Assistant) and the Pantry with
its places and Tandoor's units, for one config entry or, without ``config_entry_id``, for every
loaded one. Registered once in ``async_setup``, so it exists even before an entry is set up.
"""

from __future__ import annotations

import probatio
from homeassistant.const import ATTR_CONFIG_ENTRY_ID
from homeassistant.core import DOMAIN as HOMEASSISTANT_DOMAIN
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import service
from homeassistant.helpers.selector import ConfigEntrySelector

from .const import DOMAIN
from .coordinator import TandoorConfigEntry

SERVICE_REFRESH = "refresh"

REFRESH_SCHEMA = probatio.Schema(
    {probatio.Optional(ATTR_CONFIG_ENTRY_ID): ConfigEntrySelector({"integration": DOMAIN})}
)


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

    hass.services.async_register(DOMAIN, SERVICE_REFRESH, refresh, schema=REFRESH_SCHEMA)
