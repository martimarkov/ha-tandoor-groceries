#!/usr/bin/env python3
"""Record the JSON test fixtures from the local throwaway Tandoor 2.7.9.

The local Tandoor is MealSwipe's dev copy (~/Claude/Projects/MealSwipe/dev/tandoor/,
http://127.0.0.1:8080). Its test users' tokens are in that folder's .tokens.json.

What it does:
  1. reads the user preference, household, Pantry, Pantry places and units as they are;
  2. adds two meal plans (with "add to shopping") and three typed entries, all named zz-a1-...,
     ticks one entry, and records the shopping list;
  3. deletes everything it added again (also when something fails).

It refuses any address other than 127.0.0.1 or localhost, and refuses to write a file that
contains a token. Only the standard library is used:  python3 scripts/record_fixtures.py
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

TOKENS_FILE = Path(
    os.environ.get(
        "TANDOOR_TOKENS_FILE",
        Path.home() / "Claude/Projects/MealSwipe/dev/tandoor/.tokens.json",
    )
)
OUT = Path(__file__).resolve().parent.parent / "tests" / "fixtures"
PREFIX = "zz-a1-"


def load_tokens() -> tuple[str, str]:
    tokens = json.loads(TOKENS_FILE.read_text())
    base_url = tokens["base_url"].rstrip("/")
    if urllib.parse.urlparse(base_url).hostname not in ("127.0.0.1", "localhost"):
        sys.exit(f"Refusing {base_url}: only the local test Tandoor is allowed")
    return base_url, tokens["users"]["alex"]["token"]


BASE_URL, TOKEN = load_tokens()


def call(method: str, path: str, body: object | None = None) -> object:
    request = urllib.request.Request(
        BASE_URL + path,
        method=method,
        data=None if body is None else json.dumps(body).encode(),
        headers={
            "Authorization": f"Bearer {TOKEN}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            raw = response.read()
    except urllib.error.HTTPError as err:
        if method == "DELETE" and err.code == 404:
            return None
        raise SystemExit(f"{method} {path}: HTTP {err.code} {err.read()[:300]!r}") from None
    return json.loads(raw) if raw else None


def save(name: str, data: object) -> None:
    text = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    if "tda_" in text or TOKEN in text:
        sys.exit(f"Refusing to write {name}: it contains a token")
    (OUT / f"{name}.json").write_text(text)
    print(f"wrote tests/fixtures/{name}.json")


def by_name(results: list[dict], name: str) -> dict:
    return next(item for item in results if item["name"] == name)


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)

    # 1. As they are.
    save("user_preference", call("GET", "/api/user-preference/"))
    save("user_space_all_personal", call("GET", "/api/user-space/all_personal/"))
    save("inventory_location", call("GET", "/api/inventory-location/?page_size=200"))
    save("inventory_entry", call("GET", "/api/inventory-entry/?page_size=200"))
    save("unit", call("GET", "/api/unit/?page_size=200"))

    # 2. Our own sample shopping list.
    recipes = call("GET", "/api/recipe/?page_size=100")["results"]
    meal_types = call("GET", "/api/meal-type/")
    meal_types = meal_types["results"] if isinstance(meal_types, dict) else meal_types
    dinner = by_name(meal_types, "Dinner")

    plan_ids: list[int] = []
    entry_ids: list[int] = []
    try:
        for title, recipe, day in (
            (f"{PREFIX}curry", "Thai Green Curry", "2026-12-14"),
            (f"{PREFIX}chilli", "Chilli con Carne", "2026-12-16"),
        ):
            plan = call(
                "POST",
                "/api/meal-plan/",
                {
                    "recipe": by_name(recipes, recipe)["id"],
                    "servings": 4,
                    "meal_type": dinner["id"],
                    "from_date": f"{day}T18:30:00+00:00",
                    "title": title,
                    "note": "ha-tandoor-groceries fixture recording; deleted straight after",
                    "addshopping": True,
                },
            )
            plan_ids.append(plan["id"])

        for body in (
            # typed by hand: a new food, no unit
            {"food": {"name": f"{PREFIX}oat milk"}, "unit": None, "amount": 2, "checked": False},
            # typed by hand: an existing food in the count unit (found by name, never by id)
            {"food": {"name": "onion"}, "unit": {"name": "piece"}, "amount": 1, "checked": False},
            # typed by hand with no amount
            {"food": {"name": f"{PREFIX}sea salt"}, "unit": None, "amount": 0, "checked": False},
        ):
            entry_ids.append(call("POST", "/api/shopping-list-entry/", body)["id"])

        # One ticked entry, so the list has a done line.
        call("POST", "/api/shopping-list-entry/bulk/", {"ids": [entry_ids[0]], "checked": True})

        save("shopping_list_entry", call("GET", "/api/shopping-list-entry/?page_size=200"))
    finally:
        # 3. Clean up: our entries, our meal plans (Tandoor deletes their entries with them), our foods.
        for entry_id in entry_ids:
            call("DELETE", f"/api/shopping-list-entry/{entry_id}/")
        for plan_id in plan_ids:
            call("DELETE", f"/api/meal-plan/{plan_id}/")
        foods = call("GET", f"/api/food/?query={urllib.parse.quote(PREFIX)}&page_size=100")["results"]
        for food in foods:
            if food["name"].startswith(PREFIX):
                call("DELETE", f"/api/food/{food['id']}/")

        left = call("GET", "/api/shopping-list-entry/?page_size=200")["results"]
        ours = [
            e["id"]
            for e in left
            if e["id"] in entry_ids
            or e["food"]["name"].startswith(PREFIX)
            or ((e.get("list_recipe_data") or {}).get("meal_plan_data") or {}).get("id") in plan_ids
        ]
        foods_left = [
            f["name"]
            for f in call("GET", f"/api/food/?query={urllib.parse.quote(PREFIX)}&page_size=100")["results"]
            if f["name"].startswith(PREFIX)
        ]
        print(f"cleaned up: entries left {ours}, foods left {foods_left}")


if __name__ == "__main__":
    main()
