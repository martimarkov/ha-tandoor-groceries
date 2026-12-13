"""Phone notifications (C3b): the ready basket, the Approve tap, the outcome, and the refusals.

The set-up is test_approval.py's: a ready basket of £5.09 with the Thursday slot (£1.50), so
£6.59 with delivery. Two approvers, each with a phone whose notify service is a recording fake
(``mobile_app_phone_a`` and ``mobile_app_phone_b``). The ``mobile_app_notification_action``
event's field names are unverified, so the phone is identified in the shapes
``notify.phone_service`` supports: a ``device_id`` from the device registry, or a device name.
"""

from __future__ import annotations

from typing import Any

import pytest
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from pytest_homeassistant.common import MockConfigEntry, async_mock_service

from custom_components.tandoor_groceries.basket.runner import BasketRunner, Status
from custom_components.tandoor_groceries.notify import phone_service

from .fake_tandoor import FakeTandoor
from .test_approval import (  # noqa: F401 - fixtures
    cancel,
    data,
    fp,
    gateway,
    london_evening,
    ready,
    time_passes,
)
from .test_basket import FOUND_OR_COVERED, SLOT, THURSDAY, press, select
from .test_basket_review import MINCE, act, basket
from .test_groceries import gateway_entry, set_up

PHONE_A = "mobile_app_phone_a"
PHONE_B = "mobile_app_phone_b"
CALLS = dict[str, list[ServiceCall]]


@pytest.fixture(autouse=True)
def phones(hass: HomeAssistant) -> CALLS:
    """Fake notify services that record what they are sent."""
    return {name: async_mock_service(hass, "notify", name) for name in (PHONE_A, PHONE_B)}


@pytest.fixture
def options(hass_admin_user: Any, hass_read_only_user: Any) -> dict[str, Any]:
    return {
        "approvers": [
            {"user_id": hass_admin_user.id, "notify": PHONE_A},
            {"user_id": hass_read_only_user.id, "notify": PHONE_B},
        ]
    }


async def settle(hass: HomeAssistant) -> None:
    await hass.async_block_till_done(wait_background_tasks=True)


async def tap(hass: HomeAssistant, fingerprint: str, **who: Any) -> None:
    hass.bus.async_fire(
        "mobile_app_notification_action", {"action": f"GROCERIES_APPROVE_{fingerprint}", **who}
    )
    await settle(hass)


def sent(phones: CALLS, name: str) -> list[dict[str, Any]]:
    return [call.data for call in phones[name]]


# -- a ready basket -----------------------------------------------------------------------------


async def test_a_ready_basket_goes_to_both_phones_with_approve_and_open(
    hass: HomeAssistant, phones: CALLS, ready: BasketRunner
) -> None:
    await settle(hass)

    for name in (PHONE_A, PHONE_B):
        # The fixture built the basket twice (without a slot, then with it): two baskets.
        assert len(phones[name]) == 2
        call = sent(phones, name)[-1]
        assert call["title"] == "Basket ready: £6.59 at Fake shop"
        assert call["message"] == f"{THURSDAY} · 3 items · 2 covered by the Pantry"
        assert call["data"] == {
            "tag": "groceries-basket",
            "url": "/",
            "clickAction": "/",
            "actions": [
                {
                    "action": f"GROCERIES_APPROVE_{fp(ready)}",
                    "title": "Approve",
                    "authenticationRequired": True,
                },
                {"action": "URI", "title": "Open", "uri": "/"},
            ],
        }


@pytest.mark.parametrize("limit", [6.5])
async def test_an_over_limit_basket_gets_open_only(
    hass: HomeAssistant, phones: CALLS, limit: float, tandoor: FakeTandoor, config_entry: Any,
    gateway: Any, options: dict[str, Any],
) -> None:
    tandoor.shopping[:] = [e for e in tandoor.shopping if e["food"]["name"] in FOUND_OR_COVERED]
    await set_up(hass, gateway_entry(config_entry, options | {"limit": limit}))
    await press(hass)
    await select(hass, SLOT, THURSDAY)
    await press(hass)
    await settle(hass)

    call = sent(phones, PHONE_A)[-1]
    assert [a["title"] for a in call["data"]["actions"]] == ["Open"]
    assert "over your £6.50 limit" in call["message"]
    assert [a["title"] for a in sent(phones, PHONE_B)[-1]["data"]["actions"]] == ["Open"]


async def test_a_basket_that_needs_a_look_sends_nothing(
    hass: HomeAssistant, phones: CALLS, ready: BasketRunner
) -> None:
    await settle(hass)
    before = len(phones[PHONE_A])

    await act(hass, "set_search_words", food_id=MINCE, words="unicorn")
    await settle(hass)

    assert ready.status is Status.REVIEW
    assert len(phones[PHONE_A]) == before


