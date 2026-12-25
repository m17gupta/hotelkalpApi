"""One-use human approval for named destructive MCP operations."""

from dataclasses import asdict, dataclass
import hashlib
import html
import json
import secrets
import threading
import time
from urllib.parse import urlparse

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse

from app.mcp.tool_registry import policy_for, remote_connection

APPROVAL_TOOLS = {
    "hotel_update_booking_status": "Changes a booking status and can cancel a reservation.",
    "ecommerce_update_category": "Overwrites selected category fields or attribute associations.",
    "ecommerce_update_attribute_set": "Can replace attributes used by existing products.",
    "ecommerce_update_product": "Overwrites selected product information, including pricing or variants.",
    "ecommerce_update_fulfillment_status": "Changes fulfillment status and can cancel fulfillment.",
}


@dataclass
class Approval:
    tool: str
    actor: str
    connection: str
    tenant_id: str
    tenant_slug: str
    business: str
    fingerprint: str
    preview: str
    expires_at: float
    approved: bool = False


class ApprovalStore:
    def __init__(self, redis=None):
        self.redis = redis
        self.records: dict[str, Approval] = {}
        self.lock = threading.Lock()

    def make(self, record: Approval) -> str:
        identity = secrets.token_urlsafe(24)
        if self.redis is not None:
            from app.mcp.oauth import _encode, _key
            self.redis.setex(_key("approval", identity), 300, _encode(asdict(record)))
        else:
            with self.lock:
                self.records = {key: value for key, value in self.records.items() if value.expires_at > time.time()}
                if len(self.records) >= 1000:
                    raise ValueError("Approval service is busy. Try again shortly.")
                self.records[identity] = record
        return identity

    def get(self, identity: str) -> Approval | None:
        if not identity:
            return None
        if self.redis is not None:
            from app.mcp.oauth import _decode, _key
            raw = self.redis.get(_key("approval", identity))
            record = Approval(**_decode(raw)) if raw else None
        else:
            with self.lock:
                record = self.records.get(identity)
        return record if record and record.expires_at > time.time() else None

    def approve(self, identity: str, actor: str) -> bool:
        if self.redis is not None:
            from app.mcp.oauth import _decode, _encode, _key
            from redis.exceptions import WatchError
            key = _key("approval", identity)
            try:
                with self.redis.pipeline() as pipe:
                    pipe.watch(key)
                    raw = pipe.get(key)
                    record = Approval(**_decode(raw)) if raw else None
                    if not record or record.actor != actor or record.approved or record.expires_at <= time.time():
                        return False
                    record.approved = True
                    pipe.multi()
                    pipe.setex(key, max(1, int(record.expires_at - time.time())), _encode(asdict(record)))
                    pipe.execute()
                    return True
            except WatchError:
                return False
        with self.lock:
            record = self.records.get(identity)
            if not record or record.actor != actor or record.approved or record.expires_at <= time.time():
                return False
            record.approved = True
            return True

    def consume(self, identity: str, expected: Approval) -> bool:
        actual = self.get(identity)
        if not actual or not actual.approved or actual.actor != expected.actor or actual.connection != expected.connection or actual.fingerprint != expected.fingerprint:
            return False
        if self.redis is not None:
            from app.mcp.oauth import _decode, _key
            raw = self.redis.getdel(_key("approval", identity))
            return bool(raw and Approval(**_decode(raw)).approved)
        with self.lock:
            return self.records.pop(identity, None) is actual


store = ApprovalStore()
public_base_url = ""


async def _identity(client, token: str, tenant: dict) -> dict:
    response = await client.get("/auth/me", headers={"Authorization": f"Bearer {token}", "X-Tenant-Id": str(tenant["id"]), "X-Tenant-Slug": str(tenant["slug"])})
    if response.status_code != 200:
        raise ValueError("Business sign-in could not be verified.")
    identity = response.json()
    if not isinstance(identity, dict) or str(identity.get("tenant_id")) != str(tenant["id"]) or not identity.get("id"):
        raise ValueError("Selected business could not be verified.")
    return identity


