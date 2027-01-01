"""Transport wiring: HTTP transports are protected, stdio is untouched."""

import pytest
from mcp.server.fastmcp import FastMCP
from starlette.testclient import TestClient

from immich_mcp import main as main_module
from immich_mcp.mcp_access import AccessJWTMiddleware

ACCESS_ENV = {
    "MCP_AUTH_MODE": "cloudflare-access",
    "CF_ACCESS_TEAM_DOMAIN": "https://example.cloudflareaccess.com",
    "CF_ACCESS_AUD": "a" * 64,
    "CF_ACCESS_CERTS_URL": "http://127.0.0.1:9/certs",
}


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for name in ("MCP_AUTH_MODE", "CF_ACCESS_TEAM_DOMAIN", "CF_ACCESS_AUD",
                 "CF_ACCESS_ALLOWED_EMAILS", "CF_ACCESS_CERTS_URL"):
        monkeypatch.delenv(name, raising=False)


def set_env(monkeypatch, env):
    for name, value in env.items():
        monkeypatch.setenv(name, value)


@pytest.mark.parametrize("transport", ["streamable-http", "sse"])
def test_http_app_requires_auth_mode(transport):
    with pytest.raises(RuntimeError, match="MCP_AUTH_MODE"):
        main_module.build_http_app(FastMCP("t"), transport)


@pytest.mark.parametrize("transport,path", [("streamable-http", "/mcp"), ("sse", "/sse")])
def test_http_app_rejects_requests_without_assertion(monkeypatch, transport, path):
    set_env(monkeypatch, ACCESS_ENV)
    app = main_module.build_http_app(FastMCP("t"), transport)

    assert isinstance(app, AccessJWTMiddleware)
    response = TestClient(app).get(path)
    assert response.status_code == 403
    assert "www-authenticate" not in response.headers


def test_disabled_mode_leaves_app_unwrapped(monkeypatch):
    monkeypatch.setenv("MCP_AUTH_MODE", "disabled")
    app = main_module.build_http_app(FastMCP("t"), "streamable-http")

    assert not isinstance(app, AccessJWTMiddleware)


def test_stdio_needs_no_auth_settings(monkeypatch):
    calls = []
    monkeypatch.setattr("sys.argv", ["immich-mcp"])
    monkeypatch.setattr(FastMCP, "run", lambda self, transport: calls.append(transport))
    monkeypatch.setattr(main_module.uvicorn, "run", lambda *a, **k: pytest.fail("HTTP server started"))

    main_module.main()

    assert calls == ["stdio"]


def test_http_main_serves_protected_app_without_proxy_headers(monkeypatch):
    set_env(monkeypatch, ACCESS_ENV)
    served = {}
    monkeypatch.setattr("sys.argv", ["immich-mcp", "--transport", "streamable-http"])
    monkeypatch.setattr(main_module.uvicorn, "run", lambda app, **kw: served.update(app=app, **kw))

    main_module.main()

    assert isinstance(served["app"], AccessJWTMiddleware)
    assert served["proxy_headers"] is False
    assert served["port"] == 8000
