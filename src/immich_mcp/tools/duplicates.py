import asyncio
import logging
import time
from typing import Annotated

import httpx
from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from pydantic import Field

from ..client import get_client
from ..utils import asset_web_url

_log = logging.getLogger(__name__)

# Ordered from highest to lowest quality; first matching fragment wins.
# Fragments are matched as substrings of the lowercased MIME type.
_FORMAT_PRIORITY: tuple[tuple[int, tuple[str, ...]], ...] = (
    (100, ("dng", "x-canon-cr2", "x-nikon-nef", "x-panasonic-raw", "x-sony-arw", "x-raw")),
    (80,  ("heic", "heif")),
    (70,  ("png", "tiff")),
    (50,  ("jpeg", "jpg")),
    (40,  ("webp",)),
    (30,  ("gif",)),
)

# Background-fetch cache for /api/duplicates.
# /api/duplicates on large libraries (70k+ assets) takes several minutes, which
# exceeds the ~30-second Cloudflare AI gateway timeout.  We fetch once in the
# background so subsequent tool calls return instantly from memory.
_cache: list | None = None
_cache_fetch_time: float = 0.0
_prefetch_task: "asyncio.Task[None] | None" = None
_CACHE_TTL: float = 3600.0  # seconds before a background refresh is triggered

# Album-membership index, built in the background alongside the duplicate cache.
# AssetResponseDto has no "albums" field, so album membership cannot be read off
# an asset directly — it must be derived by cross-referencing /api/albums with
# /api/search/metadata. Until this index is complete, protection decisions fall
# back to the safe side (see _analyze_group).
_album_asset_ids: set[str] | None = None
_album_index_complete: bool = False

_ALBUM_CHUNK_SIZE = 50
_ALBUM_CHUNK_SIZE_FALLBACK = 10


async def _fetch_into_cache() -> None:
    global _cache, _cache_fetch_time
    try:
        client = get_client()
        _cache = await client.get("/api/duplicates")
        _cache_fetch_time = time.monotonic()
    except Exception as exc:
        _log.error("Duplicate cache fetch failed: %s", exc)
    await _fetch_album_index()


async def _fetch_album_chunk_pages(client, album_ids_chunk: list[str]) -> set[str]:
    """Fetch every asset ID belonging to any album in album_ids_chunk, across all pages."""
    ids: set[str] = set()
    page = 1
    while True:
        body = {
            "albumIds": album_ids_chunk,
            "size": 1000,
            "page": page,
            "withExif": False,
            "withDeleted": True,
        }
        result = await client.post("/api/search/metadata", json=body)
        assets_block = (result or {}).get("assets") or {}
        for asset in assets_block.get("items", []):
            if "id" in asset:
                ids.add(asset["id"])
        next_page = assets_block.get("nextPage")
        if not next_page:
            break
        page = int(next_page)
    return ids


async def _fetch_album_index() -> None:
    """Build the set of asset IDs that belong to at least one album.

    Runs in the same background task as the duplicate cache fetch. On any
    failure, partial results already accumulated in _album_asset_ids are kept
    (they can only make protection MORE conservative, never less), but
    _album_index_complete is left False so callers fall back to the safe
    "unknown membership" path.
    """
    global _album_asset_ids, _album_index_complete
    if _album_asset_ids is None:
        _album_asset_ids = set()

    client = get_client()
    try:
        albums = await client.get("/api/albums")
    except Exception as exc:
        _log.error("Album index fetch failed (album list): %s", exc)
        return

    album_ids = [a["id"] for a in (albums or []) if "id" in a]

    try:
        for start in range(0, len(album_ids), _ALBUM_CHUNK_SIZE):
            chunk = album_ids[start : start + _ALBUM_CHUNK_SIZE]
            try:
                chunk_asset_ids = await _fetch_album_chunk_pages(client, chunk)
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code != 400:
                    raise
                # Server rejected this chunk size; retry in smaller sub-chunks (D1).
                chunk_asset_ids = set()
                for sub_start in range(0, len(chunk), _ALBUM_CHUNK_SIZE_FALLBACK):
                    sub_chunk = chunk[sub_start : sub_start + _ALBUM_CHUNK_SIZE_FALLBACK]
                    chunk_asset_ids |= await _fetch_album_chunk_pages(client, sub_chunk)
            _album_asset_ids |= chunk_asset_ids
        _album_index_complete = True
    except Exception as exc:
        _log.error("Album index build failed: %s", exc)


