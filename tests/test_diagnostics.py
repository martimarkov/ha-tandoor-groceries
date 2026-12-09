"""Diagnostics never contain the token, not even its last 4 characters."""

from __future__ import annotations

import json

from homeassistant.const import CONF_API_TOKEN
from homeassistant.core import HomeAssistant
from pytest_homeassistant.common import MockConfigEntry

from custom_components.tandoor_groceries.const import DOMAIN
from custom_components.tandoor_groceries.diagnostics import (
    async_get_config_entry_diagnostics,
)

from .fake_tandoor import FakeTandoor, masked

SECRET = "tda_5ecret00_aaaa_bbbb_cccc_dddd9z9q"


async def test_diagnostics_redact_the_token(
    hass: HomeAssistant, tandoor: FakeTandoor, config_entry: MockConfigEntry
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=config_entry.unique_id,
        title=config_entry.title,
        data=dict(config_entry.data) | {CONF_API_TOKEN: SECRET},
    )
    tandoor.tokens[0]["token"] = masked(SECRET)
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    result = await async_get_config_entry_diagnostics(hass, entry)
    text = json.dumps(result)

    assert result["entry"]["data"][CONF_API_TOKEN] == "**REDACTED**"
    assert SECRET not in text
    assert SECRET[-4:] not in text
    assert result["token"] == {
        "last_update_success": True,
        "found": True,
        "scope": "read write",
        "expires": "2027-12-08T19:00:00+00:00",
    }
    assert result["shopping"]["entries"] == 13
    assert result["shopping"]["full_reads"] == 1
    assert result["pantry"]["locations"] == ["Fridge", "Freezer", "Cupboard"]
    assert result["on_hand"] == []
