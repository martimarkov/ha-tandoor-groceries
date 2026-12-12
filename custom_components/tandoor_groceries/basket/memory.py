"""The product memory: which shop product Marti buys for each food (PLAN.md 5.2).

Kept in Home Assistant's storage (``.storage/tandoor_groceries.<entry id>.products``), which
Home Assistant's backups include. It is keyed by retailer, then Tandoor food id:

    {"retailers": {"fake": {"8": {"product_uid": "fake-onion-loose", ...}}},
     "foods": {"80": {"pack_choice": "least_left_over"},
               "8": {"search_words": "loose brown onions"}}}

Each record holds the product id, name and size, the pack amount and unit read from them, the
last price, whether Marti confirmed it, a quantity rule ("auto" or a fixed number of packs), a
Pantry location for booking deliveries in, and a search hint such as "loose brown onions".

``foods`` holds per-food settings that hold at every retailer, whether or not a product is
remembered, each read on its own (data saved before one existed loads without it):

- a food's own pack choice ("least left over" for fresh milk, say), which overrides the
  basket's (Marti's follow-up to answer 35);
- its search words (answers 33 and 40), searched instead of its name whenever it has no
  usable remembered product. They win over a product record's older search hint, which keeps
  working where no words are set.

The basket card's actions (runner.py, C2) write it: a chosen or confirmed product is
remembered as confirmed, "Forget" forgets it, and setting search words forgets the remembered
product too. Approving a basket (C3) will remember its choices. The builder only reads it.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, Literal, Protocol

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from ..const import DOMAIN
from ..gateway.api import clean_query
from ..gateway.models import Product
from .matching import PackChoice
from .packs import parse_pack

STORAGE_VERSION = 1

type QuantityRule = Literal["auto"] | int


def storage_key(entry_id: str) -> str:
    """The storage key for a config entry's product memory."""
    return f"{DOMAIN}.{entry_id}.products"


