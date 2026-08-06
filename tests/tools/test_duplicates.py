import asyncio

import pytest

import immich_mcp.tools.duplicates as dup_mod
from immich_mcp.tools import duplicates
from immich_mcp.tools.duplicates import _analyze_group, _fetch_album_index

from .conftest import get_annotations, get_fn


@pytest.fixture
def registered(mcp, patch_client):
    duplicates.register(mcp)
    return mcp, patch_client


@pytest.fixture(autouse=True)
def reset_cache():
    """Isolate cache and album-index state between tests."""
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


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def make_asset(
    id: str,
    mime_type: str = "image/jpeg",
    file_size: int = 1_000_000,
    width: int = 1000,
    height: int = 1000,
    is_favorite: bool = False,
    is_trashed: bool = False,
    live_photo_video_id: str | None = None,
    top_level_width: int | None = None,
    top_level_height: int | None = None,
) -> dict:
    """Build a fake AssetResponseDto. fileSize/resolution live where Immich v3.1.0
    actually puts them: exifInfo.fileSizeInByte and (optionally) top-level width/height."""
    asset: dict = {
        "id": id,
        "originalMimeType": mime_type,
        "exifInfo": {
            "exifImageWidth": width,
            "exifImageHeight": height,
            "fileSizeInByte": file_size,
        },
        "isFavorite": is_favorite,
        "isTrashed": is_trashed,
        "livePhotoVideoId": live_photo_video_id,
    }
    if top_level_width is not None:
        asset["width"] = top_level_width
    if top_level_height is not None:
        asset["height"] = top_level_height
    return asset


# ---------------------------------------------------------------------------
# _analyze_group: format priority
# ---------------------------------------------------------------------------

def test_raw_beats_jpeg():
    assets = [
        make_asset("jpeg-id", mime_type="image/jpeg", file_size=2_000_000),
        make_asset("raw-id", mime_type="image/x-sony-arw", file_size=1_000_000),
    ]
    result = _analyze_group(assets, set())
    assert result["keep_id"] == "raw-id"
    assert "jpeg-id" in result["safe_to_delete_ids"]


def test_heic_beats_jpeg():
    assets = [
        make_asset("jpeg-id", mime_type="image/jpeg"),
        make_asset("heic-id", mime_type="image/heic"),
    ]
    result = _analyze_group(assets, set())
    assert result["keep_id"] == "heic-id"


def test_png_beats_jpeg():
    assets = [
        make_asset("png-id", mime_type="image/png"),
        make_asset("jpeg-id", mime_type="image/jpeg"),
    ]
    result = _analyze_group(assets, set())
    assert result["keep_id"] == "png-id"


# ---------------------------------------------------------------------------
# _analyze_group: size tiebreak within same format
# ---------------------------------------------------------------------------

def test_larger_file_wins_same_format():
    """file_size must be read from exifInfo.fileSizeInByte (AssetResponseDto has no top-level fileSize)."""
    assets = [
        make_asset("small-id", mime_type="image/jpeg", file_size=500_000),
        make_asset("large-id", mime_type="image/jpeg", file_size=5_000_000),
    ]
    result = _analyze_group(assets, set())
    assert result["keep_id"] == "large-id"
    assert "small-id" in result["safe_to_delete_ids"]


def test_higher_resolution_wins():
    assets = [
        make_asset("lo-id", mime_type="image/jpeg", width=1000, height=1000),
        make_asset("hi-id", mime_type="image/jpeg", width=4000, height=3000),
    ]
    result = _analyze_group(assets, set())
    assert result["keep_id"] == "hi-id"


def test_top_level_dimensions_take_precedence_over_exif():
    """AssetResponseDto's top-level width/height are more reliable than exifInfo; prefer them."""
    assets = [
        # exif says small, top-level says huge -> top-level should win.
        make_asset(
            "hi-id",
            mime_type="image/jpeg",
            width=100,
            height=100,
            top_level_width=4000,
            top_level_height=3000,
        ),
        make_asset("lo-id", mime_type="image/jpeg", width=1000, height=1000),
    ]
    result = _analyze_group(assets, set())
    assert result["keep_id"] == "hi-id"


