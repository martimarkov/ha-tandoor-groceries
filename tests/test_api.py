"""TandoorClient against a faked Tandoor, with replies shaped like Tandoor 2.7.9's.

HTTP is faked with Home Assistant's AiohttpClientMocker (the ``aioclient_mock`` fixture).
aioresponses (0.7.9, the newest) does not work with aiohttp 3.14, which Home Assistant 2026.12 uses.
"""

from datetime import UTC, date, datetime

import aiohttp
import pytest
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from yarl import URL

from custom_components.tandoor_groceries.tandoor.api import (
    TandoorAuthError,
    TandoorClient,
    TandoorConnectionError,
    TandoorError,
    TandoorNotFoundError,
    TandoorValidationError,
    TandoorWriteDenied,
)
from custom_components.tandoor_groceries.tandoor.models import Location

from .helpers import (
    BASE_URL,
    SHOPPING_URL,
    TOKEN,
    load_json,
    make_shopping_entries,
    register_pages,
    shopping_pages,
)


@pytest.fixture
def mocked(aioclient_mock: AiohttpClientMocker) -> AiohttpClientMocker:
    return aioclient_mock


def requested(mock: AiohttpClientMocker) -> list[tuple[str, URL, dict]]:
    """Every request made, in order: (method, url, headers)."""
    return [(method, url, headers) for method, url, _data, headers in mock.mock_calls]


async def test_reads_all_230_entries_over_5_pages(
    mocked: AiohttpClientMocker, client: TandoorClient
) -> None:
    entries = make_shopping_entries(230)
    pages = shopping_pages(entries, per_page=50)
    assert len(pages) == 5
    register_pages(mocked, pages)

    result = await client.get_shopping_entries()

    assert len(result.entries) == 230
    assert {e.id for e in result.entries} == {e["id"] for e in entries}
    assert result.count == 230
    assert result.capped is False
    # The first page's server clock, so an incremental read never skips a change.
    assert result.timestamp == datetime(2026, 12, 8, 19, 0, 1, tzinfo=UTC)

    calls = requested(mocked)
    assert len(calls) == 5
    assert [url.query.get("page") for _, url, _ in calls] == [None, "2", "3", "4", "5"]
    for _, url, headers in calls:
        assert url.query["page_size"] == "200"
        assert headers["Authorization"] == f"Bearer {TOKEN}"


async def test_follows_next_on_our_own_address(
    mocked: AiohttpClientMocker, client: TandoorClient
) -> None:
    """Behind a tunnel Tandoor may write ``next`` as http://<internal host>/...; we stay on ours."""
    pages = shopping_pages(make_shopping_entries(5), per_page=2, host="http://127.0.0.1:8080")
    register_pages(mocked, pages)

    result = await client.get_shopping_entries()

    assert len(result.entries) == 5
    assert {url.host for _, url, _ in requested(mocked)} == {"tandoor.test"}


async def test_entry_seen_twice_while_paging_is_kept_once(
    mocked: AiohttpClientMocker, client: TandoorClient
) -> None:
    entries = make_shopping_entries(4)
    pages = shopping_pages(entries, per_page=2)
    pages[1][1]["results"].insert(0, entries[1])  # it slid onto the next page meanwhile
    register_pages(mocked, pages)

    result = await client.get_shopping_entries()

    assert [e.id for e in result.entries] == [e["id"] for e in entries]


async def test_updated_after(mocked: AiohttpClientMocker, client: TandoorClient) -> None:
    since = datetime(2026, 12, 8, 19, 0, 0, tzinfo=UTC)
    mocked.get(
        f"{SHOPPING_URL}?page_size=200&updated_after=2026-12-08T19:00:00%2B00:00",
        json=load_json("shopping_list_entry"),
    )

    result = await client.get_shopping_entries(updated_after=since)

    assert len(result.entries) == 13
    (_, url, _), = requested(mocked)
    assert url.query["updated_after"] == "2026-12-08T19:00:00+00:00"  # "+" sent as %2B


