"""Reading Tandoor on timers (PLAN.md 3.3). Tandoor has no webhooks, so everything is polled.

- ``ShoppingCoordinator``, every 60 s (the poll-interval option): the first read and every
  10th read after it read the whole list (all pages, 200 a page) and replace the cache, which is
  how deleted entries disappear. The reads in between ask only for entries changed since the
  cursor (``updated_after``) and merge them in. The cursor is the server ``timestamp`` of the
  previous reply minus 2 s, so Tandoor's own clock is used and no change falls into a gap.
  After each of those incremental reads, the count check asks Tandoor how many entries the list
  holds (one entry's worth of reply); if that differs from what we know and is under Tandoor's
  1000 cap, a full read follows at once, so an entry deleted in Tandoor (a deleted meal plan
  takes its entries with it) leaves within one poll. Every write from Home Assistant is followed
  by a full read too (``async_full_refresh``).
- ``PantryCoordinator``, every 5 minutes: the Pantry entries; the Pantry places and Tandoor's
  units once an hour (units are for reading typed items such as "500 g flour"). Only our
  household's places and their entries are kept (Tandoor filters by space only).
- ``TokenCoordinator``, daily: the token user's API tokens; ours is found by its last 4
  characters, for its expiry date and scope. A scope without ``write`` raises the notice
  "The Tandoor token can only read" and the to-do list then offers no changes; a scope with it
  clears the notice. From 14 days before its expiry date the notice "The Tandoor token runs
  out" is raised; a later date (a new token) clears it. ``sensor.tandoor_token_expires`` shows
  the date.

A 401 or 403 from the shopping list means the token was refused: that raises
ConfigEntryAuthFailed, and Home Assistant asks for a new token. The Pantry and token reads never
start reauth themselves: a 403 there can also mean missing rights, and a bad token shows up on
the shopping list within one poll anyway.

With a gateway set, ``GatewayCoordinator`` reads its ``/v1/health`` every 5 minutes (which never
contacts a shop): the mode cap, the shops switched on and their last login check. A 401 starts
the gateway's own reauth (``{"gateway": True}``), which asks for the gateway's token only; any
failure makes the gateway's entities unavailable and leaves Tandoor's alone.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_SCAN_INTERVAL, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .const import (
    CURSOR_MARGIN,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    FULL_READ_EVERY,
    GATEWAY_INTERVAL,
    LOCATIONS_INTERVAL,
    LOGGER,
    PANTRY_INTERVAL,
    REAUTH_GATEWAY,
    SHOPPING_LIST_CAP,
    TOKEN_INTERVAL,
)
from .gateway.api import GatewayAuthError, GatewayClient, GatewayError
from .gateway.models import Health
from .issues import set_list_full, set_token_expiring, set_token_read_only
from .shopping.items import FoodItem, current_items
from .tandoor.api import TandoorAuthError, TandoorClient, TandoorError
from .tandoor.models import (
    AccessToken,
    Location,
    PantryEntry,
    ShoppingEntries,
    ShoppingEntry,
    Unit,
    UserSpace,
)

if TYPE_CHECKING:
    from .basket.memory import ProductMemory
    from .basket.runner import BasketRunner
    from .onhand import OnHandStore
    from .writer import ShoppingWriter


@dataclass
class TandoorData:
    """What a set-up config entry holds (``entry.runtime_data``)."""

    client: TandoorClient
    user: UserSpace
    shopping: ShoppingCoordinator
    pantry: PantryCoordinator
    token: TokenCoordinator
    writer: ShoppingWriter
    """Sends every change to Tandoor, one at a time: from the to-do list and from the actions."""
    onhand: OnHandStore
    """The foods Home Assistant marked on hand."""
    gateway: GatewayData | None = None
    """The groceries gateway, when one is set."""
    platforms: list[Platform] = field(default_factory=list)
    """The platforms set up, so unloading takes down the same ones after a Reconfigure."""


@dataclass
class GatewayData:
    """The groceries gateway of a config entry: its client, its health and the basket."""

    client: GatewayClient
    coordinator: GatewayCoordinator
    memory: ProductMemory
    """Which product is bought for each food, and each food's own pack choice."""
    basket: BasketRunner


type TandoorConfigEntry = ConfigEntry[TandoorData]


def shown_items(entry: TandoorConfigEntry) -> list[FoodItem]:
    """The to-do items as the list shows them now; changes and actions may act only on these."""
    return current_items(
        entry.runtime_data,
        entry.options,
        today=dt_util.now().date(),
        tz=dt_util.get_default_time_zone(),
    )


