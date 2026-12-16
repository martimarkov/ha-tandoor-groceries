"""Approving the basket (C3): Approve, the dry run, Cancel, the time limit and what is kept.

As in test_basket.py, a fake Tandoor and a fake gateway answer on one mocker, at 8 Dec 2026
20:00 in London. The list is cut down to the foods the fake shop has or the Pantry covers, so
the basket is ready: beef mince (£3.99) and two tins of tomatoes (£1.10), £5.09 in all, with the
Thursday slot (£1.50) chosen, which comes to £6.59 with delivery. The options name one approver
(the admin user, with a phone) and the spending limit is £120 unless a test says otherwise.
Nothing here ever reaches a trolley: Approve asks for a dry run.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from custom_components.tandoor_groceries.basket.runner import (
    BasketEvent,
    BasketRunner,
    Status,
    event_signal,
)
from custom_components.tandoor_groceries.const import DOMAIN
from custom_components.tandoor_groceries.gateway.api import GatewayClient

from . import fake_gateway
from .fake_gateway import FakeGateway
from .fake_tandoor import FakeTandoor
from .test_basket import FOUND_OR_COVERED, SLOT, STATUS, THURSDAY, press, reload, select, the_entry
from .test_basket_review import MINCE, TOMATOES, act, basket, memory, store_key
from .test_groceries import gateway_entry, set_up

PHONE = "mobile_app_phone_a"


@pytest.fixture(autouse=True)
async def london_evening(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    await hass.config.async_set_time_zone("Europe/London")
    freezer.move_to("2026-12-08T20:00:00+00:00")


@pytest.fixture
def gateway(aioclient_mock: AiohttpClientMocker) -> FakeGateway:
    fake = FakeGateway()
    fake.register(aioclient_mock)
    return fake


@pytest.fixture
def extra_options() -> dict[str, Any]:
    """What a test adds to (or changes in) the entry's options."""
    return {}


@pytest.fixture
def options(hass_admin_user: Any, extra_options: dict[str, Any]) -> dict[str, Any]:
    """The entry's options: one approver, with a phone."""
    return {"approvers": [{"user_id": hass_admin_user.id, "notify": PHONE}]} | extra_options


@pytest.fixture
async def data(
    hass: HomeAssistant,
    tandoor: FakeTandoor,
    gateway: FakeGateway,
    config_entry: MockConfigEntry,
    options: dict[str, Any],
) -> Any:
    tandoor.shopping[:] = [e for e in tandoor.shopping if e["food"]["name"] in FOUND_OR_COVERED]
    return await set_up(hass, gateway_entry(config_entry, options))


@pytest.fixture
async def ready(hass: HomeAssistant, data: Any) -> BasketRunner:
    """The basket built with the Thursday slot, ready to approve."""
    await press(hass)
    await select(hass, SLOT, THURSDAY)
    await press(hass)
    runner = basket(hass)
    assert runner.status is Status.READY
    assert runner.proposal.slot_price == Decimal("1.5")
    return runner


def fp(runner: BasketRunner) -> str:
    return runner.proposal.short_fingerprint


def prepares(gateway: FakeGateway) -> list[dict[str, Any]]:
    return gateway.calls("/v1/prepare")


async def approve(
    hass: HomeAssistant, fingerprint: str, user_id: str | None, **extra: Any
) -> dict[str, Any]:
    return await hass.services.async_call(
        DOMAIN,
        "approve_basket",
        {"fingerprint": fingerprint, **extra},
        blocking=True,
        return_response=True,
        context=Context(user_id=user_id),
    )


async def cancel(hass: HomeAssistant, user_id: str | None) -> None:
    await hass.services.async_call(
        DOMAIN, "cancel_basket", {}, blocking=True, context=Context(user_id=user_id)
    )
    await hass.async_block_till_done()


async def refused(awaitable: Any, key: str) -> ServiceValidationError:
    with pytest.raises(ServiceValidationError) as raised:
        await awaitable
    assert raised.value.translation_key == key
    return raised.value


async def time_passes(hass: HomeAssistant, freezer: FrozenDateTimeFactory, minutes: int) -> None:
    freezer.tick(timedelta(minutes=minutes))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)


# -- approving -----------------------------------------------------------------------------------


