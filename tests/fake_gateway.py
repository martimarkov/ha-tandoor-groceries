"""A small stand-in for the groceries gateway's API v1, for the basket engine's tests.

It answers through Home Assistant's AiohttpClientMocker (the ``aioclient_mock`` fixture), like
``FakeTandoor``, at ``http://gateway.test:7880/v1/``. It behaves as the real gateway's code does
(swanyard/api.ts and retailers/fake.ts in the fork) where the tests need it:

- every route needs ``Authorization: Bearer <token>``, else 401;
- bodies are checked as the gateway checks them: unknown keys are 400, numbers must be JSON
  numbers (a Decimal would not even serialise), qty is 1 to 99, one line per product, at most
  60 queries and 100 ids;
- search is the fake shop's: every word of the query must be in the product's name (any case),
  in catalogue order, at most ``limit`` (default 5);
- lookup answers ``{product_uid, found: false}`` for an unknown id;
- prepare, clear and book-slot answer 202 with a job that is already done; dry prepares write
  nothing, trolley ones fill the trolley;
- a dry prepare prices every line again as the gateway's does (``dryResult`` in api.ts): the
  total, ``drift_pct``, the ``moved`` lines (over 25%), ``missing`` lines (gone or out of stock)
  and ``price_unknown``, with the reasons ``drift`` (over 10%), ``missing`` and
  ``price_unknown``; so a test makes drift by changing a product's price, a missing line by
  setting its stock to false, an unknown price by setting the price to None.

Tests change its state (prices, stock, the trolley, each shop's login in ``logins``), give a
query its own error (``query_errors``), or make the next call to a route fail once
(``fail_next``). Faults for prepare: ``conflict`` ("trolley_not_empty" or "order_amend") answers
409; ``min_interval_s`` above 0 answers 423 ``too_soon`` to a prepare that can write (never to
a dry one: the gateway doesn't space those) made within that many seconds of the last one;
``job_over_limit`` makes the job itself fail with 422 once prices pass the limit; a price now
above the limit does that too. Every request is kept in ``requests`` as (method, path, query, body).

The catalogue is the gateway's fake shop: its original 8 products first and unchanged, then
the 22 added for the basket engine (the plan's "The fake shop's new products").
"""

from __future__ import annotations

import copy
import json
import math
import re
import time
from collections import defaultdict
from http import HTTPStatus
from typing import Any

from pytest_homeassistant.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)
from yarl import URL

GATEWAY_URL = "http://gateway.test:7880"
GATEWAY_TOKEN = "gateway-test-token-0123456789abcdef0123456789"
MODES = ("dry", "trolley", "live", "pay")


def product(
    uid: str,
    name: str,
    price: float | None,
    size: str | None,
    measure: str,
    unit_price: float,
    *,
    in_stock: bool | None = True,
    gtin: str | None = None,
    shelf_life_days: int | None = None,
) -> dict[str, Any]:
    """A product in the gateway's candidate shape."""
    return {
        "product_uid": uid,
        "name": name,
        "price": price,
        "currency": "GBP",
        "unit_price": {"measure": measure, "price": unit_price},
        "size": size,
        "in_stock": in_stock,
        "gtin": gtin,
        "shelf_life_days": shelf_life_days,
    }


# swanyard/retailers/fake.ts FAKE_CATALOGUE: the original 8, first and unchanged.
ORIGINAL = [
    product("fake-milk-4pt", "Fake Semi Skimmed Milk 4 Pints", 1.65, "2.272L", "litre", 0.73,
            gtin="02000000000015", shelf_life_days=7),
    product("fake-onions-3", "Fake Brown Onions 3 Pack", 0.85, "3 pack", "each", 0.28,
            gtin="02000000000022"),
    product("fake-mince-500g", "Fake Beef Mince 5% Fat 500g", 3.99, "500g", "kg", 7.98,
            gtin="02000000000039", shelf_life_days=4),
    product("fake-tomatoes-400g", "Fake Chopped Tomatoes 400g", 0.55, "400g", "kg", 1.38,
            gtin="02000000000046"),
    product("fake-spaghetti-500g", "Fake Spaghetti 500g", 0.75, "500g", "kg", 1.5,
            gtin="02000000000053"),
    product("fake-eggs-6", "Fake Free Range Eggs 6 Pack", 2.1, "6 pack", "each", 0.35,
            gtin="02000000000060", shelf_life_days=14),
    product("fake-cheddar-400g", "Fake Mature Cheddar 400g", 3.5, "400g", "kg", 8.75,
            gtin="02000000000077", in_stock=False),
    product("fake-bananas-5", "Fake Bananas 5 Pack", 0.95, "5 pack", "each", 0.19),
]