async def check_approval(name: str, arguments: dict, approval_id: str | None) -> tuple[dict, dict | None]:
    from app.mcp.kalp_client import ensure_token, get_http_client, resolve_business

    vertical = "hotel" if name.startswith("hotel_") else "ecommerce"
    tenant = await resolve_business(arguments.get("business_name"), vertical=vertical)
    token, _ = await ensure_token()
    identity = await _identity(get_http_client(), token, tenant)
    policy = policy_for(name, public=True)
    if not policy or not any(permission in (identity.get("permissions") or []) for permission in policy.permissions):
        raise ValueError("Permission denied for this business operation.")
    if not remote_connection.get() or not public_base_url:
        raise ValueError("Browser approval is unavailable for this connection.")
    # Fix the canonical target before preview. Changing any field requires a new approval.
    arguments = {**arguments, "business_name": tenant["slug"]}
    preview = json.dumps(arguments, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    if len(preview.encode()) > 12_000:
        raise ValueError("This change is too large for browser approval. Use the business workspace.")
    fingerprint = hashlib.sha256((name + "\n" + str(tenant["id"]) + "\n" + preview).encode()).hexdigest()
    record = Approval(name, str(identity["id"]), remote_connection.get(), str(tenant["id"]), str(tenant["slug"]),
                      str(tenant.get("display_name") or tenant.get("name") or tenant["slug"]), fingerprint, preview, time.time() + 300)
    if approval_id:
        if not store.consume(approval_id, record):
            raise ValueError("Approval is missing, expired, already used, or belongs to another operation.")
        return arguments, None
    approval_id = store.make(record)
    return arguments, {"status": "approval_required", "approval_id": approval_id,
                       "approval_url": f"{public_base_url}/mcp/approve/{approval_id}",
                       "business": record.business, "effect": APPROVAL_TOOLS[name],
                       "expires_in_seconds": 300, "message": "Review and approve in the Kalptree browser page, then repeat the same operation with this approval_id."}


def register_approval_routes(app: FastAPI, oauth_store, base_url: str) -> None:
    global store, public_base_url
    store = ApprovalStore(oauth_store.redis)
    parsed = urlparse(base_url)
    public_base_url = f"{parsed.scheme}://{parsed.netloc}" if parsed.scheme and parsed.netloc else ""

    def page(record: Approval, identity: str, error: str = "") -> HTMLResponse:
        return HTMLResponse(f"""<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Approve Kalptree action</title>
<style>body{{font:16px system-ui;max-width:680px;margin:2rem auto;padding:0 1rem;color:#17212d}}pre{{white-space:pre-wrap;overflow-wrap:anywhere;background:#eef2f5;padding:1rem}}label{{display:block;margin:1rem 0}}input,button{{padding:.7rem}}button{{background:#176b58;color:white;border:0}}</style>
<h1>Review business action</h1><p><strong>Business</strong> {html.escape(record.business)}</p><p>{html.escape(APPROVAL_TOOLS[record.tool])}</p><pre>{html.escape(record.preview)}</pre><p>{html.escape(error)}</p>
<form method="post" action="/mcp/approve/{html.escape(identity)}"><label>Email <input type="email" name="email" required autocomplete="username"></label><label>Password <input type="password" name="password" required autocomplete="current-password"></label><label><input type="checkbox" name="confirm" required> I authorize exactly this action.</label><button>Approve action</button></form><p>Approval expires in five minutes. No action runs until the MCP client submits the same request again.</p></html>""", headers={"Cache-Control": "no-store", "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'", "Referrer-Policy": "no-referrer"})

    async def view(identity: str):
        record = store.get(identity)
        if not record or record.approved:
            return HTMLResponse("Approval expired or already used.", status_code=404, headers={"Cache-Control": "no-store"})
        return page(record, identity)

    async def approve(identity: str, request: Request):
        from app.mcp.kalp_client import get_http_client
        record = store.get(identity)
        if not record or record.approved:
            return HTMLResponse("Approval expired or already used.", status_code=404)
        if request.headers.get("origin") not in (None, public_base_url):
            return HTMLResponse("Invalid request origin.", status_code=403)
        if not oauth_store.check_rate_limit("approval:"+identity, limit=5, window_sec=300):
            return HTMLResponse("Too many attempts.", status_code=429)
        form = await request.form()
        if not form.get("confirm"):
            return page(record, identity, "Select the confirmation before approving.")
        client = get_http_client()
        login = await client.post("/auth/login", json={"email": str(form.get("email") or ""), "password": str(form.get("password") or "")})
        if login.status_code != 200:
            return page(record, identity, "Sign in using the same authorized Kalptree account.")
        try:
            token = login.json().get("access_token")
            actor = await _identity(client, token, {"id": record.tenant_id, "slug": record.tenant_slug})
            policy = policy_for(record.tool, public=True)
            if str(actor["id"]) != record.actor or not policy or not any(permission in (actor.get("permissions") or []) for permission in policy.permissions):
                return page(record, identity, "This account cannot approve the selected business operation.")
            from app.core.config import get_settings
            from app.db.session import get_session_factory
            from app.repositories.platform import create_audit_event
            with get_session_factory(get_settings().database_url)() as db:
                create_audit_event(db, tenant_id=record.tenant_id, actor_user_id=record.actor,
                                   action="mcp.action.consent_recorded", subject_type="mcp_action", subject_id=record.fingerprint,
                                   description="Human confirmed a scoped MCP operation.", metadata_json={"tool": record.tool}, force=True)
                db.commit()
            if not store.approve(identity, str(actor["id"])):
                return HTMLResponse("Approval expired or already used.", status_code=409)
        except (ValueError, KeyError):
            return page(record, identity, "Could not verify business permission.")
        return HTMLResponse("<h1>Action approved</h1><p>Return to your AI client and repeat the exact request. Approval is single use.</p>", headers={"Cache-Control": "no-store", "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'"})

    app.add_api_route("/mcp/approve/{identity}", view, methods=["GET"], include_in_schema=False)
    app.add_api_route("/mcp/approve/{identity}", approve, methods=["POST"], include_in_schema=False)