def test_falls_back_to_exif_dimensions_when_top_level_absent():
    assets = [
        make_asset("hi-id", mime_type="image/jpeg", width=4000, height=3000),
        make_asset("lo-id", mime_type="image/jpeg", width=1000, height=1000),
    ]
    result = _analyze_group(assets, set())
    assert result["keep_id"] == "hi-id"


# ---------------------------------------------------------------------------
# _analyze_group: protection rules
# ---------------------------------------------------------------------------

def test_favorited_asset_is_protected():
    assets = [
        make_asset("fav-id", is_favorite=True),
        make_asset("plain-id"),
    ]
    result = _analyze_group(assets, set())
    assert result["keep_id"] == "fav-id"
    assert "plain-id" in result["safe_to_delete_ids"]
    assert result["needs_review"] is False


def test_favorited_is_never_in_safe_to_delete():
    assets = [
        make_asset("better-quality", mime_type="image/x-adobe-dng"),
        make_asset("fav-jpeg", mime_type="image/jpeg", is_favorite=True),
    ]
    result = _analyze_group(assets, set())
    # Even though RAW is higher quality, favorite must be protected
    assert "fav-jpeg" not in result["safe_to_delete_ids"]
    assert "fav-jpeg" in result["protected_ids"]
    assert result["needs_review"] is True
    assert "protected_assets" in result["review_reasons"]


def test_album_member_is_protected():
    assets = [
        make_asset("album-id"),
        make_asset("plain-id"),
    ]
    result = _analyze_group(assets, {"album-id"})
    assert result["keep_id"] == "album-id"
    assert "plain-id" in result["safe_to_delete_ids"]
    assert result["needs_review"] is False
    assert result["album_membership"] == "resolved"


def test_album_member_among_delete_candidates_goes_to_protected():
    assets = [
        make_asset("raw-id", mime_type="image/x-adobe-dng"),
        make_asset("album-jpeg", mime_type="image/jpeg"),
    ]
    result = _analyze_group(assets, {"album-jpeg"})
    assert result["keep_id"] == "raw-id"
    assert "album-jpeg" in result["protected_ids"]
    assert result["needs_review"] is True
    assert "protected_assets" in result["review_reasons"]


def test_needs_review_false_when_no_protected():
    assets = [
        make_asset("id1", mime_type="image/jpeg", file_size=2_000_000),
        make_asset("id2", mime_type="image/jpeg", file_size=1_000_000),
    ]
    result = _analyze_group(assets, set())
    assert result["needs_review"] is False
    assert result["protected_ids"] == []
    assert result["review_reasons"] == []


# ---------------------------------------------------------------------------
# _analyze_group: unresolved album membership (album_asset_ids=None)
# This is the safety-critical path: until the album index finishes building,
# every delete candidate must be treated as protected.
# ---------------------------------------------------------------------------

def test_unresolved_album_membership_protects_all_delete_candidates():
    assets = [
        make_asset("keep-id", mime_type="image/x-adobe-dng"),
        make_asset("candidate-1", mime_type="image/jpeg"),
        make_asset("candidate-2", mime_type="image/jpeg", file_size=10),
    ]
    result = _analyze_group(assets, None)

    assert result["safe_to_delete_ids"] == []
    assert result["needs_review"] is True
    assert set(result["protected_ids"]) == {"candidate-1", "candidate-2"}
    assert result["album_membership"] == "unknown"
    assert "album_membership_unknown" in result["review_reasons"]


def test_resolved_empty_album_index_allows_safe_deletion():
    """Sanity check: an empty-but-resolved index (album_asset_ids=set()) behaves
    differently from an unresolved index (album_asset_ids=None) — plain, non-favorited
    assets ARE safe to delete once the index is known-complete."""
    assets = [
        make_asset("keep-id", mime_type="image/x-adobe-dng"),
        make_asset("plain-id", mime_type="image/jpeg"),
    ]
    result = _analyze_group(assets, set())
    assert result["safe_to_delete_ids"] == ["plain-id"]
    assert result["album_membership"] == "resolved"


# ---------------------------------------------------------------------------
# _analyze_group: Live Photo
# ---------------------------------------------------------------------------

def test_live_photo_beats_plain_jpeg():
    assets = [
        make_asset("plain-id", mime_type="image/jpeg"),
        make_asset("live-id", mime_type="image/jpeg", live_photo_video_id="video-uuid"),
    ]
    result = _analyze_group(assets, set())
    assert result["keep_id"] == "live-id"


