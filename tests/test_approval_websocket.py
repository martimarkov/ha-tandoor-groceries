"""The basket card's event after C3: what can be approved, the limit, and what came of it.

The set-up is test_approval.py's: a ready basket with the Thursday slot (£1.50), £5.09 of goods.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest
from homeassistant.core import HomeAssistant

from custom_components.tandoor_groceries.basket.runner import BasketRunner, Status
from custom_components.tandoor_groceries.websocket import basket_message

from .fake_gateway import FakeGateway
from .test_approval import (  # noqa: F401  (fixtures)
    THURSDAY,
    approve,
    data,
    extra_options,
    fp,
    gateway,
    london_evening,
    options,
    ready,
)
from .test_basket import the_entry


# -- the websocket -------------------------------------------------------------------------------


async def test_the_event_says_what_can_be_approved_and_what_came_of_it(
    hass: HomeAssistant, ready: BasketRunner, hass_admin_user: Any, gateway: FakeGateway
) -> None:
    entry = the_entry(hass)
    message = basket_message(entry)
    assert message["version"] == 2
    assert (message["limit"], message["delivery"], message["spend"], message["over_by"]) == (
        120.0, 1.5, 6.59, 0.0,
    )
    assert (message["can_approve"], message["approve_reason"]) == (True, None)
    assert message["approvers"] == [hass_admin_user.id]
    assert (message["approval"], message["result"]) == (None, None)

    ready._limit = Decimal("6")
    over = basket_message(entry)
    assert (over["can_approve"], over["approve_reason"], over["over_by"]) == (
        False, "over_limit", 0.59,
    )
    ready._limit = Decimal("120")

    gateway.products["fake-mince-500g"]["price"] = 6.0
    await approve(hass, fp(ready), hass_admin_user.id)
    done = basket_message(entry)
    assert done["status"] == "needs_reapproval"
    assert (done["can_approve"], done["approve_reason"]) == (False, "not_ready")
    assert done["approval"] == {
        "id": ready.approval.approval_id,
        "approver": hass_admin_user.id,
        "approver_name": hass_admin_user.name,
        "approved_at": "2026-12-08T20:00:00+00:00",
        "expires_at": "2026-12-08T20:30:00+00:00",
        "message": ready.approval.message,
    }
    assert done["result"]["reasons"] == ["drift"]
    assert done["result"]["total"] == 7.10
    assert done["result"]["summary"] == f"Would fill 3 items, £7.10, and book {THURSDAY}"
    assert done["result"]["moved"][0]["product_uid"] == "fake-mince-500g"
    assert done["result"]["missing"] == []


@pytest.mark.parametrize("extra_options", [{"approvers": []}])
async def test_nobody_can_approve_without_approvers(
    hass: HomeAssistant, ready: BasketRunner
) -> None:
    message = basket_message(the_entry(hass))
    assert (message["can_approve"], message["approve_reason"], message["approvers"]) == (
        False, "no_approvers", [],
    )


async def test_the_event_while_the_basket_is_being_approved_isnt_editable(
    hass: HomeAssistant, ready: BasketRunner
) -> None:
    ready.status = Status.FILLING
    message = basket_message(the_entry(hass))
    assert (message["status"], message["editable"], message["approve_reason"]) == (
        "filling", False, "approval_running",
    )