def _update_failed(err: TandoorError) -> UpdateFailed:
    return UpdateFailed(
        translation_domain=DOMAIN,
        translation_key="update_failed",
        translation_placeholders={"error": str(err)},
    )


# -- shopping list ----------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ShoppingData:
    """The shopping list as Home Assistant knows it after a read.

    Equal when the entries are: a read that changed nothing doesn't update the entities.
    """

    entries: tuple[ShoppingEntry, ...]
    """Every entry we know of, by id."""
    capped: bool = False
    """Tandoor's 1000-entry limit was reached at the last full read."""
    timestamp: datetime | None = field(default=None, compare=False)
    """Tandoor's clock at the last read."""
    full_read: bool = field(default=True, compare=False)
    """Whether the last read was a full read."""


class ShoppingCoordinator(DataUpdateCoordinator[ShoppingData]):
    """Reads the shopping list: incrementally, and in full every 10th time."""

    config_entry: TandoorConfigEntry

    def __init__(
        self, hass: HomeAssistant, entry: TandoorConfigEntry, client: TandoorClient
    ) -> None:
        """Poll at the interval set in the options (60 s unless changed)."""
        seconds = int(entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL))
        super().__init__(
            hass,
            LOGGER,
            config_entry=entry,
            name="Tandoor shopping list",
            update_interval=timedelta(seconds=seconds),
            always_update=False,
        )
        self.client = client
        self._entries: dict[int, ShoppingEntry] = {}
        self.cursor: datetime | None = None
        """Where the next incremental read starts; None means the next read is a full one."""
        self.reads_since_full = 0
        self.full_reads = 0
        self.incremental_reads = 0
        self.count_mismatches = 0
        """Full reads started by the count check."""
        self._capped = False

    @property
    def next_read_is_full(self) -> bool:
        """Whether the next read reads the whole list."""
        return self.cursor is None or self.reads_since_full + 1 >= FULL_READ_EVERY

    async def async_full_refresh(self) -> None:
        """Read the whole list now (after a write from Home Assistant, or the refresh service)."""
        self.cursor = None
        await self.async_refresh()

    async def _async_update_data(self) -> ShoppingData:
        try:
            if self.next_read_is_full:
                full, result = True, await self._read_all()
            else:
                full, result = False, await self._read_changes()
                if await self._count_differs():
                    full, result = True, await self._read_all()
        except TandoorAuthError as err:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN, translation_key="auth_failed"
            ) from err
        except TandoorError as err:
            raise _update_failed(err) from err

        self.cursor = result.timestamp - CURSOR_MARGIN if result.timestamp else None
        LOGGER.debug(
            "%s read: %d entries back, %d known, next cursor %s",
            "Full" if full else "Incremental",
            len(result.entries),
            len(self._entries),
            self.cursor,
        )
        return ShoppingData(
            entries=tuple(self._entries[key] for key in sorted(self._entries)),
            capped=self._capped,
            timestamp=result.timestamp,
            full_read=full,
        )

    async def _read_all(self) -> ShoppingEntries:
        result = await self.client.get_shopping_entries()
        self._entries = {entry.id: entry for entry in result.entries}
        self.reads_since_full = 0
        self.full_reads += 1
        self._capped = result.capped
        set_list_full(self.hass, self.config_entry, result.capped)
        return result

    async def _read_changes(self) -> ShoppingEntries:
        result = await self.client.get_shopping_entries(updated_after=self.cursor)
        self._entries.update((entry.id, entry) for entry in result.entries)
        self.reads_since_full += 1
        self.incremental_reads += 1
        return result

    async def _count_differs(self) -> bool:
        """Whether Tandoor holds a different number of entries than we know (the count check).

        At or over Tandoor's 1000 cap the count can't tell, so no full read is started then. A
        count that can't be read leaves the incremental read as it is; a refused token doesn't.
        """
        try:
            count = await self.client.get_shopping_count()
        except TandoorAuthError:
            raise
        except TandoorError as err:
            LOGGER.debug("Couldn't read the shopping list's count: %s", err)
            return False
        if count == len(self._entries) or count >= SHOPPING_LIST_CAP:
            return False
        LOGGER.debug(
            "Tandoor counts %d entries, %d known: reading the whole list", count, len(self._entries)
        )
        self.count_mismatches += 1
        return True


# -- Pantry -----------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PantryData:
    """Our household's Pantry: its places, and the entries in them with an amount above 0.

    ``units`` are all of Tandoor's units, read with the places.
    """

    household_id: int | None
    locations: tuple[Location, ...]
    entries: tuple[PantryEntry, ...]
    units: tuple[Unit, ...] = ()

    @property
    def unit_names(self) -> list[str]:
        """Every unit's name and plural, for reading typed items ("500 g flour")."""
        names = [unit.name for unit in self.units]
        names += [unit.plural_name for unit in self.units if unit.plural_name]
        return names


