"""Shared fixtures for the OpenAPI contract test suite.

recording_client stands in for ImmichClient: every call is recorded (method, path,
params, json, files, data) and answered with a response drawn from a small,
deterministic dispatch table (see D16 in .claude/phases/decisions.md). The three
explicit routes exist because ignoring them would silently break a downstream call
this suite depends on:
  - GET /api/albums must return a non-empty list, or _fetch_album_index never issues
    its follow-up POST /api/search/metadata calls (and that path goes untested).
  - POST /api/search/metadata must return nextPage=None, or _fetch_album_chunk_pages
    loops forever re-requesting the next page.
  - GET /api/duplicates must return a group with >=2 assets, so duplicates_list's
    per-group analysis path actually runs.
Everything else falls back to an empty collection ([] for GET, {} otherwise) — never
None, so callers that access `.get(...)` on the result don't need extra guarding.

D22 (phase 5) adds four more explicit routes: the generic {} fallback is a dict shape
that four endpoints don't actually return (Immich returns arrays or a differently-keyed
dict for these), so a tool's post-processing of the fallback would silently no-op
instead of exercising the real path:
  - POST /api/duplicates/resolve and PUT|DELETE /api/tags/{id}/assets all return
    BulkIdResponseDto[] (a list of {id, success}), not {}.
  - PUT /api/tags/assets returns TagBulkAssetsResponseDto ({"count": n}), not {}.
  - GET /api/albums/statistics returns {"owned", "shared", "notShared"} and must be
    matched *before* the GET /api/albums/ prefix rule below, or it gets the album-shaped
    fallback instead.

D24/D25 (phase 7b) add one more: GET /api/server/features must return {"trash": True}
(not the generic GET fallback of []) — duplicates_resolve's dry_run=False contract
invocation calls this endpoint to decide whether to proceed, and a non-dict/non-bool
result is treated as "unknown" (doesn't block) rather than "disabled" (blocks), so the
fallback wouldn't actually break the resolve HTTP-call assertion either way. It's given
explicitly regardless, so the contract exercises the True branch deterministically
rather than leaving it to fall through the generic GET default.
"""

from dataclasses import dataclass, field
from typing import Any

import pytest

import immich_mcp.tools.duplicates as dup_mod


@dataclass
class RecordedCall:
    method: str
    path: str
    params: dict | None = None
    json: dict | None = None
    files: dict | None = None
    data: dict | None = None


@dataclass
class RecordingClient:
    calls: list[RecordedCall] = field(default_factory=list)

    def _record_and_respond(self, method: str, path: str, **kwargs: Any) -> Any:
        self.calls.append(
            RecordedCall(
                method=method,
                path=path,
                params=kwargs.get("params"),
                json=kwargs.get("json"),
                files=kwargs.get("files"),
                data=kwargs.get("data"),
            )
        )
        return self._response_for(method, path)

    def _response_for(self, method: str, path: str) -> Any:
        if method == "GET" and path == "/api/albums":
            return [{"id": "album-11111111-1111-1111-1111-111111111111"}]
        if method == "POST" and path == "/api/search/metadata":
            return {
                "assets": {
                    "items": [{"id": "asset-11111111-1111-1111-1111-111111111111"}],
                    "nextPage": None,
                }
            }
        if method == "GET" and path == "/api/duplicates":
            return [
                {
                    "duplicateId": "dup-11111111-1111-1111-1111-111111111111",
                    "assets": [
                        {"id": "asset-11111111-1111-1111-1111-111111111111"},
                        {"id": "asset-22222222-2222-2222-2222-222222222222"},
                    ],
                }
            ]
        if method == "POST" and path == "/api/duplicates/resolve":
            return [{"id": "dup-11111111-1111-1111-1111-111111111111", "success": True}]
        if method in ("PUT", "DELETE") and path.startswith("/api/tags/") and path.endswith("/assets"):
            return [{"id": "asset-11111111-1111-1111-1111-111111111111", "success": True}]
        if method == "PUT" and path == "/api/tags/assets":
            return {"count": 1}
        if method == "GET" and path == "/api/albums/statistics":
            return {"owned": 1, "shared": 0, "notShared": 1}
        if method == "GET" and path == "/api/server/features":
            return {"trash": True}
        if method == "GET" and path.startswith("/api/albums/"):
            # albums.py's _add_album_web_url() calls album.get("assets", []) on
            # whatever GET /api/albums/{id} returns; the general GET fallback below
            # ([]) has no .get() and raises AttributeError. Every other single-object
            # GET tool (assets_get, people_get, tags_get, shared_links_get, ...)
            # returns its response as-is with no post-processing, so [] is safe there.
            return {"id": "album-11111111-1111-1111-1111-111111111111", "assets": []}
        if method == "GET":
            return []
        return {}

    async def get(self, path: str, **kwargs: Any) -> Any:
        return self._record_and_respond("GET", path, **kwargs)

    async def post(self, path: str, **kwargs: Any) -> Any:
        return self._record_and_respond("POST", path, **kwargs)

    async def put(self, path: str, **kwargs: Any) -> Any:
        return self._record_and_respond("PUT", path, **kwargs)

    async def patch(self, path: str, **kwargs: Any) -> Any:
        return self._record_and_respond("PATCH", path, **kwargs)

    async def delete(self, path: str, **kwargs: Any) -> Any:
        return self._record_and_respond("DELETE", path, **kwargs)


@pytest.fixture
def recording_client(monkeypatch):
    client = RecordingClient()
    import immich_mcp.client as client_module

    monkeypatch.setattr(client_module, "_client", client)
    return client


@pytest.fixture(autouse=True)
def _reset_duplicates_module_state():
    """Reset duplicates.py's module-level cache/index globals between tests.

    tests/tools/test_duplicates.py has its own autouse reset, but it only applies
    within that file. This suite calls the same background-fetch internals
    directly (as the INTERNAL category), so it needs its own reset — otherwise a
    stale _album_index_complete=True from a prior test makes _fetch_album_index
    return early without recording anything, which the empty-invocation assertion
    would then wrongly treat as this test's failure rather than leftover state.
    """
    dup_mod._cache = None
    dup_mod._cache_fetch_time = 0.0
    dup_mod._prefetch_task = None
    dup_mod._album_asset_ids = None
    dup_mod._album_index_complete = False
    yield
    dup_mod._cache = None
    dup_mod._cache_fetch_time = 0.0
    dup_mod._prefetch_task = None
    dup_mod._album_asset_ids = None
    dup_mod._album_index_complete = False
