"""Contract test: the Python client and the basket builder against the real gateway code.

Opt in with ``GATEWAY_CHECKOUT=../open-supermarkets-c1a uv run pytest -m live
tests/test_gateway_contract.py``. GATEWAY_CHECKOUT is a checkout of the fork's ``swanyard``
branch, built with ``npm ci`` (PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1) and ``npx tsc -p swanyard``.
Without it, or without Node, the test is skipped.

Each test starts its own gateway on this Mac and stops it at the end:

- on 127.0.0.1 and a free port, with a throwaway token made here;
- with HOME, GATEWAY_DATA_DIR and GATEWAY_AUDIT_LOG in a temporary folder, so it finds no
  supermarket login: its start-up login check then says "missing" without calling any shop
  (swanyard/retailers/real.ts, runCheck: no session file, no network call);
- in a clean environment: no SAINSBURYS_* settings, nothing from this shell but PATH;
- with GATEWAY_FAKE_SHOP=on, GATEWAY_MAX_MODE=trolley and GATEWAY_LOGIN_CHECK_HOURS=24.

Only the fake shop (``provider: "fake"``) is ever asked for anything. Two tests, two gateways:
the 5-minute prepare rule is kept on disk, so the dry run and the trolley run need one each.
"""

from __future__ import annotations

import asyncio
import os
import secrets
import shutil
import socket
import subprocess
import time
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import aiohttp
import pytest

from custom_components.tandoor_groceries.basket.builder import Proposal, async_build_proposal
from custom_components.tandoor_groceries.basket.matching import Flag
from custom_components.tandoor_groceries.basket.memory import RememberedProduct
from custom_components.tandoor_groceries.gateway.api import (
    GatewayAuthError,
    GatewayClient,
    GatewayConflict,
    GatewayJobLost,
    GatewayModeCapped,
    GatewayNotSupported,
    GatewayOverLimit,
    GatewayRequestError,
    GatewayUpstreamError,
    PrepareLine,
    prepare_body,
)
from custom_components.tandoor_groceries.gateway.models import PrepareResult, listed_retailers
from custom_components.tandoor_groceries.shopping.merge import ShoppingLine
from custom_components.tandoor_groceries.tandoor.models import Food

# pytest-homeassistant blocks sockets in tests; socket_enabled lifts that. The gateway listens on
# 127.0.0.1 only, and only the fake shop is used.
pytestmark = [pytest.mark.live, pytest.mark.usefixtures("socket_enabled")]

FAKE = "fake"
REAL_RETAILERS = ("tesco", "sainsburys", "ocado")
START_TIMEOUT = 30.0


def gateway_script() -> Path:
    """The built gateway in GATEWAY_CHECKOUT, or skip."""
    checkout = os.environ.get("GATEWAY_CHECKOUT")
    if not checkout:
        pytest.skip("GATEWAY_CHECKOUT is not set")
    script = Path(checkout).expanduser().resolve() / "swanyard/dist/swanyard/gateway.js"
    if not script.is_file():
        pytest.skip(f"No built gateway at {script} (npm ci; npx tsc -p swanyard)")
    return script


@dataclass
class Gateway:
    url: str
    token: str
    log: Path

    def log_tail(self) -> str:
        return "\n".join(self.log.read_text(errors="replace").splitlines()[-20:])


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture
def gateway(socket_enabled: None, tmp_path: Path) -> Iterator[Gateway]:
    """A real gateway on 127.0.0.1 for this test only; stopped afterwards whatever happens."""
    script = gateway_script()
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is not installed")

    home = tmp_path / "home"
    data = tmp_path / "data"
    home.mkdir()
    data.mkdir()
    token = secrets.token_hex(32)
    port = free_port()
    # A clean environment: nothing from this shell but a PATH for Node.
    env = {
        "PATH": f"{Path(node).parent}:/usr/bin:/bin",
        "HOME": str(home),
        "GATEWAY_TOKEN": token,
        "GATEWAY_HOST": "127.0.0.1",
        "GATEWAY_PORT": str(port),
        "GATEWAY_DATA_DIR": str(data),
        "GATEWAY_AUDIT_LOG": str(data / "audit.jsonl"),
        "GATEWAY_FAKE_SHOP": "on",
        "GATEWAY_MAX_MODE": "trolley",
        "GATEWAY_LOGIN_CHECK_HOURS": "24",
        "PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD": "1",
    }
    assert not any(key.startswith("SAINSBURYS_") for key in env)
    assert not list(home.iterdir())  # no supermarket login anywhere under HOME

    log = tmp_path / "gateway.log"
    with log.open("wb") as out:
        proc = subprocess.Popen(
            [node, str(script)], cwd=tmp_path, env=env, stdout=out, stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
        )
    gw = Gateway(f"http://127.0.0.1:{port}", token, log)
    try:
        deadline = time.monotonic() + START_TIMEOUT
        while True:
            if proc.poll() is not None:
                pytest.fail(f"The gateway stopped with code {proc.returncode}:\n{gw.log_tail()}")
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                    break
            except OSError:
                if time.monotonic() > deadline:
                    pytest.fail(f"The gateway didn't start:\n{gw.log_tail()}")
                time.sleep(0.1)
        yield gw
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=10)


