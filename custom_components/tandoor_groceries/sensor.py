"""Two sensors on the device "Tandoor":

- ``sensor.tandoor_token_expires``: when our API token runs out, from the daily token read
  (coordinator.py ``TokenCoordinator``); unknown when Tandoor doesn't list our token, or it
  never runs out. The notice "The Tandoor token runs out" comes 14 days before (issues.py).
- ``sensor.tandoor_on_hand``: how many foods Home Assistant marked on hand (onhand.py), with
  their names in the attribute ``foods``, so a Markdown card can list them.
"""

from __future__ import annotations

from datetime import datetime

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .coordinator import TandoorConfigEntry, TokenCoordinator
from .entity import tandoor_device
from .onhand import OnHandStore

# Nothing here asks Tandoor anything itself.
PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TandoorConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the token expiry and on-hand sensors."""
    async_add_entities([TokenExpiresSensor(entry), OnHandSensor(entry)])


class TokenExpiresSensor(CoordinatorEntity[TokenCoordinator], SensorEntity):
    """When the Tandoor API token runs out."""

    _attr_has_entity_name = True
    _attr_translation_key = "token_expires"
    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, entry: TandoorConfigEntry) -> None:
        """Follow the entry's daily token read."""
        super().__init__(entry.runtime_data.token)
        self._attr_unique_id = f"{entry.unique_id}-token_expires"
        self._attr_device_info = tandoor_device(entry)

    @property
    def native_value(self) -> datetime | None:
        """The expiry date, or None (unknown) when our token isn't listed."""
        token = self.coordinator.data
        return token.expires if token is not None else None


class OnHandSensor(SensorEntity):
    """The number of foods Home Assistant marked on hand, and their names."""

    _attr_has_entity_name = True
    _attr_translation_key = "on_hand"
    _attr_should_poll = False

    def __init__(self, entry: TandoorConfigEntry) -> None:
        """Follow the entry's on-hand list."""
        self._store: OnHandStore = entry.runtime_data.onhand
        self._attr_unique_id = f"{entry.unique_id}-on_hand"
        self._attr_device_info = tandoor_device(entry)

    async def async_added_to_hass(self) -> None:
        """Update whenever the list changes."""
        await super().async_added_to_hass()
        self.async_on_remove(self._store.async_add_listener(self._changed))

    @callback
    def _changed(self) -> None:
        self.async_write_ha_state()

    @property
    def native_value(self) -> int:
        """How many foods."""
        return len(self._store.foods)

    @property
    def extra_state_attributes(self) -> dict[str, list[str]]:
        """The foods' names, alphabetically."""
        return {"foods": [food.name for food in self._store.foods]}
