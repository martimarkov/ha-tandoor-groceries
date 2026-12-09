"""A small stand-in for Tandoor 2.7.9's API, for tests that set up the whole integration.

It answers through Home Assistant's AiohttpClientMocker (the ``aioclient_mock`` fixture), so
Home Assistant's shared HTTP session reaches it. Its state starts as the recorded fixtures and
tests change it between polls: add or remove shopping entries, move the server clock, make an
endpoint answer 403, and so on. Every request stays in ``aioclient_mock.mock_calls``, as
(method, url, JSON body, headers).

Shopping-list writes behave as Tandoor 2.7.9's do (cookbook/serializer.py and views/api.py):

- ``POST /api/shopping-list-entry/`` finds the food by name or plural, ignoring case, or creates
  it; the unit likewise. The new entry belongs to no recipe.
- ``PATCH /api/shopping-list-entry/<id>/`` moves the entry to the food named (a food *id* would
  rename that food instead, which is recorded in ``renamed_foods``); without ``checked`` or with
  it false, ``completed_at`` is cleared.
- ``POST /api/shopping-list-entry/bulk/`` ticks or unticks the ids it knows, skipping others.
- ``DELETE`` answers 204 with no body, or 404 when the entry is gone.
- Every write moves the server clock on by a second and stamps ``updated_at`` with it.
- The list honours ``page_size`` and ``page``, and ``count`` is the total over all pages.

The Pantry, foods and units (milestone A4):

- ``GET /api/inventory-entry/`` leaves out entries with amount 0 unless ``empty`` is present,
  and filters by ``food_id`` and ``inventory_location_id``.
- ``POST /api/inventory-entry/`` writes its nested objects through, as Tandoor's does: a place
  without an id is created, and one with an id but another name is renamed (both recorded in
  ``created_locations`` and ``renamed_locations``); a food with an id and another name is
  renamed (``renamed_foods``), one without an id is found by name or plural or created; the unit
  is found by name or created. Every Pantry write is recorded in ``pantry_writes``.
- ``GET /api/food/<id>/`` and ``GET /api/food/?query=`` (names containing the text, those
  starting with it first); ``food_onhand`` comes from ``on_hand``.
- ``PUT /api/food/batch_update/`` sets or clears on hand (``on_hand``) and is recorded in
  ``batch_updates``.
- ``POST /api/unit/`` finds the unit by name or plural, or creates it.
"""

from __future__ import annotations

import copy
import re
from datetime import datetime, timedelta
from http import HTTPStatus
from typing import Any

from pytest_homeassistant.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)
from yarl import URL

from .helpers import BASE_URL, TOKEN, load_json

FORBIDDEN = {"detail": "Authentication credentials were not provided or access is forbidden."}
NOT_FOUND = {"detail": "No ShoppingListEntry matches the given query."}
SHOPPING = "/api/shopping-list-entry/"
PANTRY = "/api/inventory-entry/"
FOODS = "/api/food/"
_ENTRY_PATH = re.compile(r"^/api/shopping-list-entry/(\d+)/$")
_FOOD_PATH = re.compile(r"^/api/food/(\d+)/$")
_PANTRY_PATH = re.compile(r"^/api/inventory-entry/(\d+)/$")


def masked(token: str) -> str:
    """Return a token the way Tandoor lists it once it is older than 15 seconds."""
    return f"tda_************_******_***********{token[-4:]}"


