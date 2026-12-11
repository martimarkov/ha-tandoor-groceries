"""The basket's two selects on the device "Groceries" (only with a gateway).

- ``select.groceries_retailer``: the shop the basket is built for, by the gateway's id (fake,
  tesco, sainsburys, ocado). It offers the shops its health lists as switched on that have had
  a login there, and the fake shop (gateway/models.py ``listed_retailers``); the chosen shop
  stays offered even when it isn't. It starts at the options' shop; a change is kept
  (basket/runner.py) and reads the new shop's slots.
- ``select.groceries_delivery_slot``: "No slot" (``no_slot``) or one of the shop's available
  slots, labelled like "Fri 12 Dec 18:00–19:00, £3.50". The slots are read again when the shop
  changes and before each build; a failed read leaves only "No slot", with the reason in the
  attribute ``error``. The chosen slot goes into the basket and its fingerprint.

Both are unavailable while the gateway doesn't answer its health check.
"""

from __future__ import annotations

from typing import Any

from homeassistant.components.select import SelectEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .basket.runner import BasketRunner
from .coordinator import GatewayCoordinator, TandoorConfigEntry
from .entity import groceries_device
from .gateway.models import listed_retailers

NO_SLOT = "no_slot"

# Changing the shop reads its slots at the gateway; one change at a time.
PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TandoorConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the shop and slot selects (this platform is set up only with a gateway)."""
    gateway = entry.runtime_data.gateway
    assert gateway is not None
    async_add_entities(
        [
            RetailerSelect(entry, gateway.coordinator, gateway.basket),
            SlotSelect(entry, gateway.coordinator, gateway.basket),
        ]
    )


class _BasketSelect(CoordinatorEntity[GatewayCoordinator], SelectEntity):
    """A select that follows the basket, available while the gateway answers."""

    _attr_has_entity_name = True

    def __init__(
        self,
        entry: TandoorConfigEntry,
        coordinator: GatewayCoordinator,
        basket: BasketRunner,
        key: str,
    ) -> None:
        """Follow the gateway's health and the entry's basket."""
        super().__init__(coordinator)
        self._basket = basket
        self._attr_translation_key = key
        self._attr_unique_id = f"{entry.unique_id}-{key}"
        self._attr_device_info = groceries_device(entry)

    async def async_added_to_hass(self) -> None:
        """Update whenever the basket changes, too."""
        await super().async_added_to_hass()
        self.async_on_remove(self._basket.async_add_listener(self.async_write_ha_state))


class RetailerSelect(_BasketSelect):
    """The shop the basket is built for."""

    def __init__(
        self, entry: TandoorConfigEntry, coordinator: GatewayCoordinator, basket: BasketRunner
    ) -> None:
        """Follow the gateway's shops and the basket's choice."""
        super().__init__(entry, coordinator, basket, "retailer")

    @property
    def options(self) -> list[str]:
        """The logged-in shops the gateway has switched on, the fake shop, and the chosen one."""
        return list(listed_retailers(self.coordinator.data, self._basket.retailer))

    @property
    def current_option(self) -> str:
        """The chosen shop."""
        return self._basket.retailer

    async def async_select_option(self, option: str) -> None:
        """Build for this shop from now on, and read its slots."""
        await self._basket.async_set_retailer(option)


class SlotSelect(_BasketSelect):
    """The delivery slot for the next basket."""

    def __init__(
        self, entry: TandoorConfigEntry, coordinator: GatewayCoordinator, basket: BasketRunner
    ) -> None:
        """Follow the basket's slots."""
        super().__init__(entry, coordinator, basket, "delivery_slot")

    @property
    def options(self) -> list[str]:
        """No slot, then the available slots (and the chosen one, until the next read)."""
        labels = [choice.label for choice in self._basket.slots]
        chosen = self._basket.slot
        if chosen is not None and chosen.label not in labels:
            labels.append(chosen.label)
        return [NO_SLOT, *labels]

    @property
    def current_option(self) -> str:
        """The chosen slot's label, or no_slot."""
        chosen = self._basket.slot
        return chosen.label if chosen is not None else NO_SLOT

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """The chosen slot's id, and why the last slot read failed."""
        chosen = self._basket.slot
        return {
            "slot_id": chosen.slot_id if chosen is not None else None,
            "error": self._basket.slots_error,
        }

    async def async_select_option(self, option: str) -> None:
        """Choose a slot by its label, or none."""
        if option == NO_SLOT:
            await self._basket.async_set_slot(None)
            return
        choices = list(self._basket.slots)
        if self._basket.slot is not None:
            choices.append(self._basket.slot)
        slot_id = next(c.slot_id for c in choices if c.label == option)
        await self._basket.async_set_slot(slot_id)
