"""Fixtures for the Tandoor Groceries tests."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

import pytest
from homeassistant.const import CONF_API_TOKEN, CONF_URL
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from custom_components.tandoor_groceries.const import (
    CONF_USER_ID,
    CONF_USERNAME,
    DOMAIN,
)
from custom_components.tandoor_groceries.tandoor.api import TandoorClient

from .fake_tandoor import FakeTandoor
from .helpers import BASE_URL, TOKEN

# alex, as in tests/fixtures/user_space_all_personal.json
USER_ID = 1
UNIQUE_ID = f"tandoor.test-{USER_ID}"


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Let Home Assistant load custom_components/tandoor_groceries in every test."""


@pytest.fixture
async def client(aioclient_mock: AiohttpClientMocker) -> AsyncIterator[TandoorClient]:
    """A TandoorClient whose HTTP goes to ``aioclient_mock``."""
    session = aioclient_mock.create_session(asyncio.get_running_loop())
    try:
        yield TandoorClient(session, BASE_URL + "/", TOKEN)
    finally:
        await session.close()


@pytest.fixture
def tandoor(aioclient_mock: AiohttpClientMocker) -> FakeTandoor:
    """A fake Tandoor at BASE_URL that Home Assistant's own HTTP session reaches."""
    fake = FakeTandoor()
    fake.register(aioclient_mock)
    return fake


@pytest.fixture
def config_entry() -> MockConfigEntry:
    """A config entry for alex at the fake Tandoor (not added to Home Assistant yet)."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="alex (Home)",
        unique_id=UNIQUE_ID,
        data={
            CONF_URL: BASE_URL,
            CONF_API_TOKEN: TOKEN,
            CONF_USER_ID: USER_ID,
            CONF_USERNAME: "alex",
        },
    )
