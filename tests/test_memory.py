"""The product memory: per retailer and food, in Home Assistant's storage (PLAN.md 5.2)."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest
from homeassistant.core import HomeAssistant

from custom_components.tandoor_groceries.basket.matching import PackChoice
from custom_components.tandoor_groceries.basket.memory import (
    STORAGE_VERSION,
    ProductMemory,
    RememberedProduct,
    storage_key,
)
from custom_components.tandoor_groceries.gateway.models import Product

from .fake_gateway import CATALOGUE

PRODUCTS = {p["product_uid"]: Product.from_api(p) for p in CATALOGUE}
KEY = "tandoor_groceries.entry-1.products"


async def loaded(hass: HomeAssistant, entry_id: str = "entry-1") -> ProductMemory:
    memory = ProductMemory(hass, entry_id)
    await memory.async_load()
    return memory


async def test_remember_get_and_forget(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    memory = await loaded(hass)
    onion = RememberedProduct.from_product(
        PRODUCTS["fake-onion-loose"], hint="loose brown onions", location_id=3
    )

    assert memory.get("fake", 8) is None
    await memory.remember("fake", 8, onion)

    assert memory.get("fake", 8) == onion
    assert memory.get("tesco", 8) is None
    assert memory.all("fake") == {8: onion}
    assert hass_storage[KEY]["version"] == STORAGE_VERSION
    assert hass_storage[KEY]["data"] == {
        "retailers": {
            "fake": {
                "8": {
                    "product_uid": "fake-onion-loose",
                    "name": "Fake Brown Onion Loose",
                    "size": None,
                    "pack_amount": 1.0,
                    "pack_unit": "item",
                    "last_price": "0.18",
                    "confirmed": True,
                    "quantity": "auto",
                    "location_id": 3,
                    "hint": "loose brown onions",
                }
            }
        },
        "foods": {},
    }

    assert await memory.forget("fake", 8)
    assert not await memory.forget("fake", 8)
    assert memory.get("fake", 8) is None
    assert hass_storage[KEY]["data"] == {"retailers": {}, "foods": {}}


async def test_it_survives_a_restart(hass: HomeAssistant, hass_storage: dict[str, Any]) -> None:
    memory = await loaded(hass)
    mince = RememberedProduct.from_product(PRODUCTS["fake-mince-500g"], quantity=2)
    await memory.remember("fake", 12, mince)
    await memory.remember("tesco", 12, RememberedProduct("254656543", "Tesco Beef Mince 500G"))

    again = await loaded(hass)

    assert again.get("fake", 12) == mince
    assert again.get("fake", 12).last_price == Decimal("3.99")  # type: ignore[union-attr]
    assert again.get("fake", 12).quantity == 2  # type: ignore[union-attr]
    assert again.get("tesco", 12) == RememberedProduct("254656543", "Tesco Beef Mince 500G")
    # Another config entry has its own memory.
    assert (await loaded(hass, "entry-2")).get("fake", 12) is None


async def test_records_it_cannot_read_are_skipped(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    hass_storage[KEY] = {
        "version": STORAGE_VERSION,
        "key": KEY,
        "data": {
            "retailers": {
                "fake": {
                    "1": {"product_uid": "fake-eggs-6"},
                    "2": {"name": "no product id"},
                    "three": {"product_uid": "fake-milk-4pt"},
                    "4": {"product_uid": "fake-bread-800g", "quantity": 500,
                          "last_price": "lots", "location_id": True},
                },
                "tesco": "not a dict",
            }
        },
    }

    memory = await loaded(hass)

    assert memory.all("fake") == {
        1: RememberedProduct("fake-eggs-6", ""),
        4: RememberedProduct("fake-bread-800g", ""),
    }
    assert memory.all("tesco") == {}


def test_from_product_reads_the_pack() -> None:
    def pack(uid: str) -> tuple[float | None, str | None]:
        rec = RememberedProduct.from_product(PRODUCTS[uid])
        return rec.pack_amount, rec.pack_unit

    assert pack("fake-tomatoes-4x400g") == (1600.0, "g")
    assert pack("fake-milk-1pt") == (568.0, "ml")
    assert pack("fake-eggs-12") == (12.0, "item")
    assert pack("fake-chicken-breast-2") == (300.0, "g")
    no_pack = RememberedProduct.from_product(Product("x-1", "Something", Decimal(1)))
    assert (no_pack.pack_amount, no_pack.pack_unit, no_pack.hint) == (None, None, None)


@pytest.mark.parametrize("quantity", [0, 100, 2.5, "lots", True])
def test_a_quantity_rule_is_auto_or_1_to_99(quantity: Any) -> None:
    with pytest.raises(ValueError):
        RememberedProduct.from_product(PRODUCTS["fake-eggs-6"], quantity=quantity)


def test_a_blank_hint_is_no_hint() -> None:
    assert RememberedProduct.from_product(PRODUCTS["fake-eggs-6"], hint="  ").hint is None


async def test_it_must_be_loaded_first(hass: HomeAssistant) -> None:
    memory = ProductMemory(hass, "entry-1")
    with pytest.raises(RuntimeError):
        memory.get("fake", 1)
    with pytest.raises(RuntimeError):
        await memory.remember("fake", 1, RememberedProduct("fake-eggs-6", "Eggs"))


def test_storage_key() -> None:
    assert storage_key("abc") == "tandoor_groceries.abc.products"


# -- a food's own pack choice ---------------------------------------------------------------


async def test_a_foods_pack_choice_round_trip(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    memory = await loaded(hass)
    onion = RememberedProduct.from_product(PRODUCTS["fake-onion-loose"])
    await memory.remember("fake", 8, onion)

    assert memory.pack_choice(80) is None
    await memory.async_set_pack_choice(80, PackChoice.LEAST_LEFT_OVER)
    await memory.async_set_pack_choice(40, "cheapest")

    assert memory.pack_choice(80) == PackChoice.LEAST_LEFT_OVER
    assert memory.pack_choice(40) == PackChoice.CHEAPEST
    assert memory.pack_choices() == {80: PackChoice.LEAST_LEFT_OVER, 40: PackChoice.CHEAPEST}
    # Independent of any remembered product, and of the retailer.
    assert memory.get("fake", 80) is None
    assert hass_storage[KEY]["data"]["foods"] == {
        "40": {"pack_choice": "cheapest"},
        "80": {"pack_choice": "least_left_over"},
    }

    again = await loaded(hass)
    assert again.pack_choice(80) == PackChoice.LEAST_LEFT_OVER
    assert again.get("fake", 8) == onion

    # None clears the override; clearing one that isn't there changes nothing.
    await again.async_set_pack_choice(80, None)
    await again.async_set_pack_choice(99, None)
    assert again.pack_choice(80) is None
    assert hass_storage[KEY]["data"]["foods"] == {"40": {"pack_choice": "cheapest"}}
    with pytest.raises(ValueError):
        await again.async_set_pack_choice(40, "dearest")


async def test_data_saved_before_pack_choices_loads(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    hass_storage[KEY] = {
        "version": STORAGE_VERSION,
        "key": KEY,
        "data": {"retailers": {"fake": {"1": {"product_uid": "fake-eggs-6"}}}},
    }

    memory = await loaded(hass)

    assert memory.get("fake", 1) == RememberedProduct("fake-eggs-6", "")
    assert memory.pack_choices() == {}


async def test_pack_choices_it_cannot_read_are_skipped(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    hass_storage[KEY] = {
        "version": STORAGE_VERSION,
        "key": KEY,
        "data": {
            "retailers": [],
            "foods": {
                "1": {"pack_choice": "least_left_over"},
                "2": {"pack_choice": "dearest"},
                "three": {"pack_choice": "cheapest"},
                "4": "cheapest",
                "5": {},
            },
        },
    }

    memory = await loaded(hass)

    assert memory.pack_choices() == {1: PackChoice.LEAST_LEFT_OVER}
    assert memory.all("fake") == {}


# -- a food's search words ------------------------------------------------------------------------


async def test_a_foods_search_words_round_trip(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    memory = await loaded(hass)
    await memory.async_set_pack_choice(8, PackChoice.LEAST_LEFT_OVER)

    assert memory.search_words(8) is None
    await memory.async_set_search_words(8, "  loose\nbrown   onions ")
    await memory.async_set_search_words(40, "x" * 250)

    assert memory.search_words(8) == "loose brown onions"  # one line, as it is searched
    assert memory.search_words(40) == "x" * 200
    # Beside the pack choice, at every retailer, with or without a remembered product.
    assert memory.get("fake", 8) is None
    assert hass_storage[KEY]["data"]["foods"] == {
        "8": {"pack_choice": "least_left_over", "search_words": "loose brown onions"},
        "40": {"search_words": "x" * 200},
    }

    again = await loaded(hass)
    assert again.search_words(8) == "loose brown onions"
    assert again.pack_choice(8) == PackChoice.LEAST_LEFT_OVER

    # Blanks or None clear them; clearing words that aren't there changes nothing.
    await again.async_set_search_words(40, " \t ")
    await again.async_set_search_words(8, None)
    await again.async_set_search_words(99, None)
    assert again.search_words(40) is None
    assert again.search_words(8) is None
    assert hass_storage[KEY]["data"]["foods"] == {"8": {"pack_choice": "least_left_over"}}


async def test_search_words_it_cannot_read_are_skipped(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    hass_storage[KEY] = {
        "version": STORAGE_VERSION,
        "key": KEY,
        "data": {
            "foods": {
                "1": {"search_words": "red onions"},
                "2": {"search_words": 12},
                "3": {"search_words": "  "},
                "4": {"pack_choice": "dearest", "search_words": "milk"},
                "five": {"search_words": "eggs"},
            },
        },
    }

    memory = await loaded(hass)

    assert [memory.search_words(food_id) for food_id in (1, 2, 3, 4)] == [
        "red onions", None, None, "milk",
    ]
    assert memory.pack_choices() == {}