class PantryCoordinator(DataUpdateCoordinator[PantryData]):
    """Reads the Pantry every 5 minutes, and its places and the units every hour."""

    config_entry: TandoorConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: TandoorConfigEntry,
        client: TandoorClient,
        household_id: int | None,
    ) -> None:
        """Keep only places, and entries in places, of ``household_id``."""
        super().__init__(
            hass,
            LOGGER,
            config_entry=entry,
            name="Tandoor Pantry",
            update_interval=PANTRY_INTERVAL,
            always_update=False,
        )
        self.client = client
        self.household_id = household_id
        self._locations: tuple[Location, ...] = ()
        self._units: tuple[Unit, ...] = ()
        self._locations_read_at: datetime | None = None

    async def async_full_refresh(self) -> None:
        """Read the Pantry now, with its places and the units."""
        self._locations_read_at = None
        await self.async_refresh()

    async def _async_update_data(self) -> PantryData:
        now = dt_util.utcnow()
        try:
            read_at = self._locations_read_at
            if read_at is None or now - read_at >= LOCATIONS_INTERVAL:
                locations = await self.client.get_inventory_locations()
                self._locations = tuple(
                    loc for loc in locations if loc.household_id == self.household_id
                )
                self._units = tuple(await self.client.get_units())
                self._locations_read_at = now
            entries = await self.client.get_inventory_entries()
        except TandoorError as err:
            # Includes 401/403: see the module docstring.
            raise _update_failed(err) from err

        return PantryData(
            household_id=self.household_id,
            locations=self._locations,
            entries=tuple(
                item for item in entries if item.location.household_id == self.household_id
            ),
            units=self._units,
        )


# -- token expiry -----------------------------------------------------------------------------


class TokenCoordinator(DataUpdateCoordinator[AccessToken | None]):
    """Finds our token in the token user's list, for its expiry date. None if it isn't there."""

    config_entry: TandoorConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: TandoorConfigEntry,
        client: TandoorClient,
        token_last4: str,
    ) -> None:
        """Look for the token ending in ``token_last4``."""
        super().__init__(
            hass,
            LOGGER,
            config_entry=entry,
            name="Tandoor token",
            update_interval=TOKEN_INTERVAL,
            always_update=False,
        )
        self.client = client
        self._last4 = token_last4

    async def _async_update_data(self) -> AccessToken | None:
        try:
            tokens = await self.client.get_access_tokens()
        except TandoorError as err:
            raise _update_failed(err) from err
        ours = [token for token in tokens if token.last4 == self._last4]
        if not ours:
            LOGGER.debug("Our token isn't among the %d tokens Tandoor lists", len(tokens))
            return None
        # Two tokens ending in the same 4 characters: take the one expiring first, so a warning
        # comes too early rather than too late.
        token = min(ours, key=lambda t: t.expires or datetime.max.replace(tzinfo=dt_util.UTC))
        # Read-only only if every token that could be ours is (it can't tell them apart).
        set_token_read_only(self.hass, self.config_entry, not any(t.can_write for t in ours))
        set_token_expiring(self.hass, self.config_entry, token.expires)
        return token


# -- the groceries gateway --------------------------------------------------------------------


@callback
def start_gateway_reauth(hass: HomeAssistant, entry: TandoorConfigEntry) -> None:
    """The gateway refused its token: ask for its new one (not Tandoor's)."""
    entry.async_start_reauth(hass, data={REAUTH_GATEWAY: True})


class GatewayCoordinator(DataUpdateCoordinator[Health]):
    """Reads the gateway's health: its mode cap, its shops and their logins."""

    config_entry: TandoorConfigEntry

    def __init__(
        self, hass: HomeAssistant, entry: TandoorConfigEntry, client: GatewayClient
    ) -> None:
        """Poll every 5 minutes."""
        super().__init__(
            hass,
            LOGGER,
            config_entry=entry,
            name="Groceries gateway",
            update_interval=GATEWAY_INTERVAL,
            always_update=False,
        )
        self.client = client

    async def _async_update_data(self) -> Health:
        try:
            return await self.client.health()
        except GatewayAuthError as err:
            start_gateway_reauth(self.hass, self.config_entry)
            raise UpdateFailed(
                translation_domain=DOMAIN, translation_key="gateway_auth_failed"
            ) from err
        except GatewayError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="gateway_failed",
                translation_placeholders={"error": str(err)},
            ) from err
