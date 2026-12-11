"""Sensors on the device "Tandoor", and with a gateway on the device "Groceries".

"Tandoor":

- ``sensor.tandoor_token_expires``: when our API token runs out, from the daily token read
  (coordinator.py ``TokenCoordinator``); unknown when Tandoor doesn't list our token, or it
  never runs out. The notice "The Tandoor token runs out" comes 14 days before (issues.py).
- ``sensor.tandoor_on_hand``: how many foods Home Assistant marked on hand (onhand.py), with
  their names in the attribute ``foods``, so a Markdown card can list them.

"Groceries", from the last basket built (basket/runner.py), kept over a restart:

- ``sensor.groceries_basket_total``: the basket's total in £, unknown before the first build.
  Its attributes say which shop and slot, when it was built, how many lines (and how many are
  new, flagged, left out or unmatched) and the fingerprint's first 8 characters; and, for a
  Markdown card, the lists ``lines`` (food, product, qty, line_total, flags, source),
  ``left_out`` (food, reason) and ``unmatched`` (food, reason, message). The recorder doesn't
  keep the three lists;
- ``sensor.groceries_basket_status``: idle, building, review or failed, with the last failure
  in plain words in ``error``.

And from the gateway's health (coordinator.py ``GatewayCoordinator``), unavailable while the
gateway doesn't answer:

- ``sensor.groceries_mode``: dry, trolley or live, the lower of the options' mode and the
  gateway's cap (``GATEWAY_MAX_MODE``);
- ``sensor.groceries_<shop>_login``: ok, expired, missing, error or unknown (never checked), one
  per real shop the gateway has switched on, from its last login check. A shop switched on
  later gets its sensor at the next health read.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import slugify

from .basket.builder import Proposal
from .basket.matching import Flag
from .basket.runner import BasketRunner, Status
from .const import FAKE_RETAILER, MODES
from .coordinator import GatewayCoordinator, TandoorConfigEntry, TokenCoordinator
from .entity import groceries_device, tandoor_device
from .onhand import OnHandStore
from .options import GroceriesOptions, effective_mode

LOGIN_STATES = ("ok", "expired", "missing", "error", "unknown")

# Nothing here asks Tandoor anything itself.
PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TandoorConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the token expiry and on-hand sensors, and with a gateway the Groceries ones."""
    async_add_entities([TokenExpiresSensor(entry), OnHandSensor(entry)])
    gateway = entry.runtime_data.gateway
    if gateway is None:
        return
    coordinator = gateway.coordinator
    async_add_entities(
        [
            BasketTotalSensor(entry, gateway.basket),
            BasketStatusSensor(entry, gateway.basket),
            ModeSensor(entry, coordinator),
        ]
    )

    added: set[str] = set()

    @callback
    def add_login_sensors() -> None:
        """One login sensor per real shop switched on, including ones switched on later."""
        if coordinator.data is None:
            return
        new = [
            retailer
            for retailer in coordinator.data.retailers.values()
            if retailer.enabled and retailer.id != FAKE_RETAILER and retailer.id not in added
        ]
        if new:
            added.update(retailer.id for retailer in new)
            async_add_entities(
                LoginSensor(entry, coordinator, retailer.id, retailer.label) for retailer in new
            )

    add_login_sensors()
    entry.async_on_unload(coordinator.async_add_listener(add_login_sensors))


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


# -- the basket ---------------------------------------------------------------------------------


def basket_lists(proposal: Proposal) -> dict[str, list[dict[str, Any]]]:
    """The basket's lines, left-out lines and unmatched lines, compact, for a Markdown card."""
    return {
        "lines": [
            {
                "food": ", ".join(line.food_names),
                "product": line.product.name,
                "qty": line.qty,
                "line_total": float(line.line_total),
                "flags": sorted(line.flags),
                "source": line.source,
            }
            for line in proposal.lines
        ],
        "left_out": [
            {"food": item.line.food.name, "reason": item.reason} for item in proposal.left_out
        ],
        "unmatched": [
            {"food": item.line.food.name, "reason": item.reason, "message": item.message}
            for item in proposal.unmatched
        ],
    }


def basket_counts(proposal: Proposal) -> dict[str, int]:
    """How many lines; how many new (chosen by search), flagged otherwise, left out, unmatched."""
    return {
        "line_count": len(proposal.lines),
        "new_count": sum(Flag.NEW in line.flags for line in proposal.lines),
        "flagged_count": sum(bool(line.flags - {Flag.NEW}) for line in proposal.lines),
        "left_out_count": len(proposal.left_out),
        "unmatched_count": len(proposal.unmatched),
    }


