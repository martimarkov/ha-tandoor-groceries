"""The basket card (C2): served by the integration, and loaded on every dashboard once.

The card is plain JavaScript (frontend/groceries-basket-card.js). Here it is checked to be served,
to be registered with the frontend once per Home Assistant start rather than once per entry, and
to be valid JavaScript (with Node, where it is installed). The README's development Home
Assistant shows it working in a browser.
"""

from __future__ import annotations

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