async def test_a_changed_basket_replaces_the_notification_and_an_unchanged_one_is_not_resent(
    hass: HomeAssistant, phones: CALLS, ready: BasketRunner
) -> None:
    await settle(hass)
    first, count = fp(ready), len(phones[PHONE_A])

    await press(hass)  # built again: the same fingerprint
    await settle(hass)
    assert len(phones[PHONE_A]) == count

    await act(hass, "set_line_quantity", food_id=MINCE, quantity=2)
    await settle(hass)
    assert len(phones[PHONE_A]) == count + 1
    assert fp(ready) != first
    last = sent(phones, PHONE_A)[-1]["data"]
    assert last["tag"] == "groceries-basket"
    assert last["actions"][0]["action"] == f"GROCERIES_APPROVE_{fp(ready)}"


@pytest.mark.parametrize("options", [{"approvers": []}, {"approvers": [{"user_id": "user-a"}]}])
async def test_without_phones_nothing_is_sent(
    hass: HomeAssistant, phones: CALLS, ready: BasketRunner
) -> None:
    await settle(hass)
    assert phones[PHONE_A] == phones[PHONE_B] == []


async def test_a_missing_or_failing_notify_service_is_warned_once_and_never_stops_the_basket(
    hass: HomeAssistant,
    phones: CALLS,
    ready: BasketRunner,
    caplog: pytest.LogCaptureFixture,
    hass_admin_user: Any,
) -> None:
    async def failing(call: ServiceCall) -> None:
        raise HomeAssistantError("the phone is gone")

    hass.services.async_register("notify", PHONE_A, failing)
    hass.services.async_remove("notify", PHONE_B)
    await act(hass, "set_line_quantity", food_id=MINCE, quantity=2)
    await act(hass, "set_line_quantity", food_id=MINCE, quantity=3)
    await settle(hass)

    assert ready.status is Status.READY
    assert caplog.text.count("notify.mobile_app_phone_a failed") == 1
    assert caplog.text.count("notify.mobile_app_phone_b doesn't exist") == 1
    await ready.async_approve_as(hass_admin_user.id, fp(ready))  # still works
    assert ready.status is Status.DRY_RUN_DONE


# -- the Approve tap ----------------------------------------------------------------------------


async def test_the_first_tap_wins_and_the_other_phone_is_cleared_and_told(
    hass: HomeAssistant, phones: CALLS, ready: BasketRunner, hass_admin_user: Any
) -> None:
    await settle(hass)
    for calls in phones.values():
        calls.clear()

    await tap(hass, fp(ready), device_name="Phone A")

    assert ready.status is Status.DRY_RUN_DONE
    assert ready.approval.approver == hass_admin_user.id
    # B's Approve button is cleared, then both phones get the result under the same tag.
    assert [c["message"] for c in sent(phones, PHONE_B)] == [
        "clear_notification",
        "Dry run: would fill 3 items, £5.09, and book " + THURSDAY,
    ]
    assert sent(phones, PHONE_B)[0]["data"] == {"tag": "groceries-basket"}
    (result_a,) = sent(phones, PHONE_A)
    assert result_a["title"] == "Basket approved"
    assert result_a["message"] == "Dry run: would fill 3 items, £5.09, and book " + THURSDAY
    assert result_a["data"]["tag"] == "groceries-basket"
    assert "actions" not in result_a["data"]


async def test_a_second_tap_after_approval_is_told_it_is_approved_already(
    hass: HomeAssistant, phones: CALLS, ready: BasketRunner
) -> None:
    await tap(hass, fp(ready), device_name="Phone A")
    for calls in phones.values():
        calls.clear()

    await tap(hass, fp(ready), device_name="Phone B")

    assert sent(phones, PHONE_A) == []
    (reply,) = sent(phones, PHONE_B)
    assert reply["message"] == "This basket was approved already and its dry run is done."
    assert reply["data"] == {"tag": "groceries-basket-reply"}


async def test_two_phones_tapping_at_once_approve_once(
    hass: HomeAssistant, gateway: Any, phones: CALLS, ready: BasketRunner
) -> None:
    for name in ("Phone A", "Phone B"):
        hass.bus.async_fire(
            "mobile_app_notification_action",
            {"action": f"GROCERIES_APPROVE_{fp(ready)}", "device_name": name},
        )
    await settle(hass)

    assert len(gateway.calls("/v1/prepare")) == 1
    assert ready.status is Status.DRY_RUN_DONE
    # One approval, one dry run: the other tap was refused, not approved a second time.
    assert ready.approval.approver in {u.id for u in await hass.auth.async_get_users()}


