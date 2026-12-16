"""Config flow for Tandoor Groceries: setup, reauth, reconfigure and options (PLAN.md 3.2).

Setup asks for Tandoor's address and an API token, then checks, in this order:

1. ``GET /api/user-space/all_personal/``: whose token it is (the ``active`` space) and their
   household. Tandoor 2.7.9 answers a wrong token with 403, so 401 and 403 both mean "bad token".
2. ``GET /api/user-preference/``: if ``shopping_add_onhand`` is on, setup stops. With it on,
   Tandoor clears a food's "on hand" whenever an entry is changed without ``checked: true``.
3. ``GET /api/inventory-location/``: that the user may read the Pantry. The token already worked
   in step 1, so a 403 here means the user lacks rights, not a bad token.
4. ``GET /api/access-token/``: that the token may write. Ours is found by its last 4
   characters; a scope without ``write`` stops setup ("Make a read and write token"). Tandoor
   refuses writes from such a token with the same 403 a revoked one gets. If the token can't be
   found, the check passes.

The unique id is ``<host>-<user id>`` (the port is added when it isn't the scheme's default). It
stays the same when the address changes through Reconfigure, so entity ids never change.

Then the ``gateway`` step asks for the groceries gateway's address and token (PLAN.md 3.2). Both
may be left out: without a token the gateway is skipped, and can be added later through
Reconfigure. With one, ``GET /v1/health`` must answer: a 401 is "invalid_auth", anything else
that fails "cannot_connect". The address and token are saved in the entry's data.

Reauth asks for a new token only; Reconfigure for a new address only. Both run the same checks,
and a token that belongs to a different Tandoor user shows "wrong_account" on the form, which
stays open for another try.

Reconfigure is a menu: "Tandoor address" (above) or "Supermarket gateway", the gateway form
again with the saved address and the token left blank to keep it; clearing both stops using
the gateway. A gateway that refuses its token while running starts a reauth with
``{"gateway": True}`` in its data, which asks for the gateway's token only (``reauth_gateway``).

The options (Configure) are the poll interval, the count unit (one of Tandoor's units, or any
name typed in), the default Pantry place and the places that count (our household's places
only). Saving replaces all options, so every key is written each time; place ids are stored as
numbers. The units and places come from what the integration last read, so the options need
the entry to be running.

With a gateway set, the options also hold the basket's mode, shop and pack choice
(options.py ``GroceriesOptions``), and what approving it needs (PLAN.md 5.6): the spending
limit, what delivery costs under the free-delivery threshold (``low_basket_threshold`` and
``low_basket_charge``), how many minutes an approval stays valid, and the Home Assistant users
who may approve (up to ``MAX_APPROVERS``). Choosing approvers opens one more form for each of
them, in the order chosen (the ``approver`` step, titled with their name): a dropdown of the
phones to choose from (approvers.py ``phone_choices``: the phones of the person linked to that
user, else every phone with the Home Assistant app), which may be left empty for an approver who
has no phone. Saving with nobody chosen clears the approvers.
The foods to skip (``skip_foods``, PLAN.md 4.22) are one text field, one pattern per line, with
``*`` for anything; the lines are checked and cleaned (options.py ``parse_skip_foods``), and an
empty field switches skipping off.
The AI check of the matches (``ai_entity``, an ``ai_task`` entity, empty for none; ``ai_timeout``
in seconds) is chosen with an entity selector limited to the ``ai_task`` domain; an entity that
doesn't exist is kept as typed, and the check then says it is unavailable (basket/ai_check.py).
The basket's other options are the mode, shop and pack choice. The shops are the ones the
gateway's health answer lists as switched on that have had a login there, and the fake shop
(gateway/models.py ``listed_retailers``); the saved shop stays offered while it is switched on.
If the gateway doesn't answer, only the saved shop and the fake shop are offered. Without a
gateway these keys aren't shown, and their saved values are kept.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, override

import probatio
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_API_TOKEN, CONF_SCAN_INTERVAL, CONF_URL
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    EntitySelector,
    EntitySelectorConfig,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)
from yarl import URL

from .approvers import person_name, phone_choices
from .basket.matching import PackChoice
from .const import (
    AI_TASK_DOMAIN,
    CONF_AI_ENTITY,
    CONF_AI_TIMEOUT,
    CONF_APPROVAL_EXPIRY,
    CONF_APPROVERS,
    CONF_COUNT_UNIT,
    CONF_COUNTED_LOCATIONS,
    CONF_DEFAULT_LOCATION,
    CONF_GATEWAY_TOKEN,
    CONF_GATEWAY_URL,
    CONF_LIMIT,
    CONF_LOW_BASKET_CHARGE,
    CONF_LOW_BASKET_THRESHOLD,
    CONF_MODE,
    CONF_NOTIFY,
    CONF_PACK_CHOICE,
    CONF_RETAILER,
    CONF_SKIP_FOODS,
    CONF_USER,
    CONF_USER_ID,
    CONF_USERNAME,
    DEFAULT_GATEWAY_URL,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_URL,
    DOMAIN,
    FAKE_RETAILER,
    LOGGER,
    MAX_AI_TIMEOUT,
    MAX_APPROVAL_EXPIRY,
    MAX_APPROVERS,
    MAX_LIMIT,
    MAX_LOW_BASKET_CHARGE,
    MAX_LOW_BASKET_THRESHOLD,
    MAX_SCAN_INTERVAL,
    MIN_AI_TIMEOUT,
    MIN_APPROVAL_EXPIRY,
    MIN_LIMIT,
    MIN_LOW_BASKET_CHARGE,
    MIN_LOW_BASKET_THRESHOLD,
    MIN_SCAN_INTERVAL,
    MODES,
    REAUTH_GATEWAY,
)
from .gateway.api import GatewayAuthError, GatewayClient, GatewayError
from .gateway.models import Health, listed_retailers
from .options import (
    GroceriesOptions,
    PantryOptions,
    SkipFoodsError,
    notify_name,
    parse_skip_foods,
)
from .tandoor.api import (
    TandoorAuthError,
    TandoorClient,
    TandoorConnectionError,
    TandoorError,
)

_URL_SELECTOR = TextSelector(TextSelectorConfig(type=TextSelectorType.URL))
_TOKEN_SELECTOR = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))


@dataclass(frozen=True, slots=True)
class TandoorAccount:
    """Who a token belongs to, as Tandoor reported it during the checks."""

    user_id: int
    username: str
    display_name: str
    household: str


class CheckFailed(Exception):
    """A setup check failed; ``error`` is the key of the message shown on the form."""

    def __init__(self, error: str) -> None:
        """Remember the form error key."""
        super().__init__(error)
        self.error = error


def normalize_url(url: str) -> str:
    """Return the address without spaces or a trailing slash; raise CheckFailed if unusable."""
    text = url.strip().rstrip("/")
    try:
        parsed = URL(text)
    except ValueError as err:
        raise CheckFailed("invalid_url") from err
    if parsed.scheme not in ("http", "https") or not parsed.host:
        raise CheckFailed("invalid_url")
    return text


def unique_id_for(url: str, user_id: int) -> str:
    """Return ``<host>-<user id>``, with ``:port`` when the port isn't the scheme's default."""
    return f"{URL(url).host_port_subcomponent}-{user_id}"


async def check_tandoor(
    hass: HomeAssistant, url: str, token: str, user_id: int | None = None
) -> TandoorAccount:
    """Run the setup checks against Tandoor; raise CheckFailed with the form error key.

    With ``user_id`` (reauth and reconfigure), the token must belong to that Tandoor user.
    """
    client = TandoorClient(async_get_clientsession(hass), url, token)
    try:
        space = await client.get_user_space()
        if user_id is not None and space.user_id != user_id:
            raise CheckFailed("wrong_account")
        preference = await client.get_user_preference()
    except TandoorAuthError as err:
        raise CheckFailed("invalid_auth") from err
    except TandoorConnectionError as err:
        LOGGER.debug("Can't reach Tandoor at %s: %s", url, err)
        raise CheckFailed("cannot_connect") from err
    except TandoorError as err:
        LOGGER.debug("Unexpected reply from %s: %s", url, err)
        raise CheckFailed("not_tandoor") from err

    if preference.shopping_add_onhand:
        raise CheckFailed("add_onhand_on")
    if space.household is None:
        raise CheckFailed("no_household")

    try:
        await client.get_inventory_locations()
    except TandoorAuthError as err:
        raise CheckFailed("no_pantry_access") from err
    except TandoorConnectionError as err:
        raise CheckFailed("cannot_connect") from err
    except TandoorError as err:
        raise CheckFailed("not_tandoor") from err

    if not await _token_can_write(client, token):
        raise CheckFailed("token_read_only")

    return TandoorAccount(
        user_id=space.user_id,
        username=space.username,
        display_name=space.display_name,
        household=space.household.name,
    )


async def _token_can_write(client: TandoorClient, token: str) -> bool:
    """Whether the token's scope has ``write``; True when Tandoor won't say or doesn't list it."""
    try:
        tokens = await client.get_access_tokens()
    except TandoorError as err:
        LOGGER.debug("Couldn't read the token's scope: %s", err)
        return True
    ours = [listed for listed in tokens if listed.last4 == token[-4:]]
    return not ours or any(listed.can_write for listed in ours)


