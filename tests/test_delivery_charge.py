"""The delivery charge that counts against the spending limit (PLAN.md 4.20).

Sainsbury's slot list prices a slot for a basket of £50 or more; below that every slot costs
£7.50. The set-up is test_approval.py's (a fake Tandoor and gateway, 8 Dec 2026 20:00 in
London, one approver), with the fake gateway's Thursday slot priced as each test says and the
shop chosen by the options. The basket is beef mince and chopped tomatoes: £5.09 of goods, far
under £50.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest
from homeassistant.core import HomeAssistant, ServiceCall
from pytest_homeassistant.common import async_mock_service

from custom_components.tandoor_groceries.basket.runner import BasketRunner, Status

from . import fake_gateway
from .fake_gateway import FakeGateway
from .test_approval import (  # noqa: F401 - fixtures
    approve,
    data,
    extra_options,
    fp,
    gateway,
    london_evening,
    options,
    prepares,
    refused,
)
from .test_basket import SLOT, press, reload, select, the_entry
from .test_basket_review import basket, store_key

SAINSBURYS = {"retailer": "sainsburys"}
GOODS = Decimal("5.09")


async def built(
    hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch, price: float | None
) -> BasketRunner:
    """The basket built with the Thursday slot at ``price``."""
    monkeypatch.setitem(fake_gateway.SLOTS[0], "price", price)
    await press(hass)
    await select(hass, SLOT, f"Thu 10 Dec 08:00–09:00, £{price:.2f}")
    await press(hass)
    runner = basket(hass)
    assert runner.status is Status.READY
    assert runner.proposal.total == GOODS
    return runner


async def change_options(hass: HomeAssistant, **changes: Any) -> None:
    entry = the_entry(hass)
    hass.config_entries.async_update_entry(entry, options={**entry.options, **changes})
    await reload(hass)


# -- what counts -----------------------------------------------------------------------------


@pytest.mark.parametrize("extra_options", [SAINSBURYS])
async def test_a_small_sainsburys_basket_counts_the_low_basket_charge(
    hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch, data: Any
) -> None:
    runner = await built(hass, monkeypatch, 4.0)

    proposal = runner.proposal
    assert proposal.retailer == "sainsburys"
    assert (proposal.slot_price, proposal.delivery) == (Decimal(4), Decimal("7.50"))
    assert proposal.delivery_note == "low_basket"
    assert proposal.spend == GOODS + Decimal("7.50")  # not £9.09
    assert runner.approve_refusal() is None


@pytest.mark.parametrize(
    ("threshold", "delivery", "note"),
    [
        (5.10, "7.50", "low_basket"),  # a penny under the threshold
        (5.09, "4.00", None),  # at it: the listed price
        (5.00, "4.00", None),  # over it
        (0, "4.00", None),  # a threshold of nothing switches the rule off
    ],
)
async def test_the_threshold_is_where_the_listed_price_starts_to_count(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    data: Any,
    threshold: float,
    delivery: str,
    note: str | None,
) -> None:
    await change_options(hass, **SAINSBURYS, low_basket_threshold=threshold)

    runner = await built(hass, monkeypatch, 4.0)

    assert (runner.proposal.delivery, runner.proposal.delivery_note) == (Decimal(delivery), note)


@pytest.mark.parametrize("extra_options", [SAINSBURYS | {"low_basket_charge": 6.25}])
async def test_the_charge_is_the_one_in_the_options(
    hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch, data: Any
) -> None:
    runner = await built(hass, monkeypatch, 4.0)

    assert runner.proposal.delivery == Decimal("6.25")


@pytest.mark.parametrize("extra_options", [SAINSBURYS])
async def test_a_listed_price_above_the_low_basket_charge_is_kept(
    hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch, data: Any
) -> None:
    runner = await built(hass, monkeypatch, 9.0)

    assert (runner.proposal.slot_price, runner.proposal.delivery) == (Decimal(9), Decimal(9))
    assert runner.proposal.delivery_note is None  # never reduced, nothing to say


@pytest.mark.parametrize("extra_options", [{"retailer": "fake"}, {}])
async def test_the_fake_shop_counts_the_listed_price(
    hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch, data: Any
) -> None:
    runner = await built(hass, monkeypatch, 4.0)

    assert (runner.proposal.retailer, runner.proposal.delivery) == ("fake", Decimal(4))
    assert runner.proposal.delivery_note is None
    assert runner.proposal.spend == GOODS + 4


@pytest.mark.parametrize("extra_options", [SAINSBURYS])
async def test_no_slot_has_no_delivery_charge(hass: HomeAssistant, data: Any) -> None:
    await press(hass)

    runner = basket(hass)
    assert (runner.proposal.slot_id, runner.proposal.delivery) == (None, None)
    assert runner.proposal.spend == GOODS


@pytest.mark.parametrize("extra_options", [SAINSBURYS])
async def test_a_slot_without_a_price_still_refuses_approve(
    hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch, data: Any, hass_admin_user: Any
) -> None:
    monkeypatch.setitem(fake_gateway.SLOTS[0], "price", None)
    await press(hass)
    await select(hass, SLOT, "Thu 10 Dec 08:00–09:00")
    await press(hass)
    runner = basket(hass)

    assert (runner.proposal.slot_price, runner.proposal.delivery) == (None, None)
    await refused(approve(hass, fp(runner), hass_admin_user.id), "slot_price_unknown")


# -- the limit ---------------------------------------------------------------------------------


@pytest.mark.parametrize("extra_options", [SAINSBURYS | {"limit": 12}])
async def test_the_higher_charge_can_put_a_basket_over_the_limit(
    hass: HomeAssistant,
    gateway: FakeGateway,
    monkeypatch: pytest.MonkeyPatch,
    data: Any,
    hass_admin_user: Any,
) -> None:
    runner = await built(hass, monkeypatch, 4.0)

    # Counting the slot's listed price (£9.09) it would have been allowed; with £7.50, £12.59.
    assert runner.proposal.total + runner.proposal.slot_price <= runner.limit
    refusal = runner.approve_refusal()
    assert refusal is not None
    assert refusal.key == "over_limit"
    assert refusal.over_by == Decimal("0.59")
    error = await refused(approve(hass, fp(runner), hass_admin_user.id), "over_limit")
    assert error.translation_placeholders == {
        "total": "£12.59", "limit": "£12.00", "over_by": "£0.59",
    }
    assert prepares(gateway) == []


async def test_the_fake_shop_is_checked_against_the_limit_with_its_listed_price(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    data: Any,
    hass_admin_user: Any,
) -> None:
    await change_options(hass, limit=12)

    runner = await built(hass, monkeypatch, 4.0)  # £9.09

    assert runner.approve_refusal() is None


@pytest.mark.parametrize("extra_options", [SAINSBURYS])
async def test_the_gateway_is_given_the_limit_less_the_counted_charge(
    hass: HomeAssistant,
    gateway: FakeGateway,
    monkeypatch: pytest.MonkeyPatch,
    data: Any,
    hass_admin_user: Any,
) -> None:
    runner = await built(hass, monkeypatch, 4.0)

    await approve(hass, fp(runner), hass_admin_user.id)

    (body,) = prepares(gateway)
    assert body["provider"] == "sainsburys"
    assert body["approval"]["approved_total"] == 5.09  # the goods only
    assert body["approval"]["limit"] == 112.5  # £120 less £7.50
    result = runner.approval.result
    assert (result.total, result.delivery, result.spend) == (
        GOODS, Decimal("7.50"), Decimal("12.59"),
    )
    assert result.reasons == ()
    assert result.summary == (
        "Would fill 3 items, £5.09, and book Thu 10 Dec 08:00–09:00, £4.00. "
        "Delivery counts as £7.50, not £4.00, because the basket is under £50.00"
    )


async def test_the_dry_run_counts_the_charge_at_todays_prices(
    hass: HomeAssistant,
    gateway: FakeGateway,
    monkeypatch: pytest.MonkeyPatch,
    data: Any,
    hass_admin_user: Any,
) -> None:
    # Goods of £5.09 are over a £5 threshold, so the slot's £4 counts; a price fall under it
    # brings the low-basket charge back.
    await change_options(hass, **SAINSBURYS, low_basket_threshold=5, limit=10)
    runner = await built(hass, monkeypatch, 4.0)
    assert runner.proposal.delivery == Decimal(4)
    gateway.products["fake-mince-500g"]["price"] = 3.5  # goods now £4.60, under £5

    await approve(hass, fp(runner), hass_admin_user.id)

    result = runner.approval.result
    assert (result.total, result.delivery) == (Decimal("4.60"), Decimal("7.50"))
    assert "over_limit" in result.reasons  # £12.10 against £10
    assert runner.status is Status.NEEDS_REAPPROVAL
    assert "With delivery it comes to £12.10, over your £10.00 limit" in runner.approval.message


@pytest.mark.parametrize("extra_options", [{}])
async def test_the_fake_shops_summary_says_nothing_of_the_rule(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    data: Any,
    hass_admin_user: Any,
) -> None:
    runner = await built(hass, monkeypatch, 4.0)

    await approve(hass, fp(runner), hass_admin_user.id)

    assert runner.approval.result.summary == (
        "Would fill 3 items, £5.09, and book Thu 10 Dec 08:00–09:00, £4.00"
    )


# -- changing the options ----------------------------------------------------------------------


@pytest.mark.parametrize("extra_options", [SAINSBURYS])
async def test_a_changed_charge_gives_a_new_fingerprint_and_ends_an_approval(
    hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch, data: Any, hass_admin_user: Any
) -> None:
    runner = await built(hass, monkeypatch, 4.0)
    old = fp(runner)
    await approve(hass, old, hass_admin_user.id)
    assert runner.status is Status.DRY_RUN_DONE

    await change_options(hass, low_basket_charge=8.0)

    runner = basket(hass)
    assert runner.proposal.delivery == Decimal(8)
    assert fp(runner) != old
    assert (runner.status, runner.approval) == (Status.READY, None)  # approve again
    await refused(approve(hass, old, hass_admin_user.id), "stale_fingerprint")
    await approve(hass, fp(runner), hass_admin_user.id)
    assert basket(hass).status is Status.DRY_RUN_DONE


@pytest.mark.parametrize("extra_options", [SAINSBURYS])
async def test_the_new_fingerprint_is_kept_and_saved(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    data: Any,
) -> None:
    await built(hass, monkeypatch, 4.0)

    await change_options(hass, low_basket_charge=8.0)
    changed = fp(basket(hass))
    saved = hass_storage[store_key(hass)]["data"]["proposal"]
    assert (saved["fingerprint"][:8], saved["delivery"], saved["slot_price"]) == (
        changed, "8.00", "4.0",
    )

    await reload(hass)  # the same options again: the same basket
    assert fp(basket(hass)) == changed


@pytest.mark.parametrize("extra_options", [SAINSBURYS])
async def test_options_that_change_nothing_leave_the_approval_alone(
    hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch, data: Any, hass_admin_user: Any
) -> None:
    # A slot listed above the low-basket charge counts as listed, whatever the charge is.
    runner = await built(hass, monkeypatch, 9.0)
    await approve(hass, fp(runner), hass_admin_user.id)
    before = (fp(runner), runner.approval)

    await change_options(hass, low_basket_charge=8.0, low_basket_threshold=40)

    runner = basket(hass)
    assert (fp(runner), runner.approval) == before
    assert runner.status is Status.DRY_RUN_DONE


@pytest.mark.parametrize("extra_options", [SAINSBURYS])
async def test_a_basket_saved_by_0_3_0_is_counted_by_the_rule_at_load(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    data: Any,
    hass_admin_user: Any,
) -> None:
    # Built as 0.3.0 did: the listed price counts, the fingerprint hashes nothing more.
    await change_options(hass, low_basket_threshold=0)
    runner = await built(hass, monkeypatch, 4.0)
    old = fp(runner)
    await approve(hass, old, hass_admin_user.id)
    del hass_storage[store_key(hass)]["data"]["proposal"]["delivery"]

    await change_options(hass, low_basket_threshold=50)

    runner = basket(hass)
    assert runner.proposal.delivery == Decimal("7.50")
    assert fp(runner) != old
    assert (runner.status, runner.approval) == (Status.READY, None)


async def test_a_basket_saved_by_0_3_0_keeps_its_fingerprint_where_the_rule_isnt_used(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    data: Any,
    hass_admin_user: Any,
) -> None:
    runner = await built(hass, monkeypatch, 4.0)  # the fake shop
    old = fp(runner)
    await approve(hass, old, hass_admin_user.id)
    del hass_storage[store_key(hass)]["data"]["proposal"]["delivery"]

    await reload(hass)

    runner = basket(hass)
    assert (fp(runner), runner.proposal.delivery) == (old, Decimal(4))
    assert runner.status is Status.DRY_RUN_DONE


# -- the notification --------------------------------------------------------------------------


@pytest.mark.parametrize("extra_options", [SAINSBURYS])
async def test_the_notification_counts_the_charge_and_says_why(
    hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch, data: Any
) -> None:
    calls: list[ServiceCall] = async_mock_service(hass, "notify", "mobile_app_phone_a")

    await built(hass, monkeypatch, 4.0)
    await hass.async_block_till_done(wait_background_tasks=True)

    call = calls[-1].data
    assert call["title"] == "Basket ready: £12.59 at Sainsbury's"
    assert call["message"] == (
        "Thu 10 Dec 08:00–09:00, £4.00 · £7.50 delivery as it is under £50.00 · 3 items "
        "· 2 covered by the Pantry"
    )
    assert [a["title"] for a in call["data"]["actions"]] == ["Approve", "Open"]
