"""Read-only smoke tests against a real Immich server.

Excluded by default (see [tool.pytest.ini_options] addopts in pyproject.toml); run
explicitly with `pytest -m live` after setting IMMICH_LIVE_BASE_URL and
IMMICH_LIVE_API_KEY. See tests/live/conftest.py for why these use their own env vars
instead of the ones tests/conftest.py sets.
"""

import httpx
import pytest


@pytest.mark.live
@pytest.mark.asyncio
async def test_server_about_reachable(live_client: httpx.AsyncClient):
    response = await live_client.get("/api/server/about")
    response.raise_for_status()
    body = response.json()
    assert "version" in body


@pytest.mark.live
@pytest.mark.asyncio
async def test_users_me_reachable(live_client: httpx.AsyncClient):
    response = await live_client.get("/api/users/me")
    response.raise_for_status()
    body = response.json()
    assert "id" in body


@pytest.mark.live
@pytest.mark.asyncio
async def test_search_metadata_reachable(live_client: httpx.AsyncClient):
    response = await live_client.post("/api/search/metadata", json={"page": 1, "size": 1})
    response.raise_for_status()
    body = response.json()
    assert "assets" in body


@pytest.mark.live
@pytest.mark.asyncio
async def test_server_features_reachable(live_client: httpx.AsyncClient):
    response = await live_client.get("/api/server/features")
    response.raise_for_status()
    body = response.json()
    assert isinstance(body, dict)
    assert isinstance(body.get("trash"), bool)