def _remove_deleted_assets_from_cache(deleted_ids: list[str]) -> None:
    """Drop deleted assets from the in-memory duplicate cache.

    Rebuilds _cache (rather than mutating entries in place) so any external
    reference to a previous group dict is unaffected. Groups left with one or
    fewer assets are no longer duplicates and are dropped entirely.
    _cache_fetch_time is intentionally left untouched — this isn't a refresh,
    the TTL clock keeps running from the original fetch.
    """
    global _cache, _album_asset_ids
    deleted = set(deleted_ids)

    if _album_asset_ids is not None:
        _album_asset_ids = _album_asset_ids - deleted

    if _cache is None:
        return

    new_cache = []
    for entry in _cache:
        remaining = [a for a in entry.get("assets", []) if a.get("id") not in deleted]
        if len(remaining) > 1:
            new_entry = dict(entry)
            new_entry["assets"] = remaining
            new_cache.append(new_entry)
    _cache = new_cache


def _remove_resolved_groups_from_cache(duplicate_ids: list[str], trashed_ids: list[str]) -> None:
    """Drop resolved duplicate groups from the in-memory cache entirely.

    Unlike _remove_deleted_assets_from_cache (asset-ID based), resolve makes Immich
    consider the whole group solved server-side even when 2+ assets are kept — so the
    group must be dropped by duplicateId, not filtered down by surviving asset count.
    Rebuilds _cache rather than mutating in place, for the same reason as
    _remove_deleted_assets_from_cache. _cache_fetch_time is left untouched (not a
    refresh, the TTL clock keeps running from the original fetch).
    """
    global _cache, _album_asset_ids
    resolved = set(duplicate_ids)
    trashed = set(trashed_ids)

    if _album_asset_ids is not None:
        _album_asset_ids = _album_asset_ids - trashed

    if _cache is None:
        return

    _cache = [entry for entry in _cache if entry.get("duplicateId") not in resolved]


async def _fetch_trash_enabled() -> bool | None:
    """Check whether the server's trash feature is enabled, or None if unknown.

    Determines whether POST /api/duplicates/resolve's trashAssetIds moves assets to
    Immich's trash (restorable) or deletes them permanently — Immich's resolveGroup()
    branches on this server-wide setting. GET /api/system-config requires admin
    permissions this tool's API key may not have (403); GET /api/server/features
    (used by immich_capabilities) exposes the same fact via a required "trash" boolean
    without elevated permissions. Any failure (network error, unexpected shape, a
    non-bool "trash" value) is treated as unknown rather than raised, since callers
    fall back to a conservative "don't block" path on unknown.
    """
    try:
        features = await get_client().get("/api/server/features")
    except Exception as exc:
        _log.warning("Failed to fetch /api/server/features: %s", exc)
        return None
    if not isinstance(features, dict):
        return None
    trash = features.get("trash")
    return trash if isinstance(trash, bool) else None


def _format_score(mime_type: str | None) -> int:
    if not mime_type:
        return 0
    lower = mime_type.lower()
    for score, fragments in _FORMAT_PRIORITY:
        if any(f in lower for f in fragments):
            return score
    return 10


