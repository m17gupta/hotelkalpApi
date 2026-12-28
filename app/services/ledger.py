"""Kalp Ledger's private engine transport. BIZ remains the end-user authority."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from urllib.parse import urlparse

import httpx
from fastapi import HTTPException

from app.core.security import SessionContext


def ledger_configuration() -> dict:
    url = os.environ.get("KALP_LEDGER_WORKER_URL", "").rstrip("/")
    secret = os.environ.get("KALP_LEDGER_SERVICE_SECRET", "")
    public_base = os.environ.get("KALP_LEDGER_PUBLIC_API_BASE", "").rstrip("/")
    try:
        bindings = json.loads(os.environ.get("KALP_LEDGER_WORKSPACE_BINDINGS", "{}"))
        origins = json.loads(os.environ.get("KALP_LEDGER_ALLOWED_ORIGINS", "[]"))
    except ValueError as exc:
        raise HTTPException(503, "Ledger host configuration is invalid") from exc
    parsed = urlparse(url)
    if (parsed.scheme != "http" or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}
            or parsed.username or parsed.password or parsed.path or parsed.query or parsed.fragment
            or len(secret) < 32 or not isinstance(bindings, dict) or not isinstance(origins, list)):
        raise HTTPException(503, "Ledger private worker is not configured")
    public_url = urlparse(public_base)
    if f"{public_url.scheme}://{public_url.netloc}" not in origins or public_url.username or public_url.password or public_url.query or public_url.fragment:
        raise HTTPException(503, "Ledger's public download URL is not configured")
    return {"url": url, "secret": secret, "bindings": bindings, "origins": origins, "publicApiBase": public_base}


def workspace_principal(session: SessionContext, config: dict, access: dict | None = None) -> dict:
    if not session.user_id:
        raise HTTPException(401, "Authentication required")
    if "finance.workspace.access" not in (session.permissions or []):
        raise HTTPException(403, "Ledger workspace access is not assigned")
    local_business = os.environ.get("KALP_LEDGER_LOCAL_BUSINESS_ID")
    if local_business and str(session.tenant_id) != local_business:
        raise HTTPException(403, "This local Ledger is restricted to the selected business")
    workspace_id = config["bindings"].get(str(session.tenant_id))
    legacy = isinstance(workspace_id, str)
    if not workspace_id and access:
        workspace_id = "biz_" + access["businessId"]
    if not session.tenant_id or session.tenant_id == "platform_control" or not isinstance(workspace_id, str) or not workspace_id:
        raise HTTPException(409, "Select a Business with a configured Ledger workspace")
    # Financial profile/year authorization is additionally enforced by the engine.
    # No host role is translated into module administrator or owner grants.
    return {"issuer": "kalp-business-api", "tenantId": workspace_id, "actorId": str(session.user_id), "sourceBaseUrl": config["publicApiBase"] + "/source", **({"hostAccess": {**access, "managedBusiness": not legacy}} if access else {})}


def signed_headers(config: dict, principal: dict, method: str, path: str, body: bytes) -> dict[str, str]:
    stamp, nonce = str(int(time.time() * 1000)), secrets.token_hex(16)
    context = base64.urlsafe_b64encode(json.dumps(principal, separators=(",", ":")).encode()).decode().rstrip("=")
    message = "\n".join([stamp, nonce, context, method, path, hashlib.sha256(body).hexdigest()])
    signature = hmac.new(config["secret"].encode(), message.encode(), hashlib.sha256).hexdigest()
    return {"x-ledger-timestamp": stamp, "x-ledger-nonce": nonce, "x-ledger-context": context, "x-ledger-signature": signature}


async def forward_ledger(*, session: SessionContext, method: str, path: str, body: bytes, origin: str | None, access: dict | None = None) -> httpx.Response:
    config = ledger_configuration()
    principal = workspace_principal(session, config, access)
    return await forward_principal(config, principal, method, path, body, origin)


async def forward_module_rules(*, session: SessionContext, method: str, action: str, body: bytes, origin: str | None) -> httpx.Response:
    if not session.user_id or "finance.module.manage" not in (session.permissions or []):
        raise HTTPException(403, "Ledger module permission required")
    if action not in {"tax-rules", "tax-rule-save", "tax-rule-status", "tax-rule-preview"}:
        raise HTTPException(404, "Unknown rule operation")
    principal = {"issuer": "kalp-business-api", "tenantId": "platform-ledger-rules",
                 "actorId": str(session.user_id), "platformAccess": {"permissions": ["finance.module.manage"]}}
    return await forward_principal(ledger_configuration(), principal, method, "/ledger/v1/module/" + action, body, origin)


async def forward_principal(config: dict, principal: dict, method: str, path: str, body: bytes, origin: str | None) -> httpx.Response:
    if method == "POST" and origin not in config["origins"]:
        raise HTTPException(403, "Ledger request origin denied")
    headers = signed_headers(config, principal, method, path, body)
    headers["content-type"] = "application/json"
    if origin:
        headers["origin"] = origin
    try:
        async with httpx.AsyncClient(timeout=150 if "/lifecycle/" in path else 40, follow_redirects=False, trust_env=False) as client:
            return await client.request(method, config["url"] + path, content=body, headers=headers)
    except httpx.HTTPError as exc:
        raise HTTPException(503, "Ledger private worker is unavailable; retry or continue when the service is restored") from exc
