"""Async client for Tandoor 2.7.9's REST API: the reads (milestone A1).

Every call sends ``Authorization: Bearer <token>``. Lists are read in full: the client asks for
200 per page (Tandoor's maximum) and follows ``next`` until it is null.

Errors:
- ``TandoorAuthError``: 401 or 403. Tandoor 2.7.9 answers a wrong or expired token with 403.
- ``TandoorConnectionError``: Tandoor can't be reached, or it took too long.
- ``TandoorError``: anything else (other HTTP errors, a reply that isn't the expected JSON).
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

import aiohttp
from yarl import URL

from ..const import PAGE_SIZE, REQUEST_TIMEOUT
from .models import (
    AccessToken,
    ConnectorConfig,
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


class TandoorError(Exception):
    """Tandoor answered with something we can't use."""


class TandoorAuthError(TandoorError):
    """Tandoor refused the token (401 or 403)."""


class TandoorConnectionError(TandoorError):
    """Tandoor couldn't be reached, or didn't answer in time."""


class TandoorClient:
    """Reads Tandoor's shopping list, Pantry, units and the token user's settings."""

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

    # -- plumbing ---------------------------------------------------------------------------

    def _url(self, path: str) -> URL:
        return URL(str(self._base) + path.lstrip("/"), encoded=True)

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
        _LOGGER.debug("GET %s", url)
        try:
            async with self._session.get(
                url, headers=self._headers, timeout=self._timeout
            ) as response:
                if response.status in (401, 403):
                    raise TandoorAuthError(
                        f"Tandoor refused the token (HTTP {response.status})"
                    )
                if response.status >= 400:
                    raise TandoorError(f"Tandoor answered HTTP {response.status} for {url.path}")
                try:
                    return await response.json(content_type=None)
                except ValueError as err:
                    raise TandoorError(f"Tandoor's reply from {url.path} is not JSON") from err
        except TimeoutError as err:
            raise TandoorConnectionError(f"Tandoor didn't answer in time ({url.path})") from err
        except aiohttp.ClientError as err:
            raise TandoorConnectionError(f"Can't reach Tandoor: {err}") from err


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