# The 22 added after them. Some have no size on purpose: Tesco and Sainsbury's never send one.
ADDED = [
    product("fake-milk-1pt", "Fake Semi Skimmed Milk 568ml (1 Pint)", 0.70, None, "litre", 1.23,
            shelf_life_days=7),
    product("fake-milk-2pt", "Fake Semi Skimmed Milk 1.13L (2 Pints)", 1.25, "1.136L", "litre",
            1.10, shelf_life_days=7),
    product("fake-whole-milk-2pt", "Fake Whole Milk 1.13L (2 Pints)", 1.25, None, "litre", 1.10,
            shelf_life_days=7),
    product("fake-onion-loose", "Fake Brown Onion Loose", 0.18, None, "each", 0.18),
    product("fake-onions-1kg", "Fake Brown Onions 1kg", 0.89, None, "kg", 0.89),
    product("fake-red-onions-3", "Fake Red Onions 3 Pack", 0.95, "3 pack", "each", 0.32),
    product("fake-garlic-4", "Fake Garlic 4 Pack", 0.85, "4 pack", "each", 0.21),
    product("fake-potatoes-2kg", "Fake White Potatoes 2kg", 1.35, "2kg", "kg", 0.68),
    product("fake-carrots-1kg", "Fake Carrots 1kg", 0.60, None, "kg", 0.60),
    product("fake-plain-flour-1500g", "Fake Plain Flour 1.5kg", 0.95, "1.5kg", "kg", 0.63),
    product("fake-basmati-1kg", "Fake Basmati Rice 1kg", 2.10, "1kg", "kg", 2.10),
    product("fake-penne-500g", "Fake Penne Pasta 500g", 0.75, None, "kg", 1.50),
    product("fake-tomatoes-4x400g", "Fake Chopped Tomatoes 4 x 400g", 1.90, None, "kg", 1.19),
    product("fake-chickpeas-400g", "Fake Chickpeas In Water 400g", 0.65, "400g", "kg", 1.63),
    product("fake-eggs-12", "Fake Free Range Eggs 12 Pack", 3.70, "12 pack", "each", 0.31,
            shelf_life_days=14),
    product("fake-butter-250g", "Fake Salted Butter 250g", 2.25, "250g", "kg", 9.00,
            shelf_life_days=30),
    product("fake-mild-cheddar-400g", "Fake Mild Cheddar 400g", 3.00, "400g", "kg", 7.50,
            shelf_life_days=30),
    product("fake-chicken-breast-2", "Fake Chicken Breast Fillets 2 Pack 300g", 3.20, "300g",
            "kg", 10.67, shelf_life_days=4),
    product("fake-mince-750g", "Fake Beef Mince 5% Fat 750g", 5.50, None, "kg", 7.33,
            shelf_life_days=4),
    product("fake-olive-oil-500ml", "Fake Extra Virgin Olive Oil 500ml", 4.50, "500ml", "litre",
            9.00),
    product("fake-olive-oil-1l", "Fake Extra Virgin Olive Oil 1L", 8.00, None, "litre", 8.00,
            in_stock=None),
    product("fake-bread-800g", "Fake White Bread 800g", 1.40, "800g", "kg", 1.75,
            shelf_life_days=5),
]

CATALOGUE = ORIGINAL + ADDED

SLOTS = [
    {"slot_id": "fake-2026-12-10-08", "date": "2026-12-10",
     "start_time": "2026-12-10T08:00:00.000Z", "end_time": "2026-12-10T09:00:00.000Z",
     "price": 1.5, "available": True},
    {"slot_id": "fake-2026-12-11-18", "date": "2026-12-11",
     "start_time": "2026-12-11T18:00:00.000Z", "end_time": "2026-12-11T19:00:00.000Z",
     "price": 4.5, "available": False},
]

_JOB = re.compile(r"^/v1/jobs/([^/]+)$")


