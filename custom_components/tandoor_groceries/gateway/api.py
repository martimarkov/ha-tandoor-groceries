"""Async client for the groceries gateway's API v1 (the fork's swanyard/ folder).

The shapes and rules here were read from the gateway's code (swanyard/api.ts, validate.ts,
http.ts, jobs.ts); where its README differs, the code wins.

Every call sends ``Authorization: Bearer <token>``. Requests follow the gateway's checks:

- only the documented keys are sent, because the gateway refuses unknown ones with 400;
- numbers are JSON numbers (never Decimal or text), and money has at most 2 decimals;
- ``qty`` is a whole number from 1 to 99, and a prepare holds one line per ``product_uid``;
- at most 60 queries per search and 100 ids per lookup: longer lists are split here.

Long work (prepare, clear, book-slot) answers 202 with a job id; ``wait_job`` polls it. A job
can be done before the first poll, and a 404 for it means the gateway restarted and forgot it
(``GatewayJobLost``: check the trolley).

Errors, from the HTTP body ``{error, message, ...}`` (a job's error uses ``code`` instead of
``error``; a 500 has no message). Each is a ``GatewayError``:

- ``GatewayAuthError``: 401, the gateway token is wrong;
- ``GatewayNotSupported``: 403 ``retailer_disabled``, or 400 ``not_supported``;
- ``GatewayRequestError``: any other 400, 404, 405 or 413: the request was wrong;
- ``GatewayModeCapped``: 412, the mode is above GATEWAY_MAX_MODE (``requested`` or ``required``,
  and ``mode_cap``);
- ``GatewayNotImplemented``: 501, a ``pay`` prepare within the cap (milestone C6);
- ``GatewayOverLimit``: 422, over MAX_ORDER_GBP or the approval's own limit;
- ``GatewayBusy``: 423, ``reason`` is ``running`` (with ``job_id``) or ``too_soon`` (with
  ``retry_after_s``);
- ``GatewayConflict``: 409, ``code`` says which (trolley_not_empty, order_amend, trolley_changed,
  not_ours, trolley_unknown, not_prepared, needs_reapproval, slot_unavailable, ...);
- ``GatewayUpstreamError``: 502, the shop failed; ``kind`` is auth (the shop login), waf,
  changed or outage;
- ``GatewayTimeout``: a job ran over the gateway's 10 minutes (504), or ``wait_job`` gave up;
- ``GatewayJobLost``: 404 for a job;
- ``GatewayConnectionError``: the gateway can't be reached or didn't answer in time;
- ``GatewayError`` itself: anything else, such as a 500 or a reply that isn't the expected JSON.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any, Final

import aiohttp
from yarl import URL

from .models import (
    Basket,
    Health,
    Job,
    JobStarted,
    LookupResult,
    Order,
    Orders,
    SearchResult,
    Slots,
    StoreNumber,
    money,
)

_LOGGER = logging.getLogger(__name__)

# Limits from swanyard/api.ts and validate.ts.
MAX_QUERIES: Final = 60
MAX_LOOKUP: Final = 100
MAX_LINES: Final = 100
MAX_QUERY_LENGTH: Final = 200
MIN_QTY: Final = 1
MAX_QTY: Final = 99
SEARCH_LIMIT_MAX: Final = 20
MODES: Final = ("dry", "trolley", "live", "pay")
FAKE_FAULTS: Final = ("waf", "changed", "outage")
FAKE_LOGINS: Final = ("ok", "expired", "missing")

# Seconds. A real shop can take a minute to answer; a search batch runs 4 searches at a time.
HEALTH_TIMEOUT: Final = 30
READ_TIMEOUT: Final = 120
SEARCH_TIMEOUT: Final = 300
# Polling a job: every 5 s, giving up after 11 minutes (the gateway fails a job after 10).
JOB_INTERVAL: Final = 5.0
JOB_TIMEOUT: Final = 660.0

# validate.ts: ids are printable, no spaces; fingerprints are 8 to 64 hex digits.
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:\-]*$")
_FINGERPRINT = re.compile(r"^[0-9a-fA-F]{8,64}$")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_CENT = Decimal("0.01")
_UNSET: Any = object()


# -- errors -----------------------------------------------------------------------------------


class GatewayError(Exception):
    """The gateway answered with something we can't use, or refused the request.

    ``status`` is the HTTP status (or the failed job's), ``code`` the gateway's error code, and
    ``details`` the rest of its error body.
    """

    def __init__(
        self,
        message: str,
        *,
        status: int | None = None,
        code: str | None = None,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        """Keep the status, code and the error body's other fields."""
        super().__init__(message)
        self.status = status
        self.code = code
        self.details: dict[str, Any] = dict(details or {})


class GatewayAuthError(GatewayError):
    """The gateway refused the token (401). Not the shop login: that is a 502 with kind auth."""


class GatewayConnectionError(GatewayError):
    """The gateway couldn't be reached, or didn't answer in time."""


class GatewayNotSupported(GatewayError):
    """The retailer is switched off (403) or can't do this (400 not_supported)."""


class GatewayRequestError(GatewayError):
    """The gateway refused the request as wrong (400, 404, 405, 413)."""


class GatewayModeCapped(GatewayError):
    """The mode is above GATEWAY_MAX_MODE (412). Nothing was done."""

    @property
    def requested(self) -> str | None:
        """The mode the request asked for, when that was the problem."""
        return _str_or_none(self.details.get("requested"))

    @property
    def required(self) -> str | None:
        """The mode the route needs (clear: trolley; book-slot: live), when that was the problem."""
        return _str_or_none(self.details.get("required"))

    @property
    def mode_cap(self) -> str | None:
        """The gateway's cap."""
        return _str_or_none(self.details.get("mode_cap"))


class GatewayNotImplemented(GatewayError):
    """Paying (mode pay) within the cap: answered 501 until milestone C6. Nothing was done."""


class GatewayOverLimit(GatewayError):
    """Over MAX_ORDER_GBP or the approval's own limit (422)."""

    @property
    def total(self) -> Decimal | None:
        """The total that was over."""
        return money(self.details.get("total"))

    @property
    def limit(self) -> Decimal | None:
        """The limit it was over: the lower of MAX_ORDER_GBP and the approval's limit."""
        return money(self.details.get("limit"))

    @property
    def max_order_gbp(self) -> Decimal | None:
        """The gateway's MAX_ORDER_GBP."""
        return money(self.details.get("max_order_gbp"))


class GatewayBusy(GatewayError):
    """The retailer is busy (423): a job is running, or the last prepare was too recent."""

    @property
    def reason(self) -> str | None:
        """``running`` or ``too_soon``."""
        return _str_or_none(self.details.get("reason"))

    @property
    def job_id(self) -> str | None:
        """The running job, for ``running``."""
        return _str_or_none(self.details.get("job_id"))

    @property
    def retry_after_s(self) -> int | None:
        """Seconds to wait, for ``too_soon``."""
        value = self.details.get("retry_after_s")
        return value if isinstance(value, int) and not isinstance(value, bool) else None


class GatewayConflict(GatewayError):
    """The trolley isn't in a state the gateway will touch (409); ``code`` says which."""


class GatewayUpstreamError(GatewayError):
    """The shop failed (502)."""

    @property
    def kind(self) -> str | None:
        """auth (the shop login), waf (bot protection), changed (the site changed) or outage."""
        return _str_or_none(self.details.get("kind"))


class GatewayTimeout(GatewayError):
    """A job ran too long: the gateway's 10 minutes (504), or ``wait_job``'s own limit."""


class GatewayJobLost(GatewayError):
    """The gateway has no such job (404): it restarted and forgot it. Check the trolley."""


def _str_or_none(value: Any) -> str | None:
    return value if isinstance(value, str) else None


def error_from(
    status: int, body: Mapping[str, Any] | None, *, code_key: str = "error", job: bool = False
) -> GatewayError:
    """Return the GatewayError for an error body (``code_key`` is ``code`` for a job's error)."""
    body = body or {}
    code = _str_or_none(body.get(code_key))
    message = _str_or_none(body.get("message")) or f"The gateway answered HTTP {status}"
    details = {k: v for k, v in body.items() if k not in (code_key, "message", "status")}
    kwargs: dict[str, Any] = {"status": status, "code": code, "details": details}

    cls: type[GatewayError]
    if status == 401:
        cls = GatewayAuthError
    elif (status == 403 and code == "retailer_disabled") or (
        status == 400 and code == "not_supported"
    ):
        cls = GatewayNotSupported
    elif status == 404 and code == "job_not_found" and not job:
        cls = GatewayJobLost
    elif status == 409:
        cls = GatewayConflict
    elif status == 412:
        cls = GatewayModeCapped
    elif status == 422:
        cls = GatewayOverLimit
    elif status == 423:
        cls = GatewayBusy
    elif status == 501:
        cls = GatewayNotImplemented
    elif status == 502:
        cls = GatewayUpstreamError
    elif status == 504:
        cls = GatewayTimeout
    elif 400 <= status < 500:
        cls = GatewayRequestError
    else:
        cls = GatewayError
    return cls(message, **kwargs)


def job_error(job: Job) -> GatewayError:
    """Return the GatewayError for a failed job."""
    error = job.error or {}
    status = error.get("status")
    if not isinstance(status, int) or isinstance(status, bool):
        status = 500
    err = error_from(status, error, code_key="code", job=True)
    err.details.setdefault("failed_job_id", job.job_id)
    return err


# -- request bodies ---------------------------------------------------------------------------


def json_money(value: Decimal | int | float | str) -> float:
    """Return money as a JSON number with at most 2 decimals."""
    try:
        amount = Decimal(str(value))
    except InvalidOperation as err:
        raise ValueError(f"Not an amount of money: {value!r}") from err
    if not amount.is_finite():
        raise ValueError(f"Not an amount of money: {value!r}")
    return float(amount.quantize(_CENT, rounding=ROUND_HALF_UP))


def check_id(value: str, what: str) -> str:
    """Return ``value`` if the gateway accepts it as an id (letters, digits and . _ : -)."""
    if not isinstance(value, str) or not _ID.match(value) or len(value) > 128:
        raise ValueError(f"{what} must be 1 to 128 letters, digits or . _ : - (got {value!r})")
    return value


def check_qty(qty: int) -> int:
    """Return ``qty`` if it is a whole number from 1 to 99."""
    if isinstance(qty, bool) or not isinstance(qty, int) or not MIN_QTY <= qty <= MAX_QTY:
        raise ValueError(f"qty must be a whole number from {MIN_QTY} to {MAX_QTY} (got {qty!r})")
    return qty


def clean_query(query: str) -> str:
    """Return a search query the gateway accepts: one line of text, at most 200 characters."""
    text = " ".join(_CONTROL.sub(" ", query).split())[:MAX_QUERY_LENGTH].strip()
    if not text:
        raise ValueError("A search query must not be empty")
    return text


@dataclass(frozen=True, slots=True)
class PrepareLine:
    """One trolley line to prepare. ``price`` is the approved unit price; send it."""

    product_uid: str
    qty: int
    price: Decimal | None = None


def prepare_body(
    provider: str,
    *,
    approval_id: str,
    fingerprint: str,
    approved_total: Decimal | int | float,
    limit: Decimal | int | float,
    lines: Iterable[PrepareLine],
    mode: str,
) -> dict[str, Any]:
    """Return the exact /v1/prepare body, checked as the gateway checks it."""
    if mode not in MODES:
        raise ValueError(f"mode must be one of {', '.join(MODES)} (got {mode!r})")
    if not isinstance(fingerprint, str) or not _FINGERPRINT.match(fingerprint):
        raise ValueError("fingerprint must be 8 to 64 hexadecimal digits")
    total = json_money(approved_total)
    cap = json_money(limit)
    if not 0 <= total <= 100000:
        raise ValueError("approved_total must be from 0 to 100000")
    if not 0 < cap <= 100000:
        raise ValueError("limit must be above 0 and at most 100000")

    body_lines: list[dict[str, Any]] = []
    seen: set[str] = set()
    for line in lines:
        uid = check_id(line.product_uid, "product_uid")
        if uid in seen:
            raise ValueError(f"{uid} appears twice; send one line per product")
        seen.add(uid)
        item: dict[str, Any] = {"product_uid": uid, "qty": check_qty(line.qty)}
        if line.price is not None:
            item["price"] = json_money(line.price)
        body_lines.append(item)
    if not 1 <= len(body_lines) <= MAX_LINES:
        raise ValueError(f"A prepare needs 1 to {MAX_LINES} lines (got {len(body_lines)})")

    return {
        "provider": provider,
        "approval": {
            "id": check_id(approval_id, "approval_id"),
            "fingerprint": fingerprint.lower(),
            "approved_total": total,
            "limit": cap,
        },
        "lines": body_lines,
        "mode": mode,
    }


_PREPARE_KEYS = {"provider", "approval", "lines", "mode"}
_APPROVAL_KEYS = {"id", "fingerprint", "approved_total", "limit"}
_LINE_KEYS = {"product_uid", "qty", "price"}


def _check_prepare_body(body: Mapping[str, Any]) -> dict[str, Any]:
    """Check a prepared body's keys and lines again before sending it."""
    if set(body) != _PREPARE_KEYS or not isinstance(body.get("approval"), Mapping):
        raise ValueError(f"A prepare body has exactly the keys {sorted(_PREPARE_KEYS)}")
    approval = body["approval"]
    if set(approval) != _APPROVAL_KEYS:
        raise ValueError(f"approval has exactly the keys {sorted(_APPROVAL_KEYS)}")
    lines = body.get("lines")
    if not isinstance(lines, list):
        raise ValueError("lines must be a list")
    for line in lines:
        if not isinstance(line, Mapping) or not set(line) <= _LINE_KEYS:
            raise ValueError(f"Each line has only the keys {sorted(_LINE_KEYS)}")
    return prepare_body(
        body["provider"],
        approval_id=approval["id"],
        fingerprint=approval["fingerprint"],
        approved_total=approval["approved_total"],
        limit=approval["limit"],
        lines=[PrepareLine(x["product_uid"], x["qty"], x.get("price")) for x in lines],
        mode=body["mode"],
    )


def _chunks[T](items: Sequence[T], size: int) -> list[Sequence[T]]:
    return [items[i : i + size] for i in range(0, len(items), size)]


# -- the client -------------------------------------------------------------------------------


class GatewayClient:
    """Calls every route of the gateway's API v1 that Home Assistant uses."""

    def __init__(self, session: aiohttp.ClientSession, base_url: str, token: str) -> None:
        """Use ``session`` (Home Assistant's shared one) for ``base_url`` with ``token``."""
        self._session = session
        self._base = base_url.rstrip("/")
        self._headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}

    @property
    def base_url(self) -> str:
        """The gateway address, without a trailing slash."""
        return self._base

    # -- reads --------------------------------------------------------------------------------

    async def health(self) -> Health:
        """Version, mode cap, order cap and each retailer's last login check. Never calls a shop."""
        data = await self._request("GET", "health", timeout=HEALTH_TIMEOUT)
        return _parse(Health.from_api, data, "health")

    async def search_batch(
        self, provider: str, queries: Sequence[str], *, limit: int = 5
    ) -> list[SearchResult]:
        """Search for each query; the results come back in query order.

        A query that failed has an ``error`` and no candidates. If every query in a request
        fails, the gateway answers with the first error instead, which is raised.
        """
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 20:
            raise ValueError(f"limit must be a whole number from 1 to {SEARCH_LIMIT_MAX}")
        cleaned = [clean_query(q) for q in queries]
        results: list[SearchResult] = []
        for chunk in _chunks(cleaned, MAX_QUERIES):
            body = {"provider": provider, "queries": list(chunk), "limit": limit}
            data = await self._request("POST", "search-batch", json=body, timeout=SEARCH_TIMEOUT)
            raw = data.get("results")
            if not isinstance(raw, list) or len(raw) != len(chunk):
                raise GatewayError("The gateway's search reply doesn't match the queries sent")
            results.extend(_parse(SearchResult.from_api, item, "search") for item in raw)
        return results

    async def lookup(self, provider: str, product_uids: Iterable[str]) -> dict[str, LookupResult]:
        """Current price and stock of remembered products, by id, in the order asked."""
        uids = list(dict.fromkeys(check_id(uid, "product_uid") for uid in product_uids))
        found: dict[str, LookupResult] = {}
        for chunk in _chunks(uids, MAX_LOOKUP):
            body = {"provider": provider, "product_uids": list(chunk)}
            data = await self._request("POST", "products/lookup", json=body)
            raw = data.get("products")
            if not isinstance(raw, list):
                raise GatewayError("The gateway's lookup reply has no products")
            for item in raw:
                result = _parse(LookupResult.from_api, item, "lookup")
                found[result.product_uid] = result
        return {uid: found[uid] for uid in uids if uid in found}

    async def slots(self, provider: str) -> Slots:
        """The shop's delivery slots (cached by the gateway for 10 minutes)."""
        data = await self._request("GET", "slots", params={"provider": provider})
        return _parse(Slots.from_api, data, "slots")

    async def basket(self, provider: str) -> Basket:
        """The shop's trolley, with an amend order if there is one."""
        data = await self._request("GET", "basket", params={"provider": provider})
        return _parse(Basket.from_api, data, "basket")

    async def orders(self, provider: str, since: datetime | date | None = None) -> Orders:
        """Recent orders, newest first. ``since`` filters only orders that have a placed time."""
        params = {"provider": provider}
        if since is not None:
            params["since"] = since.isoformat()
        data = await self._request("GET", "orders", params=params)
        return _parse(Orders.from_api, data, "orders")

    async def store_number(self, provider: str) -> StoreNumber:
        """Sainsbury's only: the store the account's slot reservation names."""
        data = await self._request("GET", "store-number", params={"provider": provider})
        return _parse(StoreNumber.from_api, data, "store number")

    async def job(self, job_id: str) -> Job:
        """A job's status and, once finished, its result or error. 404: GatewayJobLost."""
        if not isinstance(job_id, str) or not re.fullmatch(r"[A-Za-z0-9]{1,64}", job_id):
            raise ValueError(f"Not a job id: {job_id!r}")
        data = await self._request("GET", f"jobs/{job_id}")
        return _parse(Job.from_api, data, "job")

    async def wait_job(
        self, job_id: str, *, interval: float = JOB_INTERVAL, timeout: float = JOB_TIMEOUT
    ) -> Job:
        """Poll a job until it is done and return it; raise its error if it failed.

        The first poll is at once (the job may already be done). A 404 is ``GatewayJobLost``:
        the gateway restarted, so the trolley must be checked.
        """
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while True:
            job = await self.job(job_id)
            if job.status == "done":
                return job
            if job.status == "failed":
                raise job_error(job)
            if loop.time() >= deadline:
                raise GatewayTimeout(
                    f"Job {job_id} was still running after {timeout:.0f} s; check the trolley",
                    details={"job_id": job_id},
                )
            await asyncio.sleep(interval)

    # -- writes -------------------------------------------------------------------------------

    async def prepare(self, body: Mapping[str, Any]) -> JobStarted:
        """Start a prepare job with a body from ``prepare_body`` (or ``Proposal.prepare_body``)."""
        data = await self._request("POST", "prepare", json=_check_prepare_body(body))
        return _parse(JobStarted.from_api, data, "prepare")

    async def book_slot(
        self, provider: str, slot_id: str, approval_id: str, *, mode: str = "live"
    ) -> JobStarted:
        """Start a book-slot job: live mode only, after a live prepare for this approval."""
        if mode not in MODES:
            raise ValueError(f"mode must be one of {', '.join(MODES)} (got {mode!r})")
        body = {
            "provider": provider,
            "slot_id": check_id(slot_id, "slot_id"),
            "approval_id": check_id(approval_id, "approval_id"),
            "mode": mode,
        }
        data = await self._request("POST", "book-slot", json=body)
        return _parse(JobStarted.from_api, data, "book-slot")

    async def clear(self, provider: str, approval_id: str) -> JobStarted:
        """Start a clear job: it empties the trolley only if it holds what the gateway put in."""
        body = {"provider": provider, "approval_id": check_id(approval_id, "approval_id")}
        data = await self._request("POST", "clear", json=body)
        return _parse(JobStarted.from_api, data, "clear")

    # -- the fake shop ----------------------------------------------------------------------

    async def fake_place_order(self, approval_id: str | None = None) -> Order:
        """Check out the fake shop's trolley, as Marti does by paying in the app."""
        body: dict[str, Any] = {}
        if approval_id is not None:
            body["approval_id"] = check_id(approval_id, "approval_id")
        data = await self._request("POST", "fake/place-order", json=body)
        order = data.get("order")
        if not isinstance(order, Mapping):
            raise GatewayError("The gateway's place-order reply has no order")
        return _parse(Order.from_api, order, "place-order")

    async def fake_state(
        self,
        *,
        reset: bool | None = None,
        trolley: Mapping[str, int] | None = None,
        prices: Mapping[str, Decimal | float | None] | None = None,
        stock: Mapping[str, bool | None] | None = None,
        login: str | None = None,
        fault: str | None = _UNSET,
        amend: Mapping[str, str] | None = _UNSET,
    ) -> tuple[str, ...]:
        """Put the fake shop into an awkward state; return what changed.

        ``trolley`` maps product ids to quantities (replacing the trolley); ``fault=None`` and
        ``amend=None`` clear those.
        """
        body: dict[str, Any] = {}
        if reset is not None:
            body["reset"] = bool(reset)
        if trolley is not None:
            body["trolley"] = [
                {"product_uid": check_id(uid, "product_uid"), "qty": check_qty(qty)}
                for uid, qty in trolley.items()
            ]
        if prices is not None:
            body["prices"] = {
                check_id(uid, "product_uid"): None if p is None else json_money(p)
                for uid, p in prices.items()
            }
        if stock is not None:
            body["stock"] = {check_id(uid, "product_uid"): s for uid, s in stock.items()}
        if login is not None:
            if login not in FAKE_LOGINS:
                raise ValueError(f"login must be one of {', '.join(FAKE_LOGINS)}")
            body["login"] = login
        if fault is not _UNSET:
            if fault is not None and fault not in FAKE_FAULTS:
                raise ValueError(f"fault must be None or one of {', '.join(FAKE_FAULTS)}")
            body["fault"] = fault
        if amend is not _UNSET:
            if amend is not None and not set(amend) <= {"order_id", "order_no", "expires_at"}:
                raise ValueError("amend has only order_id, order_no and expires_at")
            body["amend"] = None if amend is None else dict(amend)
        data = await self._request("POST", "fake/state", json=body)
        changed = data.get("changed")
        return tuple(c for c in changed if isinstance(c, str)) if isinstance(changed, list) else ()

    # -- plumbing ---------------------------------------------------------------------------

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, str] | None = None,
        json: Mapping[str, Any] | None = None,
        timeout: float = READ_TIMEOUT,
    ) -> dict[str, Any]:
        """Send one request; return the reply's JSON object, or raise the matching error."""
        url = URL(f"{self._base}/v1/{path}")
        if params:
            url = url.with_query(params)
        _LOGGER.debug("%s %s", method, url.path)
        options: dict[str, Any] = {
            "headers": self._headers,
            "timeout": aiohttp.ClientTimeout(total=timeout),
        }
        if json is not None:
            options["json"] = json
        try:
            async with self._session.request(method, url, **options) as response:
                status = response.status
                try:
                    body = await response.json(content_type=None)
                except ValueError:
                    body = None
                if status >= 400:
                    if status == 401:
                        raise GatewayAuthError(
                            "The gateway refused the token (HTTP 401)", status=401,
                            code="unauthorized",
                        )
                    raise error_from(status, body if isinstance(body, dict) else None)
                if not isinstance(body, dict):
                    raise GatewayError(f"The gateway's reply from {url.path} is not a JSON object")
                return body
        except TimeoutError as err:
            raise GatewayConnectionError(f"The gateway didn't answer in time ({url.path})") from err
        except aiohttp.ClientError as err:
            raise GatewayConnectionError(f"Can't reach the gateway: {err}") from err


def _parse[T](reader: Callable[[Mapping[str, Any]], T], data: Any, what: str) -> T:
    """Read a reply with ``reader``; a reply without the expected fields is a GatewayError."""
    if not isinstance(data, Mapping):
        raise GatewayError(f"The gateway's {what} reply is not a JSON object")
    try:
        return reader(data)
    except (KeyError, TypeError, ValueError) as err:
        raise GatewayError(f"The gateway's {what} reply is not as expected: {err}") from err