# ---------------------------------------------------------------------------
# _analyze_group: multiple assets
# ---------------------------------------------------------------------------

def test_three_asset_group():
    assets = [
        make_asset("raw-id", mime_type="image/x-canon-cr2"),
        make_asset("heic-id", mime_type="image/heic"),
        make_asset("jpeg-id", mime_type="image/jpeg"),
    ]
    result = _analyze_group(assets, set())
    assert result["keep_id"] == "raw-id"
    assert len(result["safe_to_delete_ids"]) == 2
    assert "heic-id" in result["safe_to_delete_ids"]
    assert "jpeg-id" in result["safe_to_delete_ids"]


# ---------------------------------------------------------------------------
# _fetch_album_index
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_fetch_album_index_builds_asset_id_set(patch_client):
    client = patch_client
    client.get.return_value = [{"id": "album-1"}, {"id": "album-2"}]
    client.post.return_value = {
        "assets": {
            "items": [{"id": "a1"}, {"id": "a2"}],
            "nextPage": None,
        }
    }

    await _fetch_album_index()

    assert dup_mod._album_index_complete is True
    assert dup_mod._album_asset_ids == {"a1", "a2"}
    client.get.assert_called_once_with("/api/albums")


@pytest.mark.asyncio
async def test_fetch_album_index_follows_pagination(patch_client):
    client = patch_client
    client.get.return_value = [{"id": "album-1"}]
    client.post.side_effect = [
        {"assets": {"items": [{"id": "a1"}], "nextPage": "2"}},
        {"assets": {"items": [{"id": "a2"}], "nextPage": None}},
    ]

    await _fetch_album_index()

    assert dup_mod._album_index_complete is True
    assert dup_mod._album_asset_ids == {"a1", "a2"}
    assert client.post.call_count == 2
    first_call_body = client.post.call_args_list[0].kwargs["json"]
    second_call_body = client.post.call_args_list[1].kwargs["json"]
    assert first_call_body["page"] == 1
    assert second_call_body["page"] == 2


@pytest.mark.asyncio
async def test_fetch_album_index_keeps_partial_data_on_failure(patch_client, monkeypatch):
    # Force each album into its own chunk so the first chunk can succeed and
    # the second can fail independently.
    monkeypatch.setattr(dup_mod, "_ALBUM_CHUNK_SIZE", 1)
    client = patch_client
    client.get.return_value = [{"id": "album-1"}, {"id": "album-2"}]
    client.post.side_effect = [
        {"assets": {"items": [{"id": "a1"}], "nextPage": None}},
        RuntimeError("boom"),
    ]

    await _fetch_album_index()

    # Partial data from the successful chunk is retained (D2)...
    assert dup_mod._album_asset_ids == {"a1"}
    # ...but the index is not marked complete, so callers fall back to "unknown".
    assert dup_mod._album_index_complete is False


@pytest.mark.asyncio
async def test_fetch_album_index_album_list_failure_leaves_incomplete(patch_client):
    client = patch_client
    client.get.side_effect = RuntimeError("network down")

    await _fetch_album_index()

    assert dup_mod._album_index_complete is False
    client.post.assert_not_called()


# ---------------------------------------------------------------------------
# immich_duplicates_list — prefetch / cache behaviour
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_list_returns_prefetching_when_cache_empty(registered):
    mcp, client = registered
    client.get.return_value = []

    result = await get_fn(mcp, "immich_duplicates_list")()

    assert result["cache_ready"] is False
    assert result["status"] == "prefetching"
    # Background task is created but client.get hasn't been awaited yet
    client.get.assert_not_called()


@pytest.mark.asyncio
async def test_list_populates_cache_in_background(registered):
    mcp, client = registered
    client.get.return_value = []

    # First call: prefetch starts
    await get_fn(mcp, "immich_duplicates_list")()
    # Yield control so the background task runs
    await asyncio.sleep(0)

    client.get.assert_any_call("/api/duplicates")
    assert dup_mod._cache == []


