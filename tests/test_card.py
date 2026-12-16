"""The basket card (C2): served by the integration, and loaded on every dashboard once.

The card is plain JavaScript (frontend/groceries-basket-card.js). Here it is checked to be served,
to be registered with the frontend once per Home Assistant start rather than once per entry, and
to be valid JavaScript (with Node, where it is installed). The README's development Home
Assistant shows it working in a browser.
"""

from __future__ import annotations

import inspect
import json
import re
import shutil
import subprocess
from http import HTTPStatus
from pathlib import Path

import pytest
from homeassistant.components.frontend import DATA_EXTRA_MODULE_URL
from homeassistant.core import HomeAssistant
from homeassistant.loader import async_get_integration
from homeassistant.setup import async_setup_component
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.typing import ClientSessionGenerator

from custom_components.tandoor_groceries import CARD_FILE
from custom_components.tandoor_groceries import websocket
from custom_components.tandoor_groceries.basket import runner
from custom_components.tandoor_groceries.basket.builder import (
    CONFIRM_FLAGS,
    LEFT_OUT_REASONS,
    REVIEW_FLAGS,
)
from custom_components.tandoor_groceries.basket.delivery import LOW_BASKET
from custom_components.tandoor_groceries.basket.matching import Flag
from custom_components.tandoor_groceries.basket.runner import Status
from custom_components.tandoor_groceries.basket.similarity import DOUBT_REASONS
from custom_components.tandoor_groceries.const import CARD_URL, DOMAIN

from .test_basket import press, reload, the_entry
from .test_basket_review import (
    data,  # noqa: F401  (a fixture)
    gateway,  # noqa: F401  (a fixture)
    mince_pies,  # noqa: F401  (a fixture)
    two_minces,  # noqa: F401  (a fixture)
    water,  # noqa: F401  (a fixture)
)
from .test_groceries import set_up


async def versioned_url(hass: HomeAssistant) -> str:
    """The card's URL as dashboards load it: with the integration's version."""
    integration = await async_get_integration(hass, DOMAIN)
    return f"{CARD_URL}?v={integration.version}"


@pytest.mark.usefixtures("tandoor")
async def test_the_card_is_served(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    hass_client_no_auth: ClientSessionGenerator,
    config_entry: MockConfigEntry,
) -> None:
    await set_up(hass, config_entry)
    url = await versioned_url(hass)

    response = await (await hass_client()).get(url)

    assert response.status == HTTPStatus.OK
    assert response.content_type in ("application/javascript", "text/javascript")
    assert await response.text() == CARD_FILE.read_text()
    # Cached by the browser: the version in the URL changes with each release.
    assert "max-age" in response.headers["Cache-Control"]
    # A dashboard loads it as a script, without Home Assistant's token.
    assert (await (await hass_client_no_auth()).get(url)).status == HTTPStatus.OK


@pytest.mark.usefixtures("tandoor")
async def test_the_card_is_loaded_on_every_dashboard_once(
    hass: HomeAssistant, frontend: list[tuple[str, str]], config_entry: MockConfigEntry
) -> None:
    await set_up(hass, config_entry)
    # Another entry, and a reload: entries come and go, the card is registered once.
    second = MockConfigEntry(
        domain=DOMAIN, title="alex (again)", unique_id="tandoor.test-1-again",
        data=dict(config_entry.data),
    )
    await set_up(hass, second)
    await reload(hass)
    url = await versioned_url(hass)

    assert frontend == [("added", url)]
    assert url in hass.data[DATA_EXTRA_MODULE_URL].urls
    assert str((await async_get_integration(hass, DOMAIN)).version) in url


async def test_the_card_is_served_without_an_entry(
    hass: HomeAssistant, hass_client: ClientSessionGenerator, frontend: list[tuple[str, str]]
) -> None:
    assert await async_setup_component(hass, DOMAIN, {})

    response = await (await hass_client()).get(CARD_URL)

    assert response.status == HTTPStatus.OK
    assert frontend == [("added", await versioned_url(hass))]


