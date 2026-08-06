"""Call table driving the OpenAPI contract test: how to invoke each registered tool.

Three categories (see D17 in .claude/phases/decisions.md):

- NO_HTTP: tools that never call the ImmichClient directly. Invoking them must
  record zero HTTP calls.
- INTERNAL: not tools — the two duplicates.py background-fetch coroutines that DO
  issue HTTP but aren't reachable synchronously through any tool call (duplicates_list
  only ever schedules them via asyncio.create_task and returns immediately). Listed
  here as names for coverage bookkeeping only; test_openapi_contract.py invokes them
  directly rather than through this table (see its test_internal_background_fetches_
  match_spec).
- HTTP: everything else. Each value is either a plain kwargs dict, or (for
  immich_assets_upload, which needs a real file on disk) a one-argument callable
  that takes a pytest tmp_path and returns the kwargs dict.

TOOL_INVOCATIONS is NO_HTTP | HTTP; its key set must equal the full set of
registered tool names (asserted in test_tool_invocations_cover_every_registered_tool).
"""

from collections.abc import Callable
from pathlib import Path

# Destructive tools default dry_run=True and would issue no HTTP call at all if left
# at that default — every entry below for one of these four sets dry_run=False so the
# real request path is exercised.
_DESTRUCTIVE_DRY_RUN_TOOLS = (
    "immich_assets_delete",
    "immich_assets_bulk_update",
    "immich_duplicates_delete",
    "immich_duplicates_dismiss",
    "immich_duplicates_resolve",
    "immich_tags_assets_remove",
)


def _upload_kwargs(tmp_path: Path) -> dict:
    dummy = tmp_path / "photo.jpg"
    dummy.write_bytes(b"\xff\xd8\xff\xe0fake-jpeg-bytes")
    return {"source": str(dummy)}


NO_HTTP: dict[str, dict] = {
    "immich_assets_view": {"asset_id": "asset-11111111-1111-1111-1111-111111111111"},
    # Only NO_HTTP once the duplicate cache is already populated (see the INTERNAL
    # step in test_openapi_contract.py, which must run first in the same test): with
    # an empty cache duplicates_list schedules a background asyncio.Task and returns
    # immediately, which is not a deterministic "zero calls" invocation.
    "immich_duplicates_list": {},
}

