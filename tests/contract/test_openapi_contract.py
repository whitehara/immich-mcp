"""Validates every tool's HTTP call against the vendored Immich v3.1.0 OpenAPI spec.

See .claude/phases/decisions.md (D6/D7/D16/D17) and .claude/phases/phase3b.md for the
design this implements. In short: register every tool against a recording fake of
ImmichClient, invoke each one (see tool_invocations.py), and check that every
(method, path, query params, body keys) tuple it produced is documented in the spec —
except any drifts tracked in KNOWN_DRIFT, which flip from "test failure" to "must have
actually occurred, or the ledger itself has gone stale" (KNOWN_DRIFT is currently empty —
phase 4 fixed the three drifts it used to hold).

This only checks that keys/paths/methods are documented — not types, enums, or
required-ness (see D6's stated limitation).
"""

import json
from pathlib import Path

import pytest
from mcp.server.fastmcp import FastMCP

import immich_mcp.tools.duplicates as dup_mod
from immich_mcp.tools import register_all

from .tool_invocations import HTTP, NO_HTTP, TOOL_INVOCATIONS

SPEC_PATH = Path(__file__).parent / "immich-openapi-v3.1.0.json"
SPEC = json.loads(SPEC_PATH.read_text())
BASE_PATH = SPEC["servers"][0]["url"]

# Ledger of accepted Immich v3.1.0 contract drifts this repo hasn't fixed yet. Empty as
# of phase 4 (D19) — the three entries it used to hold (GET /albums's shared query param,
# GET /albums/{id}'s withoutAssets, PUT /tags/{id}'s name body key) were fixed in that
# phase. (method, spec_path, kind, key) — spec_path is the *spec's* path key (no /api
# prefix, template braces as written in the spec).
KNOWN_DRIFT: set[tuple[str, str, str, str]] = set()


def test_spec_uses_expected_base_path():
    # Pinned by decisions.md D6/D16: the normalization below assumes servers[0].url
    # is exactly "/api". If Immich ever changes this, every path match downstream
    # would silently break in a confusing way — fail loudly here instead.
    assert BASE_PATH == "/api"


def _resolve_ref(ref: str) -> dict:
    assert ref.startswith("#/"), f"unsupported $ref target: {ref!r}"
    node = SPEC
    for part in ref[2:].split("/"):
        node = node[part]
    return node


def _resolve_schema(schema: dict) -> dict:
    """Flatten $ref / allOf into a single {"properties": {...}} dict."""
    if "$ref" in schema:
        return _resolve_schema(_resolve_ref(schema["$ref"]))
    if "allOf" in schema:
        properties: dict = {}
        for sub in schema["allOf"]:
            properties.update(_resolve_schema(sub).get("properties", {}))
        return {"properties": properties}
    return schema


def _match_spec_path(normalized_path: str) -> str:
    """Match a normalized (no /api prefix) recorded path against SPEC["paths"].

    Literal matches win outright. Otherwise, among path templates with the same
    segment count and matching literal segments, the one with the fewest {var}
    placeholders wins (see phase3b.md: several Immich literal paths, e.g.
    /assets/statistics, would otherwise be swallowed by a same-length template like
    /assets/{id}). A tie between templates with the same minimal var count is a
    hard failure — matching would be ambiguous.
    """
    if normalized_path in SPEC["paths"]:
        return normalized_path

    segments = normalized_path.split("/")
    matches: list[tuple[int, str]] = []
    for candidate in SPEC["paths"]:
        cand_segments = candidate.split("/")
        if len(cand_segments) != len(segments):
            continue
        var_count = 0
        ok = True
        for cseg, seg in zip(cand_segments, segments, strict=True):
            if cseg.startswith("{") and cseg.endswith("}"):
                var_count += 1
                continue
            if cseg != seg:
                ok = False
                break
        if ok:
            matches.append((var_count, candidate))

    if not matches:
        pytest.fail(f"no path in the spec matches {normalized_path!r}")
    matches.sort(key=lambda m: m[0])
    best_var_count = matches[0][0]
    tied = [path for var_count, path in matches if var_count == best_var_count]
    if len(tied) > 1:
        pytest.fail(f"{normalized_path!r} matches multiple spec path templates ambiguously: {tied}")
    return tied[0]


