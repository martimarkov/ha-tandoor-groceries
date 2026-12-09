"""Async client for Tandoor 2.7.9's REST API: reads (milestone A1), shopping-list writes (A3),
and Pantry entries and on hand (A4).

Every call sends ``Authorization: Bearer <token>``. Lists are read in full: the client asks for
200 per page (Tandoor's maximum) and follows ``next`` until it is null.

Writes touch shopping-list entries only, and follow what Tandoor 2.7.9 does with them
(cookbook/serializer.py, ShoppingListEntrySerializer):

- a food is always sent by name, never by id: ``{"food": {"name": ...}}`` finds the food
  case-insensitively (also by its plural) or creates it, while a food id together with a name
  would rename that food in every recipe;
- a unit is sent by name too, and only names of units Tandoor already has (it would create others);
- every PATCH carries ``checked``: without it, or with false, Tandoor clears ``completed_at``, and
  when the user's ``shopping_add_onhand`` is on it also clears the food's "on hand".

Pantry entries are only ever created (``POST /api/inventory-entry/``), never changed or deleted.
Tandoor's InventoryEntrySerializer writes its nested objects through (drf-writable-nested):

- the place is sent as ``{"id", "name"}`` with its exact current name: without the id Tandoor
  always creates a new place, and with a different name it renames the place;
- the food likewise as ``{"id", "name"}`` with its exact current name (a different name would
  rename it), or as ``{"name"}`` alone when it has no id yet, which finds the food by name or
  plural, ignoring case, or creates it;
- the unit as ``{"name"}``, which finds it by name or plural, ignoring case, or creates it.

A food's on hand is set or cleared only with ``PUT /api/food/batch_update/``, which does it for
every member of the token user's household.

Errors:
- ``TandoorAuthError``: 401, or 403 on a read. Tandoor 2.7.9 answers a wrong or revoked token
  with 403.
- ``TandoorWriteDenied``: 403 on a write. A read-only token gets the same 403 as a revoked one,
  so this does not mean "new token needed" by itself (writer.py tells the two apart).
- ``TandoorNotFoundError``: 404, such as an entry deleted in Tandoor meanwhile.
- ``TandoorValidationError``: 400; Tandoor's reply, shortened, is in the message.
- ``TandoorConnectionError``: Tandoor can't be reached, or it took too long.
- ``TandoorError``: anything else (other HTTP errors, a reply that isn't the expected JSON).
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import date, datetime
from typing import Any

import aiohttp
from yarl import URL

from ..const import PAGE_SIZE, REQUEST_TIMEOUT
from .models import (
    AccessToken,
    ConnectorConfig,
    Food,
    Location,
    PantryEntry,
    ShoppingEntries,
    ShoppingEntry,
    Unit,
    UserPreference,
    UserSpace,
)

_LOGGER = logging.getLogger(__name__)

# A safety stop: 1000 shopping entries are 5 pages; nothing we read should need 100.
MAX_PAGES = 100

# Foods read when looking one up by name: an exact match is always on the first page (see
# find_food), so only that page is read.
FOOD_SEARCH_PAGE_SIZE = 50


class TandoorError(Exception):
    """Tandoor answered with something we can't use."""


class TandoorAuthError(TandoorError):
    """Tandoor refused the token (401 or 403)."""


class TandoorConnectionError(TandoorError):
    """Tandoor couldn't be reached, or didn't answer in time."""


class TandoorNotFoundError(TandoorError):
    """Tandoor has nothing at that address (404): for an entry, it was deleted or never there."""


class TandoorWriteDenied(TandoorError):
    """Tandoor refused a write (403).

    Not a TandoorAuthError: a token whose scope lacks ``write`` gets exactly this answer while
    its reads still work, so it must not start reauth on its own.
    """


class TandoorValidationError(TandoorError):
    """Tandoor refused what was sent (400); ``detail`` is its reply, shortened."""

    def __init__(self, message: str, detail: str) -> None:
        """Keep Tandoor's reply for the error message."""
        super().__init__(message)
        self.detail = detail


# Tandoor's 400 replies list the fields it refused; this much is plenty for a message.
_DETAIL_LENGTH = 200


