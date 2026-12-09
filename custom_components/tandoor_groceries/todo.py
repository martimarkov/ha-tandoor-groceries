"""The to-do list ``todo.tandoor_shopping_list`` (device "Tandoor", entity "Shopping list").

One item per food and state, its units joined, the Pantry taken off (PLAN.md 3.4 and
shopping/items.py).

Items can be added, ticked, unticked, renamed, given a new amount ("Onion — 5" is the new total)
and deleted; writer.py sends each change to Tandoor at once under the conflict rules, and the
list is read again straight after. A token known to be read-only (its scope, read daily) offers
none of these.

It follows three coordinators: the shopping list (every 60 s), the Pantry (every 5 minutes)
and the token (daily, for its scope). The Pantry counts as the options say: in the count unit,
and only in the places chosen there (shopping/items.py ``current_items``). The coordinators only
tell the list when something changed, so it is also redrawn just after midnight, when a Pantry
entry that expired the day before stops counting.
"""

from __future__ import annotations

from datetime import datetime

from homeassistant.components.todo import (
    TodoItem,
    TodoItemStatus,
    TodoListEntity,
    TodoListEntityFeature,
)
from homeassistant.const import CONF_URL
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_track_time_change
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import ShoppingCoordinator, TandoorConfigEntry, shown_items
from .shopping.items import FoodItem

# Coordinators do the reading. Writes go through ShoppingWriter, which runs one at a time itself.
PARALLEL_UPDATES = 0

WRITE_FEATURES = (
    TodoListEntityFeature.CREATE_TODO_ITEM
    | TodoListEntityFeature.UPDATE_TODO_ITEM
    | TodoListEntityFeature.DELETE_TODO_ITEM
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TandoorConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the shopping list."""
    async_add_entities([TandoorShoppingList(hass, entry)])


class TandoorShoppingList(CoordinatorEntity[ShoppingCoordinator], TodoListEntity):
    """Tandoor's shopping list, one item per food."""

    _attr_has_entity_name = True
    _attr_translation_key = "shopping_list"

    def __init__(self, hass: HomeAssistant, entry: TandoorConfigEntry) -> None:
        """Show the entry's shopping list and Pantry."""
        super().__init__(entry.runtime_data.shopping)
        self._entry = entry
        self._pantry = entry.runtime_data.pantry
        self._token = entry.runtime_data.token
        self._writer = entry.runtime_data.writer
        assert entry.unique_id is not None
        self._attr_unique_id = f"{entry.unique_id}-shopping_list"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.unique_id)},
            name="Tandoor",
            manufacturer="Tandoor",
            entry_type=DeviceEntryType.SERVICE,
            configuration_url=entry.data[CONF_URL],
        )
        self.items: list[FoodItem] = []
        """The items shown, with the entries behind each (the snapshot for writing back)."""
        self._update_items()

    @property
    def supported_features(self) -> TodoListEntityFeature:
        """Add, change and delete, unless the token is known to be read-only."""
        token = self._token.data
        if token is not None and not token.can_write:
            return TodoListEntityFeature(0)
        return WRITE_FEATURES

    async def async_added_to_hass(self) -> None:
        """Also follow the Pantry and the token, and redraw just after midnight."""
        await super().async_added_to_hass()
        self.async_on_remove(self._pantry.async_add_listener(self._handle_coordinator_update))
        self.async_on_remove(self._token.async_add_listener(self._handle_coordinator_update))
        self.async_on_remove(
            async_track_time_change(self.hass, self._new_day, hour=0, minute=0, second=5)
        )

    async def async_create_todo_item(self, item: TodoItem) -> None:
        """Add a typed item to Tandoor's list: "2 milk", "500 g flour", "Flour — 2 kg"."""
        await self._writer.async_add(item.summary or "")

    async def async_update_todo_item(self, item: TodoItem) -> None:
        """Tick, untick, rename, or set a new total amount."""
        assert item.uid is not None
        await self._writer.async_update(
            item.uid, item.summary, item.status == TodoItemStatus.COMPLETED
        )

    async def async_delete_todo_items(self, uids: list[str]) -> None:
        """Delete the Tandoor entries behind these items."""
        await self._writer.async_delete(uids)

    @callback
    def _handle_coordinator_update(self) -> None:
        self._update_items()
        super()._handle_coordinator_update()

    @callback
    def _new_day(self, _now: datetime) -> None:
        """A new day: Pantry entries that expired yesterday stop counting."""
        self._update_items()
        self.async_write_ha_state()

    def _update_items(self) -> None:
        self.items = shown_items(self._entry)
        self._attr_todo_items = [
            TodoItem(
                uid=item.uid,
                summary=item.summary,
                description=item.description,
                status=TodoItemStatus.COMPLETED if item.checked else TodoItemStatus.NEEDS_ACTION,
                completed=item.completed,
            )
            for item in self.items
        ]