@pytest.mark.asyncio
async def test_list_returns_data_from_cache(registered):
    mcp, _ = registered
    dup_mod._cache = [
        {
            "duplicateId": "dup-1",
            "assets": [
                make_asset("a1", mime_type="image/jpeg"),
                make_asset("a2", mime_type="image/png"),
            ],
        }
    ]

    result = await get_fn(mcp, "immich_duplicates_list")()

    assert result["cache_ready"] is True
    assert result["total_groups"] == 1
    assert result["total_duplicates"] == 2
    assert result["page"] == 1
    assert result["page_size"] == 50
    assert result["total_pages"] == 1


@pytest.mark.asyncio
async def test_list_reports_album_index_ready_flag(registered):
    mcp, _ = registered
    dup_mod._cache = []

    result = await get_fn(mcp, "immich_duplicates_list")()
    assert result["album_index_ready"] is False

    dup_mod._album_index_complete = True
    result = await get_fn(mcp, "immich_duplicates_list")()
    assert result["album_index_ready"] is True


@pytest.mark.asyncio
async def test_list_does_not_call_api_on_cache_hit(registered):
    mcp, client = registered
    dup_mod._cache = []

    await get_fn(mcp, "immich_duplicates_list")()

    client.get.assert_not_called()


@pytest.mark.asyncio
async def test_list_includes_analysis_by_default(registered):
    mcp, _ = registered
    dup_mod._cache = [
        {
            "duplicateId": "dup-1",
            "assets": [
                make_asset("jpeg-id", mime_type="image/jpeg"),
                make_asset("raw-id", mime_type="image/x-adobe-dng"),
            ],
        }
    ]

    result = await get_fn(mcp, "immich_duplicates_list")(analyze=True)

    group = result["groups"][0]
    assert "analysis" in group
    assert group["analysis"]["keep_id"] == "raw-id"


@pytest.mark.asyncio
async def test_list_analysis_is_conservative_while_album_index_not_ready(registered):
    """album_index_ready defaults to False (reset by the autouse fixture), so
    every delete candidate must show up as protected, not safe_to_delete."""
    mcp, _ = registered
    dup_mod._cache = [
        {
            "duplicateId": "dup-1",
            "assets": [
                make_asset("jpeg-id", mime_type="image/jpeg"),
                make_asset("raw-id", mime_type="image/x-adobe-dng"),
            ],
        }
    ]

    result = await get_fn(mcp, "immich_duplicates_list")(analyze=True)

    analysis = result["groups"][0]["analysis"]
    assert analysis["safe_to_delete_ids"] == []
    assert analysis["album_membership"] == "unknown"
    assert analysis["needs_review"] is True


@pytest.mark.asyncio
async def test_list_uses_completed_album_index(registered):
    mcp, _ = registered
    dup_mod._album_asset_ids = set()
    dup_mod._album_index_complete = True
    dup_mod._cache = [
        {
            "duplicateId": "dup-1",
            "assets": [
                make_asset("jpeg-id", mime_type="image/jpeg"),
                make_asset("raw-id", mime_type="image/x-adobe-dng"),
            ],
        }
    ]

    result = await get_fn(mcp, "immich_duplicates_list")(analyze=True)

    analysis = result["groups"][0]["analysis"]
    assert analysis["safe_to_delete_ids"] == ["jpeg-id"]
    assert analysis["album_membership"] == "resolved"


@pytest.mark.asyncio
async def test_list_flags_needs_review_when_keep_id_differs_from_server_suggestion(registered):
    mcp, _ = registered
    dup_mod._album_asset_ids = set()
    dup_mod._album_index_complete = True
    dup_mod._cache = [
        {
            "duplicateId": "dup-1",
            "suggestedKeepAssetIds": ["jpeg-id"],
            "assets": [
                make_asset("jpeg-id", mime_type="image/jpeg"),
                make_asset("raw-id", mime_type="image/x-adobe-dng"),
            ],
        }
    ]

    result = await get_fn(mcp, "immich_duplicates_list")(analyze=True)

    analysis = result["groups"][0]["analysis"]
    # This tool picks raw-id (higher quality), but the server suggested jpeg-id.
    assert analysis["keep_id"] == "raw-id"
    assert analysis["server_suggested_keep_ids"] == ["jpeg-id"]
    assert analysis["needs_review"] is True
    assert "keep_id_differs_from_server_suggestion" in analysis["review_reasons"]