async def test_approve_asks_for_one_dry_run_and_writes_nothing(
    hass: HomeAssistant, gateway: FakeGateway, ready: BasketRunner, hass_admin_user: Any
) -> None:
    before = fp(ready)

    answer = await approve(hass, before, hass_admin_user.id)

    assert hass.states.get(STATUS).state == "dry_run_done"
    assert answer["status"] == "dry_run_done"
    assert answer["summary"] == f"Would fill 3 items, £5.09, and book {THURSDAY}"
    assert answer["approver"] == hass_admin_user.id
    assert answer["expires_at"] == "2026-12-08T20:30:00+00:00"  # 30 minutes from the tap
    assert answer["message"] is None
    # One dry prepare, as the basket's own body: the goods total is what was approved, and the
    # gateway's limit is Home Assistant's £120 less the £1.50 delivery charge.
    (body,) = prepares(gateway)
    assert body["mode"] == "dry"
    assert body["approval"]["fingerprint"] == ready.proposal.fingerprint
    assert body["approval"]["approved_total"] == 5.09
    assert body["approval"]["limit"] == 118.5
    assert body["approval"]["id"] == ready.approval.approval_id
    assert {line["product_uid"] for line in body["lines"]} == {
        "fake-mince-500g", "fake-tomatoes-400g",
    }
    # Nothing past a dry run: no write route was called, and the trolley is empty.
    assert {path for _, path, _, _ in gateway.requests} & {
        "/v1/clear", "/v1/book-slot", "/v1/fake/place-order",
    } == set()
    assert gateway.trolley == {}
    assert fp(ready) == before  # approving doesn't change the basket
    result = ready.approval.result
    assert (result.items, result.lines, result.total, result.delivery) == (
        3, 2, Decimal("5.09"), Decimal("1.5"),
    )
    assert result.reasons == ()


async def test_approving_remembers_the_lines_as_confirmed(
    hass: HomeAssistant, ready: BasketRunner, hass_admin_user: Any
) -> None:
    assert memory(hass).get("fake", MINCE) is None
    assert not ready.proposal.is_confirmed(ready.proposal.lines[0])

    await approve(hass, fp(ready), hass_admin_user.id)

    for food in (MINCE, TOMATOES):
        assert memory(hass).get("fake", food).confirmed
    assert all(ready.proposal.is_confirmed(line) for line in ready.proposal.lines)


async def test_a_phone_can_approve_too(
    hass: HomeAssistant, ready: BasketRunner, hass_admin_user: Any
) -> None:
    approval = await ready.async_approve_as(f"notify.{PHONE}", ready.proposal.fingerprint)

    assert approval.approver == hass_admin_user.id
    assert ready.status is Status.DRY_RUN_DONE


async def test_a_stale_fingerprint_is_refused(
    hass: HomeAssistant, gateway: FakeGateway, ready: BasketRunner, hass_admin_user: Any
) -> None:
    old = fp(ready)
    await act(hass, "drop_line", food_id=TOMATOES)
    assert fp(ready) != old

    await refused(approve(hass, old, hass_admin_user.id), "stale_fingerprint")

    assert prepares(gateway) == []
    assert ready.status is Status.READY
    assert ready.approval is None


async def test_only_an_approver_with_a_user_can_approve_or_cancel(
    hass: HomeAssistant,
    gateway: FakeGateway,
    ready: BasketRunner,
    hass_read_only_user: Any,
) -> None:
    for user in (hass_read_only_user.id, None, "no-such-user"):
        await refused(approve(hass, fp(ready), user), "not_an_approver")
        await refused(cancel(hass, user), "not_an_approver")

    assert prepares(gateway) == []
    assert ready.status is Status.READY
    with pytest.raises(ServiceValidationError):  # nor from a phone that isn't an approver's
        await ready.async_approve_as("mobile_app_other_phone", fp(ready))


@pytest.mark.parametrize("extra_options", [{"approvers": []}])
async def test_nobody_can_approve_without_approvers(
    hass: HomeAssistant, ready: BasketRunner, hass_admin_user: Any
) -> None:
    assert ready.approve_refusal().key == "no_approvers"
    await refused(approve(hass, fp(ready), hass_admin_user.id), "not_an_approver")


