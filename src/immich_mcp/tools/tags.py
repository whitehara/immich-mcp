from typing import Annotated

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from pydantic import Field

from ..client import get_client


def _summarize_bulk_ids(tag_id: str, asset_ids: list[str], raw: object) -> dict:
    results = raw if isinstance(raw, list) else []
    success_ids = [r["id"] for r in results if isinstance(r, dict) and r.get("success")]
    failed = [r for r in results if isinstance(r, dict) and not r.get("success")]
    return {
        "tag_id": tag_id,
        "requested_count": len(asset_ids),
        "success_count": len(success_ids),
        "failed": failed,
        "results": raw,
    }


def register(mcp: FastMCP) -> None:
    @mcp.tool(
        name="immich_tags_list",
        description="List all tags in the library.",
        annotations=ToolAnnotations(title="immich List Tags", readOnlyHint=True, idempotentHint=True),
    )
    async def tags_list() -> list:
        client = get_client()
        return await client.get("/api/tags")

    @mcp.tool(
        name="immich_tags_get",
        description="Get details of a specific tag by ID.",
        annotations=ToolAnnotations(title="immich Get Tag", readOnlyHint=True, idempotentHint=True),
    )
    async def tags_get(
        tag_id: Annotated[str, Field(description="Tag UUID")],
    ) -> dict:
        client = get_client()
        return await client.get(f"/api/tags/{tag_id}")

    @mcp.tool(
        name="immich_tags_create",
        description="Create a new tag. Use '/' as separator for nested tags (e.g. 'Travel/Japan').",
        annotations=ToolAnnotations(title="immich Create Tag"),
    )
    async def tags_create(
        name: Annotated[str, Field(min_length=1, description="Tag name; use '/' for nested tags e.g. 'Travel/Japan'")],
        color: str | None = None,
    ) -> dict:
        body: dict = {"name": name}
        if color:
            body["color"] = color
        client = get_client()
        return await client.post("/api/tags", json=body)

    @mcp.tool(
        name="immich_tags_update",
        description="Update a tag's color.",
        annotations=ToolAnnotations(title="immich Update Tag", idempotentHint=True),
    )
    async def tags_update(
        tag_id: Annotated[str, Field(description="Tag UUID")],
        color: Annotated[
            str | None,
            Field(
                pattern=r"^#?([0-9A-Fa-f]{3}|[0-9A-Fa-f]{4}|[0-9A-Fa-f]{6}|[0-9A-Fa-f]{8})$",
                description="Hex color, or None to clear",
            ),
        ],
    ) -> dict:
        client = get_client()
        return await client.put(f"/api/tags/{tag_id}", json={"color": color})

    @mcp.tool(
        name="immich_tags_assets_add",
        description="Add one or more assets to a tag.",
        annotations=ToolAnnotations(title="immich Add Assets to Tag", idempotentHint=True),
    )
    async def tags_assets_add(
        tag_id: Annotated[str, Field(description="Tag UUID")],
        asset_ids: Annotated[list[str], Field(description="List of asset UUIDs to tag")],
    ) -> dict:
        client = get_client()
        raw = await client.put(f"/api/tags/{tag_id}/assets", json={"ids": asset_ids})
        return _summarize_bulk_ids(tag_id, asset_ids, raw)

    @mcp.tool(
        name="immich_tags_assets_remove",
        description="Remove one or more assets from a tag. The assets themselves are not deleted.",
        annotations=ToolAnnotations(title="immich Remove Assets from Tag", destructiveHint=True, idempotentHint=True),
    )
    async def tags_assets_remove(
        tag_id: Annotated[str, Field(description="Tag UUID")],
        asset_ids: Annotated[list[str], Field(description="List of asset UUIDs to untag")],
        dry_run: Annotated[bool, Field(description="Preview what would be untagged without making changes")] = True,
    ) -> dict:
        if dry_run:
            return {"dry_run": True, "tag_id": tag_id, "asset_ids": asset_ids}
        client = get_client()
        raw = await client.delete(f"/api/tags/{tag_id}/assets", json={"ids": asset_ids})
        return _summarize_bulk_ids(tag_id, asset_ids, raw)

    @mcp.tool(
        name="immich_tags_bulk_assign",
        description="Assign multiple tags to multiple assets in a single call.",
        annotations=ToolAnnotations(title="immich Bulk Assign Tags", idempotentHint=True),
    )
    async def tags_bulk_assign(
        asset_ids: Annotated[list[str], Field(description="List of asset UUIDs")],
        tag_ids: Annotated[list[str], Field(description="List of tag UUIDs to assign to every asset")],
    ) -> dict:
        client = get_client()
        raw = await client.put("/api/tags/assets", json={"assetIds": asset_ids, "tagIds": tag_ids})
        count = raw.get("count") if isinstance(raw, dict) else None
        return {
            "asset_ids": asset_ids,
            "tag_ids": tag_ids,
            "count": count,
            "result": raw,
        }

    @mcp.tool(
        name="immich_tags_delete",
        description="Delete a tag by ID.",
        annotations=ToolAnnotations(title="immich Delete Tag", destructiveHint=True, idempotentHint=True),
    )
    async def tags_delete(
        tag_id: Annotated[str, Field(description="Tag UUID")],
    ) -> dict:
        client = get_client()
        await client.delete(f"/api/tags/{tag_id}")
        return {"deleted": tag_id}
