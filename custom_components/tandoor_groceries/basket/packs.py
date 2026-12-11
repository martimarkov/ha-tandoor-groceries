"""What one pack of a product holds, read from its size, else its name (PLAN.md 5.2).

Pure: no Home Assistant imports and no I/O.

Only Ocado and the fake shop send a ``size``; Tesco and Sainsbury's put the pack in the name
("Tesco Chopped Tomatoes 4X400g"), so the name is read when the size says nothing. Forms
understood, in this order of preference within one text:

- a multipack: "4 x 400g", "4X400g", "6 x 1.5L" (4 items of 400 g each);
- a counted pack with a total: "2 Pack 300g" (2 items, 300 g in all);
- an amount: "1.5kg", "500g", "2.272L", "568ml", "1L", "75cl";
- a count: "6 Pack", "12 pack", "Pack of 6", "Eggs x12";
- sold singly: "Loose" in the name, or a unit price per "each" (Sainsbury's writes "ea").

Loose produce priced by weight is the exception: Sainsbury's "Onions Loose" costs £0.95 with a
unit price of £0.95 per kg, so one of it is a kilo, not an onion. A "Loose" product whose unit
price is per kg, g, litre or ml has no pack that can be read (None), so its packs can't be
counted, and ``sold_by_weight`` says so for the basket's "check quantity" (PLAN.md 4.11).

When the size gives only an amount and the name gives the same amount as a counted pack
("300g" and "Fake Chicken Breast Fillets 2 Pack 300g"), the name's item count is kept.

Pints are not read: UK labels give the metric amount too, and PLAN.md 5.3 allows no
conversions beyond g/kg and ml/l (cl is the same metric volume).
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Literal

from ..gateway.models import UnitPrice

type Dimension = Literal["mass", "volume", "count"]

# Units, longest spellings first so "kg" is not read as "g" and "ml" not as "l".
_UNITS: dict[str, tuple[Dimension, float]] = {
    "kilograms": ("mass", 1000.0),
    "kilogram": ("mass", 1000.0),
    "kilos": ("mass", 1000.0),
    "kilo": ("mass", 1000.0),
    "kg": ("mass", 1000.0),
    "grams": ("mass", 1.0),
    "gram": ("mass", 1.0),
    "gr": ("mass", 1.0),
    "g": ("mass", 1.0),
    "millilitres": ("volume", 1.0),
    "millilitre": ("volume", 1.0),
    "milliliters": ("volume", 1.0),
    "milliliter": ("volume", 1.0),
    "ml": ("volume", 1.0),
    "cl": ("volume", 10.0),
    "litres": ("volume", 1000.0),
    "litre": ("volume", 1000.0),
    "liters": ("volume", 1000.0),
    "liter": ("volume", 1000.0),
    "ltr": ("volume", 1000.0),
    "l": ("volume", 1000.0),
}
_UNIT = "|".join(sorted(_UNITS, key=len, reverse=True))

# Unit-price measures, as the shops write them: what one "measure" is.
_MEASURES: dict[str, Dimension] = {
    "each": "count",
    "ea": "count",
    "kg": "mass",
    "g": "mass",
    "100g": "mass",
    "ltr": "volume",
    "litre": "volume",
    "liter": "volume",
    "l": "volume",
    "ml": "volume",
    "100ml": "volume",
}
_NUMBER = r"(?<![\d.])(\d+(?:\.\d+)?)"

# "4 x 400g", "4X400g", and the same with a multiplication sign (U+00D7).
_MULTIPACK = re.compile(
    rf"(?<![\d.])(\d+)\s*[x\u00d7]\s*(\d+(?:\.\d+)?)\s*({_UNIT})\b", re.IGNORECASE
)
_PACK_TOTAL = re.compile(
    rf"(?<![\d.])(\d+)\s*(?:pack|pk)\b\s*[,(]?\s*(\d+(?:\.\d+)?)\s*({_UNIT})\b", re.IGNORECASE
)
_AMOUNT = re.compile(rf"{_NUMBER}\s*({_UNIT})\b", re.IGNORECASE)
_COUNT = re.compile(r"(?<![\d.])(\d+)\s*(?:pack|pk|pieces|piece|pcs)\b", re.IGNORECASE)
_PACK_OF = re.compile(r"\bpack\s+of\s+(\d+)\b", re.IGNORECASE)
_TIMES = re.compile(r"(?<![\w.])x\s?(\d+)\b", re.IGNORECASE)
_LOOSE = re.compile(r"\bloose\b", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class Pack:
    """What one pack holds: ``items`` items of ``amount`` g or ml each, or a count.

    ``amount`` is None for a count-only pack ("6 Pack", "Loose"). ``counted`` says the number
    of items was stated (a multipack, "N Pack", "Loose" or "each"), not just assumed to be 1.
    """

    items: int
    amount: float | None
    dimension: Dimension
    counted: bool = False

    @property
    def total(self) -> float | None:
        """The pack's whole contents in g or ml, or None for a count-only pack."""
        return None if self.amount is None else self.items * self.amount


