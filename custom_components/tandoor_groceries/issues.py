"""Repair notices that need no form: Tandoor's own Home Assistant connector, a full list.

(Notices with a fix form, such as "Tesco login needed", will live in repairs.py: Home Assistant
treats a repairs.py without ``async_create_fix_flow`` as broken.)
"""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir

from .const import DOMAIN, ISSUE_CONNECTOR, ISSUE_LIST_FULL, LOGGER
from .tandoor.api import TandoorAuthError, TandoorClient, TandoorError


def _issue_id(key: str, entry: ConfigEntry) -> str:
    return f"{key}_{entry.entry_id}"


async def async_check_connector(
    hass: HomeAssistant, entry: ConfigEntry, client: TandoorClient
) -> bool | None:
    """Raise or clear "Turn off Tandoor's Home Assistant connector" (PLAN.md 3.2).

    Returns True if an enabled Home Assistant connector was found, False if none was, and None
    when Tandoor wouldn't say. ``/api/connector-config/`` is for space admins only and answers
    403 to anyone else, the same answer a wrong token gets. So a 403 here means "can't tell":
    it never starts reauth (the shopping-list reads do that), and an earlier notice is kept.
    """
    try:
        connectors = await client.get_connector_configs()
    except TandoorAuthError:
        LOGGER.debug(
            "Tandoor didn't show its connectors (403: not a space admin, or a bad token); "
            "can't tell whether its Home Assistant connector is on"
        )
        return None
    except TandoorError as err:
        LOGGER.debug("Couldn't check Tandoor's connectors: %s", err)
        return None

    enabled = [c for c in connectors if c.is_home_assistant and c.enabled]
    issue_id = _issue_id(ISSUE_CONNECTOR, entry)
    if not enabled:
        ir.async_delete_issue(hass, DOMAIN, issue_id)
        return False

    LOGGER.warning(
        "Tandoor's own Home Assistant connector is on (%s); turn it off in Tandoor",
        ", ".join(c.name for c in enabled),
    )
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        config_entry_id=entry.entry_id,
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key=ISSUE_CONNECTOR,
        translation_placeholders={"name": ", ".join(c.name for c in enabled)},
    )
    return True


def set_list_full(hass: HomeAssistant, entry: ConfigEntry, full: bool) -> None:
    """Raise or clear "Tandoor's shopping list is full" (Tandoor returns 1000 entries at most)."""
    issue_id = _issue_id(ISSUE_LIST_FULL, entry)
    if not full:
        ir.async_delete_issue(hass, DOMAIN, issue_id)
        return
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        config_entry_id=entry.entry_id,
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key=ISSUE_LIST_FULL,
    )
