"""Sending changes to Tandoor: edits from the to-do list under the conflict rules (PLAN.md 3.5),
and the actions "We have it" and "Need it again" (3.6).

shopping/edits.py decides *what* to send for a to-do edit; this module sends it, one change at a
time:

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

The actions follow the same rules, under the same lock:

- ``async_have_it`` ("We have it"): the on-hand guard (rule 3), then the food's open entries
  shown on the list are deleted, then the food is set on hand in Tandoor for the household
  (``food/batch_update``), then the on-hand store (onhand.py) records it; the list is read again.
  Then those listening (``async_on_have_it``: the basket, basket/runner.py) are told, so the
  basket leaves the food out; a listener's failure is logged, as Tandoor has taken the change.
- ``async_set_on_hand``: the on-hand guard, then on hand set or cleared for the food (with
  ``on_hand`` false, this is "Need it again"), then the store follows.
- ``async_book_in`` (PLAN.md 3.8): one Pantry entry, created with POST, the only Pantry write
  Home Assistant ever makes (no PATCH, no DELETE). The place must be one of our household's,
  read fresh so its exact current name is sent; a food given by id is read for its exact
  current name too (Tandoor renames whatever is sent under another name). A food given by
  name must exist in Tandoor (by name or plural): an unknown name is refused rather than made,
  so a typo can't add a new food (answer 28). With a note, the
  food's Pantry entries (empty ones too) are read first, and an entry with the same note means
  it was booked already: nothing is created, so running it twice is safe. The Pantry is read
  again afterwards. It doesn't touch the shopping list, so the on-hand guard doesn't apply.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import date

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    HomeAssistantError,
    ServiceValidationError,
)

from .const import DOMAIN, LOGGER
from .coordinator import TandoorConfigEntry
from .issues import set_add_onhand, set_token_read_only
from .options import PantryOptions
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
from .shopping.items import FoodItem, item_uid
from .tandoor.api import (
    TandoorAuthError,
    TandoorClient,
    TandoorError,
    TandoorNotFoundError,
    TandoorWriteDenied,
)
from .tandoor.models import Food, Location, Unit

CHANGED_IN_TANDOOR = "changed_in_tandoor"
ADD_ONHAND_ON = "add_onhand_on"
TOKEN_READ_ONLY = "token_read_only"
WRITE_FAILED = "write_failed"
AUTH_FAILED = "auth_failed"
NOT_AN_OPEN_ITEM = "not_an_open_item"
FOOD_NOT_FOUND = "food_not_found"
NO_LOCATION = "no_location"
NOT_OUR_LOCATION = "not_our_location"
UNKNOWN_UNIT = "unknown_unit"

# An open item's id (shopping/items.py): "food-12". Ticked ones end in "-done".
_OPEN_ITEM_RE = re.compile(r"^food-(\d+)$")


class _Stale(Exception):
    """An entry in the snapshot changed in Tandoor, or is gone."""


@dataclass(frozen=True, slots=True)
class Booking:
    """What ``book_in`` did: ``created`` False means an entry with the note was there already."""

    created: bool
    entry_id: int


def delivery_note(retailer: str, order_id: str, food_id: int) -> str:
    """The note a delivered line is booked in with, so booking it twice creates nothing.

    ``ha-delivery <retailer> <order id> food <food id>``, for example
    ``ha-delivery sainsburys 1234567 food 12`` (PLAN.md 3.8).
    """
    return f"ha-delivery {retailer} {order_id} food {int(food_id)}"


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
        self._have_it_listeners: list[Callable[[int], Awaitable[None]]] = []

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

    # -- on hand ------------------------------------------------------------------------------

    def async_on_have_it(self, listener: Callable[[int], Awaitable[None]]) -> Callable[[], None]:
        """Await ``listener(food_id)`` after each "We have it"; return a function that stops it."""
        self._have_it_listeners.append(listener)

        def remove() -> None:
            self._have_it_listeners.remove(listener)

        return remove

    async def async_have_it(
        self, *, item_id: str | None = None, food_id: int | None = None
    ) -> Food:
        """"We have it": delete the food's open entries, set it on hand, and remember that.

        ``item_id`` is an open item on the list ("food-12"); ``food_id`` a food, whose open
        item, if the list shows one, goes too. Returns the food.
        """
        async with self._lock:
            item: FoodItem | None = None
            if item_id is not None:
                if not (match := _OPEN_ITEM_RE.match(item_id)):
                    raise ServiceValidationError(
                        translation_domain=DOMAIN,
                        translation_key=NOT_AN_OPEN_ITEM,
                        translation_placeholders={"item": item_id},
                    )
                item = self._item(item_id)
                food_id = int(match.group(1))
            elif food_id is not None:
                uid = item_uid(food_id, False)
                item = next((shown for shown in self._shown() if shown.uid == uid), None)
            if food_id is None:
                raise ValueError("have_it needs an item or a food")
            plan = plan_delete([item]) if item is not None else None

            async with self._sending("have it", full_read=True):
                food = item.food if item is not None else await self._food(food_id)
                await self._check_add_onhand_off()
                if plan is not None:
                    await self._send(plan.operations)
                await self._client.set_food_on_hand([food.id], True)
                self._wrote()
                await self._entry.runtime_data.onhand.async_mark(food.id, food.name)
            for listener in list(self._have_it_listeners):
                try:
                    await listener(food.id)
                except Exception:  # noqa: BLE001  (Tandoor took it: a listener mustn't undo that)
                    LOGGER.exception("The basket couldn't leave out %s, which you have", food.name)
            return food

    async def async_set_on_hand(
        self, *, on_hand: bool, food_id: int | None = None, food_name: str | None = None
    ) -> Food:
        """Set or clear the food's on hand in Tandoor, and add it to or take it from the store.

        The food is given by id, or by its name or plural (ignoring case). Returns the food.
        """
        async with self._lock:
            async with self._sending("on hand", full_read=False):
                food = await self._food(food_id, food_name)
                await self._check_add_onhand_off()
                await self._client.set_food_on_hand([food.id], on_hand)
                self._wrote()
                store = self._entry.runtime_data.onhand
                if on_hand:
                    await store.async_mark(food.id, food.name)
                else:
                    await store.async_unmark(food.id)
            return food

    # -- the Pantry ---------------------------------------------------------------------------

    async def async_book_in(
        self,
        *,
        food_id: int | None = None,
        food_name: str | None = None,
        amount: float,
        unit: str | None = None,
        location: str | None = None,
        expires: date | None = None,
        note: str | None = None,
    ) -> Booking:
        """Book something into the Pantry: one new entry, unless one with ``note`` is there.

        The food is given by id, or by name (found by name or plural; refused if Tandoor has none).
        ``unit`` defaults to the count unit and must be one of Tandoor's units (or the count unit).
        ``location`` is a place id or name of our household, by default the options' place.
        """
        async with self._lock:
            try:
                async with self._sending("Pantry booking", full_read=False):
                    place = await self._our_place(location)
                    unit_name = await self._unit_name(unit)
                    food = await self._food(food_id, food_name)
                    if note:
                        for existing in await self._client.get_inventory_entries(
                            food.id, include_empty=True
                        ):
                            if existing.note == note:
                                LOGGER.debug("Already booked in as entry %s", existing.id)
                                return Booking(created=False, entry_id=existing.id)
                    created = await self._client.create_inventory_entry(
                        location=place,
                        food_id=food.id,
                        food_name=food.name,
                        unit_name=unit_name,
                        amount=amount,
                        expires=expires,
                        note=note,
                    )
                    self._wrote()
                    return Booking(created=True, entry_id=created.id)
            finally:
                await self._entry.runtime_data.pantry.async_full_refresh()

    async def _our_place(self, wanted: str | None) -> Location:
        """The Pantry place ``wanted`` (an id or a name) of our household, as Tandoor has it now."""
        if wanted is None:
            default = PantryOptions.from_options(self._entry.options).default_location
            if default is None:
                raise ServiceValidationError(translation_domain=DOMAIN, translation_key=NO_LOCATION)
            wanted = str(default)
        key = " ".join(wanted.split())
        household = self._entry.runtime_data.pantry.household_id
        for place in await self._client.get_inventory_locations():
            if household is None or place.household_id != household:
                continue
            if (key.isdigit() and place.id == int(key)) or place.name.casefold() == key.casefold():
                return place
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key=NOT_OUR_LOCATION,
            translation_placeholders={"location": wanted},
        )

    async def _unit_name(self, wanted: str | None) -> str:
        """Tandoor's own name for the unit ``wanted`` (by name or plural), by default the count unit.

        Only units Tandoor has are taken, so a typing slip doesn't make a new unit; the count unit
        is taken either way, as it was chosen in the options.
        """
        count_unit = PantryOptions.from_options(self._entry.options).count_unit
        name = " ".join((wanted or "").split()) or count_unit
        pantry = self._entry.runtime_data.pantry.data
        known = _find_unit(pantry.units if pantry else (), name)
        if known is None:  # the units are read hourly: one made since may be missing
            known = _find_unit(await self._client.get_units(), name)
        if known is not None:
            return known.name
        if name.casefold() == count_unit.casefold():
            return count_unit
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key=UNKNOWN_UNIT,
            translation_placeholders={"unit": name},
        )

    async def async_food(self, food_id: int | None, name: str | None = None) -> Food:
        """The food with this id, or this name or plural, as Tandoor has it; refused if none."""
        return await self._food(food_id, name)

    async def _food(self, food_id: int | None, name: str | None = None) -> Food:
        """The food with this id, or this name or plural; "not found" is shown to the user."""
        try:
            if food_id is not None:
                return await self._client.get_food(food_id)
            found = await self._client.find_food(name or "")
        except TandoorNotFoundError:
            found = None
        if found is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key=FOOD_NOT_FOUND,
                translation_placeholders={"food": str(food_id if food_id is not None else name)},
            )
        return found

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
        async with self._sending(plan.change, full_read=True):
            if plan.rereads:
                await self._check_unchanged(items)
            await self._check_add_onhand_off()
            await self._send(plan.operations)
            self._wrote()

    @asynccontextmanager
    async def _sending(self, change: str, *, full_read: bool) -> AsyncIterator[None]:
        """Turn Tandoor's answers into what Home Assistant shows, and read the list again after.

        With ``full_read`` the whole shopping list is read again afterwards, whatever happened.
        """
        try:
            yield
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
            LOGGER.warning("Tandoor didn't take the %s: %s", change, err)
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key=WRITE_FAILED,
                translation_placeholders={"error": str(err)},
            ) from err
        finally:
            if full_read:
                await self._entry.runtime_data.shopping.async_full_refresh()

    def _wrote(self) -> None:
        """A write went through, so the token can write after all."""
        set_token_read_only(self._hass, self._entry, False)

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


def _find_unit(units: Sequence[Unit], name: str) -> Unit | None:
    wanted = name.casefold()
    for unit in units:
        if wanted in {unit.name.casefold(), (unit.plural_name or "").casefold()}:
            return unit
    return None


def _planned(make_plan: Callable[[], EditPlan]) -> EditPlan:
    """Run the planning; a refusal becomes an error Home Assistant shows."""
    try:
        return make_plan()
    except EditRefused as err:
        raise ServiceValidationError(translation_domain=DOMAIN, translation_key=err.key) from err
