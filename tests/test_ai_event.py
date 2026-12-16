"""The AI check in the basket event (websocket.py) and on the basket card.

The event's version stays 2: ``ai`` is new at the top, and on each line. The card is drawn by its
own code in Node (tests/card_render.js) from the event as the integration makes it, then with the
event changed by hand where the test is about what the card does with text it doesn't control.
"""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from homeassistant.core import HomeAssistant
from pytest_homeassistant.typing import MockHAClientWebSocket, WebSocketGenerator

from custom_components.tandoor_groceries import CARD_FILE, websocket
from custom_components.tandoor_groceries.basket.ai_check import AiReason, AiVerdict
from custom_components.tandoor_groceries.basket.runner import AI_CHECKING

from .fake_ai_task import FakeAiTask, model
from .test_ai_flags import DILL, FRESH_DILL, basket as dill_basket, found, only, want
from .test_ai_runner import (  # noqa: F401 - fixtures
    DOUBT,
    ai,
    built,
    data,
    extra_options,
    gateway,
    london_evening,
    options,
)
from .test_basket import press, the_entry
from .test_basket_review import MINCE, TOMATOES
from .test_websocket import event, subscribe

RENDER = Path(__file__).parent / "card_render.js"

MINCE_750 = {"uid": "fake-mince-750g", "name": "Fake Beef Mince 5% Fat 750g"}


def message(hass: HomeAssistant) -> dict[str, Any]:
    return websocket.basket_message(the_entry(hass))


def by_food(basket: dict[str, Any]) -> dict[int, dict[str, Any]]:
    return {line["food_ids"][0]: line for line in basket["lines"]}


# -- the event ------------------------------------------------------------------------------------


async def test_before_any_basket_the_check_is_off(hass: HomeAssistant, data: Any) -> None:
    basket = message(hass)

    assert basket["version"] == 2
    assert basket["ai"] == {"status": "off", "reason": None, "checked": 0, "doubts": 0}


@pytest.mark.parametrize("extra_options", [{}])
async def test_without_an_ai_model_every_line_has_no_ai_and_the_check_is_off(
    hass: HomeAssistant, data: Any
) -> None:
    await built(hass)

    basket = message(hass)

    assert basket["ai"] == {"status": "off", "reason": None, "checked": 0, "doubts": 0}
    assert [line["ai"] for line in basket["lines"]] == [None, None]
    assert basket["can_approve"] is True and basket["approve_reason"] is None


async def test_while_the_check_runs_the_event_says_so_and_approve_waits(
    hass: HomeAssistant, ai: FakeAiTask, data: Any
) -> None:
    ai.release = asyncio.Event()
    await press(hass)

    basket = message(hass)

    assert basket["status"] == "ready"
    assert basket["ai"] == {"status": "checking", "reason": None, "checked": 0, "doubts": 0}
    assert (basket["can_approve"], basket["approve_reason"]) == (False, AI_CHECKING)
    assert [line["ai"] for line in basket["lines"]] == [None, None]
    ai.release.set()
    await hass.async_block_till_done(wait_background_tasks=True)


async def test_a_doubted_line_carries_the_verdict_the_reason_and_the_better_product(
    hass: HomeAssistant, ai: FakeAiTask, data: Any
) -> None:
    ai.answer = model({MINCE: DOUBT})

    await built(hass)
    basket = message(hass)

    assert basket["ai"] == {"status": "done", "reason": None, "checked": 2, "doubts": 1}
    mince, tomatoes = by_food(basket)[MINCE], by_food(basket)[TOMATOES]
    assert mince["ai"] == {
        "food_id": MINCE,
        "verdict": "wrong",
        "reason": "It is a pie filling, not mince.",
        "better": MINCE_750,
    }
    assert "ai_doubt" in mince["flags"] and mince["needs_review"] is True
    assert tomatoes["ai"] == {"food_id": TOMATOES, "verdict": "right", "reason": "Fine.", "better": None}
    assert "ai_doubt" not in tomatoes["flags"]
    assert basket["status"] == "review" and basket["counts"]["to_check"] == 1
    # The suggestion is one of the line's own other products, as the card's drop-down has them.
    assert MINCE_750["uid"] in [other["product"]["uid"] for other in mince["alternatives"]]