async def test_the_basket_must_be_ready(
    hass: HomeAssistant, tandoor: FakeTandoor, ready: BasketRunner, hass_admin_user: Any
) -> None:
    await act(hass, "set_search_words", food_id=MINCE, words="unicorn")  # nothing is found
    assert ready.status is Status.REVIEW
    error = await refused(approve(hass, fp(ready), hass_admin_user.id), "needs_a_look")
    assert error.translation_placeholders == {"count": "1"}

    await act(hass, "set_search_words", food_id=MINCE, words="")
    assert ready.status is Status.READY

    await act(hass, "drop_line", food_id=MINCE)
    await act(hass, "drop_line", food_id=TOMATOES)
    await refused(approve(hass, fp(ready), hass_admin_user.id), "empty_basket")


@pytest.mark.parametrize("extra_options", [{"limit": 6.5}])
async def test_the_delivery_charge_counts_towards_the_limit(
    hass: HomeAssistant,
    gateway: FakeGateway,
    ready: BasketRunner,
    hass_admin_user: Any,
) -> None:
    """£5.09 of goods is within £6.50, but with £1.50 delivery it is £0.09 over."""
    assert ready.limit == Decimal("6.5")
    refusal = ready.approve_refusal()
    assert (refusal.key, refusal.over_by) == ("over_limit", Decimal("0.09"))

    error = await refused(approve(hass, fp(ready), hass_admin_user.id), "over_limit")

    assert error.translation_placeholders == {
        "total": "£6.59", "limit": "£6.50", "over_by": "£0.09",
    }
    assert prepares(gateway) == []
    assert ready.status is Status.READY


async def test_a_basket_within_the_limit_sends_the_limit_less_delivery(
    hass: HomeAssistant, gateway: FakeGateway, ready: BasketRunner, hass_admin_user: Any
) -> None:
    ready._limit = Decimal("6.59")  # just enough: £5.09 + £1.50

    await approve(hass, fp(ready), hass_admin_user.id)

    (body,) = prepares(gateway)
    assert (body["approval"]["approved_total"], body["approval"]["limit"]) == (5.09, 5.09)
    assert ready.status is Status.DRY_RUN_DONE


async def test_a_slot_without_a_price_refuses_approve(
    hass: HomeAssistant,
    gateway: FakeGateway,
    data: Any,
    monkeypatch: pytest.MonkeyPatch,
    hass_admin_user: Any,
) -> None:
    monkeypatch.setitem(fake_gateway.SLOTS[0], "price", None)
    await press(hass)
    await select(hass, SLOT, "Thu 10 Dec 08:00–09:00")
    await press(hass)
    runner = basket(hass)
    assert runner.status is Status.READY

    error = await refused(approve(hass, fp(runner), hass_admin_user.id), "slot_price_unknown")

    assert error.translation_placeholders == {"slot": "Thu 10 Dec 08:00–09:00"}
    assert prepares(gateway) == []


async def test_a_slots_price_change_gives_a_new_fingerprint(
    hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch, ready: BasketRunner
) -> None:
    before = fp(ready)
    monkeypatch.setitem(fake_gateway.SLOTS[0], "price", 4.5)

    await press(hass)

    assert ready.proposal.slot_price == Decimal("4.5")
    assert fp(ready) != before


async def test_a_second_approve_is_refused_and_asks_for_nothing(
    hass: HomeAssistant, gateway: FakeGateway, ready: BasketRunner, hass_admin_user: Any
) -> None:
    await approve(hass, fp(ready), hass_admin_user.id)

    await refused(approve(hass, fp(ready), hass_admin_user.id), "already_approved")

    assert len(prepares(gateway)) == 1


# -- what the dry run says -----------------------------------------------------------------------


async def test_drift_needs_reapproval(
    hass: HomeAssistant, gateway: FakeGateway, ready: BasketRunner, hass_admin_user: Any
) -> None:
    gateway.products["fake-mince-500g"]["price"] = 6.0  # £3.99 to £6.00: +50%; £7.10 in all

    answer = await approve(hass, fp(ready), hass_admin_user.id)

    assert answer["status"] == "needs_reapproval"
    assert ready.status is Status.NEEDS_REAPPROVAL
    result = ready.approval.result
    assert result.reasons == ("drift",)
    assert result.total == Decimal("7.10")
    assert result.drift_pct == Decimal("39.5")
    assert [x["product_uid"] for x in result.moved] == ["fake-mince-500g"]
    assert "£5.09 is now £7.10, +39.5%" in answer["message"]
    # Nothing is waiting to expire: the basket has to be built and approved again.
    assert ready._expiry is None