class FakeTandoor:
    """Answers the requests the integration makes, from state the test can change."""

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
        self.units: list[dict[str, Any]] = load_json("unit")["results"]
        # The shopping list's reported count, if not the number of entries (e.g. Tandoor's cap).
        self.shopping_count: int | None = None
        # Per path: answer with this HTTP status instead (e.g. 403), or raise this exception.
        # A status for the list path also covers its entries and bulk/.
        self.status: dict[str, int] = {}
        self.errors: dict[str, Exception] = {}
        # Answer every write (POST, PATCH, DELETE) with this status: 403 is a read-only token.
        self.write_status: int | None = None
        # Foods created by POST or PATCH by name, and foods renamed by a PATCH with a food id.
        self.created_foods: list[dict[str, Any]] = []
        self.renamed_foods: list[tuple[int, str]] = []
        # The Pantry and on hand (A4): food ids on hand for the household, Pantry writes as
        # (method, path, body), batch updates' bodies, and places created or renamed by a write.
        self.on_hand: set[int] = set()
        self.pantry_writes: list[tuple[str, str, Any]] = []
        self.batch_updates: list[dict[str, Any]] = []
        self.created_locations: list[dict[str, Any]] = []
        self.renamed_locations: list[tuple[int, str]] = []
        self._known_foods: dict[int, dict[str, Any]] = {}
        self._next_id = 5000

    def register(self, mock: AiohttpClientMocker) -> None:
        """Answer every GET, POST, PATCH and DELETE under <base_url>/api/."""
        pattern = re.compile(rf"^{re.escape(self.base_url)}/api/")
        for method in (mock.get, mock.post, mock.put, mock.patch, mock.delete):
            method(pattern, side_effect=self.handle)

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
        "/api/unit/",
        "/api/food/",
    )

    # -- state helpers ------------------------------------------------------------------------

    def entry(self, entry_id: int) -> dict[str, Any]:
        """Return the shopping entry with this id (KeyError if there is none)."""
        for entry in self.shopping:
            if entry["id"] == entry_id:
                return entry
        raise KeyError(entry_id)

    def touch(self, entry_id: int, **changes: Any) -> dict[str, Any]:
        """Change an entry as someone in Tandoor would: ``updated_at`` moves to a new time."""
        entry = self.entry(entry_id)
        entry.update(changes, updated_at=self.tick())
        return entry

    def tick(self) -> str:
        """Move the server clock on by a second; return the new time."""
        now = datetime.fromisoformat(self.timestamp) + timedelta(seconds=1)
        self.timestamp = now.isoformat()
        return self.timestamp

    def find_food(self, name: str) -> dict[str, Any] | None:
        """The food named ``name`` (or with that plural), ignoring case, as Tandoor finds it."""
        wanted = name.strip().casefold()
        for food in self.foods():
            if wanted in {food["name"].casefold(), (food.get("plural_name") or "").casefold()}:
                return food
        return None

    def foods(self) -> list[dict[str, Any]]:
        """Every food the fake knows, once each: on the list, created, or in the Pantry.

        Like Tandoor, it keeps a food after its last entry is deleted.
        """
        for food in [e["food"] for e in self.shopping] + self.created_foods + [
            item["food"] for item in self.inventory if item.get("food")
        ]:
            self._known_foods.setdefault(food["id"], food)
        return list(self._known_foods.values())

    def food(self, food_id: int) -> dict[str, Any]:
        """The food with this id as Tandoor's FoodSerializer writes it (KeyError if unknown)."""
        for food in self.foods():
            if food["id"] == food_id:
                return self._full_food(food)
        raise KeyError(food_id)

    def pantry_entry(
        self, entry_id: int, food_id: int, food: str, amount: float, unit: str,
        location_id: int = 3, *, expires: str | None = None, note: str | None = None,
    ) -> dict[str, Any]:
        """Return a Pantry entry shaped like Tandoor's, in the place ``location_id``."""
        entry = copy.deepcopy(load_json("inventory_entry")["results"][0])
        units = {u["name"]: u for u in load_json("unit")["results"]}
        location = next(loc for loc in self.locations if loc["id"] == location_id)
        entry.update(
            id=entry_id,
            inventory_location=copy.deepcopy(location),
            food=self._full_food({"id": food_id, "name": food, "plural_name": None}),
            unit=copy.deepcopy(units[unit]),
            amount=float(amount),
            expires=expires,
            note=note,
            code=str(entry_id),
        )
        return entry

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
        method = method.upper()
        self.foods()  # remember every food before a write can remove its last entry
        if path in self.errors:
            raise self.errors[path]
        if (status := self._status_for(path)) is not None:
            return AiohttpClientMockResponse(method, url, status=status, json=FORBIDDEN)
        if method != "GET":
            if self.write_status is not None:
                return AiohttpClientMockResponse(
                    method, url, status=self.write_status, json=FORBIDDEN
                )
            return self._write(method, url, data or {})
        if match := _ENTRY_PATH.match(path):
            try:
                body: Any = self.entry(int(match.group(1)))
            except KeyError:
                return AiohttpClientMockResponse(
                    method, url, status=HTTPStatus.NOT_FOUND, json=NOT_FOUND
                )
            return AiohttpClientMockResponse(method, url, json=copy.deepcopy(body))
        if match := _FOOD_PATH.match(path):
            try:
                body = self.food(int(match.group(1)))
            except KeyError:
                return AiohttpClientMockResponse(
                    method, url, status=HTTPStatus.NOT_FOUND, json={"detail": "Not found."}
                )
            return AiohttpClientMockResponse(method, url, json=body)

        match path:
            case "/api/user-space/all_personal/":
                body: Any = self.user_space
            case "/api/user-preference/":
                body = self.preference
            case "/api/access-token/":
                body = self.tokens
            case "/api/inventory-location/":
                body = self._page(self.locations, url)
            case "/api/inventory-entry/":
                body = self._page(self._pantry_list(url), url)
            case "/api/food/":
                body = self._page(self._food_search(url.query.get("query")), url)
            case "/api/connector-config/":
                body = self._page(self.connectors, url)
            case "/api/unit/":
                body = self._page(self.units, url)
            case "/api/shopping-list-entry/":
                entries = self.shopping
                if since := url.query.get("updated_after"):
                    cursor = datetime.fromisoformat(since)
                    entries = [
                        e for e in entries if datetime.fromisoformat(e["updated_at"]) >= cursor
                    ]
                body = self._page(entries, url)
                if self.shopping_count is not None:
                    body["count"] = self.shopping_count
            case _:
                return AiohttpClientMockResponse(
                    method, url, status=HTTPStatus.NOT_FOUND, json={"detail": "Not found."}
                )
        return AiohttpClientMockResponse(method, url, json=copy.deepcopy(body))

    # -- writes -------------------------------------------------------------------------------

    def _write(self, method: str, url: URL, body: dict[str, Any]) -> AiohttpClientMockResponse:
        path = url.path
        if path == PANTRY or _PANTRY_PATH.match(path):
            self.pantry_writes.append((method, path, copy.deepcopy(body)))
            if method == "POST" and path == PANTRY:
                return AiohttpClientMockResponse(
                    method, url, status=HTTPStatus.CREATED, json=self._create_pantry(body)
                )
        if method == "PUT" and path == f"{FOODS}batch_update/":
            self.batch_updates.append(copy.deepcopy(body))
            return AiohttpClientMockResponse(method, url, json=self._batch_update(body))
        if method == "POST" and path == "/api/unit/":
            return AiohttpClientMockResponse(
                method, url, status=HTTPStatus.CREATED, json=copy.deepcopy(self._unit(body))
            )
        if method == "POST" and path == SHOPPING:
            return AiohttpClientMockResponse(
                method, url, status=HTTPStatus.CREATED, json=self._create(body)
            )
        if method == "POST" and path == f"{SHOPPING}bulk/":
            return AiohttpClientMockResponse(method, url, json=self._bulk(body))
        if (match := _ENTRY_PATH.match(path)) and method in ("PATCH", "DELETE"):
            entry_id = int(match.group(1))
            try:
                entry = self.entry(entry_id)
            except KeyError:
                return AiohttpClientMockResponse(
                    method, url, status=HTTPStatus.NOT_FOUND, json=NOT_FOUND
                )
            if method == "DELETE":
                self.shopping.remove(entry)
                self.tick()
                return AiohttpClientMockResponse(method, url, status=HTTPStatus.NO_CONTENT)
            return AiohttpClientMockResponse(
                method, url, json=copy.deepcopy(self._patch(entry, body))
            )
        return AiohttpClientMockResponse(
            method, url, status=HTTPStatus.METHOD_NOT_ALLOWED, json={"detail": "Not allowed."}
        )

    def _food(self, name: str) -> dict[str, Any]:
        if food := self.find_food(name):
            return food
        self._next_id += 1
        food = {
            "id": self._next_id,
            "name": name.strip(),
            "plural_name": None,
            "supermarket_category": None,
            "shopping_lists": [],
        }
        self.created_foods.append(food)
        return food

    def _unit(self, unit: dict[str, Any] | None) -> dict[str, Any] | None:
        if not unit:
            return None
        wanted = unit["name"].strip().casefold()
        for known in self.units:
            if wanted in {known["name"].casefold(), (known.get("plural_name") or "").casefold()}:
                return known
        self._next_id += 1
        created = {"id": self._next_id, "name": unit["name"].strip(), "plural_name": None}
        self.units.append(created)
        return created

    def _create(self, body: dict[str, Any]) -> dict[str, Any]:
        now = self.tick()
        self._next_id += 1
        entry = self.shopping_entry(self._next_id, 0, "placeholder", 0, updated_at=now)
        entry.update(
            food=copy.deepcopy(self._food(body["food"]["name"])),
            unit=copy.deepcopy(self._unit(body.get("unit"))),
            amount=float(body.get("amount") or 0),
            checked=bool(body.get("checked", False)),
            created_at=now,
            completed_at=None,
        )
        self.shopping.append(entry)
        return copy.deepcopy(entry)

    def _patch(self, entry: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
        now = self.tick()
        if body.get("checked") and not entry["checked"]:
            entry["completed_at"] = now
        elif not body.get("checked"):
            entry["completed_at"] = None
        if "checked" in body:
            entry["checked"] = bool(body["checked"])
        if "amount" in body:
            entry["amount"] = float(body["amount"])
        if food := body.get("food"):
            if "id" in food:  # what we must never send: Tandoor renames that food everywhere
                self.renamed_foods.append((food["id"], food["name"]))
                for other in self.shopping:
                    if other["food"]["id"] == food["id"]:
                        other["food"]["name"] = food["name"]
            else:
                entry["food"] = copy.deepcopy(self._food(food["name"]))
        entry["updated_at"] = now
        return entry

    def _bulk(self, body: dict[str, Any]) -> dict[str, Any]:
        now = self.tick()
        checked = bool(body["checked"])
        ids = set(body["ids"])
        for entry in self.shopping:
            if entry["id"] in ids:
                entry.update(checked=checked, updated_at=now, completed_at=now if checked else None)
        return {
            "ids": body["ids"],
            "checked": checked,
            "timestamp": now,
            "shopping_lists_remove_all": False,
        }

    def _create_pantry(self, body: dict[str, Any]) -> dict[str, Any]:
        """POST /api/inventory-entry/: nested place, food and unit are written through."""
        now = self.tick()
        self._next_id += 1
        location = self._location(body["inventory_location"])
        sent_food = body["food"]
        if "id" in sent_food:
            food = next(f for f in self.foods() if f["id"] == sent_food["id"])
            if sent_food["name"] != food["name"]:  # Tandoor renames the food
                self.renamed_foods.append((food["id"], sent_food["name"]))
                food["name"] = sent_food["name"]
        else:
            food = self._food(sent_food["name"])
        entry = {
            "id": self._next_id,
            "inventory_location": copy.deepcopy(location),
            "sub_location": None,
            "code": format(self._next_id, "X"),
            "food": self._full_food(food),
            "unit": copy.deepcopy(self._unit(body["unit"])),
            "amount": float(body["amount"]),
            "expires": body.get("expires"),
            "note": body.get("note"),
            "label": f"#{self._next_id}",
            "created_at": now,
            "created_by": 1,
        }
        self.inventory.append(entry)
        return copy.deepcopy(entry)

    def _location(self, sent: dict[str, Any]) -> dict[str, Any]:
        if "id" not in sent:  # Tandoor creates a new place every time
            self._next_id += 1
            created = {
                "id": self._next_id,
                "name": sent["name"],
                "is_freezer": False,
                "household": None,
                "household_id": None,
            }
            self.locations.append(created)
            self.created_locations.append(created)
            return created
        location = next(loc for loc in self.locations if loc["id"] == sent["id"])
        if sent.get("name") != location["name"]:
            self.renamed_locations.append((location["id"], sent.get("name")))
            location["name"] = sent.get("name")
        return location

    def _batch_update(self, body: dict[str, Any]) -> dict[str, Any]:
        known = {food["id"] for food in self.foods()}
        foods = {food_id for food_id in body["foods"] if food_id in known}
        if body.get("on_hand") is True:
            self.on_hand |= foods
        elif body.get("on_hand") is False:
            self.on_hand -= foods
        return {}

    def _full_food(self, food: dict[str, Any]) -> dict[str, Any]:
        """A food as Tandoor's FoodSerializer writes it, with on hand for the household."""
        base = copy.deepcopy(load_json("inventory_entry")["results"][0]["food"])
        base.update(
            id=food["id"],
            name=food["name"],
            plural_name=food.get("plural_name"),
            full_name=food["name"],
            food_onhand=food["id"] in self.on_hand,
        )
        return base

    def _pantry_list(self, url: URL) -> list[dict[str, Any]]:
        entries = list(self.inventory)
        if "empty" not in url.query:  # Tandoor checks only that the parameter is there
            entries = [e for e in entries if float(e["amount"]) > 0]
        if food_id := url.query.get("food_id"):
            entries = [e for e in entries if e.get("food") and e["food"]["id"] == int(food_id)]
        if location_id := url.query.get("inventory_location_id"):
            entries = [e for e in entries if e["inventory_location"]["id"] == int(location_id)]
        for entry in entries:
            if entry.get("food"):
                entry["food"]["food_onhand"] = entry["food"]["id"] in self.on_hand
        return entries

    def _food_search(self, query: str | None) -> list[dict[str, Any]]:
        """Tandoor's search without fuzzy matching: names containing the text, starts first."""
        foods = sorted(self.foods(), key=lambda f: f["name"].casefold())
        if query:
            wanted = query.casefold()
            foods = [f for f in foods if wanted in f["name"].casefold()]
            foods.sort(key=lambda f: not f["name"].casefold().startswith(wanted))
        return [self._full_food(food) for food in foods]

    # -- plumbing -----------------------------------------------------------------------------

    def _status_for(self, path: str) -> int | None:
        if path in self.status:
            return self.status[path]
        if path.startswith(SHOPPING) and SHOPPING in self.status:
            return self.status[SHOPPING]
        return None

    def _page(self, results: list[dict[str, Any]], url: URL) -> dict[str, Any]:
        size = min(int(url.query.get("page_size", 50)), 200)
        number = int(url.query.get("page", 1))
        start = (number - 1) * size
        more = start + size < len(results)
        return {
            "count": len(results),
            "next": f"{self.base_url}{url.path}?page={number + 1}&page_size={size}"
            if more
            else None,
            "previous": None,
            "timestamp": self.timestamp,
            "results": results[start : start + size],
        }