def test_the_card_is_valid_javascript() -> None:
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is not installed")

    result = subprocess.run(
        [node, "--check", str(CARD_FILE)], capture_output=True, text=True, check=False
    )

    assert result.returncode == 0, result.stderr


# -- what the card says about approving (C3c) ----------------------------------------------------
#
# The card is plain JavaScript with no test harness, so these read its source: a status or a
# refusal that Home Assistant can send must not fall through to nothing. The dev Home Assistant
# run (README, "The basket card") shows each state in a browser.

APPROVE_REASONS = (
    runner.BUILD_RUNNING,
    runner.AI_CHECKING,
    runner.NO_BASKET,
    runner.BASKET_CLOSED,
    runner.APPROVAL_RUNNING,
    runner.BASKET_OUTDATED,
    runner.NO_APPROVERS,
    runner.NEEDS_A_LOOK,
    runner.ALREADY_APPROVED,
    runner.NOT_READY,
    runner.EMPTY_BASKET,
    runner.SLOT_PRICE_UNKNOWN,
    runner.OVER_LIMIT,
    runner.NOT_AN_APPROVER,
)


def test_the_card_reads_the_event_version_the_websocket_sends() -> None:
    match = re.search(r"const VERSION = (\d+);", CARD_FILE.read_text())

    assert match is not None
    assert int(match.group(1)) == websocket.MESSAGE_VERSION


@pytest.mark.parametrize("key", APPROVE_REASONS)
def test_every_reason_approve_can_be_refused_has_a_text_on_the_card(key: str) -> None:
    source = CARD_FILE.read_text()

    # In the card's table of reasons, or worded in code (over the limit, needs a look, not ready).
    assert re.search(rf"\b{key}\b", source), key


@pytest.mark.parametrize(
    "status",
    [
        Status.APPROVED,
        Status.FILLING,
        Status.DRY_RUN_DONE,
        Status.NEEDS_REAPPROVAL,
        Status.BLOCKED,
        Status.CANCELLED,
        Status.EXPIRED,
        Status.FAILED,
    ],
)
def test_every_state_after_approving_has_a_panel_and_a_header_chip(status: Status) -> None:
    source = CARD_FILE.read_text()

    assert f'case "{status.value}"' in source  # the panel
    assert re.search(rf"\b{status.value}: \[", source)  # the chip beside the total


def test_the_card_approves_and_cancels_through_the_actions_and_asks_first() -> None:
    source = CARD_FILE.read_text()

    assert '"approve_basket", { fingerprint: asking.fingerprint }' in source  # as looked at
    assert '"cancel_basket"' in source
    assert "Yes, approve" in source
    assert "Approve comes with the next version" not in source


# -- what the card says about the delivery charge (0.3.1) ------------------------------------------

DELIVERY_FIELDS = ("delivery", "delivery_listed", "delivery_note", "delivery_threshold")


@pytest.mark.parametrize("field", DELIVERY_FIELDS)
def test_the_card_reads_the_delivery_fields_the_event_sends(field: str) -> None:
    source = CARD_FILE.read_text()

    assert f"basket.{field}" in source
    assert f'"{field}"' in inspect.getsource(websocket)


def test_the_card_says_when_a_small_basket_pays_the_low_basket_charge() -> None:
    source = CARD_FILE.read_text()

    # The note's key is the one the event sends, and the words use the event's numbers: no
    # pound amount is written into the card.
    assert f'basket.delivery_note !== "{LOW_BASKET}"' in source
    assert "delivery (under ${threshold}; " in source
    assert "${this._money(basket.delivery_listed)} from ${threshold})" in source
    assert "this._deliveryNote(basket)" in source  # in the header's spend line, and when asking
    code = re.sub(r"/\*.*?\*/", "", source, flags=re.DOTALL)  # the comments give an example
    assert not re.search(r"£\s*\d", code)


# -- what the card says about skipped foods, unlikely matches and shared products (0.3.3) -----------

RENDER = Path(__file__).parent / "card_render.js"


