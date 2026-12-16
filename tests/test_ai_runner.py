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
from .fake_ai_task import ENTITY, FakeAiTask, model
from .test_basket import SLOT, STATUS, THURSDAY, press, reload, select
from .test_basket_review import MINCE, TOMATOES, act, basket, memory, store_key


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
    ai.release = asyncio.Event()  # the model answers when it is let
    await press(hass)
    await select(hass, SLOT, THURSDAY)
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


# -- what the verdicts do to the basket -----------------------------------------------------------

DOUBT = ("wrong", "It is a pie filling, not mince.", "fake-mince-750g")


def flags(runner: BasketRunner) -> dict[int, set[str]]:
    """Each line's flags, by its first food."""
    return {line.food_ids[0]: {str(flag) for flag in line.flags} for line in runner.proposal.lines}


async def test_a_doubt_flags_the_line_and_the_basket_needs_a_look_until_it_is_settled(
    hass: HomeAssistant, ai: FakeAiTask, data: Any, hass_admin_user: Any
) -> None:
    ai.answer = model({MINCE: DOUBT})

    runner = await built(hass)

    assert ai_state(hass) == ("done", None)
    assert "ai_doubt" in flags(runner)[MINCE] and "ai_doubt" not in flags(runner)[TOMATOES]
    assert runner.status is Status.REVIEW and hass.states.get(STATUS).state == "review"
    assert runner.proposal.ai_doubts == 1 and runner.proposal.to_check == 1
    refusal = runner.approve_refusal()
    assert refusal.key == "needs_a_look" and refusal.placeholders == {"count": "1"}
    await refused(approve(hass, fp(runner), hass_admin_user.id), "needs_a_look")

    await act(hass, "confirm_line", food_id=MINCE)  # looked at, and fine

    assert "ai_doubt" not in flags(runner)[MINCE]
    assert runner.status is Status.READY and runner.approve_refusal() is None
    assert memory(hass).get("fake", MINCE).confirmed


async def test_choosing_another_product_settles_a_doubt(
    hass: HomeAssistant, ai: FakeAiTask, data: Any
) -> None:
    ai.answer = model({MINCE: DOUBT})
    runner = await built(hass)
    assert "ai_doubt" in flags(runner)[MINCE]

    await act(hass, "choose_product", food_id=MINCE, product_uid="fake-mince-750g")

    assert runner.proposal.lines[0].product_uid == "fake-mince-750g"
    assert "ai_doubt" not in flags(runner)[MINCE]
    assert runner.status is Status.READY


async def test_a_right_verdict_adds_no_flag_and_the_basket_stays_ready(
    hass: HomeAssistant, ai: FakeAiTask, data: Any
) -> None:
    runner = await built(hass)

    assert runner.status is Status.READY
    assert all("ai_doubt" not in each for each in flags(runner).values())
    assert runner.proposal.ai_checked == 2 and runner.proposal.ai_doubts == 0


async def test_the_flag_comes_in_while_the_basket_is_already_being_looked_at(
    hass: HomeAssistant, ai: FakeAiTask, data: Any
) -> None:
    ai.answer = model({MINCE: DOUBT})
    ai.release = asyncio.Event()
    await press(hass)
    runner = basket(hass)
    await act(hass, "set_line_quantity", food_id=MINCE, quantity=2)  # changed meanwhile
    assert runner.ai_checking and "ai_doubt" not in flags(runner)[MINCE]

    ai.release.set()
    await settle(hass)

    assert "ai_doubt" in flags(runner)[MINCE]
    assert runner.proposal.lines[0].qty == 2  # the change stayed
    assert runner.status is Status.REVIEW


async def test_a_suggestion_is_kept_only_from_the_lines_other_products(
    hass: HomeAssistant, ai: FakeAiTask, data: Any
) -> None:
    ai.answer = model(
        {
            MINCE: ("wrong", "No.", "fake-mince-750g"),
            TOMATOES: ("wrong", "No.", "fake-mince-750g"),  # not one of the tomatoes' products
        }
    )

    runner = await built(hass)

    assert runner.ai_verdicts[MINCE].better == "fake-mince-750g"
    assert runner.ai_verdicts[TOMATOES].better is None


# -- not asking twice -----------------------------------------------------------------------------


async def test_a_product_judged_once_is_not_asked_about_again_in_later_builds(
    hass: HomeAssistant, ai: FakeAiTask, data: Any
) -> None:
    ai.answer = model({MINCE: DOUBT})
    await built(hass)
    calls = len(ai.calls)
    assert calls >= 1

    await press(hass)  # built again: the same products
    runner = basket(hass)

    assert len(ai.calls) == calls  # no new call
    assert not runner.ai_checking and ai_state(hass) == ("done", None)
    # The verdicts are there as soon as the basket is, with no wait.
    assert "ai_doubt" in flags(runner)[MINCE] and runner.status is Status.REVIEW