@pytest.fixture
async def client(gateway: Gateway) -> AsyncIterator[GatewayClient]:
    async with aiohttp.ClientSession() as session:
        yield GatewayClient(session, gateway.url, gateway.token)


# -- helpers ----------------------------------------------------------------------------------


def line(food_id: int, name: str, need: float, unit: str | None = None) -> ShoppingLine:
    return ShoppingLine(
        food=Food(id=food_id, name=name), unit=unit or "piece",
        is_count_unit=unit is None, checked=False, need=need, have=0.0, buy=need,
        check_units=False, entries=(),
    )


class Memory:
    def __init__(self, records: dict[int, RememberedProduct]) -> None:
        self.records = records

    def get(self, retailer: str, food_id: int) -> RememberedProduct | None:
        return self.records.get(food_id) if retailer == FAKE else None

    def pack_choice(self, food_id: int) -> None:
        return None

    def search_words(self, food_id: int) -> None:
        return None


# Foods whose choice is the same in the gateway's first 8 fake products and in the 30.
MINCE = line(12, "mince", 500, "g")
SPAGHETTI = line(20, "spaghetti", 500, "g")
BANANAS = line(30, "bananas", 5)
MILK = line(80, "milk", 2, "l")
EGGS = line(70, "eggs", 6)
ONION = line(8, "onion", 3)


async def ready(client: GatewayClient) -> None:
    """Wait for the start-up login checks (no session files: instant, no network)."""
    for _ in range(50):
        health = await client.health()
        if all(health.retailers[r].login is not None for r in REAL_RETAILERS):
            return
        await asyncio.sleep(0.1)
    pytest.fail("The start-up login checks didn't finish")


async def build(client: GatewayClient, lines: list[ShoppingLine], memory: Memory) -> Proposal:
    return await async_build_proposal(client, memory, FAKE, lines)


# -- the tests --------------------------------------------------------------------------------