async def test_a_line_that_is_gone_needs_reapproval(
    hass: HomeAssistant, gateway: FakeGateway, ready: BasketRunner, hass_admin_user: Any
) -> None:
    gateway.products["fake-tomatoes-400g"]["in_stock"] = False

    await approve(hass, fp(ready), hass_admin_user.id)

    assert ready.status is Status.NEEDS_REAPPROVAL
    result = ready.approval.result
    assert "missing" in result.reasons
    assert [x["product_uid"] for x in result.missing] == ["fake-tomatoes-400g"]
    assert "1 line can't be bought now" in ready.approval.message


async def test_an_unknown_price_needs_reapproval(
    hass: HomeAssistant, gateway: FakeGateway, ready: BasketRunner, hass_admin_user: Any
) -> None:
    gateway.products["fake-tomatoes-400g"]["price"] = None

    await approve(hass, fp(ready), hass_admin_user.id)

    assert ready.status is Status.NEEDS_REAPPROVAL
    assert "price_unknown" in ready.approval.result.reasons


async def test_small_moves_are_fine(
    hass: HomeAssistant, gateway: FakeGateway, ready: BasketRunner, hass_admin_user: Any
) -> None:
    gateway.products["fake-mince-500g"]["price"] = 4.2  # +5%

    await approve(hass, fp(ready), hass_admin_user.id)

    assert ready.status is Status.DRY_RUN_DONE
    assert ready.approval.result.total == Decimal("5.30")


async def test_with_delivery_over_the_limit_after_the_dry_run(
    hass: HomeAssistant, gateway: FakeGateway, ready: BasketRunner, hass_admin_user: Any
) -> None:
    """Goods and delivery were £6.59; a rise of 5% takes them over a limit of £6.70.

    The gateway is sent £5.20 (£6.70 less delivery), so it is the one to see the prices pass it.
    """
    ready._limit = Decimal("6.70")
    gateway.products["fake-mince-500g"]["price"] = 4.2

    await approve(hass, fp(ready), hass_admin_user.id)

    assert ready.status is Status.NEEDS_REAPPROVAL
    assert "over the gateway's limit of £5.20" in ready.approval.message


async def test_the_gateway_over_its_limit_in_the_job_needs_reapproval(
    hass: HomeAssistant, gateway: FakeGateway, ready: BasketRunner, hass_admin_user: Any
) -> None:
    gateway.job_over_limit = True

    await approve(hass, fp(ready), hass_admin_user.id)

    assert ready.status is Status.NEEDS_REAPPROVAL
    assert "over the gateway's limit" in ready.approval.message


@pytest.mark.parametrize(
    ("conflict", "words"),
    [
        ("trolley_not_empty", "already items in the Fake shop trolley"),
        ("order_amend", "order is being amended"),
    ],
)
async def test_a_trolley_that_isnt_empty_or_an_amend_order_blocks(
    hass: HomeAssistant,
    gateway: FakeGateway,
    ready: BasketRunner,
    hass_admin_user: Any,
    conflict: str,
    words: str,
) -> None:
    gateway.conflict = conflict

    answer = await approve(hass, fp(ready), hass_admin_user.id)

    assert answer["status"] == "blocked"
    assert ready.status is Status.BLOCKED
    assert words in answer["message"]
    assert ready.error is None


# -- refusals and failures at the gateway --------------------------------------------------------


async def test_the_gateways_own_limit_refuses_before_anything_starts(
    hass: HomeAssistant, gateway: FakeGateway, ready: BasketRunner, hass_admin_user: Any
) -> None:
    gateway.max_order_gbp = 3

    error = await refused(approve(hass, fp(ready), hass_admin_user.id), "gateway_over_limit")

    assert error.translation_placeholders == {"total": "£5.09", "limit": "£3.00"}
    assert (ready.status, ready.approval) == (Status.READY, None)


