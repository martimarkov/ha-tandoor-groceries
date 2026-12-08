"""The to-do list ``todo.tandoor_shopping_list`` (device "Tandoor", entity "Shopping list").

One item per food and state, its units joined, the Pantry taken off (PLAN.md 3.4 and
shopping/items.py). Read-only for now: adding, ticking, renaming and deleting come with
milestone A3, so the entity offers none of them yet.

It follows two coordinators: the shopping list (every 60 s) and the Pantry (every 5 minutes).
"""

from __future__ import annotations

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
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .coordinator import ShoppingCoordinator, TandoorConfigEntry
from .shopping.items import FoodItem, food_items
from .shopping.merge import merge

# Coordinators do the reading; the entity never calls Tandoor itself.
PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TandoorConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the shopping list."""
    async_add_entities([TandoorShoppingList(entry)])


class TandoorShoppingList(CoordinatorEntity[ShoppingCoordinator], TodoListEntity):
    """Tandoor's shopping list, one item per food."""

    _attr_has_entity_name = True
    _attr_translation_key = "shopping_list"
    _attr_supported_features = TodoListEntityFeature(0)

    def __init__(self, entry: TandoorConfigEntry) -> None:
        """Show the entry's shopping list and Pantry."""
        super().__init__(entry.runtime_data.shopping)
        self._pantry = entry.runtime_data.pantry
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

    async def async_added_to_hass(self) -> None:
        """Also follow the Pantry."""
        await super().async_added_to_hass()
        self.async_on_remove(self._pantry.async_add_listener(self._handle_coordinator_update))

    @callback
    def _handle_coordinator_update(self) -> None:
        self._update_items()
        super()._handle_coordinator_update()

    def _update_items(self) -> None:
        shopping = self.coordinator.data
        pantry = self._pantry.data
        lines = merge(
            shopping.entries if shopping else (),
            pantry.entries if pantry else (),
            today=dt_util.now().date(),
            household_id=pantry.household_id if pantry else None,
        )
        self.items = food_items(lines, tz=dt_util.get_default_time_zone())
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
