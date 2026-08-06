from mcp.server.fastmcp import FastMCP


def register(mcp: FastMCP) -> None:
    @mcp.prompt(name="immich/review_duplicates")
    def review_duplicates() -> str:
        return """
Review and safely clean up duplicate photos in the Immich library.

## Steps

1. Call `immich_duplicates_list` with `analyze=true` to get duplicate groups
   with pre-computed keep/delete recommendations.

   **Important**: On first call after server start, the response will have
   `cache_ready=false` and `status="prefetching"` while data loads in the background.
   Large libraries (70k+ assets) may take 20–30 minutes on first load.
   Wait and call again until `cache_ready=true`.

   The response also has a top-level `album_index_ready` flag, separate from
   `cache_ready`. **While `album_index_ready=false`, every delete candidate in every
   group is treated as protected and `safe_to_delete_ids` will be empty** — this is
   not an error, it's a deliberate safe-side fallback (album membership can't be read
   off an individual asset, so "unknown" is treated as "assume protected" until the
   background index finishes building). Either wait for `album_index_ready=true` and
   call again, or proceed with per-group manual approval in the meantime.

   Results are **paginated** (default 50 groups/page). Check `total_pages` in the
   response and call again with `page=2`, `page=3`, etc. to retrieve all groups.

2. For each duplicate group, evaluate the analysis:
   - `keep_id`: the asset recommended to keep (highest quality/priority)
   - `safe_to_delete_ids`: assets safe to delete (not favorited, not in any album)
   - `protected_ids`: assets that are favorited or album members — require explicit user approval
   - `needs_review`: true when `review_reasons` is non-empty
   - `review_reasons`: why review is needed — one or more of `protected_assets`,
     `album_membership_unknown` (index still building, see step 1), and
     `keep_id_differs_from_server_suggestion` (see below)
   - `album_membership`: `"resolved"` once the album index has finished building,
     `"unknown"` while it's still in progress
   - `server_suggested_keep_ids`: Immich's own keep suggestion for the group. If
     `keep_id` is not among these, `keep_id_differs_from_server_suggestion` is added
     to `review_reasons` — present both `keep_id` and `server_suggested_keep_ids` to
     the user and let them choose which asset to keep

3. Present a summary to the user before any deletion:
   - Total groups found
   - How many assets are safe to delete automatically
   - Which groups need manual review, and why (`review_reasons`)
   - For protected assets, show: asset ID, favorite status, review_reasons

4. For each group, ask the user to choose one of the following actions:

   **a) Resolve the group (recommended)** — mark keep/trash and clear the grouping
      in a single atomic call
      - Call `immich_duplicates_resolve` with the group's `duplicate_id` and
        `trash_asset_ids` (from `safe_to_delete_ids`, plus any `protected_ids` the
        user explicitly approved). `keep_asset_ids` can usually be omitted — every
        other asset in the group is kept automatically.
      - Whether `trash_asset_ids` moves assets to trash (restorable) or deletes
        them permanently depends on the server's trash feature setting. The tool
        detects this automatically and blocks the call (no deletion happens) if
        trash is disabled server-wide, unless `allow_permanent_delete=true` is
        passed. If blocked, prefer option (b) instead:
        `immich_duplicates_delete(force=false)` followed by
        `immich_duplicates_dismiss` always goes to trash regardless of that setting.
      - Call with `dry_run=true` first to confirm (the response includes
        `trash_enabled`), then `dry_run=false` to execute

   **b) Delete individual assets** — use only when not resolving the whole group
      (e.g. the user wants to delete a specific asset without touching the rest
      of the group's duplicate status), or as the safe alternative to (a) when
      the server's trash feature is disabled
      - Call `immich_duplicates_delete` with `dry_run=true` first to confirm
      - Then call with `dry_run=false` to execute
      - Use `force=false` (always goes to trash, regardless of server settings)
        unless the user explicitly requests permanent deletion

   **c) Dismiss duplicates** — assets are intentionally kept as separate copies
      - Use this when the user considers the "duplicates" to be distinct files they want to keep
      - Call `immich_duplicates_dismiss` with the `duplicate_id` of the group
      - The assets are NOT deleted; only the duplicate grouping is removed
      - They will no longer appear in the duplicate list

## Decision Rules

| Condition | Action |
|-----------|--------|
| `isFavorite=true` | Never delete without explicit user approval |
| asset id is in `protected_ids` | Never delete without explicit user approval |
| `livePhotoVideoId` present | Keep the Live Photo pair together |
| Format: RAW/DNG > HEIC > PNG > JPEG | Prefer higher-quality format |
| Same format, larger file/resolution | Prefer higher quality |
| `isTrashed=true` | Safe to permanently delete (already in trash) |
| User wants to keep all copies | Dismiss the group (`immich_duplicates_dismiss`) |

## Edge Cases to Flag

- Both assets in a group are favorited → ask user: delete one or dismiss?
- Both assets are in albums (`protected_ids` includes both) → ask user: delete one or dismiss?
- File size difference < 5% with same format → uncertain quality difference, flag for review
- More than 2 assets in a group → show all options to user before deciding
"""
