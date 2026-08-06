import httpx
import pytest

from immich_mcp.client import ImmichClient


def _client_with_transport(transport: httpx.MockTransport) -> ImmichClient:
    client = ImmichClient()
    client._http = httpx.AsyncClient(
        base_url="https://immich.test",
        headers={"x-api-key": "super-secret-key", "Accept": "application/json"},
        transport=transport,
    )
    return client


@pytest.mark.asyncio
async def test_error_body_included_in_exception_message():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"message": "Validation failed", "errors": [{"path": ["comment"]}]})

    client = _client_with_transport(httpx.MockTransport(handler))

    with pytest.raises(httpx.HTTPStatusError) as exc_info:
        await client.get("/api/activities")

    assert "Validation failed" in str(exc_info.value)


@pytest.mark.asyncio
async def test_error_message_does_not_leak_api_key():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"message": "Unauthorized"})

    client = _client_with_transport(httpx.MockTransport(handler))

    with pytest.raises(httpx.HTTPStatusError) as exc_info:
        await client.get("/api/activities")

    assert "super-secret-key" not in str(exc_info.value)


@pytest.mark.asyncio
async def test_error_body_is_truncated_to_2000_chars():
    long_body = "x" * 5000

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text=long_body)

    client = _client_with_transport(httpx.MockTransport(handler))

    with pytest.raises(httpx.HTTPStatusError) as exc_info:
        await client.get("/api/activities")

    body_in_message = str(exc_info.value).split("Response body: ", 1)[1]
    assert len(body_in_message) <= 2000


@pytest.mark.asyncio
async def test_success_response_still_returns_json():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"id": "asset-1"})

    client = _client_with_transport(httpx.MockTransport(handler))

    result = await client.get("/api/assets/asset-1")

    assert result == {"id": "asset-1"}
