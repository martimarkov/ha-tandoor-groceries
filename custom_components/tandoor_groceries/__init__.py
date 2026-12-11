"""Tandoor Groceries: Tandoor's shopping list in Home Assistant, one line per food.

Setting up a config entry:

1. reads the token user's active space (who, which household). A refused token (401/403)
   starts reauth; an unreachable Tandoor makes Home Assistant retry later;
2. reads the shopping list in full, the Pantry, and our token's expiry and scope
   (coordinator.py); the token is read again daily, raising a notice if it can only read or
   runs out within 14 days;
3. loads the list of foods Home Assistant marked on hand (onhand.py);
4. with a gateway set, reads its health (coordinator.py ``GatewayCoordinator``); a gateway that
   doesn't answer leaves its entities unavailable but doesn't hold up setup;
5. sets up the platforms: the to-do list, and the sensors for the token's expiry and the
   foods marked on hand; with a gateway, also the "Groceries" device's sensors;
6. checks now and every hour, raising or clearing a notice (issues.py), for Tandoor's own Home
   Assistant connector, and for the user's "add to on hand when ticked" setting.

The actions (services.py) are registered once, in ``async_setup``. Removing the config entry
also deletes its on-hand list.
"""

from __future__ import annotations

from datetime import datetime

from homeassistant.const import CONF_API_TOKEN, CONF_URL, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.typing import ConfigType

from .const import (
    CONF_GATEWAY_TOKEN,
    CONF_GATEWAY_URL,
    DOMAIN,
    HOURLY_CHECKS_INTERVAL,
    LOGGER,
)
from .coordinator import (
    GatewayCoordinator,
    GatewayData,
    PantryCoordinator,
    ShoppingCoordinator,
    TandoorConfigEntry,
    TandoorData,
    TokenCoordinator,
    shown_items,
)
from .gateway.api import GatewayClient
from .issues import async_check_add_onhand, async_check_connector
from .onhand import OnHandStore
from .services import async_setup_services
from .tandoor.api import TandoorAuthError, TandoorClient, TandoorError
from .writer import ShoppingWriter

PLATFORMS: list[Platform] = [Platform.SENSOR, Platform.TODO]
# Only with a gateway: none yet besides the sensors, which every entry has.
GATEWAY_PLATFORMS: list[Platform] = []

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the integration's actions."""
    async_setup_services(hass)
    return True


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
    onhand = OnHandStore(hass, entry.entry_id)
    await onhand.async_load()

    gateway: GatewayData | None = None
    platforms = list(PLATFORMS)
    if entry.data.get(CONF_GATEWAY_TOKEN):
        gateway_client = GatewayClient(
            async_get_clientsession(hass),
            entry.data[CONF_GATEWAY_URL],
            entry.data[CONF_GATEWAY_TOKEN],
        )
        gateway_coordinator = GatewayCoordinator(hass, entry, gateway_client)
        # Not the first-refresh kind: a gateway that is down mustn't hold up the shopping list.
        await gateway_coordinator.async_refresh()
        gateway = GatewayData(client=gateway_client, coordinator=gateway_coordinator)
        platforms += GATEWAY_PLATFORMS

    entry.runtime_data = TandoorData(
        client=client,
        user=user,
        shopping=shopping,
        pantry=pantry,
        token=token_coordinator,
        # The writer acts only on the items the list shows now (shown_items), also when the
        # to-do list is disabled and an action asks for the change.
        writer=ShoppingWriter(hass, entry, lambda: shown_items(entry)),
        onhand=onhand,
        gateway=gateway,
        platforms=platforms,
    )
    await hass.config_entries.async_forward_entry_setups(entry, platforms)

    # Home Assistant's pollers poll only while something listens. The to-do list listens to the
    # token (for its scope), but not while it is disabled; the daily read raises or clears the
    # "token can only read" notice either way.
    @callback
    def token_read() -> None:
        """Nothing to do here: the token coordinator updates the notice itself."""

    entry.async_on_unload(token_coordinator.async_add_listener(token_read))

    async def hourly_checks(_now: datetime | None = None) -> None:
        await async_check_connector(hass, entry, client)
        await async_check_add_onhand(hass, entry, client)

    entry.async_create_background_task(hass, hourly_checks(), "tandoor_groceries checks")
    entry.async_on_unload(
        async_track_time_interval(
            hass, hourly_checks, HOURLY_CHECKS_INTERVAL, cancel_on_shutdown=True
        )
    )


async def async_unload_entry(hass: HomeAssistant, entry: TandoorConfigEntry) -> None:
    """Unload a config entry: the platforms it was set up with."""
    await hass.config_entries.async_unload_platforms_or_raise(
        entry, entry.runtime_data.platforms
    )


async def async_remove_entry(hass: HomeAssistant, entry: TandoorConfigEntry) -> None:
    """The config entry was deleted: delete its on-hand list too (Tandoor keeps its on hand)."""
    await OnHandStore(hass, entry.entry_id).async_remove()
