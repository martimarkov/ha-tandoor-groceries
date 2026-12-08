"""Tandoor Groceries: Tandoor's shopping list in Home Assistant, one line per food.

In development. Milestone A1 holds the Tandoor client and the pure merge and text helpers;
setting up entities (coordinators, the to-do list) comes with milestone A2.
"""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Tandoor Groceries from a config entry (nothing to set up yet)."""
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    return True
