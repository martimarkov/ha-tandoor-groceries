"""What the groceries gateway's API v1 returns, as small frozen dataclasses.

Each ``from_api`` reads one object as the gateway writes it (swanyard/api.ts in the fork). The
code there is the reference; where its README differs, the code wins.

- Money is parsed as ``Decimal(str(x))``, so 3.99 stays 3.99; whole pounds arrive as ints.
- Nearly everything may be null: a product's price, unit price, size and stock; basket and
  order totals; a prepare's drift; an order's placed time, ``upcoming`` and slot; the gateway's
  revision; a real retailer's login before its first check. Null means "unknown", never 0.
- Slot times are kept as the text the gateway sends: Tesco's are ISO times, Sainsbury's are
  "HH:MM" with dates such as "Monday 17 Feb" (PLAN.md 4.9).

A missing required field raises KeyError, TypeError or ValueError; the client turns that into a
``GatewayError``.

``listed_retailers`` decides from a health answer which shops Home Assistant offers.

Pure: no Home Assistant imports and no I/O.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

from ..const import FAKE_RETAILER


def money(value: Any) -> Decimal | None:
    """Return a JSON number as an exact Decimal (3.99 stays 3.99); anything else is unknown."""
    if value is None or isinstance(value, bool) or not isinstance(value, int | float):
        return None
    try:
        result = Decimal(str(value))
    except InvalidOperation:
        return None
    return result if result.is_finite() else None


def _int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return None


def _bool(value: Any) -> bool | None:
    return value if isinstance(value, bool) else None


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) else None


def _required_text(data: Mapping[str, Any], key: str) -> str:
    value = data[key]
    if not isinstance(value, str):
        raise TypeError(f"{key} is not text")
    return value


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


# -- products -------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class UnitPrice:
    """The shelf-edge price per measure, such as £1.10 per "litre" or £0.18 "each"."""

    measure: str
    price: Decimal | None

    @classmethod
    def from_api(cls, data: Any) -> UnitPrice | None:
        """Read ``{measure, price}``; None when there is none."""
        if not isinstance(data, Mapping) or not isinstance(data.get("measure"), str):
            return None
        return cls(measure=data["measure"], price=money(data.get("price")))


@dataclass(frozen=True, slots=True)
class Product:
    """A product as search-batch and lookup return it (the gateway's ``candidate``)."""

    product_uid: str
    name: str
    price: Decimal | None
    """None when the shop shows no usable price. Never "free"."""
    currency: str = "GBP"
    unit_price: UnitPrice | None = None
    size: str | None = None
    """Only Ocado and the fake shop send one; Tesco and Sainsbury's put the pack in the name."""
    in_stock: bool | None = True
    """None when the shop doesn't say."""
    gtin: str | None = None
    shelf_life_days: int | None = None

    @classmethod
    def from_api(cls, data: Mapping[str, Any]) -> Product:
        """Read one candidate."""
        return cls(
            product_uid=_required_text(data, "product_uid"),
            name=_text(data.get("name")) or "",
            price=money(data.get("price")),
            currency=_text(data.get("currency")) or "GBP",
            unit_price=UnitPrice.from_api(data.get("unit_price")),
            size=_text(data.get("size")),
            in_stock=_bool(data.get("in_stock")),
            gtin=_text(data.get("gtin")),
            shelf_life_days=_int(data.get("shelf_life_days")),
        )


@dataclass(frozen=True, slots=True)
class QueryError:
    """Why one search in a batch failed. Uses ``code``, not ``error``."""

    status: int | None
    code: str | None
    kind: str | None
    """For a 502: auth, waf, changed or outage."""
    message: str

    @classmethod
    def from_api(cls, data: Mapping[str, Any]) -> QueryError:
        """Read ``{status, code, kind, message}``."""
        return cls(
            status=_int(data.get("status")),
            code=_text(data.get("code")),
            kind=_text(data.get("kind")),
            message=_text(data.get("message")) or "The search failed.",
        )


@dataclass(frozen=True, slots=True)
class SearchResult:
    """One query's candidates, best first as the shop ranks them, or the error it got."""

    query: str
    candidates: tuple[Product, ...]
    error: QueryError | None = None

    @classmethod
    def from_api(cls, data: Mapping[str, Any]) -> SearchResult:
        """Read ``{query, candidates, error?}``."""
        error = data.get("error")
        return cls(
            query=_text(data.get("query")) or "",
            candidates=tuple(Product.from_api(c) for c in _list(data.get("candidates"))),
            error=QueryError.from_api(error) if isinstance(error, Mapping) else None,
        )


@dataclass(frozen=True, slots=True)
class LookupResult:
    """A remembered product looked up by id. A miss is only ``{product_uid, found: false}``."""

    product_uid: str
    found: bool
    product: Product | None = None

    @classmethod
    def from_api(cls, data: Mapping[str, Any]) -> LookupResult:
        """Read ``{product_uid, found, ...candidate}``."""
        uid = _required_text(data, "product_uid")
        found = data.get("found") is True
        return cls(product_uid=uid, found=found, product=Product.from_api(data) if found else None)


# -- health -----------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class RetailerStatus:
    """One retailer in /v1/health. Real retailers answer from their last login check."""

    id: str
    label: str
    enabled: bool
    login: str | None
    """ok, expired, missing or error; None before a real retailer's first check."""
    kind: str | None
    expires_at: str | None
    last_check: str | None
    busy: str | None
    """The kind of write job holding the retailer (prepare, clear, ...), or None."""
    reason: str | None = None
    """Why a switched-off retailer is off."""

    @classmethod
    def from_api(cls, retailer_id: str, data: Mapping[str, Any]) -> RetailerStatus:
        """Read ``{label, enabled, login, kind, expires_at, last_check, busy, reason?}``."""
        return cls(
            id=retailer_id,
            label=_text(data.get("label")) or retailer_id,
            enabled=data.get("enabled") is True,
            login=_text(data.get("login")),
            kind=_text(data.get("kind")),
            expires_at=_text(data.get("expires_at")),
            last_check=_text(data.get("last_check")),
            busy=_text(data.get("busy")),
            reason=_text(data.get("reason")),
        )


@dataclass(frozen=True, slots=True)
class Health:
    """GET /v1/health."""

    status: str
    version: str | None
    revision: str | None
    mode_cap: str
    """GATEWAY_MAX_MODE: dry, trolley, live or pay. Home Assistant never asks for more."""
    max_order_gbp: Decimal | None
    retailers: Mapping[str, RetailerStatus]

    @classmethod
    def from_api(cls, data: Mapping[str, Any]) -> Health:
        """Read the health reply."""
        retailers = data.get("retailers")
        if not isinstance(retailers, Mapping):
            raise TypeError("retailers is not an object")
        return cls(
            status=_required_text(data, "status"),
            version=_text(data.get("version")),
            revision=_text(data.get("revision")),
            mode_cap=_required_text(data, "mode_cap"),
            max_order_gbp=money(data.get("max_order_gbp")),
            retailers={
                rid: RetailerStatus.from_api(rid, value)
                for rid, value in retailers.items()
                if isinstance(value, Mapping)
            },
        )


def listed_retailers(health: Health | None, current: str | None = None) -> dict[str, str]:
    """The shops to offer, id to label, in the gateway's order.

    - A real shop the gateway has switched on, once it has had a login: its last check says
      ok, expired or error. Not ``missing`` (never logged in) or None (not checked yet).
    - The fake shop whenever the gateway has it switched on, whatever its login.
    - ``current``, the chosen shop, last if it would otherwise vanish, labelled by the gateway
      or by its id when the gateway doesn't list it.
    """
    listed = {
        rid: status.label
        for rid, status in (health.retailers.items() if health is not None else ())
        if status.enabled and (rid == FAKE_RETAILER or status.login not in (None, "missing"))
    }
    if current and current not in listed:
        status = health.retailers.get(current) if health is not None else None
        listed[current] = status.label if status is not None else current
    return listed


# -- slots, trolley, orders ---------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Slot:
    """A delivery slot. The times are the shop's own text (see the module notes)."""

    slot_id: str | None
    date: str | None
    start_time: str | None
    end_time: str | None
    price: Decimal | None
    available: bool

    @classmethod
    def from_api(cls, data: Mapping[str, Any]) -> Slot:
        """Read ``{slot_id, date, start_time, end_time, price, available}``."""
        slot_id = data.get("slot_id")
        return cls(
            slot_id=str(slot_id) if isinstance(slot_id, str | int) else None,
            date=_text(data.get("date")),
            start_time=_text(data.get("start_time")),
            end_time=_text(data.get("end_time")),
            price=money(data.get("price")),
            available=data.get("available") is True,
        )


@dataclass(frozen=True, slots=True)
class Slots:
    """GET /v1/slots: the shop's slots, cached by the gateway for 10 minutes."""

    provider: str
    from_cache: bool
    fetched_at: str | None
    slots: tuple[Slot, ...]

    @classmethod
    def from_api(cls, data: Mapping[str, Any]) -> Slots:
        """Read the slots reply."""
        return cls(
            provider=_required_text(data, "provider"),
            from_cache=data.get("from_cache") is True,
            fetched_at=_text(data.get("fetched_at")),
            slots=tuple(Slot.from_api(s) for s in _list(data.get("slots"))),
        )


@dataclass(frozen=True, slots=True)
class BasketItem:
    """A trolley line, or a line of an order."""

    product_uid: str
    name: str
    quantity: int
    unit_price: Decimal | None
    total_price: Decimal | None
    item_id: str | None = None

    @classmethod
    def from_api(cls, data: Mapping[str, Any]) -> BasketItem:
        """Read ``{item_id?, product_uid, name, quantity, unit_price, total_price}``."""
        quantity = _int(data.get("quantity"))
        if quantity is None:
            raise TypeError("quantity is not a whole number")
        return cls(
            product_uid=_required_text(data, "product_uid"),
            name=_text(data.get("name")) or "",
            quantity=quantity,
            unit_price=money(data.get("unit_price")),
            total_price=money(data.get("total_price")),
            item_id=_text(data.get("item_id")),
        )


@dataclass(frozen=True, slots=True)
class Amend:
    """An upcoming order open for changes: the trolley is that order, and is never touched."""

    order_id: str | None
    order_no: str | None
    expires_at: str | None

    @classmethod
    def from_api(cls, data: Any) -> Amend | None:
        """Read ``{order_id, order_no?, expires_at?}``; None when there is none."""
        if not isinstance(data, Mapping):
            return None
        return cls(
            order_id=_text(data.get("order_id")),
            order_no=_text(data.get("order_no")),
            expires_at=_text(data.get("expires_at")),
        )


@dataclass(frozen=True, slots=True)
class TrolleyRecord:
    """What the gateway put in this trolley, if it filled it."""

    approval_id: str | None
    mode: str | None
    job_id: str | None
    filled_at: str | None
    exact: bool
    """The trolley still holds exactly what the gateway added."""
    slot_id: str | None
    interrupted: str | None
    """A restart cut off this job kind (prepare, clear, book-slot) while it ran."""

    @classmethod
    def from_api(cls, data: Any) -> TrolleyRecord | None:
        """Read the basket's ``gateway`` object; None when there is none."""
        if not isinstance(data, Mapping):
            return None
        return cls(
            approval_id=_text(data.get("approval_id")),
            mode=_text(data.get("mode")),
            job_id=_text(data.get("job_id")),
            filled_at=_text(data.get("filled_at")),
            exact=data.get("exact") is True,
            slot_id=_text(data.get("slot_id")),
            interrupted=_text(data.get("interrupted")),
        )


@dataclass(frozen=True, slots=True)
class Basket:
    """GET /v1/basket: the shop's trolley."""

    provider: str
    items: tuple[BasketItem, ...]
    total_quantity: int
    total_cost: Decimal | None
    currency: str
    amend: Amend | None
    gateway: TrolleyRecord | None

    @classmethod
    def from_api(cls, data: Mapping[str, Any]) -> Basket:
        """Read the basket reply."""
        return cls(
            provider=_required_text(data, "provider"),
            items=tuple(BasketItem.from_api(i) for i in _list(data.get("items"))),
            total_quantity=_int(data.get("total_quantity")) or 0,
            total_cost=money(data.get("total_cost")),
            currency=_text(data.get("currency")) or "GBP",
            amend=Amend.from_api(data.get("amend")),
            gateway=TrolleyRecord.from_api(data.get("gateway")),
        )


@dataclass(frozen=True, slots=True)
class Order:
    """An order. ``placed_at`` and ``upcoming`` are not given by every shop."""

    order_id: str
    status: str | None
    total: Decimal | None
    goods_total: Decimal | None
    delivery_price: Decimal | None
    placed_at: str | None
    upcoming: bool | None
    delivery_slot: Slot | None
    items: tuple[BasketItem, ...]

    @classmethod
    def from_api(cls, data: Mapping[str, Any]) -> Order:
        """Read the gateway's order view."""
        slot = data.get("delivery_slot")
        return cls(
            order_id=_required_text(data, "order_id"),
            status=_text(data.get("status")),
            total=money(data.get("total")),
            goods_total=money(data.get("goods_total")),
            delivery_price=money(data.get("delivery_price")),
            placed_at=_text(data.get("placed_at")),
            upcoming=_bool(data.get("upcoming")),
            delivery_slot=Slot.from_api(slot) if isinstance(slot, Mapping) else None,
            items=tuple(BasketItem.from_api(i) for i in _list(data.get("items"))),
        )


@dataclass(frozen=True, slots=True)
class Orders:
    """GET /v1/orders, newest first."""

    provider: str
    upcoming_listed: bool | None
    """Upcoming orders were asked for (True), could not be (False), or aren't separate (None)."""
    orders: tuple[Order, ...]

    @classmethod
    def from_api(cls, data: Mapping[str, Any]) -> Orders:
        """Read the orders reply."""
        return cls(
            provider=_required_text(data, "provider"),
            upcoming_listed=_bool(data.get("upcoming_listed")),
            orders=tuple(Order.from_api(o) for o in _list(data.get("orders"))),
        )


@dataclass(frozen=True, slots=True)
class StoreNumber:
    """GET /v1/store-number (Sainsbury's only): the store the account delivers from."""

    provider: str
    store_number: str | None
    flexi_stores: tuple[str, ...]
    reservation_type: str | None
    configured: str | None

    @classmethod
    def from_api(cls, data: Mapping[str, Any]) -> StoreNumber:
        """Read the store-number reply."""
        return cls(
            provider=_required_text(data, "provider"),
            store_number=_text(data.get("store_number")),
            flexi_stores=tuple(s for s in _list(data.get("flexi_stores")) if isinstance(s, str)),
            reservation_type=_text(data.get("reservation_type")),
            configured=_text(data.get("configured")),
        )


# -- jobs ---------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class JobStarted:
    """The 202 answer to prepare, clear and book-slot."""

    job_id: str
    status: str
    kind: str | None
    provider: str | None
    mode: str | None = None

    @classmethod
    def from_api(cls, data: Mapping[str, Any]) -> JobStarted:
        """Read ``{job_id, status, kind, provider, mode?}``."""
        return cls(
            job_id=_required_text(data, "job_id"),
            status=_text(data.get("status")) or "running",
            kind=_text(data.get("kind")),
            provider=_text(data.get("provider")),
            mode=_text(data.get("mode")),
        )


@dataclass(frozen=True, slots=True)
class Job:
    """GET /v1/jobs/{id}. ``error`` is ``{status, code, message, ...}``: it uses ``code``."""

    job_id: str
    kind: str | None
    provider: str | None
    approval_id: str | None
    mode: str | None
    status: str
    """running, done or failed."""
    created_at: str | None
    finished_at: str | None
    result: Mapping[str, Any] | None
    error: Mapping[str, Any] | None

    @property
    def running(self) -> bool:
        """The job has not finished yet."""
        return self.status == "running"

    @classmethod
    def from_api(cls, data: Mapping[str, Any]) -> Job:
        """Read the job view."""
        result = data.get("result")
        error = data.get("error")
        return cls(
            job_id=_required_text(data, "job_id"),
            kind=_text(data.get("kind")),
            provider=_text(data.get("provider")),
            approval_id=_text(data.get("approval_id")),
            mode=_text(data.get("mode")),
            status=_required_text(data, "status"),
            created_at=_text(data.get("created_at")),
            finished_at=_text(data.get("finished_at")),
            result=result if isinstance(result, Mapping) else None,
            error=error if isinstance(error, Mapping) else None,
        )


@dataclass(frozen=True, slots=True)
class PreparedLine:
    """One line of a prepare's result."""

    product_uid: str
    name: str | None
    qty: int
    approved_price: Decimal | None
    current_price: Decimal | None
    line_total: Decimal | None
    in_trolley: int
    status: str
    """ok, not_found, out_of_stock, price_unknown, not_added, short or over."""
    move_pct: Decimal | None
    error: str | None = None

    @classmethod
    def from_api(cls, data: Mapping[str, Any]) -> PreparedLine:
        """Read one entry of the result's ``lines``."""
        return cls(
            product_uid=_required_text(data, "product_uid"),
            name=_text(data.get("name")),
            qty=_int(data.get("qty")) or 0,
            approved_price=money(data.get("approved_price")),
            current_price=money(data.get("current_price")),
            line_total=money(data.get("line_total")),
            in_trolley=_int(data.get("in_trolley")) or 0,
            status=_text(data.get("status")) or "",
            move_pct=money(data.get("move_pct")),
            error=_text(data.get("error")),
        )


@dataclass(frozen=True, slots=True)
class PrepareResult:
    """A finished prepare job's result, dry or written.

    Dry runs fill ``would_fill``; trolley and live runs fill ``filled`` and ``trolley_total``.
    ``reasons`` lists why re-approval is needed: drift, missing, extra, over_limit,
    total_unknown (written) or drift, missing, price_unknown (dry).
    """

    provider: str
    mode: str
    approval_id: str | None
    fingerprint: str | None
    written: bool
    summary: str
    approved_total: Decimal | None
    limit: Decimal | None
    repriced_total: Decimal | None
    trolley_total: Decimal | None
    difference: Decimal | None
    drift_pct: Decimal | None
    needs_reapproval: bool
    reasons: tuple[str, ...]
    lines: tuple[PreparedLine, ...]
    missing: tuple[Mapping[str, Any], ...]
    moved: tuple[Mapping[str, Any], ...]
    extra: tuple[Mapping[str, Any], ...]
    over_limit: bool | None = None
    would_fill: Mapping[str, Any] | None = None
    filled: Mapping[str, Any] | None = None

    @classmethod
    def from_api(cls, data: Mapping[str, Any]) -> PrepareResult:
        """Read a prepare job's ``result``."""

        def dicts(key: str) -> tuple[Mapping[str, Any], ...]:
            return tuple(x for x in _list(data.get(key)) if isinstance(x, Mapping))

        would_fill = data.get("would_fill")
        filled = data.get("filled")
        return cls(
            provider=_required_text(data, "provider"),
            mode=_required_text(data, "mode"),
            approval_id=_text(data.get("approval_id")),
            fingerprint=_text(data.get("fingerprint")),
            written=data.get("written") is True,
            summary=_text(data.get("summary")) or "",
            approved_total=money(data.get("approved_total")),
            limit=money(data.get("limit")),
            repriced_total=money(data.get("repriced_total")),
            trolley_total=money(data.get("trolley_total")),
            difference=money(data.get("difference")),
            drift_pct=money(data.get("drift_pct")),
            needs_reapproval=data.get("needs_reapproval") is True,
            reasons=tuple(r for r in _list(data.get("reasons")) if isinstance(r, str)),
            lines=tuple(PreparedLine.from_api(x) for x in dicts("lines")),
            missing=dicts("missing"),
            moved=dicts("moved"),
            extra=dicts("extra"),
            over_limit=_bool(data.get("over_limit")),
            would_fill=would_fill if isinstance(would_fill, Mapping) else None,
            filled=filled if isinstance(filled, Mapping) else None,
        )
