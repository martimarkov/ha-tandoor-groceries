"""The AI check as a step after the build: its status, Approve, the notification, never a failure.

The set-up is test_approval.py's (a basket of beef mince and two tins of tomatoes at a fake shop,
one approver with a phone), with the options naming a fake AI model (tests/fake_ai_task.py).
``press`` builds the basket; the check follows it as a background task, so ``settle`` waits for
that too. A check held open (``ai.release``) shows what the basket is like while it runs.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import Any

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError
from pytest_homeassistant.common import async_fire_time_changed, async_mock_service

from custom_components.tandoor_groceries.basket import runner as runner_module
from custom_components.tandoor_groceries.basket.ai_check import AiReason, AiStatus, CheckResult
from custom_components.tandoor_groceries.basket.runner import BasketRunner, Status

from .fake_ai_task import ENTITY, FakeAiTask
from .fake_gateway import FakeGateway
from .test_approval import (  # noqa: F401 - fixtures
    PHONE,
    approve,
    cancel,
    data,
    fp,
    gateway,
    london_evening,
    options,
    prepares,
    refused,
)
from .test_basket import SLOT, STATUS, THURSDAY, press, select
from .test_basket_review import MINCE, TOMATOES, act, basket, memory


@pytest.fixture
def extra_options() -> dict[str, Any]:
    return {"ai_entity": ENTITY}


@pytest.fixture(autouse=True)
def ai(hass: HomeAssistant) -> FakeAiTask:
    """The fake model, there before the entry is set up."""
    return FakeAiTask(hass).register()


@pytest.fixture
def phone(hass: HomeAssistant) -> list[ServiceCall]:
    return async_mock_service(hass, "notify", PHONE)


async def settle(hass: HomeAssistant) -> None:
    await hass.async_block_till_done(wait_background_tasks=True)


def attributes(hass: HomeAssistant) -> dict[str, Any]:
    return dict(hass.states.get(STATUS).attributes)


def ai_state(hass: HomeAssistant) -> tuple[str, str | None]:
    """The AI check as the status sensor shows it: its status and its reason."""
    shown = attributes(hass)
    return shown["ai_status"], shown["ai_reason"]


async def built(hass: HomeAssistant) -> BasketRunner:
    """The basket built with the Thursday slot, the check (if any) over."""
    await press(hass)
    await select(hass, SLOT, THURSDAY)
    await press(hass)
    await settle(hass)
    return basket(hass)


# -- the check follows the build ------------------------------------------------------------------


async def test_the_basket_is_shown_at_once_and_the_check_runs_after_it(
    hass: HomeAssistant, ai: FakeAiTask, data: Any
) -> None:
    ai.release = asyncio.Event()

    await press(hass)

    runner = basket(hass)
    assert runner.status is Status.READY  # the basket is there, to look at
    assert hass.states.get(STATUS).state == "ready"
    assert ai_state(hass) == ("checking", None)
    assert runner.ai_checking and runner.proposal is not None
    await ai.started.wait()
    assert len(ai.calls) == 1

    ai.release.set()
    await settle(hass)

    assert ai_state(hass) == ("done", None)
    assert not runner.ai_checking
    assert runner.status is Status.READY
    assert {line["food_id"] for line in ai.asked()} == {MINCE, TOMATOES}
    assert set(runner.ai_verdicts) == {MINCE, TOMATOES}


async def test_the_check_asks_about_what_the_search_chose_with_no_price_in_the_prompt(
    hass: HomeAssistant, ai: FakeAiTask, data: Any
) -> None:
    runner = await built(hass)

    text = ai.instructions[-1]
    assert runner.status is Status.READY
    for cost in ("3.99", "1.10", "1.5", "5.09", "£"):
        assert cost not in text
    asked = {line["food"]: line for line in ai.asked() if line["food_id"] in (MINCE, TOMATOES)}
    assert asked["beef mince"]["chosen"]["name"] == "Fake Beef Mince 5% Fat 500g"
    assert set(asked["beef mince"]) == {"food_id", "food", "recipes", "chosen", "others"}


async def test_a_check_that_ends_tells_the_listeners_and_saves_the_basket(
    hass: HomeAssistant, ai: FakeAiTask, data: Any
) -> None:
    ai.release = asyncio.Event()
    await press(hass)
    heard: list[tuple[str, str | None]] = []
    runner = basket(hass)
    runner.async_add_listener(lambda: heard.append((runner.ai_status.value, None)))

    ai.release.set()
    await settle(hass)

    assert heard[-1] == ("done", None)


@pytest.mark.parametrize("extra_options", [{}, {"ai_entity": None}])
async def test_without_an_entity_the_check_is_off_and_nothing_is_called(
    hass: HomeAssistant, ai: FakeAiTask, data: Any
) -> None:
    runner = await built(hass)

    assert ai_state(hass) == ("off", None)
    assert runner.status is Status.READY and not runner.ai_checking
    assert ai.calls == []


async def test_nothing_to_ask_about_is_done_without_a_call(
    hass: HomeAssistant, ai: FakeAiTask, data: Any, hass_admin_user: Any
) -> None:
    runner = await built(hass)
    await approve(hass, fp(runner), hass_admin_user.id)  # the lines are remembered as confirmed
    await cancel(hass, hass_admin_user.id)
    assert memory(hass).get("fake", MINCE).confirmed
    ai.calls.clear()

    await press(hass)
    await settle(hass)

    assert ai.calls == []
    assert ai_state(hass) == ("done", None)


# -- when it can't be done ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("extra_options", "reason"),
    [({"ai_entity": "ai_task.not_there"}, "entity_missing")],
)
async def test_an_entity_that_is_gone_is_an_unavailable_check_and_the_basket_still_stands(
    hass: HomeAssistant, ai: FakeAiTask, data: Any, reason: str, hass_admin_user: Any
) -> None:
    runner = await built(hass)

    assert ai_state(hass) == ("unavailable", reason)
    assert runner.status is Status.READY
    assert ai.calls == []
    # Never a block: the basket can be approved.
    await approve(hass, fp(runner), hass_admin_user.id)
    assert runner.status is Status.DRY_RUN_DONE


@pytest.mark.parametrize(
    ("error", "reason"),
    [(HomeAssistantError("The model said no"), "error"), (RuntimeError("boom"), "error")],
)
async def test_an_error_from_the_model_is_an_unavailable_check_and_the_basket_still_stands(
    hass: HomeAssistant, ai: FakeAiTask, data: Any, error: Exception, reason: str,
    hass_admin_user: Any,
) -> None:
    ai.error = error

    runner = await built(hass)

    assert ai_state(hass) == ("unavailable", reason)
    assert runner.status is Status.READY and runner.proposal is not None
    assert runner.ai_verdicts == {}
    await approve(hass, fp(runner), hass_admin_user.id)
    assert runner.status is Status.DRY_RUN_DONE


async def test_a_model_that_takes_too_long_is_given_up_at_the_time_limit(
    hass: HomeAssistant, ai: FakeAiTask, data: Any, hass_admin_user: Any,
    freezer: FrozenDateTimeFactory,
) -> None:
    ai.release = asyncio.Event()  # the model never answers
    runner = basket(hass)
    runner._ai_timeout = 20  # as the options' time limit, a little under what the clock jumps
    await press(hass)
    await ai.started.wait()
    assert ai_state(hass) == ("checking", None)

    freezer.tick(timedelta(seconds=21))  # the test clock is frozen: move it past the limit
    async_fire_time_changed(hass)
    await settle(hass)

    assert ai_state(hass) == ("unavailable", "timeout")
    assert runner.status is Status.READY
    await approve(hass, fp(runner), hass_admin_user.id)


async def test_an_answer_that_isnt_one_is_an_unavailable_check(
    hass: HomeAssistant, ai: FakeAiTask, data: Any
) -> None:
    ai.answer = lambda _lines: {"lines": "everything is fine"}

    runner = await built(hass)

    assert ai_state(hass) == ("unavailable", "bad_answer")
    assert runner.status is Status.READY


async def test_a_check_that_fails_in_a_way_nobody_expected_never_reaches_the_build(
    hass: HomeAssistant, ai: FakeAiTask, data: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken(*_args: Any, **_kwargs: Any) -> CheckResult:
        raise ValueError("a bug in the check")

    monkeypatch.setattr(runner_module, "async_check", broken)

    runner = await built(hass)

    assert ai_state(hass) == ("unavailable", "error")
    assert runner.status is Status.READY and runner.error is None


async def test_a_good_check_after_a_bad_one_clears_the_reason(
    hass: HomeAssistant, ai: FakeAiTask, data: Any
) -> None:
    ai.error = HomeAssistantError("down")
    await built(hass)
    assert ai_state(hass) == ("unavailable", "error")

    ai.error = None
    await press(hass)
    await settle(hass)

    assert ai_state(hass) == ("done", None)


# -- Approve --------------------------------------------------------------------------------------


async def test_approve_is_refused_while_the_check_runs_and_allowed_when_it_is_over(
    hass: HomeAssistant, gateway: FakeGateway, ai: FakeAiTask, data: Any, hass_admin_user: Any
) -> None:
    await press(hass)
    await select(hass, SLOT, THURSDAY)
    ai.release = asyncio.Event()
    await press(hass)
    runner = basket(hass)
    assert runner.status is Status.READY and runner.ai_checking
    assert runner.approve_refusal().key == "ai_checking"

    await refused(approve(hass, fp(runner), hass_admin_user.id), "ai_checking")
    assert prepares(gateway) == [] and runner.status is Status.READY

    ai.release.set()
    await settle(hass)
    assert runner.approve_refusal() is None

    await approve(hass, fp(runner), hass_admin_user.id)
    assert runner.status is Status.DRY_RUN_DONE
    assert len(prepares(gateway)) == 1


async def test_the_other_changes_to_the_basket_are_allowed_while_the_check_runs(
    hass: HomeAssistant, ai: FakeAiTask, data: Any
) -> None:
    ai.release = asyncio.Event()
    await press(hass)
    runner = basket(hass)
    assert runner.ai_checking
    before = fp(runner)

    await act(hass, "drop_line", food_id=TOMATOES)

    assert fp(runner) != before
    assert runner.ai_checking
    ai.release.set()
    await settle(hass)
    assert ai_state(hass) == ("done", None)


# -- a new basket, giving up, unloading -----------------------------------------------------------


async def test_a_new_build_drops_the_check_of_the_basket_before(
    hass: HomeAssistant, ai: FakeAiTask, data: Any
) -> None:
    ai.release = asyncio.Event()
    await press(hass)
    runner = basket(hass)
    first = runner._ai_task
    assert runner.ai_checking and first is not None

    await press(hass)  # built again while the first check is held open

    assert first.cancelled() or first.done()
    assert runner.ai_checking and runner._ai_task is not first
    ai.release.set()
    await settle(hass)
    assert ai_state(hass) == ("done", None)
    assert len(ai.calls) == 2


async def test_giving_the_basket_up_drops_the_check(
    hass: HomeAssistant, ai: FakeAiTask, data: Any, hass_admin_user: Any
) -> None:
    ai.release = asyncio.Event()
    await press(hass)
    runner = basket(hass)
    assert runner.ai_checking

    await cancel(hass, hass_admin_user.id)

    assert runner.status is Status.CANCELLED
    assert ai_state(hass) == ("off", None)
    ai.release.set()
    await settle(hass)
    assert ai_state(hass) == ("off", None)  # the check that was held open never lands


async def test_unloading_stops_a_check_that_is_running(
    hass: HomeAssistant, ai: FakeAiTask, data: Any
) -> None:
    ai.release = asyncio.Event()
    await press(hass)
    runner = basket(hass)
    task = runner._ai_task
    assert task is not None and not task.done()

    entry = hass.config_entries.async_entries("tandoor_groceries")[0]
    await hass.config_entries.async_unload(entry.entry_id)
    await settle(hass)

    assert task.done()
    assert runner.ai_status is AiStatus.OFF


async def test_waiting_for_a_check_returns_when_there_is_none_and_when_it_ends(
    hass: HomeAssistant, ai: FakeAiTask, data: Any
) -> None:
    runner = basket(hass)
    await runner.async_wait_check()  # no check: at once

    ai.release = asyncio.Event()
    await press(hass)
    waiting = asyncio.get_running_loop().create_task(runner.async_wait_check())
    for _ in range(5):
        await asyncio.sleep(0)  # (the test clock is frozen, so no real sleeping)
    assert not waiting.done()

    ai.release.set()
    await waiting
    assert not runner.ai_checking


# -- the "Basket ready" notification --------------------------------------------------------------


async def test_the_ready_notification_waits_for_the_check_and_is_sent_once_after_it(
    hass: HomeAssistant, ai: FakeAiTask, data: Any, phone: list[ServiceCall]
) -> None:
    ai.release = asyncio.Event()
    await press(hass)
    await select(hass, SLOT, THURSDAY)
    await press(hass)
    await hass.async_block_till_done()
    runner = basket(hass)
    assert runner.ai_checking
    assert phone == []  # not yet: the check is still out

    ai.release.set()
    await settle(hass)

    assert not runner.ai_checking
    (call,) = phone
    assert call.data["title"].startswith("Basket ready: £")
    assert [a["title"] for a in call.data["data"]["actions"]] == ["Approve", "Open"]


async def test_the_ready_notification_still_comes_when_the_check_fails(
    hass: HomeAssistant, ai: FakeAiTask, data: Any, phone: list[ServiceCall]
) -> None:
    ai.error = HomeAssistantError("down")

    await built(hass)

    assert phone  # a failed check never holds the notification back
    assert [a["title"] for a in phone[-1].data["data"]["actions"]] == ["Approve", "Open"]


async def test_a_basket_rebuilt_while_the_check_runs_is_announced_once_for_the_new_one(
    hass: HomeAssistant, ai: FakeAiTask, data: Any, phone: list[ServiceCall]
) -> None:
    ai.release = asyncio.Event()
    await press(hass)
    await press(hass)  # the first basket's check is dropped, and so is its notification
    assert phone == []

    ai.release.set()
    await settle(hass)

    assert len(phone) == 1
