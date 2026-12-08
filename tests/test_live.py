"""Live smoke test: read the local throwaway Tandoor and print the merged list.

Opt in with ``uv run pytest -m live -s``. It only reads. The address and token come from the
local test Tandoor's tokens file (MealSwipe's dev/tandoor/.tokens.json, or the file named by
TANDOOR_TOKENS_FILE); any address other than 127.0.0.1 or localhost is refused.
"""

from __future__ import annotations

import json
import os
from datetime import date
from pathlib import Path

import aiohttp
import pytest
from yarl import URL

from custom_components.tandoor_groceries.const import COUNT_UNIT
from custom_components.tandoor_groceries.shopping.format import (
    format_description,
    format_summary,
)
from custom_components.tandoor_groceries.shopping.merge import by_food, merge
from custom_components.tandoor_groceries.tandoor.api import TandoorClient

# pytest-homeassistant blocks sockets in tests; socket_enabled (pytest-socket) lifts that here.
# local_tandoor() still refuses any address other than 127.0.0.1 or localhost.
pytestmark = [pytest.mark.live, pytest.mark.usefixtures("socket_enabled")]

TOKENS_FILE = Path(
    os.environ.get(
        "TANDOOR_TOKENS_FILE",
        Path.home() / "Claude/Projects/MealSwipe/dev/tandoor/.tokens.json",
    )
)


def local_tandoor() -> tuple[str, str]:
    """Return the local Tandoor's address and alex's token, or skip if there is none."""
    if not TOKENS_FILE.is_file():
        pytest.skip(f"No local Tandoor tokens at {TOKENS_FILE}")
    tokens = json.loads(TOKENS_FILE.read_text())
    base_url = tokens["base_url"]
    if URL(base_url).host not in ("127.0.0.1", "localhost"):
        pytest.fail(f"Refusing {base_url}: live tests only talk to the local test Tandoor")
    return base_url, tokens["users"]["alex"]["token"]


async def test_read_and_merge_the_local_tandoor() -> None:
    base_url, token = local_tandoor()

    async with aiohttp.ClientSession() as session:
        client = TandoorClient(session, base_url, token)
        try:
            preference = await client.get_user_preference()
        except Exception as err:  # noqa: BLE001
            pytest.skip(f"The local Tandoor isn't answering at {base_url}: {err}")
        space = await client.get_user_space()
        shopping = await client.get_shopping_entries()
        pantry = await client.get_inventory_entries()
        locations = await client.get_inventory_locations()
        units = await client.get_units()

    household = space.household
    assert household is not None
    assert any(unit.name == COUNT_UNIT for unit in units)
    ours = {loc.id for loc in locations if loc.household_id == household.id}
    lines = merge(
        shopping.entries,
        pantry,
        today=date.today(),
        household_id=household.id,
        location_ids=ours,
    )
    assert sorted(i for line in lines for i in line.entry_ids) == sorted(
        e.id for e in shopping.entries
    )

    print(
        f"\nSigned in as {space.display_name}, household {household.name}; "
        f"shopping_add_onhand={preference.shopping_add_onhand}"
    )
    print(
        f"{len(shopping.entries)} entries (server time {shopping.timestamp}), "
        f"{len(pantry)} Pantry entries in {len(locations)} places, {len(units)} units"
    )
    if not lines:
        print("(the shopping list is empty)")
    for (_, done), food_lines in by_food(lines).items():
        description = format_description(food_lines)
        print(f"{'[x]' if done else '[ ]'} {format_summary(food_lines)}")
        if description:
            print(f"      {description}")