HTTP: dict[str, dict | Callable[[Path], dict]] = {
    "immich_ping": {},
    "immich_capabilities": {},
    "immich_user_me": {},
    "immich_assets_list": {},
    "immich_assets_get": {"asset_id": "asset-11111111-1111-1111-1111-111111111111"},
    "immich_assets_upload": _upload_kwargs,
    "immich_assets_update": {"asset_id": "asset-11111111-1111-1111-1111-111111111111", "is_favorite": True},
    "immich_assets_bulk_update": {
        "asset_ids": ["asset-11111111-1111-1111-1111-111111111111"],
        "is_favorite": True,
        "dry_run": False,
    },
    "immich_assets_delete": {
        "asset_ids": ["asset-11111111-1111-1111-1111-111111111111"],
        "dry_run": False,
    },
    "immich_assets_statistics": {},
    "immich_search_metadata": {"query": "beach"},
    "immich_search_smart": {"query": "sunset at the beach"},
    "immich_search_explore": {},
    # Exercise all three albums_list filters so each is validated against the spec.
    "immich_albums_list": {"is_shared": True, "is_owned": True, "name": "Trip"},
    "immich_albums_get": {"album_id": "album-11111111-1111-1111-1111-111111111111"},
    "immich_albums_create": {"album_name": "Contract Test Album"},
    "immich_albums_update": {"album_id": "album-11111111-1111-1111-1111-111111111111", "album_name": "Renamed"},
    "immich_albums_delete": {"album_id": "album-11111111-1111-1111-1111-111111111111"},
    "immich_albums_add_assets": {
        "album_id": "album-11111111-1111-1111-1111-111111111111",
        "asset_ids": ["asset-11111111-1111-1111-1111-111111111111"],
    },
    "immich_albums_remove_assets": {
        "album_id": "album-11111111-1111-1111-1111-111111111111",
        "asset_ids": ["asset-11111111-1111-1111-1111-111111111111"],
    },
    "immich_albums_statistics": {},
    "immich_people_list": {},
    "immich_people_get": {"person_id": "person-11111111-1111-1111-1111-111111111111"},
    "immich_people_update": {"person_id": "person-11111111-1111-1111-1111-111111111111", "name": "New Name"},
    "immich_people_merge": {
        "target_person_id": "person-11111111-1111-1111-1111-111111111111",
        "source_person_id": "person-22222222-2222-2222-2222-222222222222",
    },
    "immich_people_statistics": {"person_id": "person-11111111-1111-1111-1111-111111111111"},
    "immich_people_assets": {"person_id": "person-11111111-1111-1111-1111-111111111111"},
    "immich_tags_list": {},
    "immich_tags_get": {"tag_id": "tag-11111111-1111-1111-1111-111111111111"},
    "immich_tags_create": {"name": "Travel/Japan"},
    "immich_tags_update": {
        "tag_id": "tag-11111111-1111-1111-1111-111111111111",
        "color": "#ff0000",
    },
    "immich_tags_assets_add": {
        "tag_id": "tag-11111111-1111-1111-1111-111111111111",
        "asset_ids": ["asset-11111111-1111-1111-1111-111111111111"],
    },
    "immich_tags_assets_remove": {
        "tag_id": "tag-11111111-1111-1111-1111-111111111111",
        "asset_ids": ["asset-11111111-1111-1111-1111-111111111111"],
        "dry_run": False,
    },
    "immich_tags_bulk_assign": {
        "asset_ids": ["asset-11111111-1111-1111-1111-111111111111"],
        "tag_ids": ["tag-11111111-1111-1111-1111-111111111111"],
    },
    "immich_tags_delete": {"tag_id": "tag-11111111-1111-1111-1111-111111111111"},
    "immich_shared_links_list": {},
    "immich_shared_links_get": {"shared_link_id": "link-11111111-1111-1111-1111-111111111111"},
    "immich_shared_links_create": {"type": "ALBUM", "album_id": "album-11111111-1111-1111-1111-111111111111"},
    "immich_shared_links_update": {
        "shared_link_id": "link-11111111-1111-1111-1111-111111111111",
        "allow_download": False,
        "clear_expires_at": True,
    },
    "immich_shared_links_remove": {"shared_link_id": "link-11111111-1111-1111-1111-111111111111"},
    "immich_activities_list": {"album_id": "album-11111111-1111-1111-1111-111111111111"},
    "immich_activities_create": {"album_id": "album-11111111-1111-1111-1111-111111111111", "type": "LIKE"},
    "immich_activities_delete": {"activity_id": "act-11111111-1111-1111-1111-111111111111"},
    "immich_activities_statistics": {"album_id": "album-11111111-1111-1111-1111-111111111111"},
    # Must run before immich_duplicates_delete/immich_duplicates_dismiss below: both of
    # those drop the "dup-11111111-..." group from the cache populated by the INTERNAL
    # step, and resolve needs that group present to auto-derive keep_asset_ids (D23).
    "immich_duplicates_resolve": {
        "duplicate_id": "dup-11111111-1111-1111-1111-111111111111",
        "trash_asset_ids": ["asset-22222222-2222-2222-2222-222222222222"],
        "dry_run": False,
    },
    "immich_duplicates_delete": {
        "asset_ids": ["asset-11111111-1111-1111-1111-111111111111"],
        "dry_run": False,
    },
    "immich_duplicates_dismiss": {
        "duplicate_ids": ["dup-11111111-1111-1111-1111-111111111111"],
        "dry_run": False,
    },
}

# Not tool names — bookkeeping only, see module docstring.
INTERNAL_NAMES = ("duplicates._fetch_into_cache", "duplicates._fetch_album_index")

TOOL_INVOCATIONS: dict[str, dict | Callable[[Path], dict]] = {**NO_HTTP, **HTTP}
