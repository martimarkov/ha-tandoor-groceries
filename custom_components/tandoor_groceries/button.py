"""``button.groceries_build_basket`` on the device "Groceries" (only with a gateway).

Pressing it builds the basket (basket/runner.py), as the action ``build_basket`` does: the shop
and slot are the selects'. It is unavailable while the gateway doesn't answer its health
check; a build already running, or one that fails, shows as an error.
"""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .basket.runner import BasketRunner
from .coordinator import GatewayCoordinator, TandoorConfigEntry
from .entity import groceries_device

# The runner refuses a second build itself.
PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TandoorConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the build button (this platform is set up only with a gateway)."""
    gateway = entry.runtime_data.gateway
    assert gateway is not None
    async_add_entities([BuildBasketButton(entry, gateway.coordinator, gateway.basket)])


class BuildBasketButton(CoordinatorEntity[GatewayCoordinator], ButtonEntity):
    """Build the basket now."""

    _attr_has_entity_name = True
    _attr_translation_key = "build_basket"

    def __init__(
        self, entry: TandoorConfigEntry, coordinator: GatewayCoordinator, basket: BasketRunner
    ) -> None:
        """Build the entry's basket."""
        super().__init__(coordinator)
        self._basket = basket
        self._attr_unique_id = f"{entry.unique_id}-build_basket"
        self._attr_device_info = groceries_device(entry)

    async def async_press(self) -> None:
        """Build it."""
        await self._basket.async_build()