async def check_gateway(hass: HomeAssistant, url: str, token: str) -> Health:
    """Ask the gateway for its health (which never calls a shop); raise CheckFailed if it fails."""
    client = GatewayClient(async_get_clientsession(hass), url, token)
    try:
        return await client.health()
    except GatewayAuthError as err:
        raise CheckFailed("invalid_auth") from err
    except GatewayError as err:
        LOGGER.debug("The gateway at %s didn't answer its health check: %s", url, err)
        raise CheckFailed("cannot_connect") from err


async def _gateway_checked(
    hass: HomeAssistant, url_text: str, token: str, errors: dict[str, str]
) -> dict[str, str] | None:
    """Check a gateway address and token; return the entry data for them, or None (``errors``)."""
    try:
        url = normalize_url(url_text)
        await check_gateway(hass, url, token)
    except CheckFailed as err:
        errors["base"] = err.error
    except Exception:  # noqa: BLE001  (any surprise becomes "unknown" on the form)
        LOGGER.exception("Unexpected error while checking the gateway")
        errors["base"] = "unknown"
    else:
        return {CONF_GATEWAY_URL: url, CONF_GATEWAY_TOKEN: token}
    return None


def _gateway_schema(url: str | None) -> probatio.Schema:
    """The gateway form: the address (suggested, so it can be cleared) and the token."""
    return probatio.Schema(
        {
            probatio.Optional(
                CONF_GATEWAY_URL, description={"suggested_value": url}
            ): _URL_SELECTOR,
            probatio.Optional(probatio.Secret(CONF_GATEWAY_TOKEN)): _TOKEN_SELECTOR,
        }
    )