async def test_reads_a_dry_prepare_and_every_refusal(
    gateway: Gateway, client: GatewayClient
) -> None:
    await ready(client)

    # Health: the fake shop, and the real shops' logins missing (checked without a call).
    health = await client.health()
    assert health.status == "ok"
    assert health.mode_cap == "trolley"
    assert health.max_order_gbp == Decimal(150)
    assert health.retailers[FAKE].login == "ok"
    assert health.retailers[FAKE].enabled
    for retailer in REAL_RETAILERS:
        status = health.retailers[retailer]
        assert (status.enabled, status.login, status.kind) == (True, "missing", None), retailer
        assert status.last_check is not None
    # So Home Assistant offers only the fake shop.
    assert list(listed_retailers(health)) == [FAKE]

    # Search, in query order, with exact money; an unknown food has no candidates and no error.
    mince, milk, unicorn = await client.search_batch(FAKE, ["mince", "milk", "unicorn"])
    assert (mince.query, milk.query, unicorn.query) == ("mince", "milk", "unicorn")
    first = mince.candidates[0]
    assert (first.product_uid, first.price, first.size) == ("fake-mince-500g", Decimal("3.99"),
                                                            "500g")
    assert first.unit_price is not None and first.unit_price.price == Decimal("7.98")
    assert first.currency == "GBP"
    assert first.gtin == "02000000000039"
    assert first.shelf_life_days == 4
    assert milk.candidates[0].product_uid == "fake-milk-4pt"
    assert unicorn.candidates == () and unicorn.error is None
    cheddar = (await client.search_batch(FAKE, ["mature cheddar"]))[0].candidates[0]
    assert cheddar.in_stock is False

    # Lookup: a miss is only {product_uid, found: false}.
    found = await client.lookup(FAKE, ["fake-eggs-6", "fake-gone"])
    assert found["fake-eggs-6"].found
    assert found["fake-eggs-6"].product is not None
    assert found["fake-eggs-6"].product.price == Decimal("2.1")
    assert not found["fake-gone"].found and found["fake-gone"].product is None

    # Slots (cached for 10 minutes), the empty trolley, no orders.
    slots = await client.slots(FAKE)
    assert not slots.from_cache
    assert len(slots.slots) == 12
    assert any(not s.available for s in slots.slots)
    assert all(s.price is not None and s.slot_id for s in slots.slots)
    assert (await client.slots(FAKE)).from_cache
    basket = await client.basket(FAKE)
    assert (basket.items, basket.total_cost, basket.amend, basket.gateway) == (
        (), Decimal(0), None, None,
    )
    orders = await client.orders(FAKE)
    assert (orders.orders, orders.upcoming_listed) == ((), None)

    # The shop failing: bot protection, and its login gone.
    assert await client.fake_state(fault="waf") == ("fault",)
    with pytest.raises(GatewayUpstreamError) as upstream:
        await client.search_batch(FAKE, ["milk"])
    assert (upstream.value.status, upstream.value.kind) == (502, "waf")
    await client.fake_state(fault=None, login="expired")
    with pytest.raises(GatewayUpstreamError) as upstream:
        await client.basket(FAKE)
    assert upstream.value.kind == "auth"
    assert list(listed_retailers(await client.health())) == [FAKE]  # whatever its login
    await client.fake_state(login="ok")

    # Things the fake shop can't do, retailers it doesn't know.
    with pytest.raises(GatewayNotSupported) as unsupported:
        await client.store_number(FAKE)
    assert unsupported.value.code == "not_supported"
    with pytest.raises(GatewayRequestError) as bad:
        await client.basket("nosuch")
    assert bad.value.code == "unknown_provider"

    # The basket, built against the real gateway: memory first, then search.
    memory = Memory({
        EGGS.food.id: RememberedProduct("fake-eggs-6", "Fake Free Range Eggs 6 Pack"),
        ONION.food.id: RememberedProduct("fake-gone", "Gone", hint="onion"),
    })
    proposal = await build(client, [MINCE, MILK, SPAGHETTI, EGGS, ONION], memory)
    chosen = {x.food_ids: (x.product_uid, x.qty, x.source) for x in proposal.lines}
    assert chosen[(MINCE.food.id,)] == ("fake-mince-500g", 1, "search")
    assert chosen[(MILK.food.id,)] == ("fake-milk-4pt", 1, "search")
    assert chosen[(SPAGHETTI.food.id,)] == ("fake-spaghetti-500g", 1, "search")
    assert chosen[(EGGS.food.id,)] == ("fake-eggs-6", 1, "memory")
    onion = next(x for x in proposal.lines if x.food_ids == (ONION.food.id,))
    assert Flag.USUAL_UNAVAILABLE in onion.flags and onion.source == "search"
    assert proposal.unmatched == ()
    approval = f"c1a-contract-{secrets.token_hex(4)}"

    # Refused before any job starts, so the 5-minute window doesn't start either.
    await client.fake_state(trolley={"fake-bananas-5": 1})
    with pytest.raises(GatewayConflict) as conflict:
        await client.prepare(proposal.prepare_body(approval, "dry", 150))
    assert conflict.value.code == "trolley_not_empty"
    assert conflict.value.details["trolley"]["total_quantity"] == 1
    assert await client.fake_state(reset=True) == ("reset",)

    over = prepare_body(FAKE, approval_id=approval, fingerprint=proposal.fingerprint,
                        approved_total=Decimal("200.00"), limit=Decimal(150),
                        lines=[PrepareLine("fake-mince-500g", 1, Decimal("3.99"))], mode="dry")
    with pytest.raises(GatewayOverLimit) as over_limit:
        await client.prepare(over)
    assert (over_limit.value.total, over_limit.value.limit) == (Decimal(200), Decimal(150))

    for mode in ("live", "pay"):  # above the cap; pay would be 501 only with a cap of pay
        with pytest.raises(GatewayModeCapped) as capped:
            await client.prepare(proposal.prepare_body(approval, mode, 150))
        assert (capped.value.status, capped.value.requested, capped.value.mode_cap) == (
            412, mode, "trolley",
        )

    # A dry prepare, through wait_job.
    started = await client.prepare(proposal.prepare_body(approval, "dry", 150))
    assert (started.kind, started.mode, started.provider) == ("prepare", "dry", FAKE)
    job = await client.wait_job(started.job_id, interval=0.2, timeout=30)
    assert (job.kind, job.approval_id, job.mode) == ("prepare", approval, "dry")
    result = PrepareResult.from_api(job.result or {})
    assert result.mode == "dry" and not result.written
    assert result.fingerprint == proposal.fingerprint
    assert result.approved_total == proposal.total
    assert result.repriced_total == proposal.total
    assert result.would_fill == {
        "items": sum(x.qty for x in proposal.lines), "lines": len(proposal.lines),
        "total": float(proposal.total),
    }
    assert (result.trolley_total, result.drift_pct, result.difference) == (None, 0, 0)
    assert (result.needs_reapproval, result.reasons) == (False, ())
    assert {x.product_uid: (x.qty, x.approved_price, x.current_price, x.status)
            for x in result.lines} == {
        x.product_uid: (x.qty, x.unit_price, x.unit_price, "ok") for x in proposal.lines
    }
    assert (await client.basket(FAKE)).items == ()  # dry wrote nothing

    # Dry runs are not spaced (gateway 0.2.6): another one at once is accepted, as every
    # Approve needs one. Only a prepare that can write waits 5 minutes (the trolley test).
    again = await client.prepare(proposal.prepare_body(f"{approval}-again", "dry", 150))
    second = await client.wait_job(again.job_id, interval=0.2, timeout=30)
    assert PrepareResult.from_api(second.result or {}).fingerprint == proposal.fingerprint

    # Jobs it never had; trolleys it never filled; slots it may not book at this cap.
    with pytest.raises(GatewayJobLost):
        await client.job("0123456789abcdef")
    with pytest.raises(GatewayConflict) as not_ours:
        await client.clear(FAKE, approval)
    assert not_ours.value.code == "not_ours"
    with pytest.raises(GatewayModeCapped) as needs_live:
        await client.book_slot(FAKE, slots.slots[0].slot_id or "", approval)
    assert (needs_live.value.required, needs_live.value.mode_cap) == ("live", "trolley")

    # A wrong token.
    async with aiohttp.ClientSession() as session:
        with pytest.raises(GatewayAuthError):
            await GatewayClient(session, gateway.url, secrets.token_hex(32)).health()


