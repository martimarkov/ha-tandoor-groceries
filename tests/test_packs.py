"""Reading what one pack holds from a product's size or name (PLAN.md 5.2)."""

from __future__ import annotations

import pytest

from custom_components.tandoor_groceries.basket.packs import (
    Pack,
    measure_dimension,
    parse_pack,
    sold_by_weight,
)
from custom_components.tandoor_groceries.gateway.models import Product, UnitPrice

from .fake_gateway import CATALOGUE


@pytest.mark.parametrize(
    ("size", "expected"),
    [
        ("1.5kg", Pack(1, 1500.0, "mass")),
        ("500g", Pack(1, 500.0, "mass")),
        ("2.272L", Pack(1, 2272.0, "volume")),
        ("568ml", Pack(1, 568.0, "volume")),
        ("1L", Pack(1, 1000.0, "volume")),
        ("75cl", Pack(1, 750.0, "volume")),
        ("4 x 400g", Pack(4, 400.0, "mass", counted=True)),
        ("4X400g", Pack(4, 400.0, "mass", counted=True)),
        ("6 x 1.5L", Pack(6, 1500.0, "volume", counted=True)),
        ("6 Pack", Pack(6, None, "count", counted=True)),
        ("12 pack", Pack(12, None, "count", counted=True)),
        ("3 pack", Pack(3, None, "count", counted=True)),
        ("Pack of 6", Pack(6, None, "count", counted=True)),
        ("x6", Pack(6, None, "count", counted=True)),
        ("2 Pack 300g", Pack(2, 150.0, "mass", counted=True)),
    ],
)
def test_size_forms(size: str, expected: Pack) -> None:
    assert parse_pack(size, None) == expected


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        # The fake shop's products without a size, named as Tesco and Sainsbury's name theirs.
        ("Fake Semi Skimmed Milk 568ml (1 Pint)", Pack(1, 568.0, "volume")),
        ("Fake Whole Milk 1.13L (2 Pints)", Pack(1, 1130.0, "volume")),
        ("Fake Brown Onions 1kg", Pack(1, 1000.0, "mass")),
        ("Fake Beef Mince 5% Fat 750g", Pack(1, 750.0, "mass")),
        ("Fake Chopped Tomatoes 4 x 400g", Pack(4, 400.0, "mass", counted=True)),
        ("Fake Chicken Breast Fillets 2 Pack 300g", Pack(2, 150.0, "mass", counted=True)),
        # Real-style names.
        ("Tesco Chopped Tomatoes In Tomato Juice 4X400g", Pack(4, 400.0, "mass", counted=True)),
        ("Sainsbury's British Semi Skimmed Milk 2.27L (4 pints)", Pack(1, 2270.0, "volume")),
        ("Sainsbury's British Free Range Large Eggs x12", Pack(12, None, "count", counted=True)),
        ("Heinz Baked Beans In Tomato Sauce 4 X 415G", Pack(4, 415.0, "mass", counted=True)),
    ],
)
def test_names_when_there_is_no_size(name: str, expected: Pack | None) -> None:
    assert parse_pack(None, name) == expected


def test_sold_singly() -> None:
    loose = Pack(1, None, "count", counted=True)
    assert parse_pack(None, "Fake Brown Onion Loose") == loose
    assert parse_pack(None, "Fake Lemon", UnitPrice("each", None)) == loose
    assert parse_pack(None, "Fake Lemon", "each") == loose
    assert parse_pack(None, "Fake Lemon", "kg") is None


def test_ea_is_each() -> None:
    # Sainsbury's writes the unit price's measure as "ea".
    loose = Pack(1, None, "count", counted=True)
    assert parse_pack(None, "Sainsbury's Lemon", UnitPrice("ea", None)) == loose
    assert parse_pack(None, "Sainsbury's Lemon", "EA") == loose
    assert parse_pack(None, "Sainsbury's Brown Onion Loose", "ea") == loose
    assert measure_dimension("ea") == measure_dimension("each") == "count"


@pytest.mark.parametrize("measure", ["kg", "g", "ltr", "l", "ml", "KG", "litre"])
def test_loose_produce_priced_by_weight_has_no_pack(measure: str) -> None:
    # "Sainsbury's Onions Loose" costs £0.95 at £0.95 per kg: one of it is a kilo.
    name = "Sainsbury's Onions Loose"
    assert parse_pack(None, name, UnitPrice(measure, None)) is None
    assert parse_pack(None, name, measure) is None
    assert sold_by_weight(name, measure)


def test_only_loose_produce_is_sold_by_weight() -> None:
    assert not sold_by_weight("Sainsbury's Onions Loose", "ea")
    assert not sold_by_weight("Sainsbury's Onions Loose", None)
    assert not sold_by_weight("Sainsbury's Onions 1kg", "kg")
    assert not sold_by_weight(None, "kg")
    # A loose product whose name gives an amount keeps it.
    assert parse_pack(None, "Loose Carrots 1kg", "kg") == Pack(1, 1000.0, "mass")


def test_measures() -> None:
    assert measure_dimension(UnitPrice("ltr", None)) == "volume"
    assert measure_dimension(" kg ") == "mass"
    assert measure_dimension("100g") == "mass"
    assert measure_dimension("bunch") is None
    assert measure_dimension(None) is None


def test_size_first_then_the_name() -> None:
    # The size wins over a different amount in the name.
    assert parse_pack("1.136L", "Fake Semi Skimmed Milk 1.13L (2 Pints)") == Pack(
        1, 1136.0, "volume"
    )
    # A size of 300g with "2 Pack 300g" in the name keeps the name's two items.
    assert parse_pack("300g", "Fake Chicken Breast Fillets 2 Pack 300g") == Pack(
        2, 150.0, "mass", counted=True
    )
    # A size that says nothing falls back to the name.
    assert parse_pack("standard", "Fake Plain Flour 1.5kg") == Pack(1, 1500.0, "mass")


def test_nothing_to_read() -> None:
    assert parse_pack(None, None) is None
    assert parse_pack("", "Fake Bananas") is None
    assert parse_pack(None, "Fake Garlic Large") is None  # "Large" is not litres
    assert parse_pack(None, "Fake 2 Garlic") is None  # nor "2 G..." grams


def test_every_fake_product_has_a_pack() -> None:
    for item in CATALOGUE:
        p = Product.from_api(item)
        assert parse_pack(p.size, p.name, p.unit_price) is not None, p.product_uid


def test_pack_total() -> None:
    assert Pack(4, 400.0, "mass", counted=True).total == 1600.0
    assert Pack(6, None, "count", counted=True).total is None