def test_the_card_has_a_badge_for_every_flag_a_line_can_have() -> None:
    source = CARD_FILE.read_text()
    flags = re.search(r"const FLAGS = \{(.*?)\n  \};", source, flags=re.DOTALL)

    assert flags is not None
    for flag in Flag:
        assert re.search(rf"\b{flag.value}: \[", flags.group(1)), flag


def test_the_card_offers_confirm_for_exactly_the_flags_confirming_settles() -> None:
    source = CARD_FILE.read_text()
    confirmable = re.search(r"const CONFIRMABLE = \[(.*?)\];", source, flags=re.DOTALL)

    assert confirmable is not None
    assert set(re.findall(r'"(\w+)"', confirmable.group(1))) == {f.value for f in CONFIRM_FLAGS}
    assert {Flag.UNLIKELY_MATCH, Flag.SHARED_PRODUCT, Flag.AI_DOUBT} <= REVIEW_FLAGS & CONFIRM_FLAGS


@pytest.mark.parametrize("reason", DOUBT_REASONS)
def test_the_card_has_words_for_every_reason_a_product_can_be_doubted(reason: str) -> None:
    source = CARD_FILE.read_text()
    doubts = re.search(r"const DOUBTS = \{(.*?)\n  \};", source, flags=re.DOTALL)

    assert doubts is not None
    assert re.search(rf"\b{reason}:\s*\"[^\"]+\"", doubts.group(1)), reason


@pytest.mark.parametrize("reason", LEFT_OUT_REASONS)
def test_the_card_has_words_for_every_reason_a_food_is_left_out(reason: str) -> None:
    source = CARD_FILE.read_text()
    left_out = re.search(r"const LEFT_OUT = \{(.*?)\n  \};", source, flags=re.DOTALL)

    assert left_out is not None
    assert re.search(rf"\b{reason}:\s*\"[^\"]+\"", left_out.group(1)), reason


@pytest.mark.parametrize(
    "field", ["basket.skipped", "line.doubts", "line.shared_foods", "counts.skipped"]
)
def test_the_card_reads_the_new_fields_the_event_sends(field: str) -> None:
    source = CARD_FILE.read_text()
    name = field.split(".")[1]

    assert field in source
    assert f'"{name}"' in inspect.getsource(websocket)


def rendered(tmp_path: Path, entry_event: dict) -> str:
    """The card's body for this event, drawn by the card's own code in Node."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is not installed")
    event = tmp_path / "event.json"
    event.write_text(json.dumps(entry_event))
    result = subprocess.run(
        [node, str(RENDER), str(CARD_FILE), str(event)],
        capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


@pytest.mark.usefixtures("water", "mince_pies", "data")
async def test_the_card_words_a_doubt_and_lists_the_skipped_foods(
    hass: HomeAssistant, tmp_path: Path
) -> None:
    await press(hass)

    html = rendered(tmp_path, websocket.basket_message(the_entry(hass)))

    assert (
        "This product may not be what you need: it looks like a ready meal or a prepared dish."
    ) in html
    assert "Unlikely match" in html
    assert "✓ Confirm" in html  # the line can be confirmed
    # The skipped foods, each with its pattern, in a section of their own at the bottom.
    assert '<div class="section-title">Skipped <span class="dim small">2</span></div>' in html
    skipped = html.split('<div class="section-title">Skipped')[1]
    assert re.findall(r"On your skip list \(([^)]+)\)", skipped) == [
        "reserved *water", "water for *",
    ]
    assert "Water for the Rice" in skipped and "Reserved Potato Water" in skipped
    assert "Coconut Water" not in skipped  # that one was searched for, and not found
    assert "Water for the Rice" not in html.split('<div class="section-title">Skipped')[0]
    # The header counts them apart from the rest that was left out.
    assert "2 skipped" in html


@pytest.mark.usefixtures("two_minces", "data")
async def test_the_card_says_which_foods_share_a_product(
    hass: HomeAssistant, tmp_path: Path
) -> None:
    await press(hass)

    html = rendered(tmp_path, websocket.basket_message(the_entry(hass)))

    assert "beef mince and beef mince both use this product." in html
    assert "Shared product" in html
    assert "Skipped" not in html.replace("skipped", "")  # nothing skipped: no such section
