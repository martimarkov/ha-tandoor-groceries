"""Tandoor Groceries: Tandoor's shopping list in Home Assistant, one line per food.

Setting up a config entry:

1. reads the token user's active space (who, which household). A refused token (401/403)
   starts reauth; an unreachable Tandoor makes Home Assistant retry later;
2. reads the shopping list in full, the Pantry, and our token's expiry and scope
   (coordinator.py); the token is read again daily, raising a notice if it can only read or
   runs out within 14 days;
3. loads the list of foods Home Assistant marked on hand (onhand.py);
4. with a gateway set, reads its health (coordinator.py ``GatewayCoordinator``), and loads the
   product memory and the last basket (basket/runner.py); a gateway that doesn't answer leaves
   its entities unavailable but doesn't hold up setup;
5. sets up the platforms: the to-do list, and the sensors for the token's expiry and the
   foods marked on hand; with a gateway, also the "Groceries" device's sensors, its shop and
   slot selects, and its "Build basket" button;
6. every night at 03:10, takes off the on-hand list the foods whose on hand was cleared in
   Tandoor itself, or that Tandoor no longer has (onhand.py);
7. checks now and every hour, raising or clearing a notice (issues.py), for Tandoor's own Home
   Assistant connector, and for the user's "add to on hand when ticked" setting.

The actions (services.py), the basket card's websocket command (websocket.py) and the card itself
are set up once, in ``async_setup``: the card's script (frontend/groceries-basket-card.js) is
served at ``CARD_URL`` and loaded on every dashboard, so it needs no resource of its own. The card
hears of every change to the basket, of each read of the gateway's health (the mode), and of the
entry being set up again. Removing the config entry also deletes its on-hand list, its product
memory and its basket.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

from homeassistant.components.frontend import add_extra_js_url
from homeassistant.components.http import StaticPathConfig
from homeassistant.const import CONF_API_TOKEN, CONF_URL, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import (
    async_track_time_change,
    async_track_time_interval,
)
from homeassistant.helpers.storage import Store
from homeassistant.helpers.typing import ConfigType
from homeassistant.loader import async_get_integration

from .basket.memory import ProductMemory
from .basket.memory import storage_key as products_key
from .basket.runner import BasketRunner, basket_signal
from .basket.runner import storage_key as basket_key
from .const import (
    CARD_URL,
    CONF_GATEWAY_TOKEN,
    CONF_GATEWAY_URL,
    DOMAIN,
    HOURLY_CHECKS_INTERVAL,
    LOGGER,
    ON_HAND_SYNC_TIME,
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
    start_gateway_reauth,
)
from .gateway.api import GatewayClient
from .issues import async_check_add_onhand, async_check_connector
from .notify import async_setup_notifications
from .onhand import OnHandStore, async_sync_on_hand
from .options import GroceriesOptions
from .services import async_setup_services
from .tandoor.api import TandoorAuthError, TandoorClient, TandoorError
from .websocket import async_setup_websocket
from .writer import ShoppingWriter

PLATFORMS: list[Platform] = [Platform.SENSOR, Platform.TODO]
# Only with a gateway: the basket's shop and slot selects, and its build button.
GATEWAY_PLATFORMS: list[Platform] = [Platform.BUTTON, Platform.SELECT]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

CARD_FILE = Path(__file__).parent / "frontend" / "groceries-basket-card.js"


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the actions and the basket card's websocket command, and serve the card."""
    async_setup_services(hass)
    async_setup_websocket(hass)
    await _async_serve_card(hass)
    return True


