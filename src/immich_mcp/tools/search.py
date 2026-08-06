from typing import Annotated, Literal

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from pydantic import Field

from ..client import get_client
from ..utils import asset_web_url, normalize_datetime

_AssetType = Literal["IMAGE", "VIDEO", "AUDIO", "OTHER"]
_Visibility = Literal["timeline", "archive", "hidden", "locked"]


def _add_web_url_to_items(result: dict) -> dict:
    items = result.get("assets", {}).get("items", [])
    for asset in items:
        if "id" in asset:
            asset["web_url"] = asset_web_url(asset["id"])
    return result


def register(mcp: FastMCP) -> None:
    @mcp.tool(
        name="immich_search_metadata",
        description=(
            "Search assets using metadata filters: date range, type, location, camera model, "
            "person, album, tag, OCR text, filename. "
            "visibility defaults to 'timeline' if not specified — Immich v3 otherwise defaults to "
            "returning every visibility except 'locked', which would silently mix in archived and "
            "hidden assets. Pass visibility explicitly to search a specific state instead."
        ),
        annotations=ToolAnnotations(title="immich Metadata Search", readOnlyHint=True),
    )
    async def search_metadata(
        query: str | None = None,
        type: Annotated[_AssetType | None, Field(description="Filter by asset type")] = None,
        is_favorite: bool | None = None,
        visibility: Annotated[
            _Visibility | None, Field(description="Visibility state to search; defaults to 'timeline'")
        ] = "timeline",
        city: str | None = None,
        country: str | None = None,
        make: str | None = None,
        model: str | None = None,
        person_ids: Annotated[list[str] | None, Field(description="Restrict results to these person UUIDs")] = None,
        album_ids: Annotated[list[str] | None, Field(description="Restrict results to these album UUIDs")] = None,
        is_not_in_album: Annotated[bool | None, Field(description="Only include assets not in any album")] = None,
        tag_ids: Annotated[list[str] | None, Field(description="Restrict results to these tag UUIDs")] = None,
        ocr: Annotated[
            str | None, Field(description="Text recognized inside the image (OCR), not the filename")
        ] = None,
        with_exif: Annotated[bool, Field(description="Include EXIF metadata in the results")] = True,
        taken_after: Annotated[
            str | None, Field(description="ISO 8601 datetime with timezone, e.g. 2024-01-01T00:00:00.000Z "
            "(date-only 'YYYY-MM-DD' also accepted and expanded automatically)")
        ] = None,
        taken_before: Annotated[
            str | None, Field(description="ISO 8601 datetime with timezone, e.g. 2024-12-31T23:59:59.999Z "
            "(date-only 'YYYY-MM-DD' also accepted and expanded automatically)")
        ] = None,
        page: Annotated[int, Field(ge=1, description="Page number")] = 1,
        page_size: Annotated[int, Field(ge=1, le=1000, description="Results per page")] = 50,
    ) -> dict:
        body: dict = {"page": page, "size": page_size, "withExif": with_exif}
        if query:
            body["originalFileName"] = query
        if type:
            body["type"] = type
        if is_favorite is not None:
            body["isFavorite"] = is_favorite
        if visibility is not None:
            body["visibility"] = visibility
        if city:
            body["city"] = city
        if country:
            body["country"] = country
        if make:
            body["make"] = make
        if model:
            body["model"] = model
        if person_ids:
            body["personIds"] = person_ids
        if album_ids:
            body["albumIds"] = album_ids
        if is_not_in_album is not None:
            body["isNotInAlbum"] = is_not_in_album
        if tag_ids:
            body["tagIds"] = tag_ids
        if ocr:
            body["ocr"] = ocr
        if taken_after:
            body["takenAfter"] = normalize_datetime(taken_after)
        if taken_before:
            body["takenBefore"] = normalize_datetime(taken_before, end_of_day=True)
        client = get_client()
        result = await client.post("/api/search/metadata", json=body)
        return _add_web_url_to_items(result)

    @mcp.tool(
        name="immich_search_smart",
        description=(
            "Semantic search using CLIP/ML. Describe what you're looking for in natural language "
            "(e.g. 'sunset at the beach', 'birthday party'). "
            "visibility defaults to 'timeline' for the same reason as immich_search_metadata."
        ),
        annotations=ToolAnnotations(title="immich Smart Search", readOnlyHint=True),
    )
    async def search_smart(
        query: Annotated[str, Field(min_length=1, description="Natural language description of what to find")],
        type: Annotated[_AssetType | None, Field(description="Filter by asset type")] = None,
        is_favorite: bool | None = None,
        visibility: Annotated[
            _Visibility | None, Field(description="Visibility state to search; defaults to 'timeline'")
        ] = "timeline",
        page: Annotated[int, Field(ge=1, description="Page number")] = 1,
        page_size: Annotated[int, Field(ge=1, le=1000, description="Results per page")] = 50,
    ) -> dict:
        body: dict = {"query": query, "page": page, "size": page_size}
        if type:
            body["type"] = type
        if is_favorite is not None:
            body["isFavorite"] = is_favorite
        if visibility is not None:
            body["visibility"] = visibility
        client = get_client()
        result = await client.post("/api/search/smart", json=body)
        return _add_web_url_to_items(result)

    @mcp.tool(
        name="immich_search_explore",
        description="Get discovery data: popular places, recognized people, and notable things in your library.",
        annotations=ToolAnnotations(title="immich Explore Library", readOnlyHint=True, idempotentHint=True),
    )
    async def search_explore() -> list:
        client = get_client()
        return await client.get("/api/search/explore")