def _analyze_group(assets: list[dict], album_asset_ids: set[str] | None) -> dict:
    """Determine keep/delete recommendations for a duplicate group.

    album_asset_ids is the fully-built album-membership index, or None if the
    background index build hasn't completed yet. When None, every delete
    candidate is treated as protected — album membership genuinely can't be
    read off an individual asset (AssetResponseDto has no "albums" field), so
    "unknown" must be treated as "assume protected", not "assume safe".
    """
    recommendations = []
    for asset in assets:
        exif = asset.get("exifInfo") or {}
        top_width = asset.get("width")
        top_height = asset.get("height")
        if top_width and top_height:
            resolution = top_width * top_height
        else:
            width = exif.get("exifImageWidth") or exif.get("imageWidth") or 0
            height = exif.get("exifImageHeight") or exif.get("imageHeight") or 0
            resolution = width * height

        asset_id = asset["id"]
        in_album = album_asset_ids is not None and asset_id in album_asset_ids

        score = {
            "id": asset_id,
            "format_score": _format_score(asset.get("originalMimeType")),
            "file_size": exif.get("fileSizeInByte") or 0,
            "resolution": resolution,
            "is_favorite": asset.get("isFavorite", False),
            "in_album": in_album,
            "has_live_photo": bool(asset.get("livePhotoVideoId")),
            "is_trashed": asset.get("isTrashed", False),
        }
        recommendations.append(score)

    # Quality metrics determine keep_id; favorites and album membership are tiebreakers only.
    # This ensures the highest-quality asset is recommended to keep, while favorites/album
    # members among delete candidates are flagged as protected (requiring user review).
    recommendations.sort(
        key=lambda x: (
            x["has_live_photo"],
            x["format_score"],
            x["resolution"],
            x["file_size"],
            x["is_favorite"],
            x["in_album"],
        ),
        reverse=True,
    )

    keep = recommendations[0]
    delete_candidates = recommendations[1:]

    review_reasons: list[str] = []

    if album_asset_ids is None:
        album_membership = "unknown"
        protected = list(delete_candidates)
        safe_to_delete: list[dict] = []
        review_reasons.append("album_membership_unknown")
    else:
        album_membership = "resolved"
        protected = [r for r in delete_candidates if r["is_favorite"] or r["in_album"]]
        safe_to_delete = [r for r in delete_candidates if not r["is_favorite"] and not r["in_album"]]
        if protected:
            review_reasons.append("protected_assets")

    return {
        "keep_id": keep["id"],
        "safe_to_delete_ids": [r["id"] for r in safe_to_delete],
        "protected_ids": [r["id"] for r in protected],
        "needs_review": len(review_reasons) > 0,
        "review_reasons": review_reasons,
        "album_membership": album_membership,
    }


