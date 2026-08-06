from mcp.server.fastmcp import FastMCP


def register(mcp: FastMCP) -> None:
    @mcp.prompt(name="immich/find_untagged")
    def find_untagged() -> str:
        return """
Find and organize photos that lack tags, albums, or descriptions in the Immich library.

## Steps

1. Identify untagged/unorganized assets:
   - Call `immich_assets_statistics` to understand the library size
   - Use `immich_search_metadata` with `is_not_in_album=true` to find assets not
     belonging to any album directly
   - Use `immich_search_smart` with queries like "unlabeled", "no people", etc.
     to surface assets that may lack recognition data

2. Categorize what is missing:
   - No album membership → candidate for album organization (suggest `immich/organize_album`)
   - No description → offer to generate descriptions using visual content
   - No recognized people → may need manual face assignment via `immich_people_update`
   - Not favorited and no rating → ask user if they want to review

3. For assets without descriptions:
   - Retrieve the asset metadata with `immich_assets_get`
   - Use available EXIF data (date, location, camera) to suggest a description
   - Ask user to confirm or edit before applying via `immich_assets_update`

4. For assets not in any album:
   - Group by date (using `takenDate` from EXIF) or location (`city`, `country`)
   - Present grouping options to the user
   - Proceed with `immich/organize_album` workflow

5. To actually apply tags once the user has confirmed a tagging plan:
   - If the tag doesn't exist yet, create it with `immich_tags_create` (use `/` to
     nest, e.g. `Travel/Japan`)
   - For a single tag applied to many assets, use `immich_tags_assets_add` with the
     tag's ID and the list of asset IDs
   - For multiple tags applied to the same batch of assets in one call, use
     `immich_tags_bulk_assign` instead (`asset_ids` × `tag_ids`)
   - To undo a tagging mistake, `immich_tags_assets_remove` supports `dry_run=true`
     to preview before removing

6. Report a summary:
   - Count of assets with no album
   - Count of assets with no description
   - Count of assets with no recognized people
   - Recommended next steps

## Tips

- Process in batches of 50-100 assets to avoid overwhelming results
- Prioritize assets that are not archived and not trashed. `immich_search_metadata`
  defaults `visibility` to `"timeline"`, which already excludes archived and hidden
  assets — no extra filter is needed for the common case
- Favorited assets without albums are still "organized" by the user's intent — do not force them into albums
- Use `immich_tags_list` to understand existing tag taxonomy before creating new tags
"""
