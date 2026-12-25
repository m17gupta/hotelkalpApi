"""
In-process ASGI HTTP client, per-user session cache, and smart business/tenant
resolver for the embedded Kalp Business API MCP server.
"""

from __future__ import annotations

import hashlib
import json
import base64
import os
from dataclasses import dataclass, field
from typing import Any

import httpx

from app.mcp.oauth import (
    current_kalp_token,
    current_user_email,
    current_user_role,
    get_redis_client,
)
from app.mcp.tool_registry import active_public_tool, policy_for, remote_connection

API_BASE_URL = os.getenv("KALP_API_BASE_URL", "http://kalp-internal").rstrip("/")
DEFAULT_EMAIL = os.getenv("KALP_ADMIN_EMAIL", "")
DEFAULT_PASSWORD = os.getenv("KALP_ADMIN_PASSWORD", "")


@dataclass
class _SessionState:
    access_token: str | None = None
    user_email: str | None = None
    role: str | None = None
    tenants_by_token: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    me_by_token: dict[str, dict[str, Any]] = field(default_factory=dict)
    selected_tenant_by_token: dict[str, dict[str, Any]] = field(default_factory=dict)
    openapi_spec: dict[str, Any] | None = None
    http_client: httpx.AsyncClient | None = None
    asgi_app: Any = None


_state = _SessionState()


def set_asgi_app(app: Any) -> None:
    """Bind the host FastAPI app so MCP calls run in-process over ASGITransport."""
    _state.asgi_app = app
    if _state.http_client is not None and not _state.http_client.is_closed:
        _state.http_client = None


# Legacy disk caches contained underlying bearer tokens as keys. Do not load or
# persist them. Existing private process caches remain in memory; remote calls
# fetch fresh authority and use per-connection selection keys.


def get_http_client() -> httpx.AsyncClient:
    """Return a shared AsyncClient bound in-process to FastAPI when available."""
    if _state.http_client is None or _state.http_client.is_closed:
        if _state.asgi_app is not None:
            _state.http_client = httpx.AsyncClient(
                transport=httpx.ASGITransport(app=_state.asgi_app),
                base_url="http://kalp-internal",
                timeout=120.0,
            )
        else:
            _state.http_client = httpx.AsyncClient(base_url=API_BASE_URL, timeout=120.0)
    return _state.http_client