@dataclass(frozen=True, slots=True)
class RememberedProduct:
    """The product bought for one food at one retailer."""

    product_uid: str
    name: str
    size: str | None = None
    pack_amount: float | None = None
    """One pack's contents in ``pack_unit``, read from the size or name."""
    pack_unit: str | None = None
    """g, ml or item."""
    last_price: Decimal | None = None
    confirmed: bool = False
    quantity: QuantityRule = "auto"
    """"auto" counts packs from the need; a number is always bought as is."""
    location_id: int | None = None
    """The Tandoor Pantry location a delivery of it is booked into."""
    hint: str | None = None
    """Searched instead of the food's name, such as "loose brown onions"."""

    @classmethod
    def from_product(
        cls,
        product: Product,
        *,
        confirmed: bool = True,
        quantity: QuantityRule = "auto",
        location_id: int | None = None,
        hint: str | None = None,
    ) -> RememberedProduct:
        """Remember a product as the gateway returned it."""
        pack = parse_pack(product.size, product.name, product.unit_price)
        amount: float | None = None
        unit: str | None = None
        if pack is not None:
            if pack.total is not None:
                amount, unit = pack.total, "g" if pack.dimension == "mass" else "ml"
            else:
                amount, unit = float(pack.items), "item"
        return cls(
            product_uid=product.product_uid,
            name=product.name,
            size=product.size,
            pack_amount=amount,
            pack_unit=unit,
            last_price=product.price,
            confirmed=confirmed,
            quantity=_quantity(quantity),
            location_id=location_id,
            hint=hint.strip() or None if hint else None,
        )

    def as_dict(self) -> dict[str, Any]:
        """Return the record as JSON for the store (the price as text, so it stays exact)."""
        return {
            "product_uid": self.product_uid,
            "name": self.name,
            "size": self.size,
            "pack_amount": self.pack_amount,
            "pack_unit": self.pack_unit,
            "last_price": None if self.last_price is None else str(self.last_price),
            "confirmed": self.confirmed,
            "quantity": self.quantity,
            "location_id": self.location_id,
            "hint": self.hint,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RememberedProduct:
        """Read a stored record; fields it lacks get their defaults."""
        price = data.get("last_price")
        try:
            last_price = Decimal(str(price)) if price is not None else None
        except InvalidOperation:
            last_price = None
        amount = data.get("pack_amount")
        location = data.get("location_id")
        return cls(
            product_uid=str(data["product_uid"]),
            name=str(data.get("name") or ""),
            size=data.get("size") if isinstance(data.get("size"), str) else None,
            pack_amount=float(amount) if isinstance(amount, int | float) else None,
            pack_unit=data.get("pack_unit") if isinstance(data.get("pack_unit"), str) else None,
            last_price=last_price,
            confirmed=data.get("confirmed") is True,
            quantity=_quantity(data.get("quantity", "auto"), strict=False),
            location_id=location if isinstance(location, int) and not isinstance(location, bool)
            else None,
            hint=data.get("hint") if isinstance(data.get("hint"), str) else None,
        )


def _quantity(value: Any, *, strict: bool = True) -> QuantityRule:
    """Return a quantity rule: "auto" or a whole number of packs from 1 to 99."""
    if value == "auto":
        return "auto"
    if isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= 99:
        return value
    if strict:
        raise ValueError(f'A quantity rule is "auto" or a whole number from 1 to 99 ({value!r})')
    return "auto"


class Remembered(Protocol):
    """What the basket builder needs from the memory."""

    def get(self, retailer: str, food_id: int) -> RememberedProduct | None:
        """The product remembered for this food at this retailer, if any."""

    def pack_choice(self, food_id: int) -> PackChoice | None:
        """The food's own pack choice, if it overrides the basket's."""

    def search_words(self, food_id: int) -> str | None:
        """What to search for instead of the food's name, if anything."""


def search_text(words: str | None) -> str | None:
    """Search words as they are kept and sent: one line, at most 200 characters; None if blank."""
    try:
        return clean_query(words or "")
    except ValueError:
        return None


class ProductMemory:
    """The product memory of one config entry."""

    def __init__(self, hass: HomeAssistant, entry_id: str) -> None:
        """Use the store ``tandoor_groceries.<entry_id>.products``."""
        self._store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, storage_key(entry_id))
        self._records: dict[str, dict[int, RememberedProduct]] = {}
        self._pack_choices: dict[int, PackChoice] = {}
        self._search_words: dict[int, str] = {}
        self._loaded = False

    async def async_load(self) -> None:
        """Read the store. A record or setting that can't be read is skipped."""
        data = await self._store.async_load() or {}
        records: dict[str, dict[int, RememberedProduct]] = {}
        retailers = data.get("retailers") if isinstance(data, dict) else None
        for retailer, foods in (retailers if isinstance(retailers, dict) else {}).items():
            if not isinstance(foods, dict):
                continue
            for food_id, record in foods.items():
                try:
                    records.setdefault(retailer, {})[int(food_id)] = RememberedProduct.from_dict(
                        record
                    )
                except (KeyError, TypeError, ValueError):
                    continue
        choices: dict[int, PackChoice] = {}
        search_words: dict[int, str] = {}
        settings = data.get("foods") if isinstance(data, dict) else None
        for key, setting in (settings if isinstance(settings, dict) else {}).items():
            try:
                food_id = int(key)
            except (TypeError, ValueError):
                continue
            if not isinstance(setting, dict):
                continue
            try:
                choices[food_id] = PackChoice(setting["pack_choice"])
            except (KeyError, TypeError, ValueError):
                pass
            words = setting.get("search_words")
            if isinstance(words, str) and (text := search_text(words)) is not None:
                search_words[food_id] = text
        self._records = records
        self._pack_choices = choices
        self._search_words = search_words
        self._loaded = True

    def get(self, retailer: str, food_id: int) -> RememberedProduct | None:
        """The product remembered for this food at this retailer, if any."""
        self._check_loaded()
        return self._records.get(retailer, {}).get(food_id)

    def all(self, retailer: str) -> dict[int, RememberedProduct]:
        """Every food's remembered product at this retailer."""
        self._check_loaded()
        return dict(self._records.get(retailer, {}))

    async def remember(self, retailer: str, food_id: int, product: RememberedProduct) -> None:
        """Remember (or replace) the product for this food at this retailer, and save."""
        self._check_loaded()
        self._records.setdefault(retailer, {})[int(food_id)] = product
        await self._save()

    async def forget(self, retailer: str, food_id: int) -> bool:
        """Forget this food's product at this retailer; return False if there was none."""
        self._check_loaded()
        foods = self._records.get(retailer, {})
        if foods.pop(int(food_id), None) is None:
            return False
        if not foods:
            self._records.pop(retailer, None)
        await self._save()
        return True

    def pack_choice(self, food_id: int) -> PackChoice | None:
        """The food's own pack choice, if it overrides the basket's."""
        self._check_loaded()
        return self._pack_choices.get(int(food_id))

    def pack_choices(self) -> dict[int, PackChoice]:
        """Every food's own pack choice."""
        self._check_loaded()
        return dict(self._pack_choices)

    async def async_set_pack_choice(self, food_id: int, choice: PackChoice | str | None) -> None:
        """Set the food's own pack choice, or clear it with None (the basket's then holds)."""
        self._check_loaded()
        if choice is None:
            if self._pack_choices.pop(int(food_id), None) is None:
                return
        else:
            self._pack_choices[int(food_id)] = PackChoice(choice)
        await self._save()

    def search_words(self, food_id: int) -> str | None:
        """What to search for instead of the food's name, if anything."""
        self._check_loaded()
        return self._search_words.get(int(food_id))

    async def async_set_search_words(self, food_id: int, words: str | None) -> None:
        """Set the food's search words (at every retailer), or clear them with None or blanks.

        They are kept as they are searched (``search_text``): one line, at most 200 characters.
        """
        self._check_loaded()
        text = search_text(words)
        if text is None:
            if self._search_words.pop(int(food_id), None) is None:
                return
        elif self._search_words.get(int(food_id)) == text:
            return
        else:
            self._search_words[int(food_id)] = text
        await self._save()

    def _check_loaded(self) -> None:
        if not self._loaded:
            raise RuntimeError("ProductMemory.async_load() must run first")

    async def _save(self) -> None:
        foods: dict[str, dict[str, str]] = {}
        for food_id in sorted(set(self._pack_choices) | set(self._search_words)):
            setting: dict[str, str] = {}
            if (choice := self._pack_choices.get(food_id)) is not None:
                setting["pack_choice"] = str(choice)
            if (words := self._search_words.get(food_id)) is not None:
                setting["search_words"] = words
            foods[str(food_id)] = setting
        await self._store.async_save(
            {
                "retailers": {
                    retailer: {str(food_id): rec.as_dict() for food_id, rec in foods.items()}
                    for retailer, foods in self._records.items()
                },
                "foods": foods,
            }
        )
