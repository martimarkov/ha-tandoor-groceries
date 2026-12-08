"""Helpers shared by the tests."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

FIXTURES = Path(__file__).parent / "fixtures"


def load_json(name: str) -> Any:
    """Return tests/fixtures/<name>.json, recorded from the local Tandoor 2.7.9."""
    return json.loads((FIXTURES / f"{name}.json").read_text())


BASE_URL = "https://tandoor.test"
TOKEN = "test-token"
SHOPPING_URL = f"{BASE_URL}/api/shopping-list-entry/"

# Units as the local Tandoor has them (tests/fixtures/unit.json).
UNITS = {u["name"]: u for u in load_json("unit")["results"]}


def make_shopping_entries(count: int, foods: int = 77) -> list[dict[str, Any]]:
    """Return ``count`` shopping entries shaped like Tandoor's, spread over foods and units.

    Entry i is for food ``i % foods``, in no unit, g, piece or tin (by turn), from a recipe or
    typed in (by turn), and every tenth one is ticked.
    """
    recorded = load_json("shopping_list_entry")["results"]
    from_recipe = next(e for e in recorded if e["list_recipe_data"])
    typed = next(e for e in recorded if not e["list_recipe_data"])
    units = [None, UNITS["g"], UNITS["piece"], UNITS["tin"]]
    entries = []
    for i in range(count):
        entry = json.loads(json.dumps(from_recipe if i % 2 else typed))
        food = i % foods
        entry["id"] = 10_000 + i
        entry["food"] = entry["food"] | {"id": 500 + food, "name": f"food {food:02d}"}
        entry["unit"] = units[i % 4]
        entry["amount"] = float(1 + i % 3)
        entry["checked"] = i % 10 == 9
        entries.append(entry)
    return entries


def shopping_pages(
    entries: list[dict[str, Any]], per_page: int, host: str = BASE_URL
) -> list[tuple[str, dict[str, Any]]]:
    """Split entries into Tandoor pages: [(url to register, page JSON), ...].

    The first page's URL is what the client asks for; each ``next`` is written with ``host``,
    as Tandoor writes it from the address it was asked on.
    """
    chunks = [entries[i : i + per_page] for i in range(0, len(entries), per_page)] or [[]]
    pages = []
    for number, chunk in enumerate(chunks, start=1):
        url = f"{SHOPPING_URL}?page_size=200" if number == 1 else (
            f"{SHOPPING_URL}?page={number}&page_size=200"
        )
        has_next = number < len(chunks)
        pages.append(
            (
                url,
                {
                    "count": len(entries),
                    "next": f"{host}/api/shopping-list-entry/?page={number + 1}&page_size=200"
                    if has_next
                    else None,
                    "previous": None,
                    "timestamp": f"2026-12-08T19:00:{number:02d}.000000+00:00",
                    "results": chunk,
                },
            )
        )
    return pages


def register_pages(mock: AiohttpClientMocker, pages: list[tuple[str, dict[str, Any]]]) -> None:
    """Register pages last first: the mocker answers with the first match whose query is a subset."""
    for url, page in reversed(pages):
        mock.get(url, json=page)