async def test_pages_that_loop_are_an_error(
    mocked: AiohttpClientMocker, client: TandoorClient
) -> None:
    page = load_json("shopping_list_entry") | {"next": f"{SHOPPING_URL}?page_size=200"}
    mocked.get(f"{SHOPPING_URL}?page_size=200", json=page)

    with pytest.raises(TandoorError, match="loop"):
        await client.get_shopping_entries()


@pytest.mark.parametrize("status", [401, 403])
async def test_refused_token(mocked: AiohttpClientMocker, client: TandoorClient, status: int) -> None:
    # Tandoor 2.7.9 answers a wrong token with 403 and this body.
    mocked.get(
        f"{SHOPPING_URL}?page_size=200",
        status=status,
        json={"detail": "Authentication credentials were not provided or access is forbidden."},
    )

    with pytest.raises(TandoorAuthError):
        await client.get_shopping_entries()


async def test_timeout(mocked: AiohttpClientMocker, client: TandoorClient) -> None:
    mocked.get(f"{SHOPPING_URL}?page_size=200", exc=TimeoutError())

    with pytest.raises(TandoorConnectionError):
        await client.get_shopping_entries()


async def test_cannot_connect(mocked: AiohttpClientMocker, client: TandoorClient) -> None:
    mocked.get(
        f"{BASE_URL}/api/user-preference/",
        exc=aiohttp.ClientConnectionError("connection refused"),
    )

    with pytest.raises(TandoorConnectionError):
        await client.get_user_preference()


async def test_server_error(mocked: AiohttpClientMocker, client: TandoorClient) -> None:
    mocked.get(f"{BASE_URL}/api/unit/?page_size=200", status=500, text="Server Error")

    with pytest.raises(TandoorError) as raised:
        await client.get_units()
    assert not isinstance(raised.value, (TandoorAuthError, TandoorConnectionError))


async def test_reply_not_json(mocked: AiohttpClientMocker, client: TandoorClient) -> None:
    mocked.get(
        f"{BASE_URL}/api/unit/?page_size=200",
        text="<html>Log in</html>",
        headers={"Content-Type": "text/html"},
    )

    with pytest.raises(TandoorError, match="not JSON"):
        await client.get_units()


@pytest.mark.parametrize("add_onhand", [False, True])
async def test_user_preference_exposes_shopping_add_onhand(
    mocked: AiohttpClientMocker, client: TandoorClient, add_onhand: bool
) -> None:
    preference = load_json("user_preference")
    preference[0]["shopping_add_onhand"] = add_onhand
    mocked.get(f"{BASE_URL}/api/user-preference/", json=preference)

    result = await client.get_user_preference()

    assert result.shopping_add_onhand is add_onhand
    assert result.username == "alex"


async def test_user_space_is_the_active_one(
    mocked: AiohttpClientMocker, client: TandoorClient
) -> None:
    active = load_json("user_space_all_personal")[0]
    other = active | {"id": 99, "space": 7, "active": False, "household": None}
    mocked.get(f"{BASE_URL}/api/user-space/all_personal/", json=[other, active])

    space = await client.get_user_space()

    assert space.id == active["id"]
    assert space.household is not None
    assert space.household.name == "Home"


async def test_inventory_entries(mocked: AiohttpClientMocker, client: TandoorClient) -> None:
    # The more specific match first: the mocker takes the first whose query is a subset.
    mocked.get(
        f"{BASE_URL}/api/inventory-entry/?empty=1&food_id=8&page_size=200",
        json=load_json("inventory_entry") | {"count": 0, "results": []},
    )
    mocked.get(
        f"{BASE_URL}/api/inventory-entry/?page_size=200",
        json=load_json("inventory_entry"),
    )

    entries = await client.get_inventory_entries()
    assert len(entries) == 9
    assert await client.get_inventory_entries(food_id=8, include_empty=True) == []
    _, url, _ = requested(mocked)[-1]
    assert dict(url.query) == {"food_id": "8", "empty": "1", "page_size": "200"}


