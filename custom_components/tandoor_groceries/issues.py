"""Repair notices that need no form: Tandoor's own Home Assistant connector, a full list,
Tandoor's "add to on hand when ticked" setting turned on, a token that can only read, and a token
that runs out within 14 days.

(Notices with a fix form, such as "Tesco login needed", will live in repairs.py: Home Assistant
treats a repairs.py without ``async_create_fix_flow`` as broken.)
"""

from __future__ import annotations

from datetime import datetime

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util

from .const import (
    CONF_USERNAME,
    DOMAIN,
    ISSUE_ADD_ONHAND,
    ISSUE_CONNECTOR,
    ISSUE_LIST_FULL,
    ISSUE_TOKEN_EXPIRING,
    ISSUE_TOKEN_READ_ONLY,
    LOGGER,
    TOKEN_EXPIRY_WARNING,
)

_MONTHS = (
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
)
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


async def async_check_add_onhand(
    hass: HomeAssistant, entry: ConfigEntry, client: TandoorClient
) -> bool | None:
    """Raise or clear "Turn off 'add to on hand when ticked' in Tandoor" (hourly; PLAN.md 3.6).

    Returns the setting, or None when Tandoor wouldn't say (the notice is then left as it is).
    """
    try:
        preference = await client.get_user_preference()
    except TandoorError as err:
        LOGGER.debug("Couldn't read Tandoor's shopping settings: %s", err)
        return None
    if preference.shopping_add_onhand:
        LOGGER.warning(
            "Tandoor's \"add to on hand when ticked\" is on for %s: Home Assistant won't change "
            "the shopping list until it is off",
            preference.username,
        )
    set_add_onhand(hass, entry, preference.shopping_add_onhand)
    return preference.shopping_add_onhand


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


def set_add_onhand(hass: HomeAssistant, entry: ConfigEntry, on: bool) -> None:
    """Raise or clear "Turn off 'add to on hand when ticked' in Tandoor".

    With that setting on, Tandoor clears a food's "on hand" whenever one of its shopping entries
    is changed without ``checked: true``, so Home Assistant refuses every write until it is off.
    """
    issue_id = _issue_id(ISSUE_ADD_ONHAND, entry)
    if not on:
        ir.async_delete_issue(hass, DOMAIN, issue_id)
        return
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        config_entry_id=entry.entry_id,
        is_fixable=False,
        severity=ir.IssueSeverity.ERROR,
        translation_key=ISSUE_ADD_ONHAND,
        translation_placeholders={"username": entry.data.get(CONF_USERNAME, "")},
    )


def set_token_read_only(hass: HomeAssistant, entry: ConfigEntry, read_only: bool) -> None:
    """Raise or clear "The Tandoor token can only read"."""
    issue_id = _issue_id(ISSUE_TOKEN_READ_ONLY, entry)
    if not read_only:
        ir.async_delete_issue(hass, DOMAIN, issue_id)
        return
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        config_entry_id=entry.entry_id,
        is_fixable=False,
        severity=ir.IssueSeverity.ERROR,
        translation_key=ISSUE_TOKEN_READ_ONLY,
        translation_placeholders={"username": entry.data.get(CONF_USERNAME, "")},
    )


def set_token_expiring(hass: HomeAssistant, entry: ConfigEntry, expires: datetime | None) -> None:
    """Raise "The Tandoor token runs out on <date>" from 14 days before; clear it otherwise.

    The daily token read calls this. A new token (reauth reloads the entry) has a later date,
    or none, so the notice goes at the first read after it.
    """
    issue_id = _issue_id(ISSUE_TOKEN_EXPIRING, entry)
    if expires is None or expires - dt_util.utcnow() > TOKEN_EXPIRY_WARNING:
        ir.async_delete_issue(hass, DOMAIN, issue_id)
        return
    day = dt_util.as_local(expires)
    LOGGER.warning("The Tandoor token for %s runs out on %s", entry.data.get(CONF_USERNAME), day)
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        config_entry_id=entry.entry_id,
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key=ISSUE_TOKEN_EXPIRING,
        translation_placeholders={
            "username": entry.data.get(CONF_USERNAME, ""),
            "date": f"{day.day} {_MONTHS[day.month - 1]} {day.year}",
        },
    )