async def test_a_trolley_prepare_an_order_and_the_order_list(
    gateway: Gateway, client: GatewayClient
) -> None:
    await ready(client)
    proposal = await build(client, [MINCE, SPAGHETTI, BANANAS], Memory({}))
    assert [(x.product_uid, x.qty) for x in proposal.lines] == [
        ("fake-mince-500g", 1), ("fake-spaghetti-500g", 1), ("fake-bananas-5", 1),
    ]
    assert proposal.total == Decimal("5.69")
    approval = f"c1a-contract-{secrets.token_hex(4)}"

    started = await client.prepare(proposal.prepare_body(approval, "trolley", 150))
    job = await client.wait_job(started.job_id, interval=0.2, timeout=30)
    result = PrepareResult.from_api(job.result or {})
    assert (result.mode, result.written, result.over_limit) == ("trolley", True, False)
    assert result.trolley_total == proposal.total
    assert result.filled == {"items": 3, "lines": 3, "total": 5.69}
    assert (result.needs_reapproval, result.reasons, result.missing, result.extra) == (
        False, (), (), (),
    )
    assert all(x.in_trolley == x.qty and x.status == "ok" for x in result.lines)

    basket = await client.basket(FAKE)
    assert {i.product_uid: i.quantity for i in basket.items} == {
        x.product_uid: x.qty for x in proposal.lines
    }
    assert basket.total_cost == proposal.total
    assert basket.gateway is not None
    assert (basket.gateway.approval_id, basket.gateway.mode, basket.gateway.exact) == (
        approval, "trolley", True,
    )

    order = await client.fake_place_order(approval)
    assert order.order_id.startswith("fake-order-")
    assert order.total == proposal.total
    assert order.goods_total == proposal.total
    assert order.delivery_price == 0
    assert order.placed_at is not None
    assert {i.product_uid for i in order.items} == {x.product_uid for x in proposal.lines}

    orders = await client.orders(FAKE, since=datetime.now(UTC) - timedelta(hours=1))
    assert [o.order_id for o in orders.orders] == [order.order_id]
    assert orders.orders[0].items[0].unit_price is not None
    assert (await client.basket(FAKE)).items == ()
