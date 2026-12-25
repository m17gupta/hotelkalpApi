"""
OAuth 2.0 + PKCE Authorization Server & Bearer Middleware for embedded Kalp MCP.

Production features:
- Redis-backed multi-worker store and encrypted single-worker persistence.
- Strict `redirect_uri` allowlist on /authorize (prevents open redirects).
- Per-IP rate limiting on POST /authorize.
- OpenAI Apps domain verification endpoint (/.well-known/openai-apps-challenge).
"""

from __future__ import annotations

import base64
import contextvars
import hashlib
import html
import hmac
import json
import os
import re
import secrets
import tempfile
import time
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urlparse
from app.mcp.tool_registry import remote_connection
from app.core.credential_crypto import credential_cipher

import httpx
from fastapi import FastAPI
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import (
    HTMLResponse,
    JSONResponse,
    PlainTextResponse,
    RedirectResponse,
    Response,
)

current_kalp_token: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "current_kalp_token", default=None
)
current_user_email: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "current_user_email", default=None
)
current_user_role: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "current_user_role", default=None
)

_TRUSTED_CALLBACKS = {
    "https://chatgpt.com/connector_platform_oauth_redirect",
    "https://claude.ai/api/mcp/auth_callback",
    "https://antigravity.google/oauth-callback",
    "https://antigravity.google.com/oauth/callback",
}
_CHATGPT_CLIENT = "https://chatgpt.com/oauth/client.json"


_REDIS_BACKOFF_SECONDS = 30.0
_redis_unavailable_until: float = 0.0


def get_redis_client() -> Any | None:
    """Return a shared pooled Redis client if configured, else None.

    Reuses the process-wide connection pool from `app.db.redis.get_redis_client`
    instead of creating a new pool and issuing `PING` on every call.
    """
    global _redis_unavailable_until
    if time.monotonic() < _redis_unavailable_until:
        return None
    try:
        from app.core.config import get_settings
        from app.db.redis import get_redis_client as get_pooled_redis_client

        redis_url = (
            os.getenv("MCP_REDIS_URL")
            or get_settings().redis_url
            or ""
        ).strip()
        if not redis_url:
            return None
        return get_pooled_redis_client(redis_url)
    except Exception:
        _redis_unavailable_until = time.monotonic() + _REDIS_BACKOFF_SECONDS
        return None


def is_allowed_redirect_uri(redirect_uri: str) -> bool:
    """Check eligible callback URLs before exact per-client binding."""
    if not redirect_uri:
        return False
    try:
        parsed = urlparse(redirect_uri)
        port = parsed.port
    except Exception:
        return False
    if parsed.username or parsed.password or parsed.fragment or not parsed.hostname:
        return False
    host = (parsed.hostname or "").lower()
    if host in {"localhost", "127.0.0.1", "::1"} and parsed.scheme in {"http", "https"} and port:
        return True
    extras = {value.strip() for variable in ("MCP_ALLOWED_REDIRECT_URIS", "MCP_CHATGPT_REDIRECT_URIS") for value in os.getenv(variable, "").split(",") if value.strip()}
    return parsed.scheme == "https" and redirect_uri in (_TRUSTED_CALLBACKS | extras)


@dataclass
class _RegisteredClient:
    client_id: str
    client_secret: str | None
    redirect_uris: list[str]
    client_name: str = "MCP Client"
    auth_method: str = "none"


@dataclass
class _AuthCode:
    code: str
    client_id: str
    redirect_uri: str
    code_challenge: str
    code_challenge_method: str
    kalp_token: str
    email: str
    role: str | None
    expires_at: float
    resource: str = ""
    scope: str = "kalp:api"


@dataclass
class _OAuthToken:
    access_token: str
    refresh_token: str
    kalp_token: str
    email: str
    role: str | None
    expires_at: float
    client_id: str = ""
    resource: str = ""
    refresh_expires_at: float = 0
    connection_id: str = ""


def _cipher():
    from app.core.config import get_settings
    return credential_cipher(get_settings())


def _encode(record: dict[str, Any]) -> str:
    return _cipher().encrypt(json.dumps(record).encode()).decode()


def _decode(value: str) -> dict[str, Any]:
    return json.loads(_cipher().decrypt(value.encode()))


def _key(kind: str, identity: str) -> str:
    return f"kalp_mcp:v2:{kind}:{hashlib.sha256(identity.encode()).hexdigest()}"


