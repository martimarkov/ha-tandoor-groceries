"""Fixtures for the Tandoor Groceries tests."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

import pytest
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from custom_components.tandoor_groceries.tandoor.api import TandoorClient

from .helpers import BASE_URL, TOKEN


@pytest.fixture
async def client(aioclient_mock: AiohttpClientMocker) -> AsyncIterator[TandoorClient]:
    """A TandoorClient whose HTTP goes to ``aioclient_mock``."""
    session = aioclient_mock.create_session(asyncio.get_running_loop())
    try:
        yield TandoorClient(session, BASE_URL + "/", TOKEN)
    finally:
        await session.close()