def _check_call(call, drift_hits: set[tuple[str, str, str, str]]) -> None:
    assert call.path.startswith(BASE_PATH), (
        f"{call.method} {call.path}: recorded path does not start with the expected "
        f"base path {BASE_PATH!r} (servers[0].url in the spec)"
    )
    normalized = call.path[len(BASE_PATH):]
    spec_path = _match_spec_path(normalized)

    path_ops = SPEC["paths"][spec_path]
    method_lower = call.method.lower()
    if method_lower not in path_ops:
        pytest.fail(f"{call.method} {call.path}: spec has {spec_path} but no {call.method} operation")
    op = path_ops[method_lower]

    if call.params:
        allowed = {p["name"] for p in op.get("parameters", []) if p.get("in") == "query"}
        for key in call.params:
            if key in allowed:
                continue
            drift_key = (call.method, spec_path, "query_param", key)
            if drift_key in KNOWN_DRIFT:
                drift_hits.add(drift_key)
            else:
                pytest.fail(
                    f"{call.method} {call.path}: query param {key!r} is not documented on {spec_path} "
                    f"(documented: {sorted(allowed)})"
                )

    if call.json is not None:
        content = op.get("requestBody", {}).get("content", {}).get("application/json")
        if content is None:
            pytest.fail(f"{call.method} {call.path}: sent a JSON body but the spec has no application/json requestBody")
        allowed = set(_resolve_schema(content["schema"]).get("properties", {}).keys())
        for key in call.json:
            if key in allowed:
                continue
            drift_key = (call.method, spec_path, "body_key", key)
            if drift_key in KNOWN_DRIFT:
                drift_hits.add(drift_key)
            else:
                pytest.fail(
                    f"{call.method} {call.path}: body key {key!r} is not documented on {spec_path} "
                    f"(documented: {sorted(allowed)})"
                )

    if call.files is not None or call.data is not None:
        content = op.get("requestBody", {}).get("content", {}).get("multipart/form-data")
        if content is None:
            pytest.fail(
                f"{call.method} {call.path}: sent a multipart body but the spec has no "
                "multipart/form-data requestBody"
            )
        allowed = set(_resolve_schema(content["schema"]).get("properties", {}).keys())
        combined = set((call.files or {}).keys()) | set((call.data or {}).keys())
        for key in combined:
            if key not in allowed:
                pytest.fail(
                    f"{call.method} {call.path}: multipart field {key!r} is not documented on {spec_path} "
                    f"(documented: {sorted(allowed)})"
                )


def test_tool_invocations_cover_every_registered_tool():
    mcp = FastMCP("contract-test")
    register_all(mcp)
    registered = {tool.name for tool in mcp._tool_manager.list_tools()}
    assert set(TOOL_INVOCATIONS.keys()) == registered


@pytest.mark.asyncio
async def test_all_calls_match_spec(recording_client, tmp_path):
    mcp = FastMCP("contract-test")
    register_all(mcp)

    def call_fn(tool_name: str):
        tool = mcp._tool_manager.get_tool(tool_name)
        assert tool is not None, f"tool {tool_name!r} is not registered"
        return tool.fn

    drift_hits: set[tuple[str, str, str, str]] = set()

    def _validate_new_calls(before: int) -> None:
        for call in recording_client.calls[before:]:
            _check_call(call, drift_hits)

    # --- INTERNAL: duplicates.py's background-fetch coroutines. Not tools — never
    # reachable synchronously through a tool call (duplicates_list only schedules
    # them via asyncio.create_task and returns immediately). _fetch_into_cache
    # already awaits _fetch_album_index internally, so one call here exercises both.
    before = len(recording_client.calls)
    await dup_mod._fetch_into_cache()
    internal_calls = recording_client.calls[before:]
    assert internal_calls, "duplicates._fetch_into_cache / _fetch_album_index recorded no HTTP calls at all"
    internal_paths = {c.path for c in internal_calls}
    assert any(p == "/api/duplicates" for p in internal_paths), (
        "duplicates._fetch_into_cache did not call GET /api/duplicates"
    )
    assert any(p == "/api/albums" for p in internal_paths), "duplicates._fetch_album_index did not call GET /api/albums"
    assert any(p == "/api/search/metadata" for p in internal_paths), (
        "duplicates._fetch_album_index did not call POST /api/search/metadata"
    )
    _validate_new_calls(before)

    # --- NO_HTTP: must record exactly zero new calls. immich_duplicates_list relies
    # on the cache populated by the INTERNAL step just above (with no cache it would
    # schedule a background task instead of calling anything synchronously, which
    # isn't a deterministic "zero calls" check).
    for tool_name, kwargs in NO_HTTP.items():
        before = len(recording_client.calls)
        await call_fn(tool_name)(**kwargs)
        after = len(recording_client.calls)
        assert after == before, f"{tool_name} was expected to make no HTTP calls but made {after - before}"

    # --- HTTP: must record at least one new call, and every new call must match spec.
    for tool_name, kwargs_or_factory in HTTP.items():
        kwargs = kwargs_or_factory(tmp_path) if callable(kwargs_or_factory) else kwargs_or_factory
        before = len(recording_client.calls)
        await call_fn(tool_name)(**kwargs)
        after = len(recording_client.calls)
        assert after > before, f"{tool_name} was expected to make at least one HTTP call but made none"
        _validate_new_calls(before)

    # --- KNOWN_DRIFT ledger integrity: every declared drift must have actually
    # fired above, or the entry is stale (already fixed, or the spec changed under
    # it) and must be removed rather than left to silently stop testing anything.
    stale = KNOWN_DRIFT - drift_hits
    assert not stale, f"KNOWN_DRIFT entries never triggered this run (stale, remove them): {stale}"