def _configured_client(client_id: str) -> _RegisteredClient | None:
    if client_id == _CHATGPT_CLIENT:
        redirects = ["https://chatgpt.com/connector_platform_oauth_redirect"]
        redirects += [uri.strip() for uri in os.getenv("MCP_CHATGPT_REDIRECT_URIS", "").split(",") if uri.strip()]
        return _RegisteredClient(client_id, None, redirects, "ChatGPT", "none")
    try:
        entry = json.loads(os.getenv("MCP_OAUTH_CLIENTS_JSON", "{}")).get(client_id)
        if not isinstance(entry, dict):
            return None
        return _RegisteredClient(client_id, entry.get("client_secret"), entry["redirect_uris"], entry.get("client_name", "MCP Client"), entry.get("token_endpoint_auth_method", "none"))
    except (ValueError, KeyError, TypeError, AttributeError):
        return None


def _client_redirect_matches(client: _RegisteredClient, uri: str) -> bool:
    # A loopback port is bound to the exact current registered URI by DCR.
    return uri in client.redirect_uris and is_allowed_redirect_uri(uri)


@dataclass
class OAuthStore:
    store_path: Path = field(
        default_factory=lambda: Path(os.getenv("MCP_OAUTH_STORE_PATH", ".mcp_oauth_store.json"))
    )
    clients: dict[str, _RegisteredClient] = field(default_factory=dict)
    codes: dict[str, _AuthCode] = field(default_factory=dict)
    tokens: dict[str, _OAuthToken] = field(default_factory=dict)
    refresh_tokens: dict[str, _OAuthToken] = field(default_factory=dict)
    redis: Any | None = None
    unavailable: bool = False
    _rate_hits: dict[str, list[float]] = field(default_factory=lambda: defaultdict(list))

    def load(self) -> None:
        from app.core.config import get_settings

        self.redis = get_redis_client()
        production = get_settings().env.lower() in {"production", "prod"}
        requires_redis = production or os.getenv("MCP_REQUIRE_REDIS", "false").lower() in {"1", "true", "yes", "on"}
        self.unavailable = self.redis is None and requires_redis
        if self.redis is not None or self.unavailable:
            return
        if not self.store_path.exists():
            return
        try:
            raw = _decode(self.store_path.read_text(encoding="utf-8"))
        except Exception:
            return
        for cid, c in (raw.get("clients") or {}).items():
            self.clients[cid] = _RegisteredClient(**c)
        now = time.time()
        for tok, t in (raw.get("tokens") or {}).items():
            if t.get("expires_at", 0) > now:
                self.tokens[tok] = _OAuthToken(**t)
        for rt, t in (raw.get("refresh_tokens") or {}).items():
            if t.get("refresh_expires_at", 0) > now:
                self.refresh_tokens[rt] = _OAuthToken(**t)

    def _save_file(self) -> None:
        if self.redis is not None:
            return
        now = time.time()
        data = {
            "clients": {k: asdict(v) for k, v in self.clients.items()},
            "tokens": {
                k: asdict(v) for k, v in self.tokens.items() if v.expires_at > now
            },
            "refresh_tokens": {k: asdict(v) for k, v in self.refresh_tokens.items() if v.refresh_expires_at > now},
        }
        self.store_path.parent.mkdir(parents=True, exist_ok=True)
        fd, temp = tempfile.mkstemp(dir=self.store_path.parent, prefix=".mcp-secure-")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(_encode(data))
            os.replace(temp, self.store_path)
        finally:
            if os.path.exists(temp):
                os.unlink(temp)

    def save_client(self, client: _RegisteredClient) -> None:
        if self.redis is not None:
            self.redis.setex(_key("client", client.client_id), 30 * 86400, _encode(asdict(client)))
            return
        self.clients[client.client_id] = client
        self._save_file()

    def get_client(self, client_id: str) -> _RegisteredClient | None:
        configured = _configured_client(client_id)
        if configured:
            return configured
        if self.redis is not None:
            raw = self.redis.get(_key("client", client_id))
            return _RegisteredClient(**_decode(raw)) if raw else None
        return self.clients.get(client_id)

    def save_code(self, auth_code: _AuthCode) -> None:
        if self.redis is not None:
            self.redis.setex(_key("code", auth_code.code), 300, _encode(asdict(auth_code)))
            return
        self.codes[auth_code.code] = auth_code

    def pop_code(self, code: str) -> _AuthCode | None:
        if self.redis is not None:
            raw = self.redis.getdel(_key("code", code))
            return _AuthCode(**_decode(raw)) if raw else None
        return self.codes.pop(code, None)

    def save_token(self, tok: _OAuthToken) -> None:
        if self.redis is not None:
            encoded = _encode(asdict(tok))
            with self.redis.pipeline(transaction=True) as pipe:
                pipe.setex(_key("token", tok.access_token), max(1, int(tok.expires_at - time.time())), encoded)
                pipe.setex(_key("refresh", tok.refresh_token), max(1, int(tok.refresh_expires_at - time.time())), encoded)
                pipe.execute()
            return
        self.tokens[tok.access_token] = tok
        self.refresh_tokens[tok.refresh_token] = tok
        self._save_file()

    def get_token(self, access_token: str) -> _OAuthToken | None:
        if self.redis is not None:
            raw = self.redis.get(_key("token", access_token))
            tok = _OAuthToken(**_decode(raw)) if raw else None
        else:
            tok = self.tokens.get(access_token)
        return tok if tok and tok.expires_at > time.time() else None

    def get_refresh_token(self, refresh_token: str) -> _OAuthToken | None:
        if self.redis is not None:
            raw = self.redis.get(_key("refresh", refresh_token))
            tok = _OAuthToken(**_decode(raw)) if raw else None
        else:
            tok = self.refresh_tokens.get(refresh_token)
        return tok if tok and tok.refresh_expires_at > time.time() else None

    def consume_refresh(self, refresh_token: str) -> _OAuthToken | None:
        if self.redis is not None:
            raw = self.redis.getdel(_key("refresh", refresh_token))
            return _OAuthToken(**_decode(raw)) if raw else None
        return self.refresh_tokens.pop(refresh_token, None)

    def revoke(self, record: _OAuthToken) -> None:
        if self.redis is not None:
            self.redis.delete(_key("token", record.access_token), _key("refresh", record.refresh_token))
            return
        self.tokens.pop(record.access_token, None)
        self.refresh_tokens.pop(record.refresh_token, None)
        self._save_file()

    def check_rate_limit(self, key: str, limit: int = 15, window_sec: int = 60) -> bool:
        """Return True if under rate limit, False if exceeded."""
        if self.redis is not None:
            try:
                rkey = f"kalp_mcp:rl:{key}"
                script = (
                    "local c = redis.call('INCR', KEYS[1]) "
                    "if c == 1 then redis.call('EXPIRE', KEYS[1], ARGV[1]) end "
                    "return c"
                )
                count = self.redis.eval(script, 1, rkey, int(window_sec))
                return int(count) <= limit
            except Exception:
                return False
        now = time.time()
        # Prune expired keys periodically to keep in-memory fallback bounded.
        if len(self._rate_hits) > 1024:
            stale = [k for k, ts in self._rate_hits.items() if not ts or (now - ts[-1] >= window_sec)]
            for k in stale:
                self._rate_hits.pop(k, None)
        hits = [t for t in self._rate_hits[key] if now - t < window_sec]
        hits.append(now)
        self._rate_hits[key] = hits
        return len(hits) <= limit


