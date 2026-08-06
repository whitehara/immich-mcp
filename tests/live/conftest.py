"""Fixtures for live smoke tests that hit a real Immich server.

Deliberately does NOT reuse immich_mcp.config.get_settings() / client.get_client():
tests/conftest.py sets IMMICH_BASE_URL/IMMICH_API_KEY to dummy placeholder values at
module import time (before pytest even starts collecting), and get_settings() is
lru_cache'd — so by the time these tests run, those env vars can no longer be read
meaningfully. Live tests use their own IMMICH_LIVE_BASE_URL/IMMICH_LIVE_API_KEY and
build a plain httpx.AsyncClient directly (see D18 in .claude/phases/decisions.md).
"""

import os
from collections.abc import AsyncIterator

import httpx
import pytest
import pytest_asyncio


@pytest.fixture(autouse=True)
def _skip_without_live_credentials():
    if not os.environ.get("IMMICH_LIVE_BASE_URL") or not os.environ.get("IMMICH_LIVE_API_KEY"):
        pytest.skip("IMMICH_LIVE_BASE_URL / IMMICH_LIVE_API_KEY not set; skipping live smoke tests")


@pytest_asyncio.fixture
async def live_client() -> AsyncIterator[httpx.AsyncClient]:
    base_url = os.environ["IMMICH_LIVE_BASE_URL"].rstrip("/")
    api_key = os.environ["IMMICH_LIVE_API_KEY"]
    async with httpx.AsyncClient(
        base_url=base_url,
        headers={"x-api-key": api_key, "Accept": "application/json"},
        timeout=30.0,
    ) as client:
        yield client
