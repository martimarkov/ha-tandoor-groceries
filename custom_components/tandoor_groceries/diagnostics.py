"""Diagnostics: what the integration last read from Tandoor, without the tokens.

The Tandoor token and the gateway's token are redacted. Shopping entries and the Pantry
appear as counts, plus the food names on the list and the foods Home Assistant marked on hand;
the gateway as its last health answer.
"""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_API_TOKEN
from homeassistant.core import HomeAssistant

from .const import CONF_GATEWAY_TOKEN
from .coordinator import TandoorConfigEntry, TandoorData

TO_REDACT = {CONF_API_TOKEN, CONF_GATEWAY_TOKEN}


def _iso(value: Any) -> str | None:
    return value.isoformat() if value is not None else None


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: TandoorConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    data = entry.runtime_data
    shopping = data.shopping
    pantry = data.pantry
    token = data.token.data
    household = data.user.household

    return {
        "entry": {
            "title": entry.title,
            "unique_id": entry.unique_id,
            "data": async_redact_data(dict(entry.data), TO_REDACT),
            "options": dict(entry.options),
        },
        "user": {
            "id": data.user.user_id,
            "username": data.user.username,
            "space": data.user.space_id,
            "household": {"id": household.id, "name": household.name} if household else None,
            "groups": list(data.user.groups),
        },
        "shopping": {
            "last_update_success": shopping.last_update_success,
            "entries": len(shopping.data.entries) if shopping.data else None,
            "open": sum(not e.checked for e in shopping.data.entries) if shopping.data else None,
            "foods": sorted({e.food.name for e in shopping.data.entries})
            if shopping.data
            else [],
            "capped": shopping.data.capped if shopping.data else None,
            "server_time": _iso(shopping.data.timestamp) if shopping.data else None,
            "cursor": _iso(shopping.cursor),
            "reads_since_full": shopping.reads_since_full,
            "full_reads": shopping.full_reads,
            "incremental_reads": shopping.incremental_reads,
            "count_mismatches": shopping.count_mismatches,
            "interval_seconds": shopping.update_interval.total_seconds()
            if shopping.update_interval
            else None,
        },
        "pantry": {
            "last_update_success": pantry.last_update_success,
            "household_id": pantry.household_id,
            "locations": [loc.name for loc in pantry.data.locations] if pantry.data else [],
            "entries": len(pantry.data.entries) if pantry.data else None,
            "units": len(pantry.data.units) if pantry.data else None,
        },
        "on_hand": [
            {"food_id": food.food_id, "name": food.name, "since": _iso(food.since)}
            for food in data.onhand.foods
        ],
        "token": {
            "last_update_success": data.token.last_update_success,
            "found": token is not None,
            "scope": token.scope if token else None,
            "expires": _iso(token.expires) if token else None,
        },
        "gateway": _gateway(data),
    }


def _gateway(data: TandoorData) -> dict[str, Any] | None:
    """The gateway's last health answer: its version, cap and shops' logins (no tokens)."""
    if data.gateway is None:
        return None
    coordinator = data.gateway.coordinator
    health = coordinator.data
    return {
        "last_update_success": coordinator.last_update_success,
        "version": health.version if health else None,
        "revision": health.revision if health else None,
        "mode_cap": health.mode_cap if health else None,
        "retailers": {
            rid: {"enabled": r.enabled, "login": r.login, "last_check": r.last_check}
            for rid, r in health.retailers.items()
        }
        if health
        else {},
    }
