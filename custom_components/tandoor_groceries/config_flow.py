"""Config flow for Tandoor Groceries.

A stub: hassfest requires config_flow.py when the manifest says "config_flow": true.
The real flow (URL, token, checks, reauth) is milestone A2.
"""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult

from .const import DOMAIN


class TandoorGroceriesConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Tandoor Groceries."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Stop: setup is not available yet."""
        return self.async_abort(reason="not_ready")