def _token_key(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()[:24]


def _redis_get_json(key: str) -> Any | None:
    r = get_redis_client()
    if r is None:
        return None
    try:
        raw = r.get(key)
        return json.loads(raw) if raw else None
    except Exception:
        return None


def _redis_set_json(key: str, value: Any, ttl: int) -> None:
    r = get_redis_client()
    if r is None:
        return
    try:
        r.setex(key, ttl, json.dumps(value))
    except Exception:
        pass


def _redis_delete(key: str) -> None:
    r = get_redis_client()
    if r is None:
        return
    try:
        r.delete(key)
    except Exception:
        pass


async def warm_user_cache(kalp_token: str) -> None:
    """Pre-fetch /platform/tenants in the background right after login."""
    if kalp_token in _state.tenants_by_token:
        return
    try:
        client = get_http_client()
        resp = await client.get(
            "/platform/tenants",
            headers={"Authorization": f"Bearer {kalp_token}"},
        )
        if resp.status_code == 200:
            data = resp.json()
            tenants = data.get("tenants", []) if isinstance(data, dict) else []
            _state.tenants_by_token[kalp_token] = tenants
            _redis_set_json(f"kalp_mcp:tenants:{_token_key(kalp_token)}", tenants, 300)
    except Exception:
        pass


async def authenticate(email: str, password: str) -> dict[str, Any]:
    """Authenticate against /auth/login for local/stdio sessions."""
    client = get_http_client()
    resp = await client.post("/auth/login", json={"email": email, "password": password})
    if resp.status_code >= 400:
        raise ValueError(f"Login failed ({resp.status_code}): {resp.text}")
    data = resp.json()

    token = data.get("access_token") or data.get("token")
    if not token:
        raise ValueError("Login succeeded but no access_token was returned.")

    user = data.get("user") or {}
    _state.access_token = token
    _state.user_email = user.get("email", email)
    _state.role = user.get("role")
    _state.tenants_by_token.pop(token, None)
    _state.me_by_token.pop(token, None)
    return {
        "authenticated": True,
        "email": _state.user_email,
        "role": _state.role,
    }


async def ensure_token() -> tuple[str, bool]:
    """Return (bearer_token, is_oauth_user_token)."""
    oauth_token = current_kalp_token.get()
    if oauth_token:
        return oauth_token, True
    if remote_connection.get() is not None:
        raise ValueError("Authentication required. Please sign in via OAuth.")
    if _state.access_token:
        return _state.access_token, False
    if DEFAULT_EMAIL and DEFAULT_PASSWORD:
        await authenticate(DEFAULT_EMAIL, DEFAULT_PASSWORD)
        if _state.access_token:
            return _state.access_token, False
    raise ValueError("Authentication required. Please sign in via OAuth.")


async def api_request(
    method: str,
    path: str,
    *,
    params: dict[str, Any] | None = None,
    json_body: dict[str, Any] | None = None,
    tenant_slug: str | None = None,
    tenant_id: str | None = None,
    extra_headers: dict[str, str] | None = None,
    accept_pdf: bool = False,
) -> dict[str, Any] | list[Any]:
    """Perform an authenticated request against kalp-business-api."""
    token, is_oauth = await ensure_token()
    clean_params = {k: v for k, v in (params or {}).items() if v is not None}

    def _build_headers(bearer: str) -> dict[str, str]:
        headers = {"Authorization": f"Bearer {bearer}"}
        if tenant_slug:
            headers["X-Tenant-Slug"] = tenant_slug
        if tenant_id:
            headers["X-Tenant-Id"] = str(tenant_id)
        if extra_headers:
            headers.update(extra_headers)
        return headers

    client = get_http_client()
    public_tool = active_public_tool.get()
    if public_tool and path not in {"/auth/me", "/auth/my-tenants", "/platform/tenants"}:
        if not tenant_id or not tenant_slug:
            raise ValueError("Select an authorized business before accessing business records.")
        policy = policy_for(public_tool, public=True)
        identity = await client.get("/auth/me", headers=_build_headers(token))
        if identity.status_code != 200 or not policy:
            raise ValueError("Business identity could not be verified.")
        identity_data = identity.json()
        permissions = identity_data.get("permissions") or [] if isinstance(identity_data, dict) else []
        if not isinstance(identity_data, dict) or str(identity_data.get("tenant_id")) != str(tenant_id):
            raise ValueError("Business scope could not be verified.")
        if policy.permissions and not any(permission in permissions for permission in policy.permissions):
            raise ValueError("Permission denied for this business operation.")
    resp = await client.request(
        method,
        path,
        params=clean_params,
        json=json_body,
        headers=_build_headers(token),
    )
    if resp.status_code == 401 and not is_oauth and DEFAULT_EMAIL and DEFAULT_PASSWORD:
        await authenticate(DEFAULT_EMAIL, DEFAULT_PASSWORD)
        resp = await client.request(
            method,
            path,
            params=clean_params,
            json=json_body,
            headers=_build_headers(_state.access_token or ""),
        )

    if resp.status_code >= 400:
        if remote_connection.get() is not None:
            raise ValueError(f"Business API returned HTTP {resp.status_code}. Check the selected business, permissions and input.")
        raise ValueError(f"API error {resp.status_code} on {method} {path}: {resp.text}")
    if not resp.content:
        return {"ok": True}
    if accept_pdf:
        if resp.headers.get('content-type', '').split(';')[0] != 'application/pdf' or not resp.content.startswith(b'%PDF-'):
            raise ValueError('The invoice endpoint did not return a PDF.')
        if len(resp.content) > 10_000_000:
            raise ValueError('Invoice PDF exceeds the supported download size.')
        return {'mimeType': 'application/pdf', 'base64': base64.b64encode(resp.content).decode('ascii')}
    return resp.json()


async def fetch_me(refresh: bool = False) -> dict[str, Any]:
    """Fetch /auth/me for the current authenticated user."""
    token, _ = await ensure_token()
    if remote_connection.get() is not None:
        data = await api_request("GET", "/auth/me")
        return data if isinstance(data, dict) else {}
    if not refresh and token in _state.me_by_token:
        return _state.me_by_token[token]
    data = await api_request("GET", "/auth/me")
    if isinstance(data, dict):
        _state.me_by_token[token] = data
        return data
    return {}


async def fetch_tenants(refresh: bool = False) -> list[dict[str, Any]]:
    """Fetch businesses/tenants accessible to the current authenticated user."""
    token, _ = await ensure_token()
    if remote_connection.get() is not None:
        data = await api_request("GET", "/auth/my-tenants")
        items = data.get("items", []) if isinstance(data, dict) else []
        return [{"id": item.get("id"), "slug": item.get("slug"),
                 "display_name": item.get("display_name") or item.get("name"),
                 "business_type": item.get("business_type") or item.get("businessType"),
                 "vertical_packs": item.get("vertical_packs") or item.get("vertical")}
                for item in items if isinstance(item, dict) and item.get("id") and item.get("slug")]
    if not refresh:
        if token in _state.tenants_by_token:
            return _state.tenants_by_token[token]
        cached = _redis_get_json(f"kalp_mcp:tenants:{_token_key(token)}")
        if isinstance(cached, list):
            _state.tenants_by_token[token] = cached
            return cached
    data = await api_request("GET", "/platform/tenants")
    tenants = data.get("tenants", []) if isinstance(data, dict) else []
    _state.tenants_by_token[token] = tenants
    _redis_set_json(f"kalp_mcp:tenants:{_token_key(token)}", tenants, 300)
    return tenants


def _matches_vertical(tenant: dict[str, Any], vertical: str | None) -> bool:
    if not vertical:
        return True
    v = vertical.lower()
    btype = str(tenant.get("business_type") or "").lower()
    packs = str(tenant.get("vertical_packs") or "").lower()
    flags = " ".join(str(f).lower() for f in (tenant.get("feature_flags") or []))
    combined = f"{btype} {packs} {flags}"
    if v == "hotel":
        return "hotel" in combined
    if v in {"ecommerce", "commerce"}:
        return "ecommerce" in combined or "commerce" in combined
    return True


async def resolve_business(
    business_name: str | None = None,
    *,
    vertical: str | None = None,
) -> dict[str, Any]:
    """Resolve target business from explicit name, pinned selection, or single-tenant auto-select."""
    tenants = await fetch_tenants()
    if not tenants:
        tenants = await fetch_tenants(refresh=True)

    if business_name and business_name.strip():
        query = business_name.strip().lower()
        exact = [
            t
            for t in tenants
            if query
            in {
                str(t.get("slug") or "").lower(),
                str(t.get("display_name") or "").lower(),
                str(t.get("name") or "").lower(),
                str(t.get("id") or "").lower(),
            }
        ]
        if len(exact) == 1:
            return exact[0]

        partial = [
            t
            for t in tenants
            if query in str(t.get("slug") or "").lower()
            or query in str(t.get("display_name") or "").lower()
            or query in str(t.get("name") or "").lower()
        ]
        if len(partial) == 1:
            return partial[0]
        if len(partial) > 1:
            options = [
                f"{t.get('display_name') or t.get('name')} (slug: {t.get('slug')})"
                for t in partial[:10]
            ]
            raise ValueError(
                f"Multiple businesses matched '{business_name}': {', '.join(options)}. "
                "Please ask the user to specify the exact business name or slug."
            )

        available = [
            f"{t.get('display_name') or t.get('name')} ({t.get('slug')})"
            for t in tenants[:15]
        ]
        raise ValueError(
            f"No business found matching '{business_name}'. "
            f"Available businesses: {', '.join(available) or 'none'}"
        )

    selected = await get_selected_business()
    if selected is not None:
        match = next((item for item in tenants if item.get("id") == selected.get("id") and item.get("slug") == selected.get("slug")), None)
        if match:
            return match
        await clear_selected_business()
        raise ValueError("The previously selected business is no longer accessible. Select a business again.")

    if len(tenants) == 1:
        return tenants[0]

    vertical_matches = [t for t in tenants if _matches_vertical(t, vertical)]
    if len(vertical_matches) == 1:
        return vertical_matches[0]

    candidates = vertical_matches or tenants
    if not candidates:
        raise ValueError("No accessible businesses found for the current user.")

    options = [
        f"{t.get('display_name') or t.get('name')} (slug: {t.get('slug')}, type: {t.get('business_type')})"
        for t in candidates[:20]
    ]
    label = f"{vertical} " if vertical else ""
    raise ValueError(
        f"You have access to multiple {label}businesses. "
        "Please ask the user which business/hotel they want to use and pass `business_name` "
        "(or call `select_business` to set a default for this session):\n- "
        + "\n- ".join(options)
    )


async def set_selected_business(business_name: str) -> dict[str, Any]:
    """Pin a business/tenant for the current authenticated user's session."""
    token, _ = await ensure_token()
    token = remote_connection.get() or token
    tenant = await resolve_business(business_name)
    _state.selected_tenant_by_token[token] = tenant
    _redis_set_json(f"kalp_mcp:selected:{_token_key(token)}", tenant, 8 * 3600)
    return tenant


async def get_selected_business() -> dict[str, Any] | None:
    """Return the currently pinned business for the current user, if any."""
    token, _ = await ensure_token()
    token = remote_connection.get() or token
    selected = _state.selected_tenant_by_token.get(token)
    if selected is not None:
        return selected
    cached = _redis_get_json(f"kalp_mcp:selected:{_token_key(token)}")
    if isinstance(cached, dict):
        _state.selected_tenant_by_token[token] = cached
        return cached
    return None


async def clear_selected_business() -> None:
    """Clear the pinned business for the current user."""
    token, _ = await ensure_token()
    token = remote_connection.get() or token
    _state.selected_tenant_by_token.pop(token, None)
    _redis_delete(f"kalp_mcp:selected:{_token_key(token)}")


async def fetch_openapi_spec(refresh: bool = False) -> dict[str, Any]:
    """Fetch and cache the kalp-business-api OpenAPI specification."""
    if _state.openapi_spec is not None and not refresh:
        return _state.openapi_spec
    if _state.asgi_app is not None:
        _state.openapi_spec = _state.asgi_app.openapi()
        return _state.openapi_spec
    client = get_http_client()
    resp = await client.get("/openapi.json")
    if resp.status_code >= 400:
        raise ValueError(f"Failed to fetch /openapi.json ({resp.status_code})")
    _state.openapi_spec = resp.json()
    return _state.openapi_spec


def tenant_headers(tenant: dict[str, Any]) -> dict[str, str | None]:
    return {
        "tenant_slug": tenant.get("slug"),
        "tenant_id": str(tenant["id"]) if tenant.get("id") is not None else None,
    }


def current_auth_summary() -> dict[str, Any]:
    return {
        "oauth_email": current_user_email.get(),
        "oauth_role": current_user_role.get(),
        "session_email": _state.user_email,
        "session_role": _state.role,
    }