@pytest.mark.asyncio
async def test_list_no_review_flag_when_keep_id_matches_server_suggestion(registered):
    mcp, _ = registered
    dup_mod._album_asset_ids = set()
    dup_mod._album_index_complete = True
    dup_mod._cache = [
        {
            "duplicateId": "dup-1",
            "suggestedKeepAssetIds": ["raw-id"],
            "assets": [
                make_asset("jpeg-id", mime_type="image/jpeg"),
                make_asset("raw-id", mime_type="image/x-adobe-dng"),
            ],
        }
    ]

    result = await get_fn(mcp, "immich_duplicates_list")(analyze=True)

    analysis = result["groups"][0]["analysis"]
    assert analysis["needs_review"] is False
    assert analysis["review_reasons"] == []


@pytest.mark.asyncio
async def test_list_skips_analysis_when_disabled(registered):
    mcp, _ = registered
    dup_mod._cache = [
        {"duplicateId": "dup-1", "assets": [make_asset("a1"), make_asset("a2")]}
    ]

    result = await get_fn(mcp, "immich_duplicates_list")(analyze=False)

    assert "analysis" not in result["groups"][0]


def test_list_is_readonly(registered):
    mcp, _ = registered
    ann = get_annotations(mcp, "immich_duplicates_list")
    assert ann.readOnlyHint is True
    assert ann.idempotentHint is True


@pytest.mark.asyncio
async def test_list_pagination(registered):
    mcp, _ = registered
    dup_mod._cache = [
        {"duplicateId": f"dup-{i}", "assets": [make_asset(f"a{i}")]}
        for i in range(7)
    ]

    result = await get_fn(mcp, "immich_duplicates_list")(page=2, page_size=3, analyze=False)

    assert result["total_groups"] == 7
    assert result["total_pages"] == 3
    assert result["page"] == 2
    assert result["page_size"] == 3
    assert len(result["groups"]) == 3
    assert result["groups"][0]["duplicate_id"] == "dup-3"


@pytest.mark.asyncio
async def test_list_pagination_last_page(registered):
    mcp, _ = registered
    dup_mod._cache = [
        {"duplicateId": f"dup-{i}", "assets": [make_asset(f"a{i}")]}
        for i in range(7)
    ]

    result = await get_fn(mcp, "immich_duplicates_list")(page=3, page_size=3, analyze=False)

    assert len(result["groups"]) == 1
    assert result["groups"][0]["duplicate_id"] == "dup-6"


# ---------------------------------------------------------------------------
# immich_duplicates_delete
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_delete_dry_run_default(registered):
    mcp, client = registered

    result = await get_fn(mcp, "immich_duplicates_delete")(["id1", "id2"])

    client.delete.assert_not_called()
    assert result["dry_run"] is True
    assert result["would_delete_count"] == 2
    assert result["permanent"] is False


@pytest.mark.asyncio
async def test_delete_dry_run_explicit_true(registered):
    mcp, client = registered

    result = await get_fn(mcp, "immich_duplicates_delete")(["id1"], dry_run=True)

    client.delete.assert_not_called()
    assert "message" in result


@pytest.mark.asyncio
async def test_delete_executes_with_dry_run_false(registered):
    mcp, client = registered

    result = await get_fn(mcp, "immich_duplicates_delete")(
        ["id1", "id2"], dry_run=False
    )

    client.delete.assert_called_once_with(
        "/api/assets", json={"ids": ["id1", "id2"], "force": False}
    )
    assert result["deleted_count"] == 2


@pytest.mark.asyncio
async def test_delete_permanent(registered):
    mcp, client = registered

    await get_fn(mcp, "immich_duplicates_delete")(["id1"], force=True, dry_run=False)

    _, kwargs = client.delete.call_args
    assert kwargs["json"]["force"] is True


def test_delete_is_destructive(registered):
    mcp, _ = registered
    ann = get_annotations(mcp, "immich_duplicates_delete")
    assert ann.destructiveHint is True
    assert ann.idempotentHint is True


@pytest.mark.asyncio
async def test_delete_removes_asset_from_cache(registered):
    mcp, client = registered
    fetch_time_before = 12345.0
    dup_mod._cache = [
        {
            "duplicateId": "dup-1",
            "assets": [make_asset("keep-id"), make_asset("delete-id")],
        }
    ]
    dup_mod._cache_fetch_time = fetch_time_before

    await get_fn(mcp, "immich_duplicates_delete")(["delete-id"], dry_run=False)

    # Group had 2 assets; after removing one it's no longer a duplicate group.
    assert dup_mod._cache == []
    # This is a targeted removal, not a refresh — TTL clock is untouched.
    assert dup_mod._cache_fetch_time == fetch_time_before


