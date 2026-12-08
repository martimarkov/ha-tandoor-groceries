"""A small stand-in for Tandoor 2.7.9's API, for tests that set up the whole integration.

It answers through Home Assistant's AiohttpClientMocker (the ``aioclient_mock`` fixture), so
Home Assistant's shared HTTP session reaches it. Its state starts as the recorded fixtures and
tests change it between polls: add or remove shopping entries, move the server clock, make an
endpoint answer 403, and so on. Every request stays in ``aioclient_mock.mock_calls``.
"""

from __future__ import annotations

import copy
import re
from datetime import datetime
from http import HTTPStatus
from typing import Any

from pytest_homeassistant.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)
from yarl import URL

from .helpers import BASE_URL, TOKEN, load_json

FORBIDDEN = {"detail": "Authentication credentials were not provided or access is forbidden."}


def masked(token: str) -> str:
    """Return a token the way Tandoor lists it once it is older than 15 seconds."""
    return f"tda_************_******_***********{token[-4:]}"


class FakeTandoor:
    """Answers the GET requests the integration makes, from state the test can change."""

    def __init__(self, base_url: str = BASE_URL) -> None:
        """Start from the recorded fixtures."""
        self.base_url = base_url
        self.user_space: list[dict[str, Any]] = load_json("user_space_all_personal")
        self.preference: list[dict[str, Any]] = load_json("user_preference")
        self.locations: list[dict[str, Any]] = load_json("inventory_location")["results"]
        self.inventory: list[dict[str, Any]] = load_json("inventory_entry")["results"]
        recorded = load_json("shopping_list_entry")
        self.shopping: list[dict[str, Any]] = recorded["results"]
        self.timestamp: str = recorded["timestamp"]
        self.tokens: list[dict[str, Any]] = [
            {
                "id": 7,
                "token": masked(TOKEN),
                "expires": "2027-12-08T19:00:00Z",
                "scope": "read write",
                "created": "2026-12-08T19:00:00Z",
                "updated": "2026-12-08T19:00:00Z",
            }
        ]
        self.connectors: list[dict[str, Any]] = []
        # The shopping list's reported count, if not the number of entries (e.g. Tandoor's cap).
        self.shopping_count: int | None = None
        # Per path: answer with this HTTP status instead (e.g. 403), or raise this exception.
        self.status: dict[str, int] = {}
        self.errors: dict[str, Exception] = {}

    def register(self, mock: AiohttpClientMocker) -> None:
        """Answer every GET under <base_url>/api/."""
        mock.get(re.compile(rf"^{re.escape(self.base_url)}/api/"), side_effect=self.handle)

    def fail_all(self, status: int = HTTPStatus.FORBIDDEN) -> None:
        """Make every endpoint answer ``status``, as Tandoor does for a revoked token (403)."""
        for path in self.paths:
            self.status[path] = status

    paths = (
        "/api/user-space/all_personal/",
        "/api/user-preference/",
        "/api/inventory-location/",
        "/api/inventory-entry/",
        "/api/shopping-list-entry/",
        "/api/access-token/",
        "/api/connector-config/",
    )

    def shopping_entry(
        self, entry_id: int, food_id: int, food: str, amount: float, unit: str | None = None,
        *, checked: bool = False, updated_at: str = "2026-12-08T19:05:00.000000Z",
        recipe: str | None = None, day: str | None = None,
    ) -> dict[str, Any]:
        """Return a shopping entry shaped like Tandoor's, based on a recorded one."""
        recorded = load_json("shopping_list_entry")["results"]
        base = next(e for e in recorded if bool(e["list_recipe_data"]) == bool(recipe))
        entry = copy.deepcopy(base)
        units = {u["name"]: u for u in load_json("unit")["results"]}
        entry.update(
            id=entry_id,
            food=entry["food"] | {"id": food_id, "name": food},
            unit=units[unit] if unit else None,
            amount=amount,
            checked=checked,
            updated_at=updated_at,
            completed_at=updated_at if checked else None,
        )
        if recipe:
            plan = entry["list_recipe_data"]["meal_plan_data"]
            plan["recipe_name"] = recipe
            plan["from_date"] = f"{day}T18:30:00Z"
        return entry

    async def handle(self, method: str, url: URL, data: Any) -> AiohttpClientMockResponse:
        """Answer one request."""
        path = url.path
        if path in self.errors:
            raise self.errors[path]
        if path in self.status:
            return AiohttpClientMockResponse(method, url, status=self.status[path], json=FORBIDDEN)

        match path:
            case "/api/user-space/all_personal/":
                body: Any = self.user_space
            case "/api/user-preference/":
                body = self.preference
            case "/api/access-token/":
                body = self.tokens
            case "/api/inventory-location/":
                body = self._page(self.locations)
            case "/api/inventory-entry/":
                body = self._page(self.inventory)
            case "/api/connector-config/":
                body = self._page(self.connectors)
            case "/api/shopping-list-entry/":
                entries = self.shopping
                if since := url.query.get("updated_after"):
                    cursor = datetime.fromisoformat(since)
                    entries = [
                        e for e in entries if datetime.fromisoformat(e["updated_at"]) >= cursor
                    ]
                body = self._page(entries)
                if self.shopping_count is not None:
                    body["count"] = self.shopping_count
            case _:
                return AiohttpClientMockResponse(
                    method, url, status=HTTPStatus.NOT_FOUND, json={"detail": "Not found."}
                )
        return AiohttpClientMockResponse(method, url, json=copy.deepcopy(body))

    def _page(self, results: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "count": len(results),
            "next": None,
            "previous": None,
            "timestamp": self.timestamp,
            "results": results,
        }
