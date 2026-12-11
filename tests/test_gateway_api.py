"""The gateway client against the fake gateway: shapes, request rules and every error class."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import aiohttp
import pytest
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from custom_components.tandoor_groceries.gateway.api import (
    GatewayAuthError,
    GatewayBusy,
    GatewayClient,
    GatewayConflict,
    GatewayConnectionError,
    GatewayError,
    GatewayJobLost,
    GatewayModeCapped,
    GatewayNotImplemented,
    GatewayNotSupported,
    GatewayOverLimit,
    GatewayRequestError,
    GatewayTimeout,
    GatewayUpstreamError,
    PrepareLine,
    clean_query,
    json_money,
    prepare_body,
)
from custom_components.tandoor_groceries.gateway.models import (
    PrepareResult,
    UnitPrice,
    listed_retailers,
)

from .fake_gateway import GATEWAY_TOKEN, GATEWAY_URL, FakeGateway

FINGERPRINT = "ab" * 32


@pytest.fixture
def gateway(aioclient_mock: AiohttpClientMocker) -> FakeGateway:
    """The fake gateway at GATEWAY_URL."""
    fake = FakeGateway()
    fake.register(aioclient_mock)
    return fake


@pytest.fixture
async def gw(aioclient_mock: AiohttpClientMocker) -> AsyncIterator[GatewayClient]:
    """A GatewayClient whose HTTP goes to ``aioclient_mock``."""
    session = aioclient_mock.create_session(asyncio.get_running_loop())
    try:
        yield GatewayClient(session, GATEWAY_URL + "/", GATEWAY_TOKEN)
    finally:
        await session.close()


def body(**overrides: Any) -> dict[str, Any]:
    """A valid prepare body for the fake shop."""
    args: dict[str, Any] = {
        "approval_id": "c1-test-0001",
        "fingerprint": FINGERPRINT,
        "approved_total": Decimal("5.64"),
        "limit": Decimal(100),
        "lines": [PrepareLine("fake-mince-500g", 1, Decimal("3.99")),
                  PrepareLine("fake-milk-4pt", 1, Decimal("1.65"))],
        "mode": "dry",
    }
    args.update(overrides)
    return prepare_body("fake", **args)


# -- reads ----------------------------------------------------------------------------------------


async def test_health(gateway: FakeGateway, gw: GatewayClient) -> None:
    health = await gw.health()

    assert health.mode_cap == "trolley"
    assert health.max_order_gbp == Decimal(150)
    assert health.revision == "e50a0dc"
    assert health.retailers["fake"].login == "ok"
    assert health.retailers["tesco"].login == "missing"
    assert health.retailers["sainsburys"].login == "ok"

    gateway.logins["sainsburys"] = None
    health = await gw.health()
    assert health.retailers["sainsburys"].login is None  # before its first check
    assert health.retailers["sainsburys"].last_check is None


@pytest.mark.parametrize(
    ("logins", "current", "listed"),
    [
        ({}, None, {"fake": "Fake shop", "sainsburys": "Sainsbury's"}),
        ({"tesco": "expired", "ocado": "error"}, None,
         {"fake": "Fake shop", "tesco": "Tesco", "sainsburys": "Sainsbury's", "ocado": "Ocado"}),
        ({"sainsburys": None}, None, {"fake": "Fake shop"}),
        ({"fake": "missing"}, None, {"fake": "Fake shop", "sainsburys": "Sainsbury's"}),
        ({}, "tesco", {"fake": "Fake shop", "sainsburys": "Sainsbury's", "tesco": "Tesco"}),
        ({}, "sainsburys", {"fake": "Fake shop", "sainsburys": "Sainsbury's"}),
        ({}, "waitrose",
         {"fake": "Fake shop", "sainsburys": "Sainsbury's", "waitrose": "waitrose"}),
    ],
    ids=["default", "expired and error", "not checked yet", "fake shop", "chosen kept",
         "chosen listed once", "chosen unknown"],
)
async def test_listed_retailers(
    gateway: FakeGateway,
    gw: GatewayClient,
    logins: dict[str, str | None],
    current: str | None,
    listed: dict[str, str],
) -> None:
    gateway.logins |= logins

    assert listed_retailers(await gw.health(), current) == listed


async def test_listed_retailers_leave_out_switched_off_shops(
    gateway: FakeGateway, gw: GatewayClient
) -> None:
    health = gateway.health()
    health["retailers"]["sainsburys"]["enabled"] = False
    health["retailers"]["fake"]["enabled"] = False
    gateway.health = lambda: health  # type: ignore[method-assign]

    assert listed_retailers(await gw.health()) == {}
    assert listed_retailers(await gw.health(), "sainsburys") == {"sainsburys": "Sainsbury's"}
    assert listed_retailers(None, "fake") == {"fake": "fake"}


async def test_every_request_carries_the_token(
    aioclient_mock: AiohttpClientMocker, gateway: FakeGateway, gw: GatewayClient
) -> None:
    await gw.health()
    await gw.slots("fake")

    assert all(
        call[3]["Authorization"] == f"Bearer {GATEWAY_TOKEN}" for call in aioclient_mock.mock_calls
    )
    assert str(aioclient_mock.mock_calls[1][1]) == f"{GATEWAY_URL}/v1/slots?provider=fake"


async def test_a_wrong_token_is_an_auth_error(
    aioclient_mock: AiohttpClientMocker, gateway: FakeGateway
) -> None:
    session = aioclient_mock.create_session(asyncio.get_running_loop())
    try:
        client = GatewayClient(session, GATEWAY_URL, "not-the-token")
        with pytest.raises(GatewayAuthError) as err:
            await client.health()
    finally:
        await session.close()
    assert err.value.status == 401


async def test_search_batch_in_query_order(gateway: FakeGateway, gw: GatewayClient) -> None:
    results = await gw.search_batch("fake", ["olive oil", "  onion ", "unicorn"])

    assert [r.query for r in results] == ["olive oil", "onion", "unicorn"]
    oil = results[0].candidates
    assert [c.product_uid for c in oil] == ["fake-olive-oil-500ml", "fake-olive-oil-1l"]
    assert oil[0].price == Decimal("4.5")
    assert oil[0].unit_price == UnitPrice("litre", Decimal("9.0"))
    assert oil[0].size == "500ml"
    assert oil[1].size is None
    assert oil[1].in_stock is None  # unknown, not False
    # Catalogue order, at most 5.
    assert [c.product_uid for c in results[1].candidates] == [
        "fake-onions-3", "fake-onion-loose", "fake-onions-1kg", "fake-red-onions-3",
    ]
    assert results[2].candidates == ()
    assert gateway.calls("/v1/search-batch") == [
        {"provider": "fake", "queries": ["olive oil", "onion", "unicorn"], "limit": 5}
    ]


async def test_search_splits_more_than_60_queries(gateway: FakeGateway, gw: GatewayClient) -> None:
    queries = [f"word{i}" for i in range(61)] + ["milk"]

    results = await gw.search_batch("fake", queries, limit=2)

    sent = gateway.calls("/v1/search-batch")
    assert [len(b["queries"]) for b in sent] == [60, 2]
    assert [r.query for r in results] == queries
    assert [c.product_uid for c in results[-1].candidates] == ["fake-milk-4pt", "fake-milk-1pt"]


async def test_search_query_error_uses_code(gateway: FakeGateway, gw: GatewayClient) -> None:
    gateway.query_errors["garlic"] = {
        "status": 502, "code": "upstream", "kind": "outage", "message": "The shop is down.",
    }

    results = await gw.search_batch("fake", ["garlic", "milk"])

    assert results[0].error is not None
    assert (results[0].error.status, results[0].error.code, results[0].error.kind) == (
        502, "upstream", "outage",
    )
    assert results[0].candidates == ()
    assert results[1].error is None


async def test_search_where_every_query_fails_raises(
    gateway: FakeGateway, gw: GatewayClient
) -> None:
    gateway.query_errors["garlic"] = {
        "status": 502, "code": "upstream", "kind": "waf", "message": "A captcha.",
    }
    with pytest.raises(GatewayUpstreamError) as err:
        await gw.search_batch("fake", ["garlic"])
    assert err.value.kind == "waf"


@pytest.mark.parametrize("query", ["", "   ", "\x00\x01"])
async def test_empty_queries_are_refused(gw: GatewayClient, query: str) -> None:
    with pytest.raises(ValueError):
        await gw.search_batch("fake", [query])


def test_queries_are_cleaned() -> None:
    assert clean_query(" loose\tbrown\nonions ") == "loose brown onions"
    assert len(clean_query("x" * 300)) == 200


async def test_lookup_found_and_missing(gateway: FakeGateway, gw: GatewayClient) -> None:
    found = await gw.lookup("fake", ["fake-milk-2pt", "fake-gone", "fake-milk-2pt"])

    assert list(found) == ["fake-milk-2pt", "fake-gone"]
    assert found["fake-milk-2pt"].found
    assert found["fake-milk-2pt"].product is not None
    assert found["fake-milk-2pt"].product.price == Decimal("1.25")
    assert not found["fake-gone"].found
    assert found["fake-gone"].product is None
    assert gateway.calls("/v1/products/lookup") == [
        {"provider": "fake", "product_uids": ["fake-milk-2pt", "fake-gone"]}
    ]


async def test_lookup_splits_more_than_100_ids(gateway: FakeGateway, gw: GatewayClient) -> None:
    uids = [f"fake-x{i}" for i in range(150)]

    found = await gw.lookup("fake", uids)

    assert [len(b["product_uids"]) for b in gateway.calls("/v1/products/lookup")] == [100, 50]
    assert list(found) == uids


async def test_slots_basket_orders_and_store_number(
    gateway: FakeGateway, gw: GatewayClient
) -> None:
    gateway.trolley = {"fake-milk-2pt": 2}

    slots = await gw.slots("fake")
    basket = await gw.basket("fake")
    store = await gw.store_number("sainsburys")
    orders = await gw.orders("fake", since=datetime(2026, 12, 8, 19, tzinfo=UTC))

    assert slots.slots[0].price == Decimal("1.5")
    assert slots.slots[0].start_time == "2026-12-10T08:00:00.000Z"
    assert not slots.slots[1].available
    assert basket.items[0].quantity == 2
    assert basket.items[0].total_price == Decimal("2.5")
    assert basket.total_cost == Decimal("2.5")
    assert basket.amend is None
    assert basket.gateway is None
    assert store.store_number == "0560"
    assert orders.orders == ()
    assert orders.upcoming_listed is None
    assert gateway.calls("/v1/orders") == [
        {"provider": "fake", "since": "2026-12-08T19:00:00+00:00"}
    ]


# -- request bodies -------------------------------------------------------------------------------


def test_prepare_body_is_exactly_the_documented_keys() -> None:
    sent = body()

    assert sent == {
        "provider": "fake",
        "approval": {
            "id": "c1-test-0001", "fingerprint": FINGERPRINT, "approved_total": 5.64,
            "limit": 100.0,
        },
        "lines": [
            {"product_uid": "fake-mince-500g", "qty": 1, "price": 3.99},
            {"product_uid": "fake-milk-4pt", "qty": 1, "price": 1.65},
        ],
        "mode": "dry",
    }
    # JSON numbers, never Decimal.
    assert all(type(x["price"]) is float for x in sent["lines"])


@pytest.mark.parametrize(
    "overrides",
    [
        {"lines": [PrepareLine("fake-milk-4pt", 0)]},
        {"lines": [PrepareLine("fake-milk-4pt", 100)]},
        {"lines": [PrepareLine("fake-milk-4pt", 1.5)]},  # type: ignore[arg-type]
        {"lines": [PrepareLine("fake-milk-4pt", 1), PrepareLine("fake-milk-4pt", 2)]},
        {"lines": []},
        {"lines": [PrepareLine("fake milk", 1)]},
        {"fingerprint": "not-hex"},
        {"approval_id": "has space"},
        {"mode": "everything"},
        {"limit": 0},
    ],
)
def test_prepare_body_refuses_what_the_gateway_refuses(overrides: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        body(**overrides)


def test_money_has_at_most_two_decimals() -> None:
    assert json_money(Decimal("3.999")) == 4.0
    assert json_money(Decimal("1.005")) == 1.01
    assert json_money(2) == 2.0
    with pytest.raises(ValueError):
        json_money("lots")


async def test_prepare_and_wait(gateway: FakeGateway, gw: GatewayClient) -> None:
    started = await gw.prepare(body())
    job = await gw.wait_job(started.job_id, interval=0)
    result = PrepareResult.from_api(job.result or {})

    assert started.kind == "prepare"
    assert started.mode == "dry"
    assert job.status == "done"
    assert result.mode == "dry"
    assert not result.written
    assert result.would_fill == {"items": 2, "lines": 2, "total": 5.64}
    assert result.repriced_total == Decimal("5.64")
    assert result.trolley_total is None
    assert result.lines[0].approved_price == Decimal("3.99")
    assert gateway.trolley == {}


async def test_prepare_refuses_a_hand_made_body(gw: GatewayClient) -> None:
    sent = body()
    sent["approval"]["note"] = "hi"
    with pytest.raises(ValueError):
        await gw.prepare(sent)


async def test_clear_book_slot_and_the_fake_routes(
    gateway: FakeGateway, gw: GatewayClient
) -> None:
    gateway.trolley = {"fake-eggs-6": 1}

    order = await gw.fake_place_order("c1-test-0001")
    changed = await gw.fake_state(prices={"fake-eggs-6": Decimal("2.40")}, fault=None)
    booked = await gw.wait_job(
        (await gw.book_slot("fake", "fake-2026-12-10-08", "c1-test-0001")).job_id, interval=0
    )
    cleared = await gw.clear("fake", "c1-test-0001")

    assert order.order_id == "fake-order-0001"
    assert order.items[0].product_uid == "fake-eggs-6"
    assert order.total == Decimal("2.1")
    assert changed == ("prices", "fault")
    assert gateway.fake_state_bodies == [{"prices": {"fake-eggs-6": 2.4}, "fault": None}]
    assert booked.result is not None and booked.result["slot_id"] == "fake-2026-12-10-08"
    assert gateway.calls("/v1/book-slot") == [
        {"provider": "fake", "slot_id": "fake-2026-12-10-08", "approval_id": "c1-test-0001",
         "mode": "live"}
    ]
    assert cleared.kind == "clear"
    assert gateway.calls("/v1/clear") == [{"provider": "fake", "approval_id": "c1-test-0001"}]


# -- jobs -----------------------------------------------------------------------------------------


async def test_wait_job_polls_until_done(gateway: FakeGateway, gw: GatewayClient) -> None:
    started = await gw.prepare(body())
    gateway.running_polls[started.job_id] = 2

    job = await gw.wait_job(started.job_id, interval=0)

    assert job.status == "done"
    assert len(gateway.calls(f"/v1/jobs/{started.job_id}")) == 3


async def test_wait_job_gives_up(gateway: FakeGateway, gw: GatewayClient) -> None:
    started = await gw.prepare(body())
    gateway.running_polls[started.job_id] = 100

    with pytest.raises(GatewayTimeout):
        await gw.wait_job(started.job_id, interval=0, timeout=0)


async def test_a_lost_job(gateway: FakeGateway, gw: GatewayClient) -> None:
    with pytest.raises(GatewayJobLost) as err:
        await gw.wait_job("0123456789abcdef", interval=0)
    assert err.value.status == 404


@pytest.mark.parametrize(
    ("error", "cls", "check"),
    [
        (
            {"status": 422, "code": "over_limit", "message": "Over.", "total": 160.5,
             "limit": 150, "max_order_gbp": 150},
            GatewayOverLimit,
            lambda e: e.total == Decimal("160.5") and e.limit == Decimal(150),
        ),
        (
            {"status": 502, "code": "upstream", "message": "Logged out.", "kind": "auth",
             "provider": "fake"},
            GatewayUpstreamError,
            lambda e: e.kind == "auth",
        ),
        (
            {"status": 409, "code": "order_amend", "message": "Amending.", "order_id": "o1"},
            GatewayConflict,
            lambda e: e.code == "order_amend" and e.details["order_id"] == "o1",
        ),
        (
            {"status": 504, "code": "timeout", "message": "Too long."},
            GatewayTimeout,
            lambda e: e.code == "timeout",
        ),
        (
            {"status": 404, "code": "not_found", "message": "No such slot."},
            GatewayRequestError,
            lambda e: e.code == "not_found",
        ),
        (
            {"status": 500, "code": "internal_error", "message": "The job failed unexpectedly."},
            GatewayError,
            lambda e: type(e) is GatewayError,
        ),
    ],
)
async def test_a_failed_job_raises_by_its_code(
    gateway: FakeGateway, gw: GatewayClient, error: dict[str, Any], cls: type, check: Any
) -> None:
    started = await gw.prepare(body())
    gateway.fail_job(started.job_id, error)

    with pytest.raises(cls) as err:
        await gw.wait_job(started.job_id, interval=0)

    assert err.value.status == error["status"]
    assert str(err.value) == error["message"]
    assert err.value.details["failed_job_id"] == started.job_id
    assert check(err.value)


# -- errors ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "reply", "cls", "check"),
    [
        (403, {"error": "retailer_disabled", "message": "Off.", "provider": "tesco"},
         GatewayNotSupported, lambda e: e.code == "retailer_disabled"),
        (400, {"error": "not_supported", "message": "Ocado can't."},
         GatewayNotSupported, lambda e: e.code == "not_supported"),
        (400, {"error": "bad_request", "message": "lines[0].qty: bad", "field": "lines[0].qty"},
         GatewayRequestError, lambda e: e.details["field"] == "lines[0].qty"),
        (413, {"error": "body_too_large", "message": "Big.", "limit_bytes": 65536},
         GatewayRequestError, lambda e: e.code == "body_too_large"),
        (412, {"error": "mode_not_allowed", "message": "Capped.", "requested": "live",
               "mode_cap": "dry"},
         GatewayModeCapped, lambda e: (e.requested, e.mode_cap) == ("live", "dry")),
        (412, {"error": "mode_not_allowed", "message": "Capped.", "required": "trolley",
               "mode_cap": "dry"},
         GatewayModeCapped, lambda e: (e.required, e.requested) == ("trolley", None)),
        (501, {"error": "not_implemented", "message": "C6.", "mode": "pay"},
         GatewayNotImplemented, lambda e: e.code == "not_implemented"),
        (422, {"error": "over_limit", "message": "Over.", "total": 200, "limit": 150,
               "approval_limit": 180, "max_order_gbp": 150},
         GatewayOverLimit, lambda e: (e.total, e.max_order_gbp) == (Decimal(200), Decimal(150))),
        (423, {"error": "busy", "message": "Busy.", "reason": "running", "running": "prepare",
               "job_id": "00000000000000aa"},
         GatewayBusy, lambda e: (e.reason, e.job_id) == ("running", "00000000000000aa")),
        (423, {"error": "busy", "message": "Wait.", "reason": "too_soon", "retry_after_s": 240},
         GatewayBusy, lambda e: (e.reason, e.retry_after_s, e.job_id) == ("too_soon", 240, None)),
        (409, {"error": "trolley_not_empty", "message": "Full.",
               "trolley": {"items": [], "total_quantity": 3, "total": 4.5}},
         GatewayConflict, lambda e: e.code == "trolley_not_empty" and "trolley" in e.details),
        (502, {"error": "upstream", "message": "Captcha.", "kind": "waf", "provider": "fake"},
         GatewayUpstreamError, lambda e: e.kind == "waf"),
        (500, {"error": "internal_error"},
         GatewayError, lambda e: type(e) is GatewayError and e.code == "internal_error"),
        (503, None, GatewayError, lambda e: type(e) is GatewayError and e.status == 503),
    ],
)
async def test_error_replies_become_their_classes(
    gateway: FakeGateway, gw: GatewayClient, status: int, reply: Any, cls: type, check: Any
) -> None:
    gateway.fail_next("/v1/prepare", status, reply)

    with pytest.raises(cls) as err:
        await gw.prepare(body())

    assert err.value.status == status
    assert check(err.value)


async def test_a_reply_without_its_fields_is_a_gateway_error(
    gateway: FakeGateway, gw: GatewayClient
) -> None:
    gateway.fail_next("/v1/basket", 200, {"items": "nope"})
    with pytest.raises(GatewayError, match="basket"):
        await gw.basket("fake")

    gateway.fail_next("/v1/products/lookup", 200, {"provider": "fake", "products": [{}]})
    with pytest.raises(GatewayError, match="lookup"):
        await gw.lookup("fake", ["fake-milk-4pt"])

    gateway.fail_next("/v1/health", 200, ["not", "an", "object"])
    with pytest.raises(GatewayError, match="not a JSON object"):
        await gw.health()


@pytest.mark.parametrize("exc", [aiohttp.ClientConnectionError("refused"), TimeoutError()])
async def test_connection_failures(
    aioclient_mock: AiohttpClientMocker, gw: GatewayClient, exc: Exception
) -> None:
    aioclient_mock.get(f"{GATEWAY_URL}/v1/health", exc=exc)

    with pytest.raises(GatewayConnectionError):
        await gw.health()