@pytest.mark.asyncio
async def test_delete_leaves_group_intact_when_still_duplicated(registered):
    mcp, client = registered
    dup_mod._cache = [
        {
            "duplicateId": "dup-1",
            "assets": [make_asset("a1"), make_asset("a2"), make_asset("a3")],
        }
    ]

    await get_fn(mcp, "immich_duplicates_delete")(["a3"], dry_run=False)

    assert len(dup_mod._cache) == 1
    remaining_ids = {a["id"] for a in dup_mod._cache[0]["assets"]}
    assert remaining_ids == {"a1", "a2"}


@pytest.mark.asyncio
async def test_delete_removes_asset_from_album_index(registered):
    mcp, client = registered
    dup_mod._cache = []
    dup_mod._album_asset_ids = {"delete-id", "other-id"}
    dup_mod._album_index_complete = True

    await get_fn(mcp, "immich_duplicates_delete")(["delete-id"], dry_run=False)

    assert dup_mod._album_asset_ids == {"other-id"}


# ---------------------------------------------------------------------------
# immich_duplicates_dismiss
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_dismiss_dry_run_default(registered):
    mcp, client = registered

    result = await get_fn(mcp, "immich_duplicates_dismiss")(["dup-1", "dup-2"])

    client.delete.assert_not_called()
    assert result["dry_run"] is True
    assert result["would_dismiss_count"] == 2
    assert result["duplicate_ids"] == ["dup-1", "dup-2"]


@pytest.mark.asyncio
async def test_dismiss_dry_run_explicit_true(registered):
    mcp, client = registered

    result = await get_fn(mcp, "immich_duplicates_dismiss")(["dup-1"], dry_run=True)

    client.delete.assert_not_called()
    assert "message" in result


@pytest.mark.asyncio
async def test_dismiss_executes_with_dry_run_false(registered):
    mcp, client = registered

    result = await get_fn(mcp, "immich_duplicates_dismiss")(
        ["dup-1", "dup-2"], dry_run=False
    )

    client.delete.assert_called_once_with(
        "/api/duplicates", json={"ids": ["dup-1", "dup-2"]}
    )
    assert result["dismissed_count"] == 2
    assert result["duplicate_ids"] == ["dup-1", "dup-2"]


def test_dismiss_is_destructive(registered):
    mcp, _ = registered
    ann = get_annotations(mcp, "immich_duplicates_dismiss")
    assert ann.destructiveHint is True
    assert ann.idempotentHint is True


@pytest.mark.asyncio
async def test_dismiss_removes_group_from_cache(registered):
    mcp, client = registered
    dup_mod._cache = [
        {"duplicateId": "dup-1", "assets": [make_asset("a1"), make_asset("a2")]}
    ]

    await get_fn(mcp, "immich_duplicates_dismiss")(["dup-1"], dry_run=False)

    assert dup_mod._cache == []


# ---------------------------------------------------------------------------
# immich_duplicates_resolve
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_resolve_dry_run_default(registered):
    mcp, client = registered
    dup_mod._cache = [
        {"duplicateId": "dup-1", "assets": [make_asset("keep-id"), make_asset("trash-id")]}
    ]

    result = await get_fn(mcp, "immich_duplicates_resolve")("dup-1", ["trash-id"])

    client.post.assert_not_called()
    assert result["dry_run"] is True
    assert result["keep_asset_ids"] == ["keep-id"]
    assert result["trash_asset_ids"] == ["trash-id"]


@pytest.mark.asyncio
async def test_resolve_rejects_empty_trash_list(registered):
    mcp, client = registered

    result = await get_fn(mcp, "immich_duplicates_resolve")("dup-1", [])

    client.post.assert_not_called()
    assert "error" in result