class BadRequest(Exception):
    """A 400 the way validate.ts words it."""


def _only_keys(obj: dict[str, Any], allowed: set[str], field: str = "body") -> None:
    for key in obj:
        if key not in allowed:
            allowed_list = ", ".join(sorted(allowed))
            raise BadRequest(f'{field}: unknown field "{key}"; allowed: {allowed_list}')


def _number(
    value: Any, field: str, *, integer: bool = False, lo: float = 0, hi: float = 1e9
) -> Any:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise BadRequest(f"{field}: must be a number")
    if integer and not float(value).is_integer():
        raise BadRequest(f"{field}: must be a whole number")
    if not lo <= value <= hi:
        raise BadRequest(f"{field}: out of range")
    return value


def _money(value: Any, field: str, lo: float = 0) -> float:
    _number(value, field, lo=lo, hi=100000)
    if round(value, 2) != value:
        raise BadRequest(f"{field}: has more than 2 decimals")
    return value


class FakeGateway:
    """Answers the requests the basket engine makes, from state the test can change."""

    def __init__(self, base_url: str = GATEWAY_URL, token: str = GATEWAY_TOKEN) -> None:
        """Start with the whole catalogue, an empty trolley and no orders."""
        self.base_url = base_url
        self.token = token
        self.products = {p["product_uid"]: copy.deepcopy(p) for p in CATALOGUE}
        self.trolley: dict[str, int] = {}
        self.orders: list[dict[str, Any]] = []
        self.jobs: dict[str, dict[str, Any]] = {}
        self.conflict: str | None = None
        self.min_interval_s: float = 0
        self.job_over_limit = False
        self._last_write_prepare: float | None = None
        self.mode_cap = "trolley"
        self.max_order_gbp = 150
        # Each shop's login in health: ok, expired, missing, error, or None (not checked yet).
        self.logins: dict[str, str | None] = {
            "fake": "ok", "tesco": "missing", "sainsburys": "ok", "ocado": "missing",
        }
        # Per query: the error that search answers for it ({status, code, kind, message}).
        self.query_errors: dict[str, dict[str, Any]] = {}
        # Per path: (status, body, headers) answered once by the next call, in order.
        self.next_errors: dict[str, list[tuple[int, Any, dict[str, str]]]] = defaultdict(list)
        # Per job id: answer the next polls with "running" this many times.
        self.running_polls: dict[str, int] = {}
        self.requests: list[tuple[str, str, dict[str, str], Any]] = []
        self.fake_state_bodies: list[dict[str, Any]] = []
        self._mock: AiohttpClientMocker | None = None
        self._next_job = 0

    def register(self, mock: AiohttpClientMocker) -> None:
        """Answer every GET and POST under <base_url>/v1/."""
        self._mock = mock
        pattern = re.compile(rf"^{re.escape(self.base_url)}/v1/")
        mock.get(pattern, side_effect=self.handle)
        mock.post(pattern, side_effect=self.handle)

    def fail_next(
        self, path: str, status: int, body: Any = None, headers: dict[str, str] | None = None
    ) -> None:
        """Make the next request to ``path`` (such as "/v1/prepare") answer ``status`` once."""
        self.next_errors[path].append((status, body, headers or {}))

    def calls(self, path: str) -> list[Any]:
        """The bodies (or query) of every request to ``path``."""
        return [body if method == "POST" else query for method, p, query, body in self.requests
                if p == path]

    # -- handling -------------------------------------------------------------------------------

    async def handle(self, method: str, url: URL, data: Any) -> AiohttpClientMockResponse:
        """Answer one request."""
        method = method.upper()
        path = url.path
        query = dict(url.query)
        headers = (self._mock.mock_calls[-1][3] if self._mock else None) or {}
        if headers.get("Authorization") != f"Bearer {self.token}":
            return self._reply(method, url, 401, {"error": "unauthorized",
                                                  "message": "A valid bearer token is required."})
        body: Any = None
        if method == "POST":
            # What aiohttp would send: plain JSON. A Decimal or a set fails here, as it would there.
            body = json.loads(json.dumps(data if data is not None else {}))
        self.requests.append((method, path, query, body))
        if self.next_errors.get(path):
            status, error_body, error_headers = self.next_errors[path].pop(0)
            return self._reply(method, url, status, error_body, error_headers)
        try:
            status, reply = self._route(method, path, query, body)
        except BadRequest as err:
            status, reply = 400, {"error": "bad_request", "message": str(err)}
        return self._reply(method, url, status, reply)

    def _reply(
        self, method: str, url: URL, status: int, body: Any, headers: dict[str, str] | None = None
    ) -> AiohttpClientMockResponse:
        return AiohttpClientMockResponse(
            method, url, status=status, json=body, headers=headers or None
        )

    def _route(
        self, method: str, path: str, query: dict[str, str], body: Any
    ) -> tuple[int, Any]:
        match (method, path):
            case ("GET", "/v1/health"):
                return 200, self.health()
            case ("POST", "/v1/search-batch"):
                return self.search_batch(body)
            case ("POST", "/v1/products/lookup"):
                return self.lookup(body)
            case ("GET", "/v1/slots"):
                return 200, {"provider": query.get("provider"), "from_cache": False,
                             "fetched_at": "2026-12-09T19:00:00.000Z", "slots": SLOTS}
            case ("GET", "/v1/basket"):
                return 200, self.basket(query.get("provider"))
            case ("POST", "/v1/prepare"):
                return self.prepare(body)
            case ("POST", "/v1/clear"):
                _only_keys(body, {"provider", "approval_id"})
                removed = [{"product_uid": u, "qty": q} for u, q in self.trolley.items()]
                self.trolley.clear()
                return self._job("clear", body["provider"], body["approval_id"], None,
                                 {"provider": body["provider"], "approval_id": body["approval_id"],
                                  "removed": removed, "trolley_total": 0, "summary": "Emptied."})
            case ("POST", "/v1/book-slot"):
                _only_keys(body, {"provider", "slot_id", "approval_id", "mode"})
                slot = next(s for s in SLOTS if s["slot_id"] == body["slot_id"])
                return self._job("book-slot", body["provider"], body["approval_id"],
                                 body.get("mode", "live"),
                                 {"provider": body["provider"], "slot_id": slot["slot_id"],
                                  "slot": slot, "goods_total": 10, "delivery_price": slot["price"],
                                  "total": 11.5, "summary": "Booked."})
            case ("GET", "/v1/orders"):
                return 200, {"provider": query.get("provider"), "upcoming_listed": None,
                             "orders": list(reversed(self.orders))}
            case ("GET", "/v1/store-number"):
                return 200, {"provider": query.get("provider"), "store_number": "0560",
                             "flexi_stores": ["0561"], "reservation_type": "DELIVERY",
                             "configured": "0560"}
            case ("POST", "/v1/fake/place-order"):
                return self.place_order(body)
            case ("POST", "/v1/fake/state"):
                return self.fake_state(body)
            case ("GET", _) if (match := _JOB.match(path)):
                return self.job(match.group(1))
        return 404, {"error": "not_found", "message": f"No route for {path}."}

    # -- routes ---------------------------------------------------------------------------------

    def health(self) -> dict[str, Any]:
        """Every shop switched on, with its login from ``logins``.

        By default the fake shop and Sainsbury's are logged in, Tesco and Ocado never were.
        A login not checked yet (None) has no last check either, as at the gateway.
        """
        def shop(rid: str, label: str, checked: str) -> dict[str, Any]:
            login = self.logins[rid]
            return {"label": label, "enabled": True, "login": login, "kind": None,
                    "expires_at": None, "last_check": None if login is None else checked,
                    "busy": None}

        return {
            "status": "ok", "version": "0.2.0", "revision": "e50a0dc", "mode_cap": self.mode_cap,
            "max_order_gbp": self.max_order_gbp,
            "retailers": {
                "fake": shop("fake", "Fake shop", "2026-12-09T19:00:00.000Z"),
                "tesco": shop("tesco", "Tesco", "2026-12-09T18:00:00.000Z"),
                "sainsburys": shop("sainsburys", "Sainsbury's", "2026-12-09T18:00:00.000Z"),
                "ocado": shop("ocado", "Ocado", "2026-12-09T18:00:00.000Z"),
            },
        }

    def search(self, query: str, limit: int) -> list[dict[str, Any]]:
        """The fake shop's search: every word of the query in the name, catalogue order."""
        words = query.lower().split()
        hits = [p for p in self.products.values()
                if words and all(w in p["name"].lower() for w in words)]
        return copy.deepcopy(hits[:limit])

    def search_batch(self, body: dict[str, Any]) -> tuple[int, Any]:
        _only_keys(body, {"provider", "queries", "limit"})
        queries = body.get("queries")
        if not isinstance(queries, list) or not 1 <= len(queries) <= 60:
            raise BadRequest("queries: must have 1 to 60 items")
        limit = _number(body.get("limit", 5), "limit", integer=True, lo=1, hi=20)
        results = []
        for q in queries:
            if not isinstance(q, str) or not q.strip() or len(q.strip()) > 200:
                raise BadRequest("queries: each must be 1 to 200 characters")
            q = q.strip()
            if q in self.query_errors:
                results.append({"query": q, "candidates": [], "error": self.query_errors[q]})
            else:
                results.append({"query": q, "candidates": self.search(q, limit)})
        if all("error" in r for r in results):
            first = results[0]["error"]
            return first["status"], {"error": first["code"], "message": first["message"],
                                     "kind": first.get("kind"), "provider": body["provider"]}
        return 200, {"provider": body["provider"], "results": results}

    def lookup(self, body: dict[str, Any]) -> tuple[int, Any]:
        _only_keys(body, {"provider", "product_uids"})
        uids = body.get("product_uids")
        if not isinstance(uids, list) or not 1 <= len(uids) <= 100:
            raise BadRequest("product_uids: must have 1 to 100 items")
        products = []
        for uid in dict.fromkeys(uids):
            if uid in self.products:
                products.append({"found": True, **copy.deepcopy(self.products[uid])})
            else:
                products.append({"product_uid": uid, "found": False})
        return 200, {"provider": body["provider"], "products": products}

    def basket(self, provider: str | None) -> dict[str, Any]:
        items = []
        for uid, qty in self.trolley.items():
            price = self.products[uid]["price"]
            items.append({"item_id": f"item-{uid}", "product_uid": uid,
                          "name": self.products[uid]["name"], "quantity": qty,
                          "unit_price": price,
                          "total_price": None if price is None else round(price * qty, 2)})
        known = all(i["total_price"] is not None for i in items)
        return {
            "provider": provider, "items": items,
            "total_quantity": sum(self.trolley.values()),
            "total_cost": round(sum(i["total_price"] for i in items), 2) if known else None,
            "currency": "GBP", "amend": None, "gateway": None,
        }

    def prepare(self, body: dict[str, Any]) -> tuple[int, Any]:
        _only_keys(body, {"provider", "approval", "lines", "mode"})
        approval = body.get("approval")
        if not isinstance(approval, dict):
            raise BadRequest("approval: must be an object")
        _only_keys(approval, {"id", "fingerprint", "approved_total", "limit"}, "approval")
        if not re.fullmatch(r"[0-9a-f]{8,64}", str(approval.get("fingerprint"))):
            raise BadRequest("approval.fingerprint: must be 8 to 64 hexadecimal digits")
        approved = _money(approval.get("approved_total"), "approval.approved_total")
        limit = _money(approval.get("limit"), "approval.limit", lo=0.01)
        lines = body.get("lines")
        if not isinstance(lines, list) or not 1 <= len(lines) <= 100:
            raise BadRequest("lines: must have 1 to 100 items")
        seen: set[str] = set()
        for i, line in enumerate(lines):
            _only_keys(line, {"product_uid", "qty", "price"}, f"lines[{i}]")
            if line["product_uid"] in seen:
                raise BadRequest(f"lines[{i}].product_uid: appears twice")
            seen.add(line["product_uid"])
            _number(line.get("qty"), f"lines[{i}].qty", integer=True, lo=1, hi=99)
            if line.get("price") is not None:
                _money(line["price"], f"lines[{i}].price")
        mode = body.get("mode")
        if mode not in MODES:
            raise BadRequest("mode: must be one of dry, trolley, live, pay")
        if MODES.index(mode) > MODES.index(self.mode_cap):
            return 412, {"error": "mode_not_allowed", "message": "Above the cap.",
                         "requested": mode, "mode_cap": self.mode_cap}
        if mode == "pay":
            return 501, {"error": "not_implemented", "message": "Paying is C6.", "mode": mode}
        if approved > min(limit, self.max_order_gbp):
            return 422, {"error": "over_limit", "message": "Over the limit.", "total": approved,
                         "limit": min(limit, self.max_order_gbp), "approval_limit": limit,
                         "max_order_gbp": self.max_order_gbp}
        if mode != "dry" and self.min_interval_s and self._last_write_prepare is not None:
            wait = self._last_write_prepare + self.min_interval_s - time.time()
            if wait > 0:
                seconds = math.ceil(wait)
                return 423, {"error": "busy", "reason": "too_soon", "retry_after_s": seconds,
                             "message": f"Try again in {seconds} s."}
        if self.conflict is not None:
            return 409, {"error": self.conflict, "message": "The trolley can't be used."}
        if mode != "dry":
            self._last_write_prepare = time.time()
        priced = [self._priced(x) for x in lines]
        total = round(sum(p["total"] for p in priced if p["usable"]), 2)
        if self.job_over_limit or total > min(limit, self.max_order_gbp):
            status, reply = self._job("prepare", body["provider"], approval["id"], mode, None)
            self.fail_job(reply["job_id"], {
                "status": 422, "code": "over_limit", "message": "Over the limit.", "total": total,
                "limit": min(limit, self.max_order_gbp)})
            return status, reply
        if mode == "dry":
            return self._dry_job(body, approval, lines, priced, approved, limit, total)
        result: dict[str, Any] = {
            "provider": body["provider"], "mode": mode, "approval_id": approval["id"],
            "fingerprint": approval["fingerprint"], "written": mode != "dry",
            "summary": "Would fill." if mode == "dry" else "Filled.",
            "approved_total": approved, "limit": limit, "repriced_total": total,
            "trolley_total": None if mode == "dry" else total, "difference": 0, "drift_pct": 0,
            "needs_reapproval": False, "reasons": [],
            "lines": [
                {"product_uid": x["product_uid"], "name": None, "qty": x["qty"],
                 "approved_price": x.get("price"),
                 "current_price": self.products.get(x["product_uid"], {}).get("price"),
                 "line_total": None, "in_trolley": 0 if mode == "dry" else x["qty"],
                 "status": "ok", "move_pct": 0}
                for x in lines
            ],
            "missing": [], "moved": [], "extra": [],
        }
        if mode == "dry":
            result["would_fill"] = {"items": sum(x["qty"] for x in lines), "lines": len(lines),
                                    "total": total}
        else:
            for x in lines:
                self.trolley[x["product_uid"]] = x["qty"]
            result["filled"] = {"items": sum(x["qty"] for x in lines), "lines": len(lines),
                                "total": total}
            result["over_limit"] = False
        return self._job("prepare", body["provider"], approval["id"], mode, result)

    def _priced(self, line: dict[str, Any]) -> dict[str, Any]:
        """A line at today's price: its status, and whether it would be bought."""
        product = self.products.get(line["product_uid"])
        if product is None:
            status = "not_found"
        elif product["in_stock"] is False:
            status = "out_of_stock"
        elif product["price"] is None:
            status = "price_unknown"
        else:
            status = "ok"
        price = product["price"] if product is not None else None
        usable = status in ("ok", "price_unknown")
        return {"src": line, "status": status, "price": price, "usable": usable,
                "total": round((price or 0) * line["qty"], 2)}

    def _dry_job(
        self, body: dict[str, Any], approval: dict[str, Any], lines: list[dict[str, Any]],
        priced: list[dict[str, Any]], approved: float, limit: float, total: float,
    ) -> tuple[int, Any]:
        """The dry run's answer as dryResult in api.ts gives it."""
        going = [p for p in priced if p["usable"]]
        missing = [{"product_uid": p["src"]["product_uid"], "qty": p["src"]["qty"],
                    "reason": p["status"], "in_trolley": 0}
                   for p in priced if not p["usable"]]
        unknown = [p for p in going if p["price"] is None]
        reasons: list[str] = []
        if abs(total - approved) * 100 > 10 * approved:
            reasons.append("drift")
        if missing:
            reasons.append("missing")
        if unknown:
            reasons.append("price_unknown")
        moved = []
        for p in priced:
            was = p["src"].get("price")
            if was and p["price"] is not None and abs(p["price"] - was) * 100 > 25 * was:
                moved.append({"product_uid": p["src"]["product_uid"], "from": was,
                              "to": p["price"], "pct": round((p["price"] - was) / was * 100, 1)})
        items = sum(p["src"]["qty"] for p in going)
        drift = round((total - approved) / approved * 100, 1) if approved else 0
        result = {
            "provider": body["provider"], "mode": "dry", "approval_id": approval["id"],
            "fingerprint": approval["fingerprint"], "written": False,
            "summary": f"Would fill with {items} items. Nothing was written.",
            "would_fill": {"items": items, "lines": len(going), "total": total},
            "approved_total": approved, "limit": limit, "repriced_total": total,
            "trolley_total": None, "difference": round(total - approved, 2), "drift_pct": drift,
            "needs_reapproval": bool(reasons), "reasons": reasons,
            "lines": [
                {"product_uid": p["src"]["product_uid"], "name": None, "qty": p["src"]["qty"],
                 "approved_price": p["src"].get("price"), "current_price": p["price"],
                 "line_total": None if p["price"] is None else p["total"], "in_trolley": 0,
                 "status": p["status"], "move_pct": None}
                for p in priced
            ],
            "missing": missing, "moved": moved, "extra": [],
        }
        return self._job("prepare", body["provider"], approval["id"], "dry", result)

    def place_order(self, body: dict[str, Any]) -> tuple[int, Any]:
        _only_keys(body, {"approval_id"})
        if not self.trolley:
            return 409, {"error": "trolley_empty", "message": "The trolley is empty."}
        basket = self.basket("fake")
        order = {
            "order_id": f"fake-order-{len(self.orders) + 1:04d}", "status": "placed",
            "total": basket["total_cost"], "goods_total": basket["total_cost"],
            "delivery_price": 0, "placed_at": "2026-12-09T19:30:00.000Z", "upcoming": None,
            "delivery_slot": None,
            "items": [{k: i[k] for k in ("product_uid", "name", "quantity", "unit_price",
                                         "total_price")} for i in basket["items"]],
        }
        self.orders.append(order)
        self.trolley.clear()
        return 201, {"provider": "fake", "order": order}

    def fake_state(self, body: dict[str, Any]) -> tuple[int, Any]:
        _only_keys(body, {"reset", "trolley", "prices", "stock", "login", "fault", "amend"})
        self.fake_state_bodies.append(body)
        if body.get("reset"):
            self.products = {p["product_uid"]: copy.deepcopy(p) for p in CATALOGUE}
            self.trolley.clear()
        for uid, price in (body.get("prices") or {}).items():
            self.products[uid]["price"] = price
        for uid, stock in (body.get("stock") or {}).items():
            self.products[uid]["in_stock"] = stock
        if "trolley" in body:
            self.trolley = {t["product_uid"]: t["qty"] for t in body["trolley"]}
        return 200, {"provider": "fake", "changed": [k for k in body]}

    def job(self, job_id: str) -> tuple[int, Any]:
        if job_id not in self.jobs:
            return 404, {"error": "job_not_found", "message": "No such job."}
        view = self.jobs[job_id]
        if self.running_polls.get(job_id, 0) > 0:
            self.running_polls[job_id] -= 1
            return 200, view | {"status": "running", "finished_at": None, "result": None}
        return 200, view

    def _job(
        self, kind: str, provider: str, approval_id: str, mode: str | None, result: Any
    ) -> tuple[int, Any]:
        self._next_job += 1
        job_id = f"{self._next_job:016x}"
        self.jobs[job_id] = {
            "job_id": job_id, "kind": kind, "provider": provider, "approval_id": approval_id,
            "mode": mode, "status": "done", "created_at": "2026-12-09T19:00:00.000Z",
            "finished_at": "2026-12-09T19:00:01.000Z", "result": result, "error": None,
        }
        return HTTPStatus.ACCEPTED, {"job_id": job_id, "status": "running", "kind": kind,
                                     "provider": provider, "mode": mode}

    def fail_job(self, job_id: str, error: dict[str, Any]) -> None:
        """Make a finished job a failed one, with this error ({status, code, message, ...})."""
        self.jobs[job_id] |= {"status": "failed", "result": None, "error": error}