async def test_a_capped_gateway_or_a_busy_one_refuses_and_the_basket_stays_ready(
    hass: HomeAssistant, gateway: FakeGateway, ready: BasketRunner, hass_admin_user: Any
) -> None:
    gateway.fail_next(
        "/v1/prepare", 412, {"error": "mode_not_allowed", "message": "no", "mode_cap": "dry"}
    )
    await refused(approve(hass, fp(ready), hass_admin_user.id), "mode_refused")
    gateway.fail_next(
        "/v1/prepare", 423, {"error": "busy", "message": "busy", "reason": "running"}
    )
    await refused(approve(hass, fp(ready), hass_admin_user.id), "gateway_busy")

    assert (ready.status, ready.approval) == (Status.READY, None)
    await approve(hass, fp(ready), hass_admin_user.id)  # and then it works
    assert ready.status is Status.DRY_RUN_DONE


async def test_a_shop_that_fails_makes_the_approval_failed(
    hass: HomeAssistant, gateway: FakeGateway, ready: BasketRunner, hass_admin_user: Any
) -> None:
    gateway.fail_next(
        "/v1/prepare", 502, {"error": "upstream", "message": "no", "kind": "auth"}
    )

    with pytest.raises(HomeAssistantError) as raised:
        await approve(hass, fp(ready), hass_admin_user.id)

    assert raised.value.translation_key == "approve_failed"
    assert ready.status is Status.FAILED
    assert ready.error == "Fake shop needs a new login"
    assert hass.states.get(STATUS).state == "failed"
    # A change to the basket takes it back to review or ready.
    await act(hass, "set_line_quantity", food_id=TOMATOES, quantity=3)
    assert (ready.status, ready.approval, ready.error) == (Status.READY, None, None)


# -- the time limit ------------------------------------------------------------------------------


async def test_an_approval_expires_after_thirty_minutes(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    ready: BasketRunner,
    hass_admin_user: Any,
) -> None:
    await approve(hass, fp(ready), hass_admin_user.id)

    await time_passes(hass, freezer, 29)
    assert ready.status is Status.DRY_RUN_DONE

    await time_passes(hass, freezer, 2)
    assert ready.status is Status.EXPIRED
    assert hass.states.get(STATUS).state == "expired"
    assert ready.closed
    await refused(act(hass, "drop_line", food_id=TOMATOES), "basket_closed")
    await refused(approve(hass, fp(ready), hass_admin_user.id), "basket_closed")


@pytest.mark.parametrize("extra_options", [{"approval_expiry": 10}])
async def test_the_expiry_is_an_option(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    ready: BasketRunner,
    hass_admin_user: Any,
) -> None:
    answer = await approve(hass, fp(ready), hass_admin_user.id)
    assert answer["expires_at"] == "2026-12-08T20:10:00+00:00"

    await time_passes(hass, freezer, 11)

    assert ready.status is Status.EXPIRED


# -- what is kept --------------------------------------------------------------------------------


async def test_a_restart_keeps_the_approval_and_its_timer(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    hass_storage: dict[str, Any],
    ready: BasketRunner,
    hass_admin_user: Any,
) -> None:
    await approve(hass, fp(ready), hass_admin_user.id)
    before = ready.approval
    saved = hass_storage[store_key(hass)]
    assert (saved["version"], saved["minor_version"]) == (1, 4)
    assert saved["data"]["status"] == "dry_run_done"

    await reload(hass)

    runner = basket(hass)
    assert runner.status is Status.DRY_RUN_DONE
    assert runner.approval == before
    assert runner.proposal.slot_price == Decimal("1.5")
    assert runner.slot.price == Decimal("1.5")
    await time_passes(hass, freezer, 31)  # the timer was armed again
    assert runner.status is Status.EXPIRED


async def test_an_approval_that_ran_out_during_a_restart_is_expired_at_load(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    ready: BasketRunner,
    hass_admin_user: Any,
) -> None:
    await approve(hass, fp(ready), hass_admin_user.id)
    freezer.tick(timedelta(minutes=45))

    await reload(hass)

    assert basket(hass).status is Status.EXPIRED
    assert basket(hass).closed


@pytest.mark.parametrize("saved_status", ["approved", "filling"])
async def test_an_approval_cut_short_by_a_restart_is_failed(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    ready: BasketRunner,
    hass_admin_user: Any,
    saved_status: str,
) -> None:
    await approve(hass, fp(ready), hass_admin_user.id)
    hass_storage[store_key(hass)]["data"]["status"] = saved_status

    await reload(hass)

    runner = basket(hass)
    assert runner.status is Status.FAILED
    assert "restarted while the basket was being approved" in runner.error
    assert "Nothing was written" in runner.error
    assert runner.proposal is not None  # the basket is still shown