async def test_a_confirmed_line_is_not_asked_about(
    hass: HomeAssistant, ai: FakeAiTask, data: Any
) -> None:
    await press(hass)
    await act(hass, "confirm_line", food_id=MINCE)
    ai.calls.clear()
    basket(hass)._ai_cache.clear()  # nothing remembered: it is only the confirming that spares it

    await press(hass)
    await settle(hass)

    assert {line["food_id"] for line in ai.asked()} == {TOMATOES}


async def test_a_food_with_its_own_search_words_is_not_asked_about(
    hass: HomeAssistant, ai: FakeAiTask, data: Any
) -> None:
    await memory(hass).async_set_search_words(MINCE, "beef mince 500g")

    await built(hass)

    assert {line["food_id"] for line in ai.asked()} == {TOMATOES}


async def test_without_the_entity_the_remembered_verdicts_are_not_used(
    hass: HomeAssistant, ai: FakeAiTask, data: Any
) -> None:
    ai.answer = model({MINCE: DOUBT})
    runner = await built(hass)
    assert runner.status is Status.REVIEW
    calls = len(ai.calls)

    runner._ai_entity = None  # as when the options no longer name a model
    await press(hass)

    assert ai_state(hass) == ("off", None)
    assert runner.status is Status.READY and runner.ai_verdicts == {}
    assert all("ai_doubt" not in each for each in flags(runner).values())
    assert len(ai.calls) == calls


async def test_a_failed_check_remembers_nothing_so_the_next_build_asks_again(
    hass: HomeAssistant, ai: FakeAiTask, data: Any
) -> None:
    ai.error = HomeAssistantError("down")
    await built(hass)
    assert ai_state(hass) == ("unavailable", "error")
    ai.error = None
    ai.calls.clear()

    await press(hass)
    await settle(hass)

    assert {line["food_id"] for line in ai.asked()} == {MINCE, TOMATOES}
    assert ai_state(hass) == ("done", None)


# -- a restart ------------------------------------------------------------------------------------


async def test_a_restart_keeps_the_verdicts_what_was_remembered_and_how_the_check_ended(
    hass: HomeAssistant, ai: FakeAiTask, data: Any, hass_storage: dict[str, Any]
) -> None:
    ai.answer = model({MINCE: DOUBT})
    before = await built(hass)
    saved = hass_storage[store_key(hass)]
    assert (saved["version"], saved["minor_version"]) == (1, 4)
    assert saved["data"]["ai"] == {"status": "done", "reason": None}
    assert {(item["retailer"], item["food_id"]) for item in saved["data"]["ai_cache"]} == {
        ("fake", MINCE), ("fake", TOMATOES),
    }
    calls = len(ai.calls)

    await reload(hass)

    runner = basket(hass)
    assert ai_state(hass) == ("done", None)
    assert runner.proposal.ai == before.proposal.ai
    assert "ai_doubt" in flags(runner)[MINCE] and runner.status is Status.REVIEW
    await press(hass)
    await settle(hass)
    assert len(ai.calls) == calls  # remembered over the restart: nothing asked again
    assert "ai_doubt" in flags(basket(hass))[MINCE]


async def test_a_check_cut_short_by_a_restart_is_unavailable(
    hass: HomeAssistant, ai: FakeAiTask, data: Any, hass_storage: dict[str, Any]
) -> None:
    ai.release = asyncio.Event()
    await press(hass)
    assert basket(hass).ai_checking
    assert hass_storage[store_key(hass)]["data"]["ai"]["status"] == "checking"

    await reload(hass)

    runner = basket(hass)
    assert ai_state(hass) == ("unavailable", "error")
    assert runner.status is Status.READY and runner.approve_refusal() is None


async def test_the_saved_verdicts_hold_no_prices_accounts_or_addresses(
    hass: HomeAssistant, ai: FakeAiTask, data: Any, hass_storage: dict[str, Any]
) -> None:
    ai.answer = model({MINCE: DOUBT})
    await built(hass)

    kept = hass_storage[store_key(hass)]["data"]["ai_cache"]

    assert all(
        set(item) == {"retailer", "food_id", "product_uid", "verdict", "reason", "better"}
        for item in kept
    )


@pytest.mark.parametrize("junk", [None, "x", 4, [{"verdict": "maybe"}, "x", None, {"food_id": 1}]])
async def test_a_kept_list_that_cant_be_read_is_left_out(
    hass: HomeAssistant, ai: FakeAiTask, data: Any, hass_storage: dict[str, Any], junk: Any
) -> None:
    await built(hass)
    hass_storage[store_key(hass)]["data"]["ai_cache"] = junk

    await reload(hass)

    assert basket(hass)._ai_cache == {}
    assert basket(hass).proposal is not None


async def test_a_basket_the_check_doubted_gets_open_only_with_the_reason_in_the_text(
    hass: HomeAssistant, ai: FakeAiTask, data: Any, phone: list[ServiceCall]
) -> None:
    ai.answer = model({MINCE: DOUBT})

    await built(hass)

    call = phone[-1].data
    assert [a["title"] for a in call["data"]["actions"]] == ["Open"]  # no Approve button
    assert call["message"].endswith("Can't be approved from here: 1 things in the basket need a look first.")
    assert call["title"].startswith("Basket ready: £")