def parse_pack(
    size: str | None, name: str | None, unit_price: UnitPrice | str | None = None
) -> Pack | None:
    """Return what one pack holds, from ``size`` first, then the name; None if neither says.

    ``unit_price`` may be the product's unit price or just its measure ("each", "kg").
    Loose produce priced by weight has no pack that can be read (see ``sold_by_weight``).
    """
    from_size = _parse_text(size) if size else None
    from_name = _parse_text(name) if name else None
    if from_size is not None:
        if (
            from_name is not None
            and from_name.counted
            and not from_size.counted
            and from_name.dimension == from_size.dimension
            and _same(from_name.total, from_size.total)
        ):
            return from_name
        return from_size
    if from_name is not None:
        return from_name
    dimension = measure_dimension(unit_price)
    if sold_by_weight(name, unit_price):
        return None
    if (name and _LOOSE.search(name)) or dimension == "count":
        return Pack(items=1, amount=None, dimension="count", counted=True)
    return None


def measure_dimension(unit_price: UnitPrice | str | None) -> Dimension | None:
    """What a unit price is per: count ("each", "ea"), mass, volume, or None if not known."""
    measure = unit_price.measure if isinstance(unit_price, UnitPrice) else unit_price
    if not measure:
        return None
    return _MEASURES.get(measure.strip().casefold())


def sold_by_weight(name: str | None, unit_price: UnitPrice | str | None) -> bool:
    """A "Loose" product priced per kg, g, litre or ml: one of it is a weight, not an item."""
    return bool(name and _LOOSE.search(name)) and measure_dimension(unit_price) in (
        "mass",
        "volume",
    )


def _same(a: float | None, b: float | None) -> bool:
    return a is not None and b is not None and math.isclose(a, b, rel_tol=0.01)


def _unit(text: str) -> tuple[Dimension, float]:
    return _UNITS[text.casefold()]


def _parse_text(text: str) -> Pack | None:
    """Read one size or name."""
    if match := _MULTIPACK.search(text):
        dimension, factor = _unit(match.group(3))
        items = int(match.group(1))
        if items > 0:
            return Pack(items, float(match.group(2)) * factor, dimension, counted=True)
    if match := _PACK_TOTAL.search(text):
        dimension, factor = _unit(match.group(3))
        items = int(match.group(1))
        if items > 0:
            total = float(match.group(2)) * factor
            return Pack(items, total / items, dimension, counted=True)
    if match := _AMOUNT.search(text):
        dimension, factor = _unit(match.group(2))
        amount = float(match.group(1)) * factor
        if amount > 0:
            return Pack(1, amount, dimension)
    if (
        (match := _COUNT.search(text))
        or (match := _PACK_OF.search(text))
        or (match := _TIMES.search(text))
    ):
        items = int(match.group(1))
        if items > 0:
            return Pack(items, None, "count", counted=True)
    return None