async def test_a_basket_saved_before_approving_existed_is_read(
    hass: HomeAssistant, hass_storage: dict[str, Any], ready: BasketRunner
) -> None:
    saved = hass_storage[store_key(hass)]
    saved["minor_version"] = 2
    del saved["data"]["approval"], saved["data"]["closed"]
    del saved["data"]["slot"]["price"], saved["data"]["proposal"]["slot_price"]

    await reload(hass)

    runner = basket(hass)
    assert (runner.status, runner.approval, runner.closed) == (Status.READY, None, False)
    assert runner.slot.price is None  # read again with the next slot read
    assert (hass_storage[store_key(hass)]["minor_version"]) == 4


# -- cancelling and what carries over ------------------------------------------------------------


async def test_choices_carry_over_a_rebuild_and_cancel_clears_them(
    hass: HomeAssistant, ready: BasketRunner, hass_admin_user: Any
) -> None:
    await act(hass, "drop_line", food_id=TOMATOES)
    await act(hass, "set_line_quantity", food_id=MINCE, quantity=2)
    assert [(x.food_ids, x.qty) for x in ready.proposal.lines] == [((MINCE,), 2)]

    await press(hass)  # answer 44: the choices carry over
    assert [(x.food_ids, x.qty) for x in basket(hass).proposal.lines] == [((MINCE,), 2)]

    await cancel(hass, hass_admin_user.id)
    assert ready.status is Status.CANCELLED
    assert hass.states.get(STATUS).state == "cancelled"
    assert ready.closed
    await refused(act(hass, "drop_line", food_id=MINCE), "basket_closed")
    await refused(cancel(hass, hass_admin_user.id), "nothing_to_cancel")

    await press(hass)  # and then they are gone
    assert ready.status is Status.READY
    assert [(x.food_ids, x.qty) for x in ready.proposal.lines] == [
        ((MINCE,), 1), ((TOMATOES,), 2),
    ]
    assert not ready.closed


async def test_expiring_also_clears_the_choices(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    ready: BasketRunner,
    hass_admin_user: Any,
) -> None:
    await act(hass, "drop_line", food_id=TOMATOES)
    await approve(hass, fp(ready), hass_admin_user.id)
    await time_passes(hass, freezer, 31)
    assert ready.status is Status.EXPIRED

    await press(hass)

    assert len(ready.proposal.lines) == 2


async def test_a_failed_build_after_a_cancel_still_starts_afresh(
    hass: HomeAssistant, gateway: FakeGateway, ready: BasketRunner, hass_admin_user: Any
) -> None:
    await act(hass, "drop_line", food_id=TOMATOES)
    await cancel(hass, hass_admin_user.id)
    gateway.fail_next("/v1/search-batch", 502, {"error": "upstream", "message": "no"})
    with pytest.raises(HomeAssistantError):
        await act(hass, "build_basket")

    await press(hass)

    assert len(ready.proposal.lines) == 2


async def test_cancelling_an_approved_basket_ends_its_timer(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    ready: BasketRunner,
    hass_admin_user: Any,
) -> None:
    await approve(hass, fp(ready), hass_admin_user.id)

    await cancel(hass, hass_admin_user.id)
    await time_passes(hass, freezer, 40)

    assert ready.status is Status.CANCELLED  # not "expired"
    assert ready.approval is not None  # who approved is still known


async def test_a_change_after_the_dry_run_takes_the_basket_back_to_ready(
    hass: HomeAssistant, ready: BasketRunner, hass_admin_user: Any
) -> None:
    await approve(hass, fp(ready), hass_admin_user.id)

    await act(hass, "set_line_quantity", food_id=TOMATOES, quantity=3)

    assert (ready.status, ready.approval, ready._expiry) == (Status.READY, None, None)


async def test_building_again_drops_the_approval(
    hass: HomeAssistant, ready: BasketRunner, hass_admin_user: Any
) -> None:
    await approve(hass, fp(ready), hass_admin_user.id)

    await press(hass)

    assert (ready.status, ready.approval) == (Status.READY, None)


# -- while the dry run runs ----------------------------------------------------------------------