def _public_base_url(request: Request, configured_public_url: str = "") -> str:
    if configured_public_url:
        parsed = urlparse(configured_public_url)
        return f"{parsed.scheme}://{parsed.netloc}"
    proto = request.headers.get("x-forwarded-proto") or request.url.scheme or "http"
    host = (
        request.headers.get("x-forwarded-host")
        or request.headers.get("host")
        or request.url.netloc
    )
    return f"{proto}://{host}".rstrip("/")


def _verify_pkce_s256(code_verifier: str, code_challenge: str) -> bool:
    digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
    expected = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return secrets.compare_digest(expected, code_challenge)


def _render_login_html(*, params: dict[str, str], error: str | None = None) -> str:
    hidden_fields = "\n".join(
        f'<input type="hidden" name="{html.escape(k)}" value="{html.escape(v)}" />'
        for k, v in params.items()
    )
    error_html = f'<div class="err">{html.escape(error)}</div>' if error else ""
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Sign in — Kalp Business MCP</title>
  <style>
    body {{
      font-family: system-ui, -apple-system, sans-serif;
      background: #0f172a;
      color: #f8fafc;
      display: flex;
      align-items: center;
      justify-content: center;
      min-height: 100vh;
      margin: 0;
    }}
    .card {{
      background: #1e293b;
      border: 1px solid #334155;
      border-radius: 12px;
      padding: 28px;
      width: 100%;
      max-width: 380px;
      box-shadow: 0 20px 40px rgba(0, 0, 0, 0.35);
    }}
    h1 {{ font-size: 20px; margin: 0 0 6px; }}
    p {{ font-size: 13px; color: #94a3b8; margin: 0 0 20px; }}
    label {{ display: block; font-size: 13px; margin-bottom: 6px; color: #cbd5e1; }}
    input[type="email"], input[type="password"] {{
      width: 100%;
      box-sizing: border-box;
      padding: 10px 12px;
      border-radius: 8px;
      border: 1px solid #475569;
      background: #0f172a;
      color: #f8fafc;
      margin-bottom: 14px;
      font-size: 14px;
    }}
    button {{
      width: 100%;
      padding: 11px;
      border: none;
      border-radius: 8px;
      background: #3b82f6;
      color: #fff;
      font-weight: 600;
      font-size: 14px;
      cursor: pointer;
    }}
    button:hover {{ background: #2563eb; }}
    .err {{
      background: rgba(239, 68, 68, 0.15);
      border: 1px solid #ef4444;
      color: #fecaca;
      padding: 10px 12px;
      border-radius: 8px;
      font-size: 13px;
      margin-bottom: 14px;
    }}
  </style>
</head>
<body>
  <div class="card">
    <h1>Sign in to Kalp</h1>
    <p>Sign in to grant the connected MCP client access according to your Kalptree permissions. Your password stays on Kalptree.</p>
    {error_html}
    <form method="post" action="/authorize">
      {hidden_fields}
      <label for="email">Email</label>
      <input id="email" name="email" type="email" required autocomplete="email" placeholder="you@company.com" />
      <label for="password">Password</label>
      <input id="password" name="password" type="password" required autocomplete="current-password" />
      <button type="submit">Sign In &amp; Authorize</button>
    </form>
  </div>
</body>
</html>"""


class MCPBearerAuthMiddleware(BaseHTTPMiddleware):
    """Protect only MCP endpoints (/sse, /mcp, /messages) with OAuth Bearer tokens."""

    def __init__(self, app: Any, store: OAuthStore, configured_public_url: str = "") -> None:
        super().__init__(app)
        self.store = store
        self.configured_public_url = configured_public_url

    async def dispatch(self, request: Request, call_next: Any) -> Response:
        path = request.url.path
        protected = path in {"/sse", "/mcp"} or path.startswith("/messages")
        if self.store.unavailable and (protected or path in {"/authorize", "/token", "/register", "/revoke"} or path.startswith("/mcp/approve/")):
            return JSONResponse({"error": "temporarily_unavailable"}, status_code=503)
        if not protected:
            return await call_next(request)

        auth_header = request.headers.get("authorization") or ""
        token_value = ""
        if auth_header.lower().startswith("bearer "):
            token_value = auth_header[7:].strip()

        base = _public_base_url(request, self.configured_public_url)
        resource_path = "/mcp" if path == "/mcp" else "/sse"
        try:
            record = self.store.get_token(token_value) if token_value else None
        except Exception:
            return JSONResponse({"error": "temporarily_unavailable"}, status_code=503)
        if not record or record.resource != f"{base}{resource_path}":
            return JSONResponse(
                {"error": "unauthorized", "error_description": "Valid Bearer token required."},
                status_code=401,
                headers={
                    "WWW-Authenticate": (
                        f'Bearer resource_metadata="{base}/.well-known/oauth-protected-resource{resource_path}"'
                    )
                },
            )

        t1 = current_kalp_token.set(record.kalp_token)
        t2 = current_user_email.set(record.email)
        t3 = current_user_role.set(record.role)
        t4 = remote_connection.set(record.connection_id or hashlib.sha256(token_value.encode()).hexdigest())
        try:
            return await call_next(request)
        finally:
            current_kalp_token.reset(t1)
            current_user_email.reset(t2)
            current_user_role.reset(t3)
            remote_connection.reset(t4)


def register_oauth_routes(
    fastapi_app: FastAPI,
    *,
    store: OAuthStore,
    configured_public_url: str = "",
) -> None:
    """Register OAuth 2.0 + PKCE and domain verification endpoints on FastAPI."""

    async def protected_resource_metadata(request: Request) -> JSONResponse:
        base = _public_base_url(request, configured_public_url)
        suffix = "/sse" if request.url.path.endswith("/sse") else "/mcp"
        return JSONResponse(
            {
                "resource": f"{base}{suffix}",
                "authorization_servers": [base],
                "bearer_methods_supported": ["header"],
                "scopes_supported": ["kalp:api"],
            }
        )

    async def auth_server_metadata(request: Request) -> JSONResponse:
        base = _public_base_url(request, configured_public_url)
        return JSONResponse(
            {
                "issuer": base,
                "authorization_endpoint": f"{base}/authorize",
                "token_endpoint": f"{base}/token",
                "registration_endpoint": f"{base}/register",
                "response_types_supported": ["code"],
                "grant_types_supported": ["authorization_code", "refresh_token"],
                "code_challenge_methods_supported": ["S256"],
                "authorization_response_iss_parameter_supported": True,
                "revocation_endpoint": f"{base}/revoke",
                "token_endpoint_auth_methods_supported": [
                    "none",
                    "client_secret_post",
                    "client_secret_basic",
                ],
                "scopes_supported": ["kalp:api"],
            }
        )

    async def openai_domain_challenge(_request: Request) -> Response:
        token = os.getenv("MCP_OPENAI_VERIFICATION_TOKEN", "").strip()
        if not token:
            return PlainTextResponse("Verification token not configured.", status_code=404)
        return PlainTextResponse(token, status_code=200)

    async def mcp_privacy_policy(_request: Request) -> HTMLResponse:
        return HTMLResponse(
            """<!DOCTYPE html>
<html lang="en">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Privacy Policy — Kalptree MCP</title>
<style>body{font-family:system-ui,sans-serif;max-width:760px;margin:40px auto;padding:0 20px;line-height:1.6;color:#1e293b}h1,h2{color:#0f172a}</style></head>
<body>
<h1>Privacy Policy — Kalptree Business MCP</h1>
<p><strong>Effective Date:</strong> December 2026</p>
<p>Kalptree Business MCP connects your Kalptree account to ChatGPT and compatible MCP clients via OAuth 2.0 + PKCE.</p>
<h2>1. Data Accessed</h2>
<p>When you sign in, the MCP server accesses only the businesses, ecommerce catalog/orders, hotel bookings/rooms, and CMS content that your authenticated Kalptree account is authorized to view or manage.</p>
<h2>2. Authentication &amp; Tokens</h2>
<p>Passwords are verified by Kalptree's authentication service and are not stored by the MCP connector. OAuth credentials are encrypted in server storage and limited to the authenticated Kalptree session. Access tokens last up to one hour, and a refresh token expires no later than the underlying Kalptree session.</p>
<h2>3. Data Usage &amp; Sharing</h2>
<p>We do not sell, rent, or share your business data with third parties. Data is transmitted solely to execute the tools you explicitly invoke in your AI client.</p>
<h2>4. Data Retention</h2>
<p>The MCP connector retrieves records from your Kalptree business. OAuth credentials expire no later than the underlying session; refresh rotates tokens and requires an active business session. Business selections are connection-scoped. Destructive-operation approvals expire after five minutes, and security and approval audit records are retained under Kalptree's existing audit policy. Underlying business records remain in your Kalptree account.</p>
<h2>5. Revocation &amp; Deletion</h2>
<p>Disconnect the connector in your AI client or revoke its OAuth credentials. For data deletion or support inquiries, contact <a href="mailto:support@kalptree.xyz">support@kalptree.xyz</a>.</p>
</body></html>"""
        )

    async def mcp_terms_of_service(_request: Request) -> HTMLResponse:
        return HTMLResponse(
            """<!DOCTYPE html>
<html lang="en">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Terms of Service — Kalptree MCP</title>
<style>body{font-family:system-ui,sans-serif;max-width:760px;margin:40px auto;padding:0 20px;line-height:1.6;color:#1e293b}h1,h2{color:#0f172a}</style></head>
<body>
<h1>Terms of Service — Kalptree Business MCP</h1>
<p><strong>Effective Date:</strong> December 2026</p>
<h2>1. Acceptance of Terms</h2>
<p>By connecting and using the Kalptree Business MCP integration, you agree to use it only with Kalptree accounts and businesses you are authorized to access.</p>
<h2>2. Authorized Actions &amp; Responsibility</h2>
<p>Actions performed through ChatGPT or other MCP clients (including creating, updating, or deleting products, orders, hotel bookings, or CMS pages) modify live business data according to your account permissions. You are responsible for reviewing confirmation prompts before approving write or destructive actions.</p>
<h2>3. Availability</h2>
<p>The service is provided on an as-available basis and requires an active Kalptree account.</p>
<h2>4. Contact</h2>
<p>For questions or support, contact <a href="mailto:support@kalptree.xyz">support@kalptree.xyz</a>.</p>
</body></html>"""
        )

    async def register_client(request: Request) -> JSONResponse:
        body = await request.json()
        redirect_uris = body.get("redirect_uris") or []
        if not isinstance(redirect_uris, list) or not redirect_uris:
            return JSONResponse(
                {"error": "invalid_client_metadata", "error_description": "redirect_uris required."},
                status_code=400,
            )
        if not all(is_allowed_redirect_uri(str(u)) for u in redirect_uris):
            return JSONResponse(
                {"error": "invalid_redirect_uri", "error_description": "Untrusted redirect_uri."},
                status_code=400,
            )
        client_id = f"kalp_mcp_{secrets.token_urlsafe(16)}"
        auth_method = body.get("token_endpoint_auth_method", "none")
        if auth_method not in {"none", "client_secret_post", "client_secret_basic"}:
            return JSONResponse({"error": "invalid_client_metadata"}, status_code=400)
        client_secret = secrets.token_urlsafe(24) if auth_method != "none" else None
        client = _RegisteredClient(
            client_id=client_id,
            client_secret=client_secret,
            redirect_uris=[str(u) for u in redirect_uris],
            client_name=str(body.get("client_name") or "MCP Client"),
            auth_method=auth_method,
        )
        store.save_client(client)
        resp: dict[str, Any] = {
            "client_id": client.client_id,
            "redirect_uris": client.redirect_uris,
            "client_name": client.client_name,
            "token_endpoint_auth_method": auth_method,
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
        }
        if client_secret:
            resp["client_secret"] = client_secret
            resp["client_secret_expires_at"] = 0
        return JSONResponse(resp, status_code=201)

    def validated_authorization(request: Request, values) -> dict[str, str] | None:
        base = _public_base_url(request, configured_public_url)
        params = {key: str(values.get(key) or "") for key in ("client_id", "redirect_uri", "state", "code_challenge", "code_challenge_method", "scope", "resource", "response_type")}
        params["scope"] = params["scope"] or "kalp:api"
        params["resource"] = params["resource"] or f"{base}/mcp"
        client = store.get_client(params["client_id"])
        if not client or not _client_redirect_matches(client, params["redirect_uri"]):
            return None
        if params["response_type"] != "code" or params["scope"] != "kalp:api" or params["resource"] not in {f"{base}/mcp", f"{base}/sse"}:
            return None
        if params["code_challenge_method"] != "S256" or not re.fullmatch(r"[A-Za-z0-9_-]{43}", params["code_challenge"]):
            return None
        return params

    async def authorize_get(request: Request) -> Response:
        params = validated_authorization(request, request.query_params)
        if params is None:
            return JSONResponse({"error": "invalid_request", "error_description": "Invalid client, redirect, resource, scope or PKCE."}, status_code=400)
        return HTMLResponse(_render_login_html(params=params), headers={"Cache-Control": "no-store", "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'", "Referrer-Policy": "no-referrer"})

    async def authorize_post(request: Request) -> Response:
        from app.mcp.kalp_client import get_http_client

        origin = request.headers.get("origin")
        if origin and origin != _public_base_url(request, configured_public_url):
            return JSONResponse({"error": "invalid_request"}, status_code=403)
        client_ip = (
            request.headers.get("x-forwarded-for", "").split(",")[0].strip()
            or (request.client.host if request.client else "unknown")
        )
        form = await request.form()
        email = str(form.get("email") or "").strip()
        password = str(form.get("password") or "")
        params = validated_authorization(request, form)
        if params is None:
            return JSONResponse(
                {"error": "invalid_request", "error_description": "Invalid authorization request."},
                status_code=400,
            )

        if not store.check_rate_limit(f"auth:{client_ip}", limit=15, window_sec=60):
            return HTMLResponse(
                _render_login_html(
                    params=params,
                    error="Too many login attempts. Please wait a minute and try again.",
                ),
                status_code=429,
            )

        if not email or not password:
            return HTMLResponse(
                _render_login_html(params=params, error="Email and password are required."),
                status_code=400,
            )

        try:
            client = get_http_client()
            resp = await client.post("/auth/login", json={"email": email, "password": password})
        except httpx.RequestError:
            return HTMLResponse(
                _render_login_html(params=params, error="Authentication service unavailable."),
                status_code=502,
            )

        if resp.status_code >= 400:
            return HTMLResponse(
                _render_login_html(
                    params=params,
                    error="Invalid Kalp email or password. Please try again.",
                ),
                status_code=401,
            )

        data = resp.json()
        kalp_token = data.get("access_token") or data.get("token")
        if not kalp_token:
            return HTMLResponse(
                _render_login_html(
                    params=params,
                    error="Login succeeded but API did not return an access token.",
                ),
                status_code=500,
            )

        user = data.get("session") or data.get("user") or {}
        code = secrets.token_urlsafe(32)
        store.save_code(
            _AuthCode(
                code=code,
                client_id=params["client_id"],
                redirect_uri=params["redirect_uri"],
                code_challenge=params["code_challenge"],
                code_challenge_method=params["code_challenge_method"],
                kalp_token=kalp_token,
                email=user.get("email", email),
                role=user.get("role"),
                expires_at=time.time() + 300,
                resource=params["resource"], scope=params["scope"],
            )
        )

        qs: dict[str, str] = {"code": code, "iss": _public_base_url(request, configured_public_url)}
        if params["state"]:
            qs["state"] = params["state"]
        sep = "&" if "?" in params["redirect_uri"] else "?"
        return RedirectResponse(f"{params['redirect_uri']}{sep}{urlencode(qs)}", status_code=302)

    def authenticated_client(request: Request, payload: dict) -> _RegisteredClient | None:
        client_id = str(payload.get("client_id") or "")
        secret = str(payload.get("client_secret") or "")
        auth_header = request.headers.get("authorization", "")
        basic = auth_header.lower().startswith("basic ")
        if basic:
            try:
                from urllib.parse import unquote_plus
                basic_id, basic_secret = base64.b64decode(auth_header[6:], validate=True).decode().split(":", 1)
                if client_id and client_id != unquote_plus(basic_id):
                    return None
                client_id, secret = unquote_plus(basic_id), unquote_plus(basic_secret)
            except (ValueError, UnicodeError):
                return None
        client = store.get_client(client_id)
        if not client:
            return None
        if client.auth_method == "none":
            return client if not secret and not basic else None
        if basic != (client.auth_method == "client_secret_basic"):
            return None
        return client if client.client_secret and hmac.compare_digest(secret, client.client_secret) else None

    def token_failure(message: str) -> JSONResponse:
        return JSONResponse({"error": "invalid_grant", "error_description": message}, status_code=400, headers={"Cache-Control": "no-store"})

    def underlying_expiry(kalp_token: str) -> float:
        from app.core.security import decode_access_token
        from app.core.config import get_settings
        return float(decode_access_token(kalp_token, get_settings()).exp)

    def token_response(tok: _OAuthToken) -> JSONResponse:
        return JSONResponse({"access_token": tok.access_token, "token_type": "Bearer",
                             "expires_in": max(1, int(tok.expires_at - time.time())),
                             "refresh_token": tok.refresh_token, "scope": "kalp:api"}, headers={"Cache-Control": "no-store", "Pragma": "no-cache"})

    async def token_endpoint(request: Request) -> JSONResponse:

        content_type = (request.headers.get("content-type") or "").lower()
        if "application/json" in content_type:
            payload = await request.json()
        else:
            form = await request.form()
            payload = {k: str(v) for k, v in form.items()}

        grant_type = payload.get("grant_type")
        client = authenticated_client(request, payload)
        if not client:
            return JSONResponse({"error": "invalid_client"}, status_code=401)
        if grant_type == "authorization_code":
            code = str(payload.get("code") or "")
            auth_code = store.pop_code(code)
            if not auth_code or auth_code.expires_at <= time.time():
                return JSONResponse(
                    {"error": "invalid_grant", "error_description": "Invalid or expired code."},
                    status_code=400,
                )

            redirect_uri = str(payload.get("redirect_uri") or "")
            if redirect_uri != auth_code.redirect_uri or client.client_id != auth_code.client_id or payload.get("resource", auth_code.resource) != auth_code.resource:
                return JSONResponse(
                    {"error": "invalid_grant", "error_description": "redirect_uri mismatch."},
                    status_code=400,
                )

            verifier = str(payload.get("code_verifier") or "")
            if not re.fullmatch(r"[A-Za-z0-9._~-]{43,128}", verifier) or not _verify_pkce_s256(verifier, auth_code.code_challenge):
                return token_failure("PKCE verification failed.")

            try:
                expiry = underlying_expiry(auth_code.kalp_token)
            except Exception:
                return token_failure("The business session expired. Sign in again.")
            access_token = secrets.token_urlsafe(32)
            refresh_token = secrets.token_urlsafe(32)
            tok = _OAuthToken(
                access_token=access_token,
                refresh_token=refresh_token,
                kalp_token=auth_code.kalp_token,
                email=auth_code.email,
                role=auth_code.role,
                expires_at=min(expiry, time.time() + 3600),
                client_id=client.client_id, resource=auth_code.resource,
                refresh_expires_at=expiry, connection_id=secrets.token_urlsafe(24),
            )
            from app.core.security import decode_access_token
            from app.core.config import get_settings
            from app.db.session import get_session_factory
            from app.repositories.platform import create_audit_event
            try:
                principal = decode_access_token(tok.kalp_token, get_settings())
                with get_session_factory(get_settings().database_url)() as db:
                    create_audit_event(db, tenant_id=principal.tenant_id if principal.tenant_id not in (None, "platform_control") else None,
                                       actor_user_id=principal.id, action="mcp.connection.authorized", subject_type="mcp_connection",
                                       subject_id=hashlib.sha256(tok.connection_id.encode()).hexdigest(),
                                       description="Authorized a Kalptree MCP connection.", metadata_json={"client_name": client.client_name[:100]}, force=True)
                    db.commit()
                store.save_token(tok)
            except Exception:
                return JSONResponse({"error": "temporarily_unavailable"}, status_code=503)
            return token_response(tok)

        if grant_type == "refresh_token":
            rt = str(payload.get("refresh_token") or "")
            old = store.get_refresh_token(rt)
            if not old or old.client_id != client.client_id or payload.get("resource", old.resource) != old.resource:
                return JSONResponse(
                    {"error": "invalid_grant", "error_description": "Invalid refresh_token."},
                    status_code=400,
                )
            try:
                expiry = underlying_expiry(old.kalp_token)
                from app.mcp.kalp_client import get_http_client
                check = await get_http_client().get("/auth/me", headers={"Authorization": f"Bearer {old.kalp_token}"})
                if check.status_code != 200:
                    return token_failure("The business session is no longer valid. Sign in again.")
            except Exception:
                return token_failure("The business session could not be verified. Sign in again.")
            if not store.consume_refresh(rt):
                return token_failure("Refresh token already used or revoked.")
            store.revoke(old)
            new_access = secrets.token_urlsafe(32)
            tok = _OAuthToken(
                access_token=new_access,
                refresh_token=secrets.token_urlsafe(32),
                kalp_token=old.kalp_token,
                email=old.email,
                role=old.role,
                expires_at=min(expiry, time.time() + 3600), client_id=client.client_id,
                resource=old.resource, refresh_expires_at=min(expiry, old.refresh_expires_at), connection_id=old.connection_id,
            )
            store.save_token(tok)
            return token_response(tok)

        return JSONResponse({"error": "unsupported_grant_type"}, status_code=400)

    async def revoke_endpoint(request: Request) -> Response:
        form = await request.form()
        client = authenticated_client(request, dict(form))
        if not client:
            return JSONResponse({"error": "invalid_client"}, status_code=401)
        token = str(form.get("token") or "")
        record = store.get_token(token) or store.get_refresh_token(token)
        if record and record.client_id == client.client_id:
            store.revoke(record)
        return Response(status_code=200, headers={"Cache-Control": "no-store"})

    fastapi_app.add_api_route("/revoke", revoke_endpoint, methods=["POST"], include_in_schema=False)

    fastapi_app.add_api_route("/.well-known/oauth-protected-resource", protected_resource_metadata, methods=["GET"], include_in_schema=False)
    fastapi_app.add_api_route("/.well-known/oauth-protected-resource/sse", protected_resource_metadata, methods=["GET"], include_in_schema=False)
    fastapi_app.add_api_route("/.well-known/oauth-protected-resource/mcp", protected_resource_metadata, methods=["GET"], include_in_schema=False)
    fastapi_app.add_api_route("/.well-known/oauth-authorization-server", auth_server_metadata, methods=["GET"], include_in_schema=False)
    fastapi_app.add_api_route("/.well-known/openai-apps-challenge", openai_domain_challenge, methods=["GET"], include_in_schema=False)
    fastapi_app.add_api_route("/mcp/privacy", mcp_privacy_policy, methods=["GET"], include_in_schema=False)
    fastapi_app.add_api_route("/mcp/terms", mcp_terms_of_service, methods=["GET"], include_in_schema=False)
    fastapi_app.add_api_route("/register", register_client, methods=["POST"], include_in_schema=False)
    fastapi_app.add_api_route("/authorize", authorize_get, methods=["GET"], include_in_schema=False)
    fastapi_app.add_api_route("/authorize", authorize_post, methods=["POST"], include_in_schema=False)
    fastapi_app.add_api_route("/token", token_endpoint, methods=["POST"], include_in_schema=False)