async def test_locations_and_units(mocked: AiohttpClientMocker, client: TandoorClient) -> None:
    mocked.get(
        f"{BASE_URL}/api/inventory-location/?page_size=200",
        json=load_json("inventory_location"),
    )
    mocked.get(f"{BASE_URL}/api/unit/?page_size=200", json=load_json("unit"))

    locations = await client.get_inventory_locations()
    units = await client.get_units()

    assert [x.name for x in locations] == ["Fridge", "Freezer", "Cupboard", "Next door's fridge"]
    assert "piece" in {u.name for u in units}
    assert client.base_url == BASE_URL


# -- shopping-list writes (A3) ------------------------------------------------------------------

ENTRY_URL = f"{SHOPPING_URL}1073/"


def recorded_entry(entry_id: int = 1073) -> dict:
    return next(e for e in load_json("shopping_list_entry")["results"] if e["id"] == entry_id)


def sent(mock: AiohttpClientMocker) -> list[tuple[str, str, object]]:
    """Every request made, in order: (method, path, JSON body)."""
    return [(method.upper(), url.path, data) for method, url, data, _ in mock.mock_calls]


async def test_get_one_entry(mocked: AiohttpClientMocker, client: TandoorClient) -> None:
    mocked.get(ENTRY_URL, json=recorded_entry())

    entry = await client.get_shopping_entry(1073)

    assert entry.id == 1073
    assert entry.food.name == "onion"
    assert entry.is_manual is True
    assert sent(mocked) == [("GET", "/api/shopping-list-entry/1073/", None)]


async def test_get_one_entry_that_is_gone(
    mocked: AiohttpClientMocker, client: TandoorClient
) -> None:
    mocked.get(ENTRY_URL, status=404, json={"detail": "No ShoppingListEntry matches the given query."})

    with pytest.raises(TandoorNotFoundError):
        await client.get_shopping_entry(1073)


async def test_count_asks_for_one_entry_and_no_cursor(
    mocked: AiohttpClientMocker, client: TandoorClient
) -> None:
    page = load_json("shopping_list_entry")
    mocked.get(f"{SHOPPING_URL}?page_size=1", json=page | {"results": page["results"][:1]})

    assert await client.get_shopping_count() == 13

    ((_, url, _),) = requested(mocked)
    assert dict(url.query) == {"page_size": "1"}


async def test_count_missing_is_an_error(
    mocked: AiohttpClientMocker, client: TandoorClient
) -> None:
    mocked.get(f"{SHOPPING_URL}?page_size=1", json={"results": []})

    with pytest.raises(TandoorError, match="no count"):
        await client.get_shopping_count()


async def test_create_sends_names_only(mocked: AiohttpClientMocker, client: TandoorClient) -> None:
    mocked.post(SHOPPING_URL, status=201, json=recorded_entry())

    entry = await client.create_shopping_entry("Flour", 500, "g")
    await client.create_shopping_entry("milk", 0, None)

    assert entry.id == 1073
    assert sent(mocked) == [
        (
            "POST",
            "/api/shopping-list-entry/",
            {"food": {"name": "Flour"}, "unit": {"name": "g"}, "amount": 500, "checked": False},
        ),
        (
            "POST",
            "/api/shopping-list-entry/",
            {"food": {"name": "milk"}, "unit": None, "amount": 0, "checked": False},
        ),
    ]


async def test_patch_always_sends_checked_and_never_a_food_id(
    mocked: AiohttpClientMocker, client: TandoorClient
) -> None:
    mocked.patch(ENTRY_URL, json=recorded_entry())

    await client.patch_shopping_entry(1073, checked=False, amount=2.5)
    await client.patch_shopping_entry(1073, checked=True, food_name="red onion")
    await client.patch_shopping_entry(1073, checked=False)

    bodies = [body for _, _, body in sent(mocked)]
    assert bodies == [
        {"checked": False, "amount": 2.5},
        {"checked": True, "food": {"name": "red onion"}},
        {"checked": False},
    ]
    assert all(method == "PATCH" for method, _, _ in sent(mocked))


