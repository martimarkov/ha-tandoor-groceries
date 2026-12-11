"""The foods Home Assistant marked on hand (PLAN.md 3.6), kept in Home Assistant's storage.

Tandoor's on hand is a flag per food and household member: it doesn't say who set it or when,
and any food may carry it. So Home Assistant keeps its own short list of the foods *it* marked,
with when, in a Store named ``tandoor_groceries.<entry id>.onhand``::

    {"12": {"name": "onion", "since": "2026-12-09T18:00:00+00:00"}}

``have_it`` and ``set_on_hand`` (writer.py) add to it and take from it after Tandoor took the
change; ``sensor.tandoor_on_hand`` shows it.

Every night at 03:10 ``async_sync_on_hand`` asks Tandoor about each listed food (answer 29): a
food whose on hand was cleared in Tandoor itself leaves the list, and so does a food Tandoor no
longer has; a food renamed in Tandoor keeps its place under its new name. A food Tandoor
can't be asked about just now stays, until the next night.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import DOMAIN, LOGGER
from .tandoor.api import TandoorClient, TandoorError, TandoorNotFoundError

STORE_VERSION = 1


@dataclass(frozen=True, slots=True)
class OnHandFood:
    """A food Home Assistant marked on hand."""

    food_id: int
    name: str
    since: datetime | None


def store_key(entry_id: str) -> str:
    """The storage key for a config entry's on-hand list."""
    return f"{DOMAIN}.{entry_id}.onhand"


class OnHandStore:
    """The foods Home Assistant marked on hand in Tandoor, for one config entry."""

    def __init__(self, hass: HomeAssistant, entry_id: str) -> None:
        """Keep the list in ``.storage/tandoor_groceries.<entry_id>.onhand``."""
        self._store: Store[dict[str, dict[str, Any]]] = Store(
            hass, STORE_VERSION, store_key(entry_id)
        )
        self._foods: dict[int, OnHandFood] = {}
        self._listeners: list[Callable[[], None]] = []

    @property
    def foods(self) -> list[OnHandFood]:
        """The foods, by name."""
        return sorted(self._foods.values(), key=lambda food: (food.name.casefold(), food.food_id))

    async def async_load(self) -> None:
        """Read the list saved earlier, if any."""
        stored = await self._store.async_load() or {}
        foods: dict[int, OnHandFood] = {}
        for key, value in stored.items():
            try:
                since = value.get("since")
                foods[int(key)] = OnHandFood(
                    food_id=int(key),
                    name=str(value.get("name") or ""),
                    since=dt_util.parse_datetime(since) if since else None,
                )
            except (AttributeError, TypeError, ValueError):
                LOGGER.warning("Ignoring an unreadable on-hand record %r: %r", key, value)
        self._foods = foods

    async def async_mark(self, food_id: int, name: str) -> None:
        """Record that Home Assistant marked the food on hand, now."""
        self._foods[int(food_id)] = OnHandFood(int(food_id), name, dt_util.utcnow())
        await self._save()

    async def async_unmark(self, food_id: int) -> None:
        """Forget the food: its on hand was cleared, or Tandoor no longer has it."""
        if self._foods.pop(int(food_id), None) is not None:
            await self._save()

    async def async_rename(self, food_id: int, name: str) -> None:
        """The food has a new name in Tandoor; it stays marked since the same time."""
        food = self._foods.get(int(food_id))
        if food is not None and food.name != name:
            self._foods[food.food_id] = OnHandFood(food.food_id, name, food.since)
            await self._save()

    async def async_remove(self) -> None:
        """Delete the saved list (the config entry was removed)."""
        await self._store.async_remove()

    @callback
    def async_add_listener(self, listener: Callable[[], None]) -> CALLBACK_TYPE:
        """Call ``listener`` after every change; return a function that stops it."""
        self._listeners.append(listener)

        @callback
        def remove() -> None:
            self._listeners.remove(listener)

        return remove

    async def _save(self) -> None:
        await self._store.async_save(
            {
                str(food.food_id): {
                    "name": food.name,
                    "since": food.since.isoformat() if food.since else None,
                }
                for food in self._foods.values()
            }
        )
        for listener in list(self._listeners):
            listener()


async def async_sync_on_hand(store: OnHandStore, client: TandoorClient) -> None:
    """Take off the list the foods no longer on hand in Tandoor, or gone from it (answer 29)."""
    for listed in store.foods:
        try:
            food = await client.get_food(listed.food_id)
        except TandoorNotFoundError:
            LOGGER.debug("%s is gone from Tandoor; no longer listed on hand", listed.name)
            await store.async_unmark(listed.food_id)
            continue
        except TandoorError as err:
            LOGGER.debug("Couldn't ask Tandoor about %s, trying tomorrow: %s", listed.name, err)
            continue
        if food.on_hand is False:
            LOGGER.debug("%s isn't on hand in Tandoor any more", food.name)
            await store.async_unmark(food.id)
        elif food.name != listed.name:
            await store.async_rename(food.id, food.name)
