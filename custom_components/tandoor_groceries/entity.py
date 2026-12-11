"""The devices a config entry's entities belong to: "Tandoor", and "Groceries" with a gateway.

The basket's entities belong to "Groceries", so their ids start with ``groceries_``
(``sensor.groceries_basket_total``).
"""

from __future__ import annotations

from homeassistant.const import CONF_URL
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo

from .const import DOMAIN
from .coordinator import TandoorConfigEntry


def tandoor_device(entry: TandoorConfigEntry) -> DeviceInfo:
    """The service device "Tandoor" of a config entry, which links to Tandoor's address."""
    assert entry.unique_id is not None
    return DeviceInfo(
        identifiers={(DOMAIN, entry.unique_id)},
        name="Tandoor",
        manufacturer="Tandoor",
        entry_type=DeviceEntryType.SERVICE,
        configuration_url=entry.data[CONF_URL],
    )


def groceries_device(entry: TandoorConfigEntry) -> DeviceInfo:
    """The service device "Groceries": the basket, the supermarket gateway and its shops."""
    assert entry.unique_id is not None
    return DeviceInfo(
        identifiers={(DOMAIN, f"{entry.unique_id}-groceries")},
        name="Groceries",
        model="Supermarket gateway",
        entry_type=DeviceEntryType.SERVICE,
    )
