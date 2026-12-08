"""Tandoor Groceries: Tandoor's shopping list in Home Assistant, one line per food.

Setting up a config entry:

1. reads the token user's active space (who, which household). A refused token (401/403)
   starts reauth; an unreachable Tandoor makes Home Assistant retry later;
2. reads the shopping list in full, the Pantry, and our token's expiry (coordinator.py);
3. sets up the platforms;
4. checks for Tandoor's own Home Assistant connector now and every hour (issues.py).
"""

from __future__ import annotations

from datetime import datetime

from homeassistant.const import CONF_API_TOKEN, CONF_URL, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_track_time_interval

from .const import CONNECTOR_CHECK_INTERVAL, DOMAIN, LOGGER
from .coordinator import (
    PantryCoordinator,
    ShoppingCoordinator,
    TandoorConfigEntry,
    TandoorData,
    TokenCoordinator,
)
from .issues import async_check_connector
from .tandoor.api import TandoorAuthError, TandoorClient, TandoorError

PLATFORMS: list[Platform] = [Platform.TODO]


async def async_setup_entry(hass: HomeAssistant, entry: TandoorConfigEntry) -> None:
    """Set up Tandoor Groceries from a config entry."""
    token: str = entry.data[CONF_API_TOKEN]
    client = TandoorClient(async_get_clientsession(hass), entry.data[CONF_URL], token)
    try:
        user = await client.get_user_space()
    except TandoorAuthError as err:
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN, translation_key="auth_failed"
        ) from err
    except TandoorError as err:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="cannot_connect",
            translation_placeholders={"error": str(err)},
        ) from err

    if user.household is None:
        LOGGER.warning(
            "Tandoor user %s isn't in a household; the Pantry will look empty", user.username
        )
    household_id = user.household.id if user.household else None

    shopping = ShoppingCoordinator(hass, entry, client)
    pantry = PantryCoordinator(hass, entry, client, household_id)
    token_coordinator = TokenCoordinator(hass, entry, client, token[-4:])
    await shopping.async_config_entry_first_refresh()
    await pantry.async_config_entry_first_refresh()
    # The token's expiry is nice to know, but must not hold up setup.
    await token_coordinator.async_refresh()

    entry.runtime_data = TandoorData(
        client=client,
        user=user,
        shopping=shopping,
        pantry=pantry,
        token=token_coordinator,
    )
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    async def check_connector(_now: datetime | None = None) -> None:
        await async_check_connector(hass, entry, client)

    entry.async_create_background_task(
        hass, check_connector(), "tandoor_groceries connector check"
    )
    entry.async_on_unload(
        async_track_time_interval(
            hass, check_connector, CONNECTOR_CHECK_INTERVAL, cancel_on_shutdown=True
        )
    )


async def async_unload_entry(hass: HomeAssistant, entry: TandoorConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
