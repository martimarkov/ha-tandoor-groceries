"""The basket card (C2): served by the integration, and loaded on every dashboard once.

The card is plain JavaScript (frontend/groceries-basket-card.js). Here it is checked to be served,
to be registered with the frontend once per Home Assistant start rather than once per entry, and
to be valid JavaScript (with Node, where it is installed). The README's development Home
Assistant shows it working in a browser.
"""

from __future__ import annotations

import inspect
import re
import shutil
import subprocess
from http import HTTPStatus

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
from custom_components.tandoor_groceries.basket.delivery import LOW_BASKET
from custom_components.tandoor_groceries.basket.runner import Status
from custom_components.tandoor_groceries.const import CARD_URL, DOMAIN

from .test_basket import reload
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