async def test_an_unsure_line_is_doubted_too_and_a_line_with_no_better_product_has_none(
    hass: HomeAssistant, ai: FakeAiTask, data: Any
) -> None:
    ai.answer = model({MINCE: ("unsure", "Could be either.", None)})

    await built(hass)
    mince = by_food(message(hass))[MINCE]

    assert mince["ai"]["verdict"] == "unsure" and mince["ai"]["better"] is None
    assert "ai_doubt" in mince["flags"]


@pytest.mark.parametrize(
    ("setup", "reason"),
    [("error", "error"), ("nonsense", "bad_answer")],
)
async def test_an_unavailable_check_says_why_in_the_event(
    hass: HomeAssistant, ai: FakeAiTask, data: Any, setup: str, reason: str
) -> None:
    if setup == "error":
        ai.error = RuntimeError("down")
    else:
        ai.answer = lambda _lines: {"lines": "nonsense"}

    await built(hass)
    basket = message(hass)

    assert basket["ai"] == {"status": "unavailable", "reason": reason, "checked": 0, "doubts": 0}
    assert basket["status"] == "ready"  # nothing is held up
    assert [line["ai"] for line in basket["lines"]] == [None, None]


@pytest.mark.parametrize("extra_options", [{"ai_entity": "ai_task.not_there"}])
async def test_a_missing_model_is_unavailable_with_its_reason(
    hass: HomeAssistant, data: Any
) -> None:
    await built(hass)

    assert message(hass)["ai"]["reason"] == "entity_missing"


async def test_a_better_product_that_is_no_longer_on_offer_is_not_sent() -> None:
    gone = AiVerdict(3, "dill-fresh", "wrong", "Dried, not fresh.", "gone")
    proposal = dill_basket([want(DILL)], [found(DILL, FRESH_DILL)]).changed(ai={3: gone})

    sent = websocket._line_ai(only(proposal))

    assert sent == {"food_id": 3, "verdict": "wrong", "reason": "Dried, not fresh.", "better": None}


async def test_the_card_hears_when_the_check_ends(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, ai: FakeAiTask, data: Any
) -> None:
    ai.answer = model({MINCE: DOUBT})
    ai.release = asyncio.Event()
    await press(hass)
    client: MockHAClientWebSocket = await subscribe(hass, hass_ws_client)
    first = await event(client)
    assert first["ai"]["status"] == "checking" and first["status"] == "ready"

    ai.release.set()
    await hass.async_block_till_done(wait_background_tasks=True)

    last = await event(client)
    while last["ai"]["status"] == "checking":
        last = await event(client)
    assert last["ai"] == {"status": "done", "reason": None, "checked": 2, "doubts": 1}
    assert last["status"] == "review"


# -- the card -------------------------------------------------------------------------------------