def register(mcp: FastMCP) -> None:
    @mcp.tool(
        name="immich_duplicates_list",
        description=(
            "List duplicate asset groups detected by Immich, with pagination. "
            "Each group contains assets with matching content hashes. "
            "Returns full metadata needed for deletion decisions: "
            "file format, size, resolution, favorite status, album membership, Live Photo status. "
            "Results are served from an in-memory cache (refreshed every hour). "
            "On first call after server start the cache is empty: the response will have "
            "cache_ready=false and status='prefetching' while data loads in the background — "
            "call again in a few minutes. "
            "Album membership is indexed in the background separately (album_index_ready in the "
            "response); while it is false, protection judgments are conservative — every delete "
            "candidate in a group is treated as protected (analysis.album_membership='unknown') "
            "rather than risking an unprotected asset that is actually in an album. "
            "Each group's analysis also includes server_suggested_keep_ids (Immich's own "
            "suggestion) for cross-checking against this tool's keep_id. "
            "Use page/page_size to paginate through all groups; check total_pages in the response."
        ),
        annotations=ToolAnnotations(title="immich List Duplicates", readOnlyHint=True, idempotentHint=True),
    )
    async def duplicates_list(
        analyze: Annotated[bool, Field(description="Include keep/delete recommendations for each group")] = True,
        page: Annotated[int, Field(ge=1, description="Page number (1-based)")] = 1,
        page_size: Annotated[int, Field(ge=1, le=500, description="Number of duplicate groups per page")] = 50,
    ) -> dict:
        global _prefetch_task

        if _cache is None:
            # No data yet — kick off background fetch and return immediately.
            if _prefetch_task is None or _prefetch_task.done():
                _prefetch_task = asyncio.create_task(_fetch_into_cache())
            return {
                "cache_ready": False,
                "status": "prefetching",
                "message": (
                    "Duplicate data is being fetched from Immich in the background. "
                    "Large libraries (70k+ assets) may take 20-30 minutes on first load. "
                    "Call this tool again later to check if the cache is ready."
                ),
            }

        # Cache is stale — refresh silently in the background while serving current data.
        if (time.monotonic() - _cache_fetch_time) >= _CACHE_TTL:
            if _prefetch_task is None or _prefetch_task.done():
                _prefetch_task = asyncio.create_task(_fetch_into_cache())

        raw = _cache
        total_groups = len(raw)
        total_duplicates = sum(len(e.get("assets", [])) for e in raw)
        total_pages = max(1, (total_groups + page_size - 1) // page_size)

        start = (page - 1) * page_size
        end = start + page_size

        album_ids_for_analysis = _album_asset_ids if _album_index_complete else None

        groups = []
        for entry in raw[start:end]:
            entry_assets = entry.get("assets", [])
            for asset in entry_assets:
                if "id" in asset:
                    asset["web_url"] = asset_web_url(asset["id"])
            group: dict = {
                "duplicate_id": entry.get("duplicateId"),
                "assets": entry_assets,
            }
            if analyze:
                analysis = _analyze_group(entry_assets, album_ids_for_analysis)
                suggested_keep_ids = entry.get("suggestedKeepAssetIds") or []
                analysis["server_suggested_keep_ids"] = suggested_keep_ids
                if suggested_keep_ids and analysis["keep_id"] not in suggested_keep_ids:
                    analysis["needs_review"] = True
                    analysis["review_reasons"].append("keep_id_differs_from_server_suggestion")
                group["analysis"] = analysis
            groups.append(group)

        return {
            "cache_ready": True,
            "album_index_ready": _album_index_complete,
            "total_groups": total_groups,
            "total_duplicates": total_duplicates,
            "page": page,
            "page_size": page_size,
            "total_pages": total_pages,
            "groups": groups,
        }

    @mcp.tool(
        name="immich_duplicates_delete",
        description=(
            "Delete specific assets from duplicate groups. "
            "Always run with dry_run=true first to confirm what will be deleted. "
            "Set force=true to permanently delete (bypass trash). "
            "Do NOT delete assets that are favorited or belong to albums without explicit user approval. "
            "Prefer immich_duplicates_resolve when resolving a whole duplicate group — it moves "
            "assets to trash and clears the grouping in a single atomic call."
        ),
        annotations=ToolAnnotations(title="immich Delete Duplicate Assets", destructiveHint=True, idempotentHint=True),
    )
    async def duplicates_delete(
        asset_ids: Annotated[list[str], Field(description="Asset UUIDs to delete")],
        force: Annotated[bool, Field(description="Permanently delete, bypassing trash")] = False,
        dry_run: Annotated[bool, Field(description="Preview what would be deleted without making changes")] = True,
    ) -> dict:
        if dry_run:
            return {
                "dry_run": True,
                "would_delete_count": len(asset_ids),
                "asset_ids": asset_ids,
                "permanent": force,
                "message": "Set dry_run=false to execute deletion.",
            }

        client = get_client()
        await client.delete("/api/assets", json={"ids": asset_ids, "force": force})
        _remove_deleted_assets_from_cache(asset_ids)
        return {
            "deleted_count": len(asset_ids),
            "asset_ids": asset_ids,
            "permanent": force,
        }

    @mcp.tool(
        name="immich_duplicates_dismiss",
        description=(
            "Dismiss duplicate groups without deleting any assets. "
            "Use this when the assets are intentionally kept as separate copies "
            "and should no longer appear in the duplicate list. "
            "The asset files are NOT deleted — only the duplicate grouping is removed. "
            "Always run with dry_run=true first."
        ),
        annotations=ToolAnnotations(title="immich Dismiss Duplicates", destructiveHint=True, idempotentHint=True),
    )
    async def duplicates_dismiss(
        duplicate_ids: Annotated[list[str], Field(description="Duplicate group IDs to dismiss")],
        dry_run: Annotated[bool, Field(description="Preview what would be dismissed without making changes")] = True,
    ) -> dict:
        if dry_run:
            return {
                "dry_run": True,
                "would_dismiss_count": len(duplicate_ids),
                "duplicate_ids": duplicate_ids,
                "message": "Set dry_run=false to execute dismissal.",
            }

        client = get_client()
        await client.delete("/api/duplicates", json={"ids": duplicate_ids})
        _remove_resolved_groups_from_cache(duplicate_ids, [])
        return {
            "dismissed_count": len(duplicate_ids),
            "duplicate_ids": duplicate_ids,
        }

    @mcp.tool(
        name="immich_duplicates_resolve",
        description=(
            "Resolve a duplicate group atomically: mark which assets to keep and which to trash "
            "in a single Immich API call, then clear the group from the duplicate list. Prefer "
            "this over immich_duplicates_delete when resolving a group from "
            "immich_duplicates_list. If the server's trash feature is disabled, trash_asset_ids "
            "permanently deletes files instead of trashing them — this is detected "
            "automatically and blocked unless allow_permanent_delete=true; dry_run reports "
            "trash_enabled either way. If keep_asset_ids is omitted, every asset in the group "
            "not listed in trash_asset_ids is kept automatically — Immich requires every asset "
            "in the group to be classified as either kept or trashed. Always run with "
            "dry_run=true first."
        ),
        annotations=ToolAnnotations(title="immich Resolve Duplicate Group", destructiveHint=True, idempotentHint=True),
    )
    async def duplicates_resolve(
        duplicate_id: Annotated[str, Field(description="Duplicate group ID (from immich_duplicates_list)")],
        trash_asset_ids: Annotated[list[str], Field(description="Asset UUIDs to move to trash")],
        keep_asset_ids: Annotated[
            list[str] | None,
            Field(description="Asset UUIDs to keep; if omitted, every other asset in the group is kept"),
        ] = None,
        dry_run: Annotated[bool, Field(description="Preview without making changes")] = True,
        allow_permanent_delete: Annotated[
            bool,
            Field(description="Allow permanent deletion when the server's trash feature is disabled"),
        ] = False,
    ) -> dict:
        if not trash_asset_ids:
            return {"error": "trash_asset_ids must not be empty"}

        group = next((e for e in (_cache or []) if e.get("duplicateId") == duplicate_id), None)
        group_asset_ids = {a["id"] for a in group.get("assets", [])} if group else None

        if keep_asset_ids is None:
            if group_asset_ids is None:
                return {
                    "error": (
                        "duplicate_id not found in the cached duplicate list and keep_asset_ids "
                        "was not provided; call immich_duplicates_list first, or pass "
                        "keep_asset_ids explicitly"
                    )
                }
            keep_asset_ids = sorted(group_asset_ids - set(trash_asset_ids))
        elif group_asset_ids is not None:
            missing = group_asset_ids - (set(keep_asset_ids) | set(trash_asset_ids))
            if missing:
                return {
                    "error": (
                        "Immich requires every asset in the group to be listed in either "
                        "keep_asset_ids or trash_asset_ids"
                    ),
                    "missing_asset_ids": sorted(missing),
                }

        trash_enabled = await _fetch_trash_enabled()
        permanent_delete_hint = (
            "The server's trash feature is disabled, so trash_asset_ids would permanently "
            "delete files with no way to restore them. Pass allow_permanent_delete=true to "
            "proceed anyway, or use immich_duplicates_delete(force=false) followed by "
            "immich_duplicates_dismiss instead — that path always goes to trash regardless "
            "of this server setting."
        )

        if dry_run:
            result = {
                "dry_run": True,
                "duplicate_id": duplicate_id,
                "keep_asset_ids": keep_asset_ids,
                "trash_asset_ids": trash_asset_ids,
                "trash_enabled": trash_enabled,
            }
            if trash_enabled is False:
                result["warning"] = permanent_delete_hint
            return result

        if trash_enabled is False and not allow_permanent_delete:
            return {
                "error": "Blocked: the server's trash feature is disabled.",
                "trash_enabled": False,
                "hint": permanent_delete_hint,
            }

        client = get_client()
        raw = await client.post(
            "/api/duplicates/resolve",
            json={
                "groups": [
                    {
                        "duplicateId": duplicate_id,
                        "keepAssetIds": keep_asset_ids,
                        "trashAssetIds": trash_asset_ids,
                    }
                ]
            },
        )
        entries = raw if isinstance(raw, list) else []
        entry = next((e for e in entries if isinstance(e, dict) and e.get("id") == duplicate_id), None)
        success = bool(entry and entry.get("success"))
        if success:
            _remove_resolved_groups_from_cache([duplicate_id], trash_asset_ids)
        return {
            "duplicate_id": duplicate_id,
            "success": success,
            "keep_asset_ids": keep_asset_ids,
            "trash_asset_ids": trash_asset_ids,
            "trash_enabled": trash_enabled,
            "result": raw,
        }
