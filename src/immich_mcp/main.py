import argparse
import os

import uvicorn
from mcp.server.fastmcp import FastMCP

from .client import managed_client
from .mcp_access import ASGIApp, protect
from .prompts import register_all as register_prompts
from .tools import register_all as register_tools


def build_http_app(mcp: FastMCP, transport: str) -> ASGIApp:
    """The HTTP app for `transport`, wrapped in Cloudflare Access JWT verification.

    Raises RuntimeError when MCP_AUTH_MODE is unset or the configuration is invalid.
    """
    app = mcp.sse_app() if transport == "sse" else mcp.streamable_http_app()
    return protect(app, os.environ)


def main() -> None:
    parser = argparse.ArgumentParser(description="Immich MCP server")
    parser.add_argument(
        "--transport",
        choices=["stdio", "sse", "streamable-http"],
        default="stdio",
        help="Transport mode (default: stdio)",
    )
    parser.add_argument("--host", default="0.0.0.0", help="Host for HTTP transports")
    parser.add_argument("--port", type=int, default=8000, help="Port for HTTP transports")
    args = parser.parse_args()

    mcp = FastMCP(
        "immich-mcp",
        lifespan=managed_client,
        host=args.host,
        port=args.port,
        instructions=(
            "MCP server for Immich photo management. "
            "Provides tools for browsing, searching, organizing, and managing photos and videos. "
            "Includes duplicate detection and safe deletion workflows. "
            "Always use dry_run=true before executing destructive operations."
        ),
    )

    register_tools(mcp)
    register_prompts(mcp)

    if args.transport == "stdio":
        mcp.run(transport="stdio")
        return

    # proxy_headers=False: the client address must be the real peer, never X-Forwarded-For.
    uvicorn.run(
        build_http_app(mcp, args.transport),
        host=args.host,
        port=args.port,
        log_level=mcp.settings.log_level.lower(),
        proxy_headers=False,
    )


if __name__ == "__main__":
    main()