class _BasketSensor(SensorEntity):
    """A sensor that follows the basket."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, entry: TandoorConfigEntry, basket: BasketRunner, key: str) -> None:
        """Follow the entry's basket."""
        self._basket = basket
        self._attr_translation_key = key
        self._attr_unique_id = f"{entry.unique_id}-{key}"
        self._attr_device_info = groceries_device(entry)

    async def async_added_to_hass(self) -> None:
        """Update whenever the basket changes."""
        await super().async_added_to_hass()
        self.async_on_remove(self._basket.async_add_listener(self.async_write_ha_state))


class BasketTotalSensor(_BasketSensor):
    """The last basket's total, with its lines for the card."""

    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_native_unit_of_measurement = "GBP"
    _attr_suggested_display_precision = 2
    _unrecorded_attributes = frozenset({"lines", "left_out", "unmatched"})

    def __init__(self, entry: TandoorConfigEntry, basket: BasketRunner) -> None:
        """Follow the entry's basket."""
        super().__init__(entry, basket, "basket_total")

    @property
    def native_value(self) -> Decimal | None:
        """The total, or unknown before the first build."""
        proposal = self._basket.proposal
        return proposal.total if proposal is not None else None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Which shop and slot, when, the counts, the fingerprint, and the lists."""
        proposal = self._basket.proposal
        if proposal is None:
            return None
        built_at = self._basket.built_at
        return {
            "retailer": proposal.retailer,
            "slot": self._basket.slot_label,
            "slot_id": proposal.slot_id,
            "built_at": built_at.isoformat() if built_at else None,
            **basket_counts(proposal),
            "short_fingerprint": proposal.short_fingerprint,
            **basket_lists(proposal),
        }


class BasketStatusSensor(_BasketSensor):
    """Where the basket is: idle, building, review or failed."""

    _attr_device_class = SensorDeviceClass.ENUM

    def __init__(self, entry: TandoorConfigEntry, basket: BasketRunner) -> None:
        """Follow the entry's basket."""
        super().__init__(entry, basket, "basket_status")
        self._attr_options = [status.value for status in Status]

    @property
    def native_value(self) -> str:
        """The status."""
        return self._basket.status.value

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """The last failure, in plain words."""
        return {"error": self._basket.error}


# -- the gateway --------------------------------------------------------------------------------


class ModeSensor(CoordinatorEntity[GatewayCoordinator], SensorEntity):
    """The mode a basket would be filled in: the options' mode, lowered by the gateway's cap."""

    _attr_has_entity_name = True
    _attr_translation_key = "mode"
    _attr_device_class = SensorDeviceClass.ENUM

    def __init__(self, entry: TandoorConfigEntry, coordinator: GatewayCoordinator) -> None:
        """Follow the gateway's health."""
        super().__init__(coordinator)
        self._attr_options = list(MODES)
        self._chosen = GroceriesOptions.from_options(entry.options).mode
        self._attr_unique_id = f"{entry.unique_id}-mode"
        self._attr_device_info = groceries_device(entry)

    @property
    def native_value(self) -> str:
        """The lower of the two."""
        return effective_mode(self._chosen, self.coordinator.data.mode_cap)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """The mode chosen in the options, and the gateway's cap."""
        return {"chosen": self._chosen, "mode_cap": self.coordinator.data.mode_cap}


class LoginSensor(CoordinatorEntity[GatewayCoordinator], SensorEntity):
    """A shop's login at the gateway, from its last login check (health never calls the shop)."""

    _attr_has_entity_name = True
    _attr_translation_key = "login"
    _attr_device_class = SensorDeviceClass.ENUM

    def __init__(
        self,
        entry: TandoorConfigEntry,
        coordinator: GatewayCoordinator,
        retailer_id: str,
        label: str,
    ) -> None:
        """Follow one shop in the gateway's health."""
        super().__init__(coordinator)
        self._attr_options = list(LOGIN_STATES)
        self._retailer_id = retailer_id
        key = slugify(retailer_id)
        self._attr_unique_id = f"{entry.unique_id}-{key}_login"
        self._attr_translation_placeholders = {"retailer": label}
        # "Sainsbury's login" would make sensor.groceries_sainsbury_s_login; the shop's id reads
        # better and matches the gateway's.
        self.entity_id = f"sensor.groceries_{key}_login"
        self._attr_device_info = groceries_device(entry)

    @property
    def available(self) -> bool:
        """Unavailable while the gateway doesn't answer, or has switched the shop off."""
        health = self.coordinator.data
        retailer = health.retailers.get(self._retailer_id) if health is not None else None
        return super().available and retailer is not None and retailer.enabled

    @property
    def native_value(self) -> str:
        """ok, expired, missing or error; unknown before its first check."""
        login = self.coordinator.data.retailers[self._retailer_id].login
        return login if login in LOGIN_STATES else "unknown"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """When the login runs out and was last checked, its kind, and any job holding the shop."""
        retailer = self.coordinator.data.retailers[self._retailer_id]
        return {
            "expires_at": retailer.expires_at,
            "last_check": retailer.last_check,
            "kind": retailer.kind,
            "busy": retailer.busy,
        }
