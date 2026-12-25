"""
Lightweight MCP Streamable HTTP handler for FastMCP.
"""

from __future__ import annotations

from typing import Any

from mcp.server.fastmcp import FastMCP
from starlette.requests import Request
from starlette.responses import JSONResponse, Response


def _jsonrpc_error(req_id: Any, code: int, message: str) -> JSONResponse:
    return JSONResponse(
        {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}
    )


async def _handle_single_rpc(
    mcp: FastMCP, msg: dict[str, Any], session_id: str | None
) -> tuple[dict[str, Any] | None, dict[str, str]]:
    method = msg.get("method")
    req_id = msg.get("id")
    params = msg.get("params") or {}
    headers: dict[str, str] = {}

    if req_id is None:
        return None, headers

    if method == "initialize":
        client_proto = "2025-03-26"
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": client_proto,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": mcp.name, "version": "1.0.0"},
            },
        }, headers

    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}, headers

    if method == "tools/list":
        tools = await mcp.list_tools()
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "tools": [
                    t.model_dump(by_alias=True, exclude_none=True) for t in tools
                ]
            },
        }, headers

    if method == "tools/call":
        name = str(params.get("name") or "")
        arguments = params.get("arguments") or {}
        try:
            content = await mcp.call_tool(name, arguments)
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [
                        c.model_dump(by_alias=True, exclude_none=True) for c in content
                    ],
                    "isError": False,
                },
            }, headers
        except Exception as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": str(exc) if isinstance(exc, ValueError) else "Operation failed. Check your business, role and inputs."}],
                    "isError": True,
                },
            }, headers

    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }, headers


def make_streamable_http_endpoint(mcp: FastMCP):
    """Return a Starlette/FastAPI endpoint handling Streamable HTTP POST/DELETE."""

    async def handle_streamable_http(request: Request) -> Response:
        if request.method == "DELETE":
            return Response(status_code=200)

        try:
            payload = await request.json()
        except Exception:
            return _jsonrpc_error(None, -32700, "Parse error")

        session_id = request.headers.get("mcp-session-id")

        if isinstance(payload, list):
            responses = []
            headers: dict[str, str] = {}
            for item in payload:
                if isinstance(item, dict):
                    res, hdrs = await _handle_single_rpc(mcp, item, session_id)
                    headers.update(hdrs)
                    if res is not None:
                        responses.append(res)
            if not responses:
                return Response(status_code=202, headers=headers)
            return JSONResponse(responses, headers=headers)

        if not isinstance(payload, dict):
            return _jsonrpc_error(None, -32600, "Invalid Request")

        res, headers = await _handle_single_rpc(mcp, payload, session_id)
        if res is None:
            return Response(status_code=202, headers=headers)
        return JSONResponse(res, headers=headers)

    return handle_streamable_http