class TandoorClient:
    """Reads Tandoor's shopping list, Pantry, units and settings; writes shopping-list entries."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        base_url: str,
        token: str,
        *,
        timeout: float = REQUEST_TIMEOUT,
    ) -> None:
        """Use ``session`` (Home Assistant's shared one) for ``base_url`` with ``token``."""
        self._session = session
        self._base = URL(base_url.rstrip("/") + "/")
        self._headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
        self._timeout = aiohttp.ClientTimeout(total=timeout)

    @property
    def base_url(self) -> str:
        """The Tandoor address, without a trailing slash."""
        return str(self._base).rstrip("/")

    # -- reads ------------------------------------------------------------------------------

    async def get_shopping_entries(
        self, updated_after: datetime | None = None
    ) -> ShoppingEntries:
        """Read every page of the shopping list.

        Tandoor returns unticked entries plus entries ticked within the user's
        ``shopping_recent_days`` (at most 14), and at most 1000 of them. With ``updated_after``
        it returns only entries changed since then; that misses deletions, so a full read
        (without it) is still needed from time to time.
        """
        params: dict[str, str | int] = {}
        if updated_after is not None:
            params["updated_after"] = updated_after.isoformat()
        results, timestamp, count = await self._get_all("api/shopping-list-entry/", params)
        return ShoppingEntries(
            entries=tuple(ShoppingEntry.from_api(item) for item in results),
            timestamp=timestamp,
            count=count,
        )

    async def get_shopping_entry(self, entry_id: int) -> ShoppingEntry:
        """Read one shopping entry; TandoorNotFoundError if it is gone.

        Unlike the list, this finds ticked entries of any age.
        """
        data = await self._request("GET", self._entry_url(entry_id))
        return ShoppingEntry.from_api(_expect_dict(data))

    async def get_shopping_count(self) -> int:
        """Return how many entries a full read would return, from one entry's worth of reply.

        Tandoor counts unticked entries plus those ticked within the recent-days window, at most
        1000, the same entries a full read returns.
        """
        url = self._url("api/shopping-list-entry/").with_query({"page_size": 1})
        page = _expect_dict(await self._request("GET", url))
        try:
            return int(page["count"])
        except (KeyError, TypeError, ValueError) as err:
            raise TandoorError("Tandoor's shopping-list reply has no count") from err

    async def get_user_preference(self) -> UserPreference:
        """Read the token user's preferences, including ``shopping_add_onhand``."""
        data = await self._get_json(self._url("api/user-preference/"))
        # Pagination is off for this endpoint: a list holding the token user's preference only.
        if isinstance(data, dict) and "results" in data:
            data = data["results"]
        if isinstance(data, list):
            if not data:
                raise TandoorError("Tandoor returned no user preference")
            data = data[0]
        return UserPreference.from_api(_expect_dict(data))

    async def get_user_space(self) -> UserSpace:
        """Read the token user's active space: who they are, their household, their groups.

        Uses ``/api/user-space/all_personal/``: plain ``/api/user-space/`` lists every member
        of the space when the token user is a space admin.
        """
        data = await self._get_json(self._url("api/user-space/all_personal/"))
        if not isinstance(data, list):
            raise TandoorError("Tandoor's user-space reply is not a list")
        spaces = [UserSpace.from_api(_expect_dict(item)) for item in data]
        active = [space for space in spaces if space.active] or spaces
        if not active:
            raise TandoorError("The Tandoor user belongs to no space")
        return active[0]

    async def get_inventory_entries(
        self, food_id: int | None = None, *, include_empty: bool = False
    ) -> list[PantryEntry]:
        """Read Pantry entries, optionally for one food.

        Tandoor leaves out entries with amount 0 unless ``include_empty`` is set.
        """
        params: dict[str, str | int] = {}
        if food_id is not None:
            params["food_id"] = food_id
        if include_empty:
            params["empty"] = 1  # Tandoor checks only that the parameter is there
        results, _, _ = await self._get_all("api/inventory-entry/", params)
        return [PantryEntry.from_api(item) for item in results]

    async def get_inventory_locations(self) -> list[Location]:
        """Read the Pantry places of every household in the space."""
        results, _, _ = await self._get_all("api/inventory-location/")
        return [Location.from_api(item) for item in results]

    async def get_units(self) -> list[Unit]:
        """Read every unit in the space."""
        results, _, _ = await self._get_all("api/unit/")
        return [Unit.from_api(item) for item in results]

    async def get_access_tokens(self) -> list[AccessToken]:
        """Read the token user's API tokens: expiry and scope, and only the last 4 characters.

        Tandoor lists this endpoint without paging.
        """
        data = await self._get_json(self._url("api/access-token/"))
        if isinstance(data, dict) and "results" in data:
            data = data["results"]
        if not isinstance(data, list):
            raise TandoorError("Tandoor's access-token reply is not a list")
        return [AccessToken.from_api(_expect_dict(item)) for item in data]

    async def get_connector_configs(self) -> list[ConnectorConfig]:
        """Read Tandoor's connectors.

        Only space admins may: anyone else gets 403, which here says nothing about the token.
        """
        results, _, _ = await self._get_all("api/connector-config/")
        return [ConnectorConfig.from_api(item) for item in results]

    async def get_food(self, food_id: int) -> Food:
        """Read one food: its exact current name, plural and on hand. TandoorNotFoundError if gone."""
        data = await self._request("GET", self._url(f"api/food/{int(food_id)}/"))
        return Food.from_api(_expect_dict(data))

    async def find_food(self, name: str) -> Food | None:
        """Return the food called ``name``, or with that plural, ignoring case; None if none is.

        Tandoor's food search (``?query=``) either keeps the foods whose name contains the text,
        those starting with it first, or (with fuzzy search on in the user's settings) returns
        every food, most alike first. Either way an exact name is on the first page, which is
        the only page read. A plural that isn't part of the name (``mice`` for ``mouse``) is found
        only with fuzzy search on; Tandoor itself still matches it when the name is sent.
        """
        wanted = _name_key(name)
        if not wanted:
            return None
        url = self._url("api/food/").with_query(
            {"query": " ".join(name.split()), "page_size": FOOD_SEARCH_PAGE_SIZE}
        )
        page = _expect_dict(await self._get_json(url))
        results = page.get("results")
        if not isinstance(results, list):
            raise TandoorError("Tandoor's reply from api/food/ is not a page of results")
        for item in results:
            food = Food.from_api(_expect_dict(item))
            if wanted in {_name_key(food.name), _name_key(food.plural_name or "")}:
                return food
        return None

    # -- shopping-list writes ---------------------------------------------------------------

    async def create_shopping_entry(
        self, food_name: str, amount: float, unit_name: str | None = None
    ) -> ShoppingEntry:
        """Add an unticked entry. Tandoor finds the food and unit by name, or creates them.

        Send only the names of units Tandoor already has. The new entry belongs to no recipe.
        """
        body = {
            "food": {"name": food_name},
            "unit": {"name": unit_name} if unit_name else None,
            "amount": amount,
            "checked": False,
        }
        data = await self._request("POST", self._url("api/shopping-list-entry/"), json=body)
        return ShoppingEntry.from_api(_expect_dict(data))

    async def patch_shopping_entry(
        self,
        entry_id: int,
        *,
        checked: bool,
        amount: float | None = None,
        food_name: str | None = None,
    ) -> ShoppingEntry:
        """Change an entry's amount or move it to another food (found or created by name).

        ``checked`` is required and must be the entry's current value: Tandoor treats a missing
        or false ``checked`` as "unticked" and clears ``completed_at``, and on hand too when the
        user's ``shopping_add_onhand`` is on. The food is sent by name only, never by id.
        """
        body: dict[str, Any] = {"checked": checked}
        if amount is not None:
            body["amount"] = amount
        if food_name is not None:
            body["food"] = {"name": food_name}
        data = await self._request("PATCH", self._entry_url(entry_id), json=body)
        return ShoppingEntry.from_api(_expect_dict(data))

    async def bulk_check(self, entry_ids: Sequence[int], checked: bool) -> datetime | None:
        """Tick (``checked`` True) or untick entries; return Tandoor's time of the change.

        Tandoor sets ``updated_at`` and ``completed_at`` and quietly skips ids that aren't the
        user's or their household's.
        """
        body = {"ids": list(entry_ids), "checked": checked}
        data = _expect_dict(
            await self._request("POST", self._url("api/shopping-list-entry/bulk/"), json=body)
        )
        return _parse_timestamp(data.get("timestamp"))

    async def delete_shopping_entry(self, entry_id: int) -> bool:
        """Delete an entry. Return False if it was already gone (a 404 counts as done)."""
        try:
            await self._request("DELETE", self._entry_url(entry_id))
        except TandoorNotFoundError:
            _LOGGER.debug("Shopping entry %s was already gone", entry_id)
            return False
        return True

    # -- the Pantry and on hand ---------------------------------------------------------------

    async def create_inventory_entry(
        self,
        *,
        location: Location,
        food_id: int | None,
        food_name: str,
        unit_name: str,
        amount: float,
        expires: date | None = None,
        note: str | None = None,
    ) -> PantryEntry:
        """Add a Pantry entry. Tandoor logs it as an "add". The only Pantry write there is.

        ``location`` must carry the place's exact current name, and with ``food_id``,
        ``food_name`` must be that food's exact current name (from ``get_food`` or
        ``find_food``): Tandoor writes both names through, so any other name renames them.
        Without ``food_id`` the food is found by name or plural, or created. The unit is found
        by name, or created.
        """
        food: dict[str, Any] = {"name": food_name}
        if food_id is not None:
            food = {"id": int(food_id), "name": food_name}
        body = {
            "inventory_location": {"id": location.id, "name": location.name},
            "food": food,
            "unit": {"name": unit_name},
            "amount": amount,
            "expires": expires.isoformat() if expires is not None else None,
            "note": note or None,
        }
        data = await self._request("POST", self._url("api/inventory-entry/"), json=body)
        return PantryEntry.from_api(_expect_dict(data))

    async def set_food_on_hand(self, food_ids: Sequence[int], on_hand: bool) -> None:
        """Set (True) or clear on hand for these foods, for everyone in the user's household.

        Tandoor answers ``{}``, and quietly skips ids that aren't foods of the space.
        """
        body = {"foods": [int(food_id) for food_id in food_ids], "on_hand": on_hand}
        await self._request("PUT", self._url("api/food/batch_update/"), json=body)

    # -- plumbing ---------------------------------------------------------------------------

    def _url(self, path: str) -> URL:
        return URL(str(self._base) + path.lstrip("/"), encoded=True)

    def _entry_url(self, entry_id: int) -> URL:
        return self._url(f"api/shopping-list-entry/{int(entry_id)}/")

    def _next_url(self, next_link: str) -> URL:
        """Follow ``next`` on our own scheme and host.

        Tandoor builds ``next`` from the address it was asked on. Behind a proxy or tunnel that
        can be plain http or an internal host, so only its path and query are used.
        """
        link = URL(next_link)
        relative = link.relative() if link.is_absolute() else link
        return self._base.origin().join(relative)

    async def _get_all(
        self, path: str, params: dict[str, str | int] | None = None
    ) -> tuple[list[dict[str, Any]], datetime | None, int]:
        """Read every page of a list endpoint.

        Returns the items (one per id; a later page wins if an item moved while reading),
        the server ``timestamp`` of the first page and the ``count`` Tandoor reported.
        """
        url = self._url(path).with_query({**(params or {}), "page_size": PAGE_SIZE})
        items: dict[Any, dict[str, Any]] = {}
        timestamp: datetime | None = None
        count = 0
        seen: set[str] = {str(url)}

        for page_number in range(MAX_PAGES):
            page = _expect_dict(await self._get_json(url))
            results = page.get("results")
            if not isinstance(results, list):
                raise TandoorError(f"Tandoor's reply from {path} is not a page of results")
            if page_number == 0:
                timestamp = _parse_timestamp(page.get("timestamp"))
                count = int(page.get("count") or 0)
            for item in results:
                items[_expect_dict(item).get("id", id(item))] = item

            next_link = page.get("next")
            if not next_link:
                return list(items.values()), timestamp, count
            url = self._next_url(next_link)
            if str(url) in seen:
                raise TandoorError(f"Tandoor's pages for {path} go round in a loop")
            seen.add(str(url))

        raise TandoorError(f"Tandoor's list {path} has more than {MAX_PAGES} pages")

    async def _get_json(self, url: URL) -> Any:
        return await self._request("GET", url)

    async def _request(self, method: str, url: URL, json: Any = None) -> Any:
        """Send one request; return the parsed JSON reply, or None for 204 No Content."""
        _LOGGER.debug("%s %s", method, url)
        write = method != "GET"
        options: dict[str, Any] = {"headers": self._headers, "timeout": self._timeout}
        if json is not None:
            options["json"] = json
        try:
            async with self._session.request(method, url, **options) as response:
                status = response.status
                if status == 401 or (status == 403 and not write):
                    raise TandoorAuthError(f"Tandoor refused the token (HTTP {status})")
                if status == 403:
                    raise TandoorWriteDenied(
                        f"Tandoor refused the change to {url.path} (HTTP 403)"
                    )
                if status == 404:
                    raise TandoorNotFoundError(f"Tandoor has nothing at {url.path} (HTTP 404)")
                if status == 400:
                    detail = " ".join((await response.text()).split())[:_DETAIL_LENGTH]
                    raise TandoorValidationError(
                        f"Tandoor refused the change to {url.path}: {detail}", detail
                    )
                if status >= 400:
                    raise TandoorError(f"Tandoor answered HTTP {status} for {url.path}")
                if status == 204:
                    return None
                try:
                    return await response.json(content_type=None)
                except ValueError as err:
                    raise TandoorError(f"Tandoor's reply from {url.path} is not JSON") from err
        except TimeoutError as err:
            raise TandoorConnectionError(f"Tandoor didn't answer in time ({url.path})") from err
        except aiohttp.ClientError as err:
            raise TandoorConnectionError(f"Can't reach Tandoor: {err}") from err


def _name_key(name: str) -> str:
    """A food name as Tandoor compares it: spaces trimmed, case ignored."""
    return " ".join(name.split()).casefold()


def _expect_dict(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise TandoorError("Tandoor's reply is not the expected JSON object")
    return value


def _parse_timestamp(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except (TypeError, ValueError):
        _LOGGER.debug("Ignoring Tandoor timestamp %r", value)
        return None