async def test_bulk_check(mocked: AiohttpClientMocker, client: TandoorClient) -> None:
    mocked.post(
        f"{SHOPPING_URL}bulk/",
        json={
            "ids": [1071, 1073],
            "checked": True,
            "timestamp": "2026-12-08T20:00:01.000000+00:00",
            "shopping_lists_remove_all": False,
        },
    )

    when = await client.bulk_check([1071, 1073], True)

    assert when == datetime(2026, 12, 8, 20, 0, 1, tzinfo=UTC)
    assert sent(mocked) == [
        ("POST", "/api/shopping-list-entry/bulk/", {"ids": [1071, 1073], "checked": True})
    ]


async def test_delete_answers_204_with_no_body(
    mocked: AiohttpClientMocker, client: TandoorClient
) -> None:
    mocked.delete(ENTRY_URL, status=204)

    assert await client.delete_shopping_entry(1073) is True
    assert sent(mocked) == [("DELETE", "/api/shopping-list-entry/1073/", None)]


async def test_delete_of_an_entry_already_gone_counts_as_done(
    mocked: AiohttpClientMocker, client: TandoorClient
) -> None:
    mocked.delete(ENTRY_URL, status=404, json={"detail": "Not found."})

    assert await client.delete_shopping_entry(1073) is False


async def test_403_on_a_write_is_not_an_auth_error(
    mocked: AiohttpClientMocker, client: TandoorClient
) -> None:
    """A read-only token gets 403 on writes, the same as a revoked one: reauth isn't decided here."""
    forbidden = {"detail": "You do not have permission to perform this action."}
    mocked.post(f"{SHOPPING_URL}bulk/", status=403, json=forbidden)
    mocked.patch(ENTRY_URL, status=403, json=forbidden)
    mocked.get(ENTRY_URL, status=403, json=forbidden)

    with pytest.raises(TandoorWriteDenied) as raised:
        await client.bulk_check([1073], True)
    assert not isinstance(raised.value, TandoorAuthError)
    with pytest.raises(TandoorWriteDenied):
        await client.patch_shopping_entry(1073, checked=False, amount=1)
    # A 403 on a read still means the token was refused.
    with pytest.raises(TandoorAuthError):
        await client.get_shopping_entry(1073)


async def test_401_on_a_write_is_an_auth_error(
    mocked: AiohttpClientMocker, client: TandoorClient
) -> None:
    mocked.delete(ENTRY_URL, status=401, json={"detail": "Invalid token."})

    with pytest.raises(TandoorAuthError):
        await client.delete_shopping_entry(1073)


async def test_400_keeps_tandoors_reply(
    mocked: AiohttpClientMocker, client: TandoorClient
) -> None:
    mocked.post(SHOPPING_URL, status=400, json={"amount": ["A valid number is required"]})

    with pytest.raises(TandoorValidationError) as raised:
        await client.create_shopping_entry("milk", 1, None)

    assert "A valid number is required" in raised.value.detail
    assert "A valid number is required" in str(raised.value)


@pytest.mark.parametrize(
    "error", [aiohttp.ClientConnectionError("refused"), TimeoutError()], ids=["refused", "timeout"]
)
async def test_write_cannot_connect(
    mocked: AiohttpClientMocker, client: TandoorClient, error: Exception
) -> None:
    mocked.post(f"{SHOPPING_URL}bulk/", exc=error)

    with pytest.raises(TandoorConnectionError):
        await client.bulk_check([1073], False)


# -- foods, the Pantry and on hand (A4) -----------------------------------------------------------

FOOD_URL = f"{BASE_URL}/api/food/"
PANTRY_URL = f"{BASE_URL}/api/inventory-entry/"


def recorded_food(**changes: object) -> dict:
    """A food as Tandoor's FoodSerializer writes it (the onion in the recorded Pantry)."""
    pantry = load_json("inventory_entry")["results"]
    return next(e["food"] for e in pantry if e["food"]["id"] == 8) | changes


