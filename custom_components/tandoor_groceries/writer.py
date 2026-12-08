"""Sending edits from the to-do list to Tandoor, under the conflict rules (PLAN.md 3.5).

shopping/edits.py decides *what* to send; this module sends it, one edit at a time:

1. **Only items shown.** The item must be among the to-do list's current items, otherwise the
   edit is refused with "Changed in Tandoor, look again". Only the entries in the item's
   snapshot (the entries it showed, with their ``updated_at``) are acted on.
2. **Renames and amount changes re-read first.** Each snapshot entry is read again. If one is
   gone or its ``updated_at`` moved, the edit is refused with "Changed in Tandoor, look again".
   Ticks, unticks and deletes skip this: doing them twice changes nothing.
3. **The on-hand guard.** The token user's preferences are read before the edit is sent. With
   ``shopping_add_onhand`` on, the edit is refused and the notice ``add_onhand_on`` raised.
4. **No queue.** The operations go to Tandoor at once, in order. Afterwards the whole list is
   always read again, whatever happened, so the list shows what Tandoor holds.
5. **A 403 on a write.** A read-only token and a revoked one get the same 403. The token user's
   space is read again: if that is refused too, Home Assistant asks for a new token (reauth);
   otherwise the token can only read, and the notice ``token_read_only`` is raised.

Edits run one after another (a lock), so a second edit plans from what the first left.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    HomeAssistantError,
    ServiceValidationError,
)

from .const import DOMAIN, LOGGER
from .coordinator import TandoorConfigEntry
from .issues import set_add_onhand, set_token_read_only
from .shopping.edits import (
    Bulk,
    Create,
    Delete,
    EditPlan,
    EditRefused,
    Operation,
    Patch,
    plan_add,
    plan_delete,
    plan_update,
)
from .shopping.items import FoodItem
from .tandoor.api import (
    TandoorAuthError,
    TandoorClient,
    TandoorError,
    TandoorNotFoundError,
    TandoorWriteDenied,
)

CHANGED_IN_TANDOOR = "changed_in_tandoor"
ADD_ONHAND_ON = "add_onhand_on"
TOKEN_READ_ONLY = "token_read_only"
WRITE_FAILED = "write_failed"
AUTH_FAILED = "auth_failed"


class _Stale(Exception):
    """An entry in the snapshot changed in Tandoor, or is gone."""


class ShoppingWriter:
    """Sends the to-do list's edits to Tandoor for one config entry."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: TandoorConfigEntry,
        shown: Callable[[], Sequence[FoodItem]],
    ) -> None:
        """Write for ``entry``; ``shown`` returns the items the to-do list shows right now."""
        self._hass = hass
        self._entry = entry
        self._shown = shown
        self._lock = asyncio.Lock()

    @property
    def _client(self) -> TandoorClient:
        return self._entry.runtime_data.client

    # -- the three kinds of edit --------------------------------------------------------------

    async def async_add(self, text: str) -> None:
        """Add a typed item ("2 milk", "500 g flour")."""
        async with self._lock:
            pantry = self._entry.runtime_data.pantry.data
            plan = _planned(lambda: plan_add(text, pantry.unit_names if pantry else ()))
            await self._run(plan, ())

    async def async_update(self, uid: str, summary: str | None, completed: bool) -> None:
        """Tick, untick, rename or change the amount of the item ``uid``."""
        async with self._lock:
            item = self._item(uid)
            plan = _planned(lambda: plan_update(item, summary, completed))
            await self._run(plan, (item,))

    async def async_delete(self, uids: Sequence[str]) -> None:
        """Delete the entries behind these items."""
        async with self._lock:
            items = [self._item(uid) for uid in uids]
            await self._run(plan_delete(items), items)

    # -- running a plan -----------------------------------------------------------------------

    def _item(self, uid: str) -> FoodItem:
        for item in self._shown():
            if item.uid == uid:
                return item
        # Shown when the edit was asked for, but a read since then changed it (rule 1).
        raise ServiceValidationError(translation_domain=DOMAIN, translation_key=CHANGED_IN_TANDOOR)

    async def _run(self, plan: EditPlan, items: Sequence[FoodItem]) -> None:
        if not plan.operations:
            LOGGER.debug("Nothing to send to Tandoor for this %s", plan.change)
            return
        LOGGER.debug("Sending %s to Tandoor: %s", plan.change, plan.operations)
        try:
            if plan.rereads:
                await self._check_unchanged(items)
            await self._check_add_onhand_off()
            await self._send(plan.operations)
        except _Stale as err:
            # A conflict, not a fault: like the refusals, it isn't logged as an error.
            LOGGER.debug("Not sent: %s", err)
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key=CHANGED_IN_TANDOOR
            ) from err
        except TandoorNotFoundError as err:
            # An entry went between the re-read and the write.
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key=CHANGED_IN_TANDOOR
            ) from err
        except TandoorWriteDenied as err:
            await self._write_denied(err)
        except TandoorAuthError as err:
            self._token_refused(err)
        except TandoorError as err:
            LOGGER.warning("Tandoor didn't take the %s: %s", plan.change, err)
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key=WRITE_FAILED,
                translation_placeholders={"error": str(err)},
            ) from err
        else:
            # A write went through, so the token can write after all.
            set_token_read_only(self._hass, self._entry, False)
        finally:
            await self._entry.runtime_data.shopping.async_full_refresh()

    async def _check_unchanged(self, items: Sequence[FoodItem]) -> None:
        """Rule 2: each entry shown is still there, with the same ``updated_at``."""
        for item in items:
            for entry_id, updated_at in item.snapshot:
                try:
                    now = await self._client.get_shopping_entry(entry_id)
                except TandoorNotFoundError as err:
                    raise _Stale(f"entry {entry_id} is gone") from err
                if now.updated_at != updated_at:
                    raise _Stale(f"entry {entry_id} changed at {now.updated_at}")

    async def _check_add_onhand_off(self) -> None:
        """Rule 3: refuse while Tandoor's "add to on hand when ticked" is on."""
        preference = await self._client.get_user_preference()
        set_add_onhand(self._hass, self._entry, preference.shopping_add_onhand)
        if preference.shopping_add_onhand:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key=ADD_ONHAND_ON)

    async def _send(self, operations: Sequence[Operation]) -> None:
        client = self._client
        for op in operations:
            match op:
                case Create():
                    await client.create_shopping_entry(op.food_name, op.amount, op.unit_name)
                case Patch():
                    await client.patch_shopping_entry(
                        op.entry_id, checked=op.checked, amount=op.amount, food_name=op.food_name
                    )
                case Bulk():
                    await client.bulk_check(op.entry_ids, op.checked)
                case Delete():
                    await client.delete_shopping_entry(op.entry_id)

    async def _write_denied(self, err: TandoorWriteDenied) -> None:
        """Rule 5: a refused token (reauth) or a token that can only read (a notice)."""
        try:
            await self._client.get_user_space()
        except TandoorAuthError:
            self._token_refused(err)
        except TandoorError as read_err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key=WRITE_FAILED,
                translation_placeholders={"error": str(read_err)},
            ) from err
        LOGGER.warning("Tandoor refused a write but still answers reads: the token can only read")
        set_token_read_only(self._hass, self._entry, True)
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key=TOKEN_READ_ONLY
        ) from err

    def _token_refused(self, err: TandoorError) -> None:
        self._entry.async_start_reauth(self._hass)
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN, translation_key=AUTH_FAILED
        ) from err


def _planned(make_plan: Callable[[], EditPlan]) -> EditPlan:
    """Run the planning; a refusal becomes an error Home Assistant shows."""
    try:
        return make_plan()
    except EditRefused as err:
        raise ServiceValidationError(translation_domain=DOMAIN, translation_key=err.key) from err