async def test_nothing_changes_while_the_basket_is_being_approved(
    hass: HomeAssistant,
    gateway: FakeGateway,
    ready: BasketRunner,
    hass_admin_user: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    release = asyncio.Event()
    waiting = asyncio.Event()
    wait_job = GatewayClient.wait_job

    async def slow(self: GatewayClient, *args: Any, **kwargs: Any) -> Any:
        waiting.set()
        await release.wait()
        return await wait_job(self, *args, **kwargs)

    monkeypatch.setattr(GatewayClient, "wait_job", slow)
    task = hass.async_create_task(approve(hass, fp(ready), hass_admin_user.id))
    await waiting.wait()

    assert ready.status is Status.FILLING
    assert not ready.editable
    await refused(act(hass, "drop_line", food_id=TOMATOES), "approval_running")
    await refused(act(hass, "build_basket"), "approval_running")
    await refused(approve(hass, fp(ready), hass_admin_user.id), "approval_running")
    assert ready.approve_refusal().key == "approval_running"
    # "We have it" is applied once the dry run is over.
    await ready.async_food_on_hand(TOMATOES)
    assert TOMATOES in ready.proposal.foods() and len(ready.proposal.lines) == 2

    release.set()
    await task

    assert len(prepares(gateway)) == 1
    assert ready.status is Status.READY  # the basket changed, so the approval is void
    assert [x.food_ids for x in ready.proposal.lines] == [(MINCE,)]


# -- telling the notifications -------------------------------------------------------------------


async def test_events_say_when_the_basket_is_ready_and_how_an_approval_ended(
    hass: HomeAssistant, data: Any, hass_admin_user: Any
) -> None:
    await press(hass)
    await select(hass, SLOT, THURSDAY)
    events: list[BasketEvent] = []
    stop = async_dispatcher_connect(hass, event_signal(the_entry(hass).entry_id), events.append)

    await press(hass)
    runner = basket(hass)
    await approve(hass, fp(runner), hass_admin_user.id)
    await cancel(hass, hass_admin_user.id)
    stop()

    assert [(e.kind, e.status) for e in events] == [
        ("ready", Status.READY),
        ("approval", Status.DRY_RUN_DONE),
        ("approval", Status.CANCELLED),
    ]
    assert events[0].fingerprint == runner.proposal.fingerprint
    assert events[1].approval.result.summary.startswith("Would fill 3 items")
    assert events[1].message is None


async def test_a_blocked_approval_is_announced_with_its_reason(
    hass: HomeAssistant, gateway: FakeGateway, ready: BasketRunner, hass_admin_user: Any
) -> None:
    events: list[BasketEvent] = []
    async_dispatcher_connect(hass, event_signal(the_entry(hass).entry_id), events.append)
    gateway.conflict = "trolley_not_empty"

    await approve(hass, fp(ready), hass_admin_user.id)
    await hass.async_block_till_done()

    assert [(e.kind, e.status) for e in events] == [("approval", Status.BLOCKED)]
    assert "Empty it" in events[0].message


# -- the fake gateway's faults -------------------------------------------------------------------


async def test_only_a_prepare_that_can_write_gets_too_soon(
    gateway: FakeGateway, aioclient_mock: AiohttpClientMocker
) -> None:
    from custom_components.tandoor_groceries.gateway.api import (
        GatewayBusy,
        PrepareLine,
        prepare_body,
    )

    gateway.min_interval_s = 300
    client = GatewayClient(
        aioclient_mock.create_session(asyncio.get_running_loop()),
        fake_gateway.GATEWAY_URL,
        fake_gateway.GATEWAY_TOKEN,
    )

    def body(mode: str, n: int) -> dict[str, Any]:
        return prepare_body(
            "fake",
            approval_id=f"a{n}",
            fingerprint="ab" * 8,
            approved_total=0.75,
            limit=50,
            lines=[PrepareLine("fake-spaghetti-500g", 1)],
            mode=mode,
        )

    await client.prepare(body("dry", 1))
    await client.prepare(body("dry", 2))  # two dry runs in a row are fine
    await client.prepare(body("trolley", 3))
    with pytest.raises(GatewayBusy) as raised:
        await client.prepare(body("trolley", 4))
    assert (raised.value.reason, raised.value.retry_after_s) == ("too_soon", 300)
    await client.prepare(body("dry", 5))