async def test_get_food(mocked: AiohttpClientMocker, client: TandoorClient) -> None:
    mocked.get(f"{FOOD_URL}8/", json=recorded_food(food_onhand=True))

    food = await client.get_food(8)

    assert (food.id, food.name, food.on_hand) == (8, "onion", True)
    assert sent(mocked) == [("GET", "/api/food/8/", None)]


async def test_get_food_that_is_gone(mocked: AiohttpClientMocker, client: TandoorClient) -> None:
    mocked.get(f"{FOOD_URL}8/", status=404, json={"detail": "Not found."})

    with pytest.raises(TandoorNotFoundError):
        await client.get_food(8)


async def test_find_food_by_exact_name_or_plural(
    mocked: AiohttpClientMocker, client: TandoorClient
) -> None:
    page = {
        "count": 3,
        "next": f"{FOOD_URL}?page=2&query=onion",  # never followed: an exact match is on page 1
        "previous": None,
        "results": [
            recorded_food(id=9, name="onion powder", plural_name=None),
            recorded_food(id=8, name="Onion", plural_name="Onions"),
            recorded_food(id=10, name="red onion", plural_name=None),
        ],
    }
    mocked.get(FOOD_URL, json=page)

    assert (await client.find_food("onion")).id == 8
    assert (await client.find_food("  ONIONS ")).id == 8
    assert (await client.find_food("red  onion")).id == 10
    assert await client.find_food("oni") is None
    assert await client.find_food("  ") is None

    queries = [dict(url.query) for _, url, _ in requested(mocked)]
    assert len(queries) == 4  # one page each; the blank name asks nothing
    assert queries[0] == {"query": "onion", "page_size": "50"}
    assert queries[2] == {"query": "red onion", "page_size": "50"}


async def test_create_inventory_entry_sends_ids_with_exact_names(
    mocked: AiohttpClientMocker, client: TandoorClient
) -> None:
    created = load_json("inventory_entry")["results"][1]
    mocked.post(PANTRY_URL, status=201, json=created)
    cupboard = Location(id=3, name="Cupboard", is_freezer=False, household_id=1)

    entry = await client.create_inventory_entry(
        location=cupboard,
        food_id=8,
        food_name="onion",
        unit_name="piece",
        amount=1,
        expires=date(2026, 12, 20),
        note="ha-delivery tesco 123 food 8",
    )
    await client.create_inventory_entry(
        location=cupboard, food_id=None, food_name="zz-new food", unit_name="tin", amount=2.5
    )

    assert entry.id == created["id"]
    assert entry.food is not None and entry.food.name == "onion"
    assert sent(mocked) == [
        (
            "POST",
            "/api/inventory-entry/",
            {
                "inventory_location": {"id": 3, "name": "Cupboard"},
                "food": {"id": 8, "name": "onion"},
                "unit": {"name": "piece"},
                "amount": 1,
                "expires": "2026-12-20",
                "note": "ha-delivery tesco 123 food 8",
            },
        ),
        (
            "POST",
            "/api/inventory-entry/",
            {
                "inventory_location": {"id": 3, "name": "Cupboard"},
                "food": {"name": "zz-new food"},
                "unit": {"name": "tin"},
                "amount": 2.5,
                "expires": None,
                "note": None,
            },
        ),
    ]


async def test_set_food_on_hand(mocked: AiohttpClientMocker, client: TandoorClient) -> None:
    mocked.put(f"{FOOD_URL}batch_update/", json={})

    await client.set_food_on_hand([8], True)
    await client.set_food_on_hand((8, 14), False)

    assert sent(mocked) == [
        ("PUT", "/api/food/batch_update/", {"foods": [8], "on_hand": True}),
        ("PUT", "/api/food/batch_update/", {"foods": [8, 14], "on_hand": False}),
    ]


async def test_set_food_on_hand_with_a_read_only_token(
    mocked: AiohttpClientMocker, client: TandoorClient
) -> None:
    mocked.put(f"{FOOD_URL}batch_update/", status=403, json={"detail": "Forbidden."})

    with pytest.raises(TandoorWriteDenied):
        await client.set_food_on_hand([8], True)