async def test_a_stale_fingerprint_is_refused_with_this_basket_changed(
    hass: HomeAssistant, gateway: Any, phones: CALLS, ready: BasketRunner
) -> None:
    old = fp(ready)
    await act(hass, "set_line_quantity", food_id=MINCE, quantity=2)
    await settle(hass)
    for calls in phones.values():
        calls.clear()

    await tap(hass, old, device_name="Phone A")

    assert ready.status is Status.READY
    assert gateway.calls("/v1/prepare") == []
    (reply,) = sent(phones, PHONE_A)
    assert reply["message"] == "This basket changed, so nothing was approved. Open the new basket."
    assert sent(phones, PHONE_B) == []


async def test_a_phone_that_is_not_an_approvers_is_refused_and_logged(
    hass: HomeAssistant,
    gateway: Any,
    phones: CALLS,
    ready: BasketRunner,
    caplog: pytest.LogCaptureFixture,
) -> None:
    other = async_mock_service(hass, "notify", "mobile_app_phone_c")
    await settle(hass)
    for calls in phones.values():
        calls.clear()

    await tap(hass, fp(ready), device_name="Phone C")
    await tap(hass, fp(ready))  # no phone at all

    assert ready.status is Status.READY
    assert gateway.calls("/v1/prepare") == []
    assert other == [] and phones[PHONE_A] == [] and phones[PHONE_B] == []
    assert "Refused an Approve tap from mobile_app_phone_c" in caplog.text


async def test_other_actions_are_ignored(
    hass: HomeAssistant, ready: BasketRunner, phones: CALLS
) -> None:
    hass.bus.async_fire(
        "mobile_app_notification_action", {"action": "URI", "device_name": "Phone A"}
    )
    hass.bus.async_fire("mobile_app_notification_action", {"action": "SOMETHING_ELSE"})
    await settle(hass)
    assert ready.status is Status.READY


async def test_the_phone_is_found_from_its_device_id(
    hass: HomeAssistant,
    phones: CALLS,
    ready: BasketRunner,
    device_registry: dr.DeviceRegistry,
    hass_read_only_user: Any,
) -> None:
    app = MockConfigEntry(domain="mobile_app")
    app.add_to_hass(hass)
    device = device_registry.async_get_or_create(
        config_entry_id=app.entry_id, identifiers={("mobile_app", "x")}, name="Phone B"
    )
    assert phone_service(hass, {"device_id": device.id}) == PHONE_B
    assert phone_service(hass, {"device_id": "nope"}) is None
    assert phone_service(hass, {"name": "Phone A"}) == PHONE_A
    assert phone_service(hass, {"sourceDeviceName": "Phone A"}) == PHONE_A
    assert phone_service(hass, {}) is None

    await tap(hass, fp(ready), device_id=device.id)

    assert ready.status is Status.DRY_RUN_DONE
    assert ready.approval.approver == hass_read_only_user.id  # Phone B is the second approver


# -- other outcomes -----------------------------------------------------------------------------


async def test_cancelling_replaces_the_notification_on_both_phones(
    hass: HomeAssistant, phones: CALLS, ready: BasketRunner, hass_admin_user: Any
) -> None:
    await settle(hass)
    for calls in phones.values():
        calls.clear()

    await cancel(hass, hass_admin_user.id)
    await settle(hass)

    for name in (PHONE_A, PHONE_B):
        (call,) = sent(phones, name)
        assert call["title"] == "Basket cancelled"
        assert call["data"]["tag"] == "groceries-basket"
        assert "actions" not in call["data"]


async def test_an_expired_approval_replaces_the_notification(
    hass: HomeAssistant, phones: CALLS, ready: BasketRunner, freezer: Any
) -> None:
    await tap(hass, fp(ready), device_name="Phone A")
    for calls in phones.values():
        calls.clear()

    await time_passes(hass, freezer, 31)

    for name in (PHONE_A, PHONE_B):
        (call,) = sent(phones, name)
        assert call["title"] == "Approval expired"
        assert call["data"]["tag"] == "groceries-basket"


async def test_a_blocked_dry_run_is_sent_to_both_phones(
    hass: HomeAssistant, gateway: Any, phones: CALLS, ready: BasketRunner
) -> None:
    gateway.conflict = "trolley_not_empty"
    await settle(hass)
    for calls in phones.values():
        calls.clear()

    await tap(hass, fp(ready), device_name="Phone A")

    assert ready.status is Status.BLOCKED
    assert sent(phones, PHONE_A)[-1]["title"] == "Basket blocked"
    assert sent(phones, PHONE_B)[-1]["title"] == "Basket blocked"
    assert sent(phones, PHONE_B)[-1]["message"] == ready.approval.message
