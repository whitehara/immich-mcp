import pytest

from immich_mcp.tools import tags

from .conftest import get_annotations, get_fn


@pytest.fixture
def registered(mcp, patch_client):
    tags.register(mcp)
    return mcp, patch_client


@pytest.mark.asyncio
async def test_list_tags(registered):
    mcp, client = registered
    client.get.return_value = [{"id": "t1", "name": "Travel"}]

    result = await get_fn(mcp, "immich_tags_list")()

    client.get.assert_called_once_with("/api/tags")
    assert result[0]["name"] == "Travel"


@pytest.mark.asyncio
async def test_get_tag(registered):
    mcp, client = registered
    client.get.return_value = {"id": "t1", "name": "Travel"}

    result = await get_fn(mcp, "immich_tags_get")("t1")

    client.get.assert_called_once_with("/api/tags/t1")
    assert result["id"] == "t1"


@pytest.mark.asyncio
async def test_create_tag_minimal(registered):
    mcp, client = registered
    client.post.return_value = {"id": "t2", "name": "Travel/Japan"}

    await get_fn(mcp, "immich_tags_create")("Travel/Japan")

    client.post.assert_called_once_with("/api/tags", json={"name": "Travel/Japan"})


@pytest.mark.asyncio
async def test_create_tag_with_color(registered):
    mcp, client = registered
    client.post.return_value = {}

    await get_fn(mcp, "immich_tags_create")("Travel", color="#FF5733")

    _, kwargs = client.post.call_args
    assert kwargs["json"]["color"] == "#FF5733"


@pytest.mark.asyncio
async def test_update_tag_color(registered):
    mcp, client = registered
    client.put.return_value = {}

    await get_fn(mcp, "immich_tags_update")("t1", color="#FF5733")

    client.put.assert_called_once_with("/api/tags/t1", json={"color": "#FF5733"})


@pytest.mark.asyncio
async def test_update_tag_clear_color(registered):
    mcp, client = registered
    client.put.return_value = {}

    await get_fn(mcp, "immich_tags_update")("t1", color=None)

    client.put.assert_called_once_with("/api/tags/t1", json={"color": None})


@pytest.mark.asyncio
async def test_update_tag_rejects_invalid_color(registered):
    from mcp.server.fastmcp.exceptions import ToolError

    mcp, client = registered
    tool = mcp._tool_manager.get_tool("immich_tags_update")

    with pytest.raises(ToolError):
        await tool.run({"tag_id": "t1", "color": "not-a-color"})

    client.put.assert_not_called()


@pytest.mark.asyncio
async def test_assets_add(registered):
    mcp, client = registered
    client.put.return_value = [{"id": "asset-1", "success": True}]

    result = await get_fn(mcp, "immich_tags_assets_add")("t1", ["asset-1"])

    client.put.assert_called_once_with("/api/tags/t1/assets", json={"ids": ["asset-1"]})
    assert result["success_count"] == 1
    assert result["failed"] == []


@pytest.mark.asyncio
async def test_assets_remove_dry_run(registered):
    mcp, client = registered

    result = await get_fn(mcp, "immich_tags_assets_remove")("t1", ["asset-1"])

    client.delete.assert_not_called()
    assert result["dry_run"] is True


@pytest.mark.asyncio
async def test_assets_remove_executes(registered):
    mcp, client = registered
    client.delete.return_value = [{"id": "asset-1", "success": True}]

    result = await get_fn(mcp, "immich_tags_assets_remove")("t1", ["asset-1"], dry_run=False)

    client.delete.assert_called_once_with("/api/tags/t1/assets", json={"ids": ["asset-1"]})
    assert result["success_count"] == 1


@pytest.mark.asyncio
async def test_assets_remove_reports_failures(registered):
    mcp, client = registered
    client.delete.return_value = [{"id": "asset-1", "success": False, "error": "not_found"}]

    result = await get_fn(mcp, "immich_tags_assets_remove")("t1", ["asset-1"], dry_run=False)

    assert result["success_count"] == 0
    assert result["failed"] == [{"id": "asset-1", "success": False, "error": "not_found"}]


@pytest.mark.asyncio
async def test_bulk_assign(registered):
    mcp, client = registered
    client.put.return_value = {"count": 2}

    result = await get_fn(mcp, "immich_tags_bulk_assign")(["asset-1", "asset-2"], ["t1"])

    client.put.assert_called_once_with(
        "/api/tags/assets", json={"assetIds": ["asset-1", "asset-2"], "tagIds": ["t1"]}
    )
    assert result["count"] == 2


def test_assets_remove_is_destructive(registered):
    mcp, _ = registered
    ann = get_annotations(mcp, "immich_tags_assets_remove")
    assert ann.destructiveHint is True
    assert ann.idempotentHint is True


def test_assets_add_is_idempotent(registered):
    mcp, _ = registered
    ann = get_annotations(mcp, "immich_tags_assets_add")
    assert ann.idempotentHint is True


@pytest.mark.asyncio
async def test_delete_tag(registered):
    mcp, client = registered

    result = await get_fn(mcp, "immich_tags_delete")("t1")

    client.delete.assert_called_once_with("/api/tags/t1")
    assert result["deleted"] == "t1"


def test_delete_is_destructive(registered):
    mcp, _ = registered
    ann = get_annotations(mcp, "immich_tags_delete")
    assert ann.destructiveHint is True
    assert ann.idempotentHint is True


def test_list_is_readonly(registered):
    mcp, _ = registered
    ann = get_annotations(mcp, "immich_tags_list")
    assert ann.readOnlyHint is True
