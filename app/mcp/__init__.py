"""
Embedded MCP server integration for kalp-business-api.

Mounts OAuth 2.0 + PKCE endpoints, Streamable HTTP (/mcp, POST /sse), and
legacy SSE (GET /sse, /messages/) directly on the host FastAPI application.
"""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI
from starlette.routing import Mount, Route

# Ensure apps/api/.env and repo-root .env are loaded into os.environ for MCP settings.
_API_DIR = Path(__file__).resolve().parents[2]
load_dotenv(_API_DIR / ".env")
load_dotenv(_API_DIR.parent.parent / ".env")

from app.mcp.kalp_client import set_asgi_app
from app.mcp.oauth import (
    MCPBearerAuthMiddleware,
    OAuthStore,
    register_oauth_routes,
)
from app.mcp.streamable_http import make_streamable_http_endpoint
from app.mcp.tools import mcp
from app.mcp.public_approvals import register_approval_routes


def mount_mcp_on_fastapi(fastapi_app: FastAPI) -> None:
    """Attach MCP + OAuth endpoints and Bearer middleware to the FastAPI app."""
    if os.getenv("KALP_MCP_ENABLED", "true").strip().lower() not in {"1", "true", "yes", "on"}:
        return

    set_asgi_app(fastapi_app)
    configured_public_url = os.getenv("MCP_PUBLIC_URL", "").strip()

    store = OAuthStore()
    store.load()

    register_oauth_routes(
        fastapi_app,
        store=store,
        configured_public_url=configured_public_url,
    )
    register_approval_routes(fastapi_app, store, configured_public_url)

    streamable_endpoint = make_streamable_http_endpoint(mcp)
    fastapi_app.add_api_route("/mcp", streamable_endpoint, methods=["POST", "DELETE"], include_in_schema=False)
    fastapi_app.add_api_route("/sse", streamable_endpoint, methods=["POST", "DELETE"], include_in_schema=False)

    # The legacy SSE SDK session is not bound to the OAuth connection. Remote
    # clients use stateless Streamable HTTP until that binding is supported.
    if os.getenv("MCP_ENABLE_LEGACY_SSE", "false").lower() == "true":
        sse_subapp = mcp.sse_app()
        for route in sse_subapp.routes:
            if isinstance(route, Route) and route.path == "/sse":
                fastapi_app.add_api_route("/sse", route.endpoint, methods=["GET"], include_in_schema=False)
            elif isinstance(route, Mount) and route.path == "/messages":
                fastapi_app.mount("/messages", route.app)

    fastapi_app.add_middleware(
        MCPBearerAuthMiddleware,
        store=store,
        configured_public_url=configured_public_url,
    )
