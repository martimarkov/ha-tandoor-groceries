"""What every entity of a config entry shares: the device "Tandoor" they belong to."""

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