async def _checked(
    hass: HomeAssistant,
    url: str,
    token: str,
    errors: dict[str, str],
    user_id: int | None = None,
) -> TandoorAccount | None:
    """Run the checks, putting any failure into ``errors``; unexpected errors become "unknown"."""
    try:
        return await check_tandoor(hass, url, token, user_id)
    except CheckFailed as err:
        errors["base"] = err.error
    except Exception:  # noqa: BLE001  (any surprise becomes "unknown" on the form)
        LOGGER.exception("Unexpected error while checking Tandoor")
        errors["base"] = "unknown"
    return None


class TandoorGroceriesConfigFlow(ConfigFlow, domain=DOMAIN):
    """Set up Tandoor Groceries: Tandoor's address and an API token, then the gateway."""

    VERSION = 1

    def __init__(self) -> None:
        """Nothing checked yet."""
        self._title = ""
        self._tandoor: dict[str, Any] = {}

    @staticmethod
    @callback
    @override
    def async_get_options_flow(config_entry: ConfigEntry) -> TandoorGroceriesOptionsFlow:
        """Return the options flow."""
        return TandoorGroceriesOptionsFlow()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the address and the token, and check them."""
        errors: dict[str, str] = {}
        if user_input is not None:
            token = user_input[CONF_API_TOKEN].strip()
            try:
                url = normalize_url(user_input[CONF_URL])
            except CheckFailed as err:
                errors["base"] = err.error
            else:
                account = await _checked(self.hass, url, token, errors)
                if account is not None:
                    await self.async_set_unique_id(unique_id_for(url, account.user_id))
                    self._abort_if_unique_id_configured()
                    self._title = f"{account.display_name} ({account.household})"
                    self._tandoor = {
                        CONF_URL: url,
                        CONF_API_TOKEN: token,
                        CONF_USER_ID: account.user_id,
                        CONF_USERNAME: account.username,
                    }
                    return await self.async_step_gateway()

        url_default = (user_input or {}).get(CONF_URL, DEFAULT_URL)
        return self.async_show_form(
            step_id="user",
            data_schema=probatio.Schema(
                {
                    probatio.Required(CONF_URL, default=url_default): _URL_SELECTOR,
                    probatio.Required(probatio.Secret(CONF_API_TOKEN)): _TOKEN_SELECTOR,
                }
            ),
            errors=errors,
        )

    async def async_step_gateway(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the gateway's address and token; without a token the gateway is skipped."""
        errors: dict[str, str] = {}
        if user_input is not None:
            token = (user_input.get(CONF_GATEWAY_TOKEN) or "").strip()
            if not token:
                return self.async_create_entry(title=self._title, data=self._tandoor)
            url_text = user_input.get(CONF_GATEWAY_URL) or ""
            gateway = await _gateway_checked(self.hass, url_text, token, errors)
            if gateway is not None:
                return self.async_create_entry(
                    title=self._title, data={**self._tandoor, **gateway}
                )

        url = (user_input or {}).get(CONF_GATEWAY_URL, DEFAULT_GATEWAY_URL)
        return self.async_show_form(
            step_id="gateway", data_schema=_gateway_schema(url), errors=errors
        )

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        """Tandoor, or the gateway (``{"gateway": True}``), refused its token: ask for a new one."""
        if entry_data.get(REAUTH_GATEWAY):
            return await self.async_step_reauth_gateway()
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_gateway(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the gateway's new token, and check it at the saved address."""
        entry = self._get_reauth_entry()
        url = entry.data.get(CONF_GATEWAY_URL) or DEFAULT_GATEWAY_URL
        errors: dict[str, str] = {}
        if user_input is not None:
            token = user_input[CONF_GATEWAY_TOKEN].strip()
            gateway = await _gateway_checked(self.hass, url, token, errors)
            if gateway is not None:
                return self.async_update_reload_and_abort(entry, data_updates=gateway)

        return self.async_show_form(
            step_id="reauth_gateway",
            data_schema=probatio.Schema(
                {probatio.Required(probatio.Secret(CONF_GATEWAY_TOKEN)): _TOKEN_SELECTOR}
            ),
            errors=errors,
            description_placeholders={"url": url},
        )

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for a new token for the same Tandoor user, and check it."""
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            token = user_input[CONF_API_TOKEN].strip()
            account = await _checked(
                self.hass, entry.data[CONF_URL], token, errors, entry.data[CONF_USER_ID]
            )
            if account is not None:
                return self.async_update_reload_and_abort(
                    entry,
                    data_updates={CONF_API_TOKEN: token, CONF_USERNAME: account.username},
                )

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=probatio.Schema(
                {probatio.Required(probatio.Secret(CONF_API_TOKEN)): _TOKEN_SELECTOR}
            ),
            errors=errors,
            description_placeholders={
                "username": entry.data.get(CONF_USERNAME, ""),
                "url": entry.data[CONF_URL],
            },
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose what to change: Tandoor's address or the supermarket gateway."""
        return self.async_show_menu(
            step_id="reconfigure", menu_options=["reconfigure_tandoor", "reconfigure_gateway"]
        )

    async def async_step_reconfigure_tandoor(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change Tandoor's address; the token stays and must work there for the same user."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                url = normalize_url(user_input[CONF_URL])
            except CheckFailed as err:
                errors["base"] = err.error
            else:
                account = await _checked(
                    self.hass, url, entry.data[CONF_API_TOKEN], errors, entry.data[CONF_USER_ID]
                )
                if account is not None:
                    return self.async_update_reload_and_abort(
                        entry, data_updates={CONF_URL: url}
                    )

        url_default = (user_input or entry.data)[CONF_URL]
        return self.async_show_form(
            step_id="reconfigure_tandoor",
            data_schema=probatio.Schema(
                {probatio.Required(CONF_URL, default=url_default): _URL_SELECTOR}
            ),
            errors=errors,
            description_placeholders={"username": entry.data.get(CONF_USERNAME, "")},
        )

    async def async_step_reconfigure_gateway(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Add, change or stop using the gateway. A blank token keeps the saved one."""
        entry = self._get_reconfigure_entry()
        saved_token = entry.data.get(CONF_GATEWAY_TOKEN)
        errors: dict[str, str] = {}
        if user_input is not None:
            url_text = (user_input.get(CONF_GATEWAY_URL) or "").strip()
            token = (user_input.get(CONF_GATEWAY_TOKEN) or "").strip()
            if not url_text and not token:
                data = {
                    key: value
                    for key, value in entry.data.items()
                    if key not in (CONF_GATEWAY_URL, CONF_GATEWAY_TOKEN)
                }
                return self.async_update_reload_and_abort(entry, data=data)
            if not token and not saved_token:
                errors["base"] = "token_needed"
            else:
                gateway = await _gateway_checked(
                    self.hass, url_text, token or saved_token or "", errors
                )
                if gateway is not None:
                    return self.async_update_reload_and_abort(entry, data_updates=gateway)

        url = (user_input or {}).get(
            CONF_GATEWAY_URL, entry.data.get(CONF_GATEWAY_URL, DEFAULT_GATEWAY_URL)
        )
        return self.async_show_form(
            step_id="reconfigure_gateway", data_schema=_gateway_schema(url), errors=errors
        )


async def _retailer_choices(hass: HomeAssistant, entry: ConfigEntry, saved: str) -> dict[str, str]:
    """The shops to offer, id to label; the saved one and fake if the gateway fails.

    The saved shop stays while the gateway has it switched on, even with no login yet, so that
    saving the other options doesn't move the basket to another shop.
    """
    try:
        health = await GatewayClient(
            async_get_clientsession(hass),
            entry.data[CONF_GATEWAY_URL],
            entry.data[CONF_GATEWAY_TOKEN],
        ).health()
    except GatewayError as err:
        LOGGER.debug("The gateway didn't list its shops for the options: %s", err)
        return {saved: saved} | {FAKE_RETAILER: "Fake shop"}
    status = health.retailers.get(saved)
    choices = listed_retailers(health, saved if status is not None and status.enabled else None)
    return choices or {saved: saved} | {FAKE_RETAILER: "Fake shop"}


def _groceries_schema(
    current: GroceriesOptions,
    retailers: Mapping[str, str],
    users: Mapping[str, str],
    skip_text: str | None = None,
) -> dict:
    """The basket options' fields, for an entry with a gateway.

    A saved shop the gateway has since switched off isn't offered; the first one listed is. A
    saved approver who is no longer a user (or is inactive) isn't suggested. The skip list is
    suggested as one pattern a line, or as ``skip_text`` when that is given (what was typed, when
    the form is shown again with an error).
    """
    approvers = [a.user_id for a in current.approvers if a.user_id in users]
    retailer = current.retailer if current.retailer in retailers else next(iter(retailers))
    skip = "\n".join(current.skip_foods) if skip_text is None else skip_text
    return {
        probatio.Required(CONF_MODE, default=current.mode): SelectSelector(
            SelectSelectorConfig(
                options=list(MODES), translation_key=CONF_MODE, mode=SelectSelectorMode.LIST
            )
        ),
        probatio.Required(CONF_RETAILER, default=retailer): SelectSelector(
            SelectSelectorConfig(
                options=[
                    SelectOptionDict(value=rid, label=label) for rid, label in retailers.items()
                ],
                mode=SelectSelectorMode.DROPDOWN,
            )
        ),
        probatio.Required(CONF_PACK_CHOICE, default=current.pack_choice.value): SelectSelector(
            SelectSelectorConfig(
                options=[choice.value for choice in PackChoice],
                translation_key=CONF_PACK_CHOICE,
                mode=SelectSelectorMode.LIST,
            )
        ),
        probatio.Optional(
            CONF_SKIP_FOODS, description={"suggested_value": skip}
        ): TextSelector(TextSelectorConfig(multiline=True)),
        probatio.Optional(
            CONF_AI_ENTITY, description={"suggested_value": current.ai_entity}
        ): EntitySelector(EntitySelectorConfig(domain=AI_TASK_DOMAIN)),
        probatio.Required(CONF_AI_TIMEOUT, default=current.ai_timeout): NumberSelector(
            NumberSelectorConfig(
                min=MIN_AI_TIMEOUT,
                max=MAX_AI_TIMEOUT,
                step=1,
                mode=NumberSelectorMode.BOX,
                unit_of_measurement="s",
            )
        ),
        probatio.Required(CONF_LIMIT, default=float(current.limit)): NumberSelector(
            NumberSelectorConfig(
                min=MIN_LIMIT,
                max=MAX_LIMIT,
                step=0.01,
                mode=NumberSelectorMode.BOX,
                unit_of_measurement="£",
            )
        ),
        probatio.Required(
            CONF_LOW_BASKET_THRESHOLD, default=float(current.low_basket_threshold)
        ): NumberSelector(
            NumberSelectorConfig(
                min=MIN_LOW_BASKET_THRESHOLD,
                max=MAX_LOW_BASKET_THRESHOLD,
                step=0.01,
                mode=NumberSelectorMode.BOX,
                unit_of_measurement="£",
            )
        ),
        probatio.Required(
            CONF_LOW_BASKET_CHARGE, default=float(current.low_basket_charge)
        ): NumberSelector(
            NumberSelectorConfig(
                min=MIN_LOW_BASKET_CHARGE,
                max=MAX_LOW_BASKET_CHARGE,
                step=0.01,
                mode=NumberSelectorMode.BOX,
                unit_of_measurement="£",
            )
        ),
        probatio.Required(CONF_APPROVAL_EXPIRY, default=current.approval_expiry): NumberSelector(
            NumberSelectorConfig(
                min=MIN_APPROVAL_EXPIRY,
                max=MAX_APPROVAL_EXPIRY,
                step=1,
                mode=NumberSelectorMode.BOX,
                unit_of_measurement="min",
            )
        ),
        probatio.Optional(
            CONF_APPROVERS, description={"suggested_value": approvers}
        ): SelectSelector(
            SelectSelectorConfig(
                options=[SelectOptionDict(value=uid, label=name) for uid, name in users.items()],
                multiple=True,
                mode=SelectSelectorMode.LIST,
            )
        ),
    }


class TandoorGroceriesOptionsFlow(OptionsFlowWithReload):
    """Options: poll interval, count unit, Pantry places and the basket's. Saving reloads."""

    def __init__(self) -> None:
        """Hold what the first form saved while the approvers' forms are open."""
        self._saved: dict[str, Any] = {}
        self._approvers: list[str] = []
        self._phones: list[str | None] = []
        """The phone chosen for each approver so far, in the order of ``_approvers``."""

    async def _users(self) -> dict[str, str]:
        """The Home Assistant users who can approve: active, and not a system user."""
        users = await self.hass.auth.async_get_users()
        return {
            user.id: user.name or user.id
            for user in users
            if user.is_active and not user.system_generated
        }

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show and save the options; every key is written, as saving replaces them all."""
        entry = self.config_entry
        if entry.state is not ConfigEntryState.LOADED:
            return self.async_abort(reason="not_loaded")
        pantry = entry.runtime_data.pantry.data
        places = {loc.id: loc.name for loc in pantry.locations} if pantry else {}
        units = sorted({unit.name for unit in pantry.units}, key=str.casefold) if pantry else []

        groceries = GroceriesOptions.from_options(entry.options)
        has_gateway = bool(entry.data.get(CONF_GATEWAY_TOKEN))

        errors: dict[str, str] = {}
        skip_text: str | None = None
        if user_input is not None:
            count_unit = " ".join(str(user_input.get(CONF_COUNT_UNIT) or "").split())
            skip_foods = list(groceries.skip_foods)  # as saved, when the form has no such field
            if not count_unit:
                errors[CONF_COUNT_UNIT] = "count_unit_empty"
            if has_gateway:
                # An empty field is an empty list (skipping off), not "left as it was".
                skip_text = str(user_input.get(CONF_SKIP_FOODS) or "")
                try:
                    skip_foods = parse_skip_foods(skip_text)
                except SkipFoodsError as err:
                    errors[CONF_SKIP_FOODS] = err.key
            if not errors:
                default = user_input.get(CONF_DEFAULT_LOCATION)
                chosen: list[str] = []
                if has_gateway:
                    chosen = list(dict.fromkeys(user_input.get(CONF_APPROVERS) or ()))
                    chosen = chosen[:MAX_APPROVERS]
                    # The approvers are chosen here and given their phones on the next form.
                    groceries = GroceriesOptions.from_options(
                        {
                            **user_input,
                            CONF_APPROVERS: [{CONF_USER: uid} for uid in chosen],
                            CONF_SKIP_FOODS: skip_foods,
                        }
                    )
                saved = {
                    CONF_SCAN_INTERVAL: int(user_input[CONF_SCAN_INTERVAL]),
                    CONF_COUNT_UNIT: count_unit,
                    CONF_DEFAULT_LOCATION: int(default) if default else None,
                    CONF_COUNTED_LOCATIONS: sorted(
                        int(place) for place in user_input.get(CONF_COUNTED_LOCATIONS) or ()
                    ),
                    **groceries.as_options(),
                }
                if chosen:
                    self._saved, self._approvers, self._phones = saved, chosen, []
                    return await self.async_step_approver()
                return self.async_create_entry(data=saved)

        current = PantryOptions.from_options(entry.options)
        interval = entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
        if current.count_unit not in units:
            units.append(current.count_unit)
        place_options = [
            SelectOptionDict(value=str(place_id), label=name) for place_id, name in places.items()
        ]
        # Places deleted in Tandoor since they were chosen are left out of the suggestions.
        default = current.default_location if current.default_location in places else None
        counted = [str(place) for place in sorted(current.counted_locations) if place in places]
        basket = (
            _groceries_schema(
                groceries,
                await _retailer_choices(self.hass, entry, groceries.retailer),
                await self._users(),
                skip_text if errors else None,
            )
            if has_gateway
            else {}
        )
        return self.async_show_form(
            step_id="init",
            data_schema=probatio.Schema(
                {
                    probatio.Required(CONF_SCAN_INTERVAL, default=interval): NumberSelector(
                        NumberSelectorConfig(
                            min=MIN_SCAN_INTERVAL,
                            max=MAX_SCAN_INTERVAL,
                            step=1,
                            mode=NumberSelectorMode.BOX,
                            unit_of_measurement="s",
                        )
                    ),
                    probatio.Required(
                        CONF_COUNT_UNIT, default=current.count_unit
                    ): SelectSelector(
                        SelectSelectorConfig(
                            options=units,
                            custom_value=True,
                            mode=SelectSelectorMode.DROPDOWN,
                            sort=False,
                        )
                    ),
                    probatio.Optional(
                        CONF_DEFAULT_LOCATION,
                        description={"suggested_value": str(default) if default else None},
                    ): SelectSelector(
                        SelectSelectorConfig(
                            options=place_options, mode=SelectSelectorMode.DROPDOWN
                        )
                    ),
                    probatio.Optional(
                        CONF_COUNTED_LOCATIONS, description={"suggested_value": counted}
                    ): SelectSelector(
                        SelectSelectorConfig(
                            options=place_options,
                            multiple=True,
                            mode=SelectSelectorMode.LIST,
                        )
                    ),
                    **basket,
                }
            ),
            errors=errors,
        )

    async def _approver_name(self, user_id: str) -> str:
        """What to call an approver: their Home Assistant user's name, else their person's."""
        user = await self.hass.auth.async_get_user(user_id)
        return (user.name if user else None) or person_name(self.hass, user_id) or user_id

    async def async_step_approver(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the phone of the next approver; it may stay empty. The last one saves."""
        position = len(self._phones)
        if user_input is not None:
            self._phones.append(notify_name(user_input.get(CONF_NOTIFY)))
            position += 1
            if position >= len(self._approvers):
                approvers = [
                    {CONF_USER: user_id, CONF_NOTIFY: notify}
                    for user_id, notify in zip(self._approvers, self._phones, strict=True)
                ]
                return self.async_create_entry(data={**self._saved, CONF_APPROVERS: approvers})

        user_id = self._approvers[position]
        saved = {
            approver.user_id: approver.notify
            for approver in GroceriesOptions.from_options(self.config_entry.options).approvers
        }
        choices = phone_choices(self.hass, user_id, saved.get(user_id))
        return self.async_show_form(
            step_id="approver",
            data_schema=probatio.Schema(
                {
                    probatio.Optional(
                        CONF_NOTIFY, description={"suggested_value": choices.suggested}
                    ): SelectSelector(
                        SelectSelectorConfig(
                            options=[
                                SelectOptionDict(value=phone.service, label=phone.label)
                                for phone in choices.phones
                            ],
                            mode=SelectSelectorMode.DROPDOWN,
                        )
                    )
                }
            ),
            description_placeholders={"name": await self._approver_name(user_id)},
            last_step=position == len(self._approvers) - 1,
        )
