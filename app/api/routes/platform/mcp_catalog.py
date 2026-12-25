"""Permission-gated read projection of the configured MCP registry."""
from datetime import datetime, timezone

from fastapi import APIRouter, Depends

from app.core.authz import require_permission
from app.core.security import SessionContext
from app.mcp.tool_registry import public_inventory

router = APIRouter()


@router.get("/mcp/catalog")
def mcp_catalog(session: SessionContext = Depends(require_permission("platform.audit.read"))):
    return {
        "contractVersion": "kalp.mcp.catalog.v1",
        "generatedAt": datetime.now(timezone.utc).isoformat(),
        "tools": public_inventory(),
    }