@pytest.mark.asyncio
async def test_resolve_auto_derives_keep_ids_from_cache(registered):
    mcp, client = registered
    dup_mod._cache = [
        {
            "duplicateId": "dup-1",
            "assets": [make_asset("a1"), make_asset("a2"), make_asset("a3")],
        }
    ]
    client.post.return_value = [{"id": "dup-1", "success": True}]

    result = await get_fn(mcp, "immich_duplicates_resolve")(
        "dup-1", ["a3"], dry_run=False
    )

    client.post.assert_called_once_with(
        "/api/duplicates/resolve",
        json={
            "groups": [
                {"duplicateId": "dup-1", "keepAssetIds": ["a1", "a2"], "trashAssetIds": ["a3"]}
            ]
        },
    )
    assert result["success"] is True


@pytest.mark.asyncio
async def test_resolve_errors_without_cache_or_explicit_keep_ids(registered):
    mcp, client = registered
    dup_mod._cache = []

    result = await get_fn(mcp, "immich_duplicates_resolve")("dup-unknown", ["trash-id"])

    client.post.assert_not_called()
    assert "error" in result


@pytest.mark.asyncio
async def test_resolve_validates_explicit_keep_ids_cover_group(registered):
    mcp, client = registered
    dup_mod._cache = [
        {
            "duplicateId": "dup-1",
            "assets": [make_asset("a1"), make_asset("a2"), make_asset("a3")],
        }
    ]

    result = await get_fn(mcp, "immich_duplicates_resolve")(
        "dup-1", ["a3"], keep_asset_ids=["a1"], dry_run=False
    )

    client.post.assert_not_called()
    assert "error" in result
    assert result["missing_asset_ids"] == ["a2"]


@pytest.mark.asyncio
async def test_resolve_executes_with_explicit_keep_ids(registered):
    mcp, client = registered
    dup_mod._cache = [
        {"duplicateId": "dup-1", "assets": [make_asset("a1"), make_asset("a2")]}
    ]
    client.post.return_value = [{"id": "dup-1", "success": True}]

    await get_fn(mcp, "immich_duplicates_resolve")(
        "dup-1", ["a2"], keep_asset_ids=["a1"], dry_run=False
    )

    _, kwargs = client.post.call_args
    assert kwargs["json"]["groups"][0]["keepAssetIds"] == ["a1"]


@pytest.mark.asyncio
async def test_resolve_removes_group_from_cache_even_with_multiple_keeps(registered):
    mcp, client = registered
    dup_mod._cache = [
        {
            "duplicateId": "dup-1",
            "assets": [make_asset("a1"), make_asset("a2"), make_asset("a3")],
        }
    ]
    client.post.return_value = [{"id": "dup-1", "success": True}]

    await get_fn(mcp, "immich_duplicates_resolve")("dup-1", ["a3"], dry_run=False)

    # Even though 2 assets (a1, a2) remain, Immich resolved the whole group
    # server-side — asset-count-based removal (as delete uses) would wrongly
    # leave this group behind as a ghost.
    assert dup_mod._cache == []


@pytest.mark.asyncio
async def test_resolve_updates_album_index_and_preserves_fetch_time(registered):
    mcp, client = registered
    fetch_time_before = 99999.0
    dup_mod._cache = [
        {"duplicateId": "dup-1", "assets": [make_asset("a1"), make_asset("a2")]}
    ]
    dup_mod._cache_fetch_time = fetch_time_before
    dup_mod._album_asset_ids = {"a2", "other-id"}
    dup_mod._album_index_complete = True
    client.post.return_value = [{"id": "dup-1", "success": True}]

    await get_fn(mcp, "immich_duplicates_resolve")("dup-1", ["a2"], dry_run=False)

    assert dup_mod._album_asset_ids == {"other-id"}
    assert dup_mod._cache_fetch_time == fetch_time_before


@pytest.mark.asyncio
async def test_resolve_does_not_touch_cache_on_server_failure(registered):
    mcp, client = registered
    dup_mod._cache = [
        {"duplicateId": "dup-1", "assets": [make_asset("a1"), make_asset("a2")]}
    ]
    client.post.return_value = [
        {"id": "dup-1", "success": False, "error": "validation"}
    ]

    result = await get_fn(mcp, "immich_duplicates_resolve")("dup-1", ["a2"], dry_run=False)

    assert result["success"] is False
    assert len(dup_mod._cache) == 1