def draw(tmp_path: Path, basket: dict[str, Any]) -> str:
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is not installed")
    path = tmp_path / "event.json"
    path.write_text(json.dumps(basket))
    result = subprocess.run(
        [node, str(RENDER), str(CARD_FILE), str(path)], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


async def test_the_card_shows_the_reason_and_offers_the_better_product(
    hass: HomeAssistant, ai: FakeAiTask, data: Any, tmp_path: Path
) -> None:
    ai.answer = model({MINCE: DOUBT})
    await built(hass)

    html = draw(tmp_path, message(hass))

    assert "The AI thinks this isn&#39;t what you need: It is a pie filling, not mince." in html
    assert "AI doubts it" in html  # the badge
    assert "Use this one instead: Fake Beef Mince 5% Fat 750g" in html
    assert re.search(
        r'data-action="use_better"[^>]*data-key="[^"]+"[^>]*data-food="7"'
        r'[^>]*data-product="fake-mince-750g"',
        html,
    )
    assert "✓ Confirm" in html  # settles the doubt too
    assert "✓ AI checked" in html  # the tomatoes: right
    assert "AI checked 2 lines, 1 to look at" in html
    assert "AI checking" not in html


async def test_the_card_says_when_the_check_runs(
    hass: HomeAssistant, ai: FakeAiTask, data: Any, tmp_path: Path
) -> None:
    ai.release = asyncio.Event()
    await press(hass)

    html = draw(tmp_path, message(hass))

    assert '<div class="dim small ai-note">AI checking…</div>' in html
    ai.release.set()
    await hass.async_block_till_done(wait_background_tasks=True)


@pytest.mark.parametrize("reason", [reason.value for reason in AiReason])
async def test_the_card_words_every_reason_the_check_can_be_unavailable(
    hass: HomeAssistant, ai: FakeAiTask, data: Any, tmp_path: Path, reason: str
) -> None:
    await built(hass)
    basket = {**message(hass), "ai": {"status": "unavailable", "reason": reason, "checked": 0, "doubts": 0}}

    html = draw(tmp_path, basket)

    text = re.search(r'ai-note">(AI check unavailable: [^<]+)<', html)
    assert text is not None, html
    assert not text.group(1).startswith("AI check unavailable: it could not")
    assert text.group(1).endswith("It doesn&#39;t hold up the basket.")


@pytest.mark.parametrize("extra_options", [{}])
async def test_the_card_shows_nothing_of_the_ai_when_it_is_off(
    hass: HomeAssistant, data: Any, tmp_path: Path
) -> None:
    await built(hass)

    html = draw(tmp_path, message(hass))

    assert "AI " not in html and "ai-note" not in html


async def test_text_from_the_model_and_the_shop_is_text_on_the_card_never_markup(
    hass: HomeAssistant, ai: FakeAiTask, data: Any, tmp_path: Path
) -> None:
    ai.answer = model({MINCE: DOUBT})
    await built(hass)
    basket = message(hass)
    line = by_food(basket)[MINCE]
    evil = '<img src=x onerror=alert(1)> "quoted" & </div><script>alert(2)</script>'
    line["ai"]["reason"] = evil
    line["ai"]["better"] = {"uid": 'x" onmouseover="alert(3)', "name": evil}

    html = draw(tmp_path, basket)

    assert "<script>" not in html and "<img" not in html
    assert "<img src=x onerror" not in html
    assert "&lt;img src=x onerror=alert(1)&gt;" in html
    assert "&lt;script&gt;alert(2)&lt;/script&gt;" in html
    assert 'data-product="x&quot; onmouseover=&quot;alert(3)"' in html
    assert 'onmouseover="alert(3)"' not in html


async def test_the_card_leaves_out_the_button_when_there_is_no_better_product(
    hass: HomeAssistant, ai: FakeAiTask, data: Any, tmp_path: Path
) -> None:
    ai.answer = model({MINCE: ("wrong", "No.", None)})
    await built(hass)

    html = draw(tmp_path, message(hass))

    assert "The AI thinks this isn&#39;t what you need: No." in html
    assert "Use this one instead" not in html


# -- the card's source ----------------------------------------------------------------------------


@pytest.mark.parametrize("reason", [reason.value for reason in AiReason])
def test_the_card_has_words_for_every_reason_the_check_can_be_unavailable_in_its_table(
    reason: str,
) -> None:
    source = CARD_FILE.read_text()
    table = re.search(r"const AI_REASONS = \{(.*?)\n  \};", source, flags=re.DOTALL)

    assert table is not None
    assert re.search(rf"\b{reason}:\s*\"[^\"]+\"", table.group(1)), reason


def test_the_card_uses_choose_product_for_the_suggestion_and_reads_the_fields_the_event_sends() -> None:
    source = CARD_FILE.read_text()

    assert '"choose_product", { food_id: foodId, product_uid: target.dataset.product }' in source
    for field in ("basket.ai", "line.ai", "ai.better", "ai.food_id", "ai.reason", "ai.checked"):
        assert field in source, field
    for name in ("status", "reason", "checked", "doubts", "verdict", "better", "food_id"):
        assert f'"{name}"' in __import__("inspect").getsource(websocket), name
    # The model's words only ever go through esc(): no raw innerHTML of them.
    assert "ai.reason" in source and "esc(" in source