async def _async_serve_card(hass: HomeAssistant) -> None:
    """Serve the basket card's script and load it on every dashboard (once per start).

    Browsers cache the script; its URL carries the integration's version, so an update brings
    the new card.
    """
    await hass.http.async_register_static_paths(
        [StaticPathConfig(CARD_URL, str(CARD_FILE), cache_headers=True)]
    )
    integration = await async_get_integration(hass, DOMAIN)
    add_extra_js_url(hass, f"{CARD_URL}?v={integration.version}")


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
        memory = ProductMemory(hass, entry.entry_id)
        await memory.async_load()
        gateway = GatewayData(
            client=gateway_client,
            coordinator=gateway_coordinator,
            memory=memory,
            basket=_basket(hass, entry, gateway_client, gateway_coordinator, memory),
        )
        await gateway.basket.async_load()
        entry.async_on_unload(gateway.basket.async_stop)
        entry.async_on_unload(
            async_setup_notifications(
                hass,
                gateway.basket,
                entry.entry_id,
                lambda coro, name: entry.async_create_background_task(hass, coro, name),
            )
        )
        platforms += GATEWAY_PLATFORMS

        @callback
        def health_read() -> None:
            """The mode on the basket card follows the gateway's cap."""
            async_dispatcher_send(hass, basket_signal(entry.entry_id))

        entry.async_on_unload(gateway_coordinator.async_add_listener(health_read))

    # The writer acts only on the items the list shows now (shown_items), also when the to-do
    # list is disabled and an action asks for the change.
    writer = ShoppingWriter(hass, entry, lambda: shown_items(entry))
    if gateway is not None:
        # "We have it" leaves the food out of the basket too.
        entry.async_on_unload(writer.async_on_have_it(gateway.basket.async_food_on_hand))
    entry.runtime_data = TandoorData(
        client=client,
        user=user,
        shopping=shopping,
        pantry=pantry,
        token=token_coordinator,
        writer=writer,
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

    async def sync_on_hand(_now: datetime) -> None:
        await async_sync_on_hand(onhand, client)

    hour, minute = ON_HAND_SYNC_TIME
    entry.async_on_unload(
        async_track_time_change(hass, sync_on_hand, hour=hour, minute=minute, second=0)
    )

    async def hourly_checks(_now: datetime | None = None) -> None:
        await async_check_connector(hass, entry, client)
        await async_check_add_onhand(hass, entry, client)

    entry.async_create_background_task(hass, hourly_checks(), "tandoor_groceries checks")
    entry.async_on_unload(
        async_track_time_interval(
            hass, hourly_checks, HOURLY_CHECKS_INTERVAL, cancel_on_shutdown=True
        )
    )

    # A basket card that subscribed before (or during a reload) gets the basket now.
    async_dispatcher_send(hass, basket_signal(entry.entry_id))


def _basket(
    hass: HomeAssistant,
    entry: TandoorConfigEntry,
    client: GatewayClient,
    coordinator: GatewayCoordinator,
    memory: ProductMemory,
) -> BasketRunner:
    """The basket of an entry with a gateway, built from the lines the to-do list shows."""
    options = GroceriesOptions.from_options(entry.options)

    async def read_tandoor() -> str | None:
        """Read the list and the Pantry again; say so if Tandoor didn't answer."""
        data = entry.runtime_data
        await data.shopping.async_full_refresh()
        await data.pantry.async_full_refresh()
        for reader, what in ((data.shopping, "shopping list"), (data.pantry, "Pantry")):
            if not reader.last_update_success:
                return f"Can't read Tandoor's {what}: {reader.last_exception}"
        return None

    def label(retailer: str) -> str | None:
        health = coordinator.data
        status = health.retailers.get(retailer) if health is not None else None
        return status.label if status is not None else None

    return BasketRunner(
        hass,
        entry.entry_id,
        client,
        memory,
        default_retailer=options.retailer,
        pack_choice=options.pack_choice,
        limit=options.limit,
        delivery_rule=options.delivery_rule,
        skip_foods=options.skip_foods,
        ai_entity=options.ai_entity,
        ai_timeout=options.ai_timeout,
        create_task=lambda coro, name: entry.async_create_background_task(
            hass, coro, name, eager_start=False
        ),
        approvers=options.approvers,
        approval_expiry=timedelta(minutes=options.approval_expiry),
        lines=lambda: [line for item in shown_items(entry) for line in item.lines],
        read_tandoor=read_tandoor,
        label=label,
        refused=lambda: start_gateway_reauth(hass, entry),
    )


async def async_unload_entry(hass: HomeAssistant, entry: TandoorConfigEntry) -> None:
    """Unload a config entry: the platforms it was set up with."""
    await hass.config_entries.async_unload_platforms_or_raise(
        entry, entry.runtime_data.platforms
    )


async def async_remove_entry(hass: HomeAssistant, entry: TandoorConfigEntry) -> None:
    """The config entry was deleted: delete its on-hand list, product memory and basket too.

    Tandoor keeps its on hand, and the gateway its shops' logins.
    """
    await OnHandStore(hass, entry.entry_id).async_remove()
    for key in (products_key(entry.entry_id), basket_key(entry.entry_id)):
        await Store(hass, 1, key).async_remove()