@pytest.mark.asyncio
async def test_resolve_dry_run_reports_trash_enabled_true(registered):
    mcp, client = registered
    dup_mod._cache = [
        {"duplicateId": "dup-1", "assets": [make_asset("keep-id"), make_asset("trash-id")]}
    ]
    client.get.return_value = {"trash": True}

    result = await get_fn(mcp, "immich_duplicates_resolve")("dup-1", ["trash-id"])

    client.get.assert_called_once_with("/api/server/features")
    assert result["trash_enabled"] is True
    assert "warning" not in result


@pytest.mark.asyncio
async def test_resolve_dry_run_warns_when_trash_disabled(registered):
    mcp, client = registered
    dup_mod._cache = [
        {"duplicateId": "dup-1", "assets": [make_asset("keep-id"), make_asset("trash-id")]}
    ]
    client.get.return_value = {"trash": False}

    result = await get_fn(mcp, "immich_duplicates_resolve")("dup-1", ["trash-id"])

    client.post.assert_not_called()
    assert result["trash_enabled"] is False
    assert "warning" in result


@pytest.mark.asyncio
async def test_resolve_blocks_when_trash_disabled_and_not_allowed(registered):
    mcp, client = registered
    dup_mod._cache = [
        {"duplicateId": "dup-1", "assets": [make_asset("a1"), make_asset("a2")]}
    ]
    client.get.return_value = {"trash": False}

    result = await get_fn(mcp, "immich_duplicates_resolve")("dup-1", ["a2"], dry_run=False)

    client.post.assert_not_called()
    assert "error" in result
    assert result["trash_enabled"] is False


@pytest.mark.asyncio
async def test_resolve_proceeds_when_trash_disabled_and_allowed(registered):
    mcp, client = registered
    dup_mod._cache = [
        {"duplicateId": "dup-1", "assets": [make_asset("a1"), make_asset("a2")]}
    ]
    client.get.return_value = {"trash": False}
    client.post.return_value = [{"id": "dup-1", "success": True}]

    result = await get_fn(mcp, "immich_duplicates_resolve")(
        "dup-1", ["a2"], dry_run=False, allow_permanent_delete=True
    )

    client.post.assert_called_once()
    assert result["success"] is True


@pytest.mark.asyncio
async def test_resolve_proceeds_when_trash_check_fails(registered):
    mcp, client = registered
    dup_mod._cache = [
        {"duplicateId": "dup-1", "assets": [make_asset("a1"), make_asset("a2")]}
    ]
    client.get.side_effect = Exception("network error")
    client.post.return_value = [{"id": "dup-1", "success": True}]

    result = await get_fn(mcp, "immich_duplicates_resolve")("dup-1", ["a2"], dry_run=False)

    client.post.assert_called_once()
    assert result["trash_enabled"] is None


@pytest.mark.asyncio
async def test_resolve_treats_non_bool_trash_field_as_unknown(registered):
    mcp, client = registered
    dup_mod._cache = [
        {"duplicateId": "dup-1", "assets": [make_asset("a1"), make_asset("a2")]}
    ]
    client.get.return_value = {"trash": "true"}
    client.post.return_value = [{"id": "dup-1", "success": True}]

    result = await get_fn(mcp, "immich_duplicates_resolve")("dup-1", ["a2"], dry_run=False)

    client.post.assert_called_once()
    assert result["trash_enabled"] is None


@pytest.mark.asyncio
async def test_resolve_does_not_leak_allow_permanent_delete_into_request_body(registered):
    mcp, client = registered
    dup_mod._cache = [
        {"duplicateId": "dup-1", "assets": [make_asset("a1"), make_asset("a2")]}
    ]
    client.get.return_value = {"trash": True}
    client.post.return_value = [{"id": "dup-1", "success": True}]

    await get_fn(mcp, "immich_duplicates_resolve")(
        "dup-1", ["a2"], dry_run=False, allow_permanent_delete=True
    )

    client.post.assert_called_once_with(
        "/api/duplicates/resolve",
        json={
            "groups": [
                {"duplicateId": "dup-1", "keepAssetIds": ["a1"], "trashAssetIds": ["a2"]}
            ]
        },
    )


def test_resolve_is_destructive(registered):
    mcp, _ = registered
    ann = get_annotations(mcp, "immich_duplicates_resolve")
    assert ann.destructiveHint is True
    assert ann.idempotentHint is True
