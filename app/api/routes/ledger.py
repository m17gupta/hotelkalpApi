"""Ledger's BIZ-owned API entrypoint; the Node engine is a private implementation detail."""
import os
import json
import asyncio

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy.orm import Session

from app.core.authz import require_permission
from app.core.security import SessionContext
from app.db.session import get_db_session
from app.services.ledger import forward_ledger, ledger_configuration, workspace_principal
from app.services.ledger_access import host_access, require_action, job_session
from app.services.commercial import account_snapshot
from app.services.ledger_ai import get_ledger_ai_adapter, verify_worker

router = APIRouter(prefix="/ledger", tags=["Kalp Ledger - Finance"])
GET_ACTIONS = {"snapshot", "results", "health", "source", "workbook", "export", "ai/status", "account-details", "tax-source"}
POST_ACTIONS = {"account-update", "profile-settings", "setup", "owners", "members", "grants", "accounts", "uploads", "review", "resolve", "tax-records", "rule-status", "ai-consent", "labels", "tags", "request-support", "review-support", "link-funding", "link-document", "compliance", "preset", "retry", "suggest", "ai/preferences", "ai/analyze", "ai/cancel", "ai/retry", "ai/template", "ai/request-access", "ai/apply"}


@router.get("/module")
def module_status(session: SessionContext = Depends(require_permission("finance.module.manage")), db: Session = Depends(get_db_session)):
    ai_adapter = get_ledger_ai_adapter()
    try:
        config = ledger_configuration()
        configured = True
        selected = bool(config["bindings"].get(str(session.tenant_id)))
        if os.environ.get("KALP_LEDGER_LOCAL_BUSINESS_ID"):
            selected = str(session.tenant_id) == os.environ["KALP_LEDGER_LOCAL_BUSINESS_ID"]
    except HTTPException:
        configured, selected = False, False
    entitled = False
    if session.tenant_id and session.tenant_id != "platform_control" and "commercial.accounts.read" in (session.permissions or []):
        snapshot = account_snapshot(db, owner_type="business", owner_id=str(session.tenant_id))
        if snapshot and snapshot["plan"] and snapshot["plan"].status == "active" and snapshot["account"].status == "active":
            entitled = (snapshot["plan"].entitlements_json or {}).get("ledger.ai") is True
    return {"product": "Kalp Ledger", "category": "Finance", "configured": configured, "selectedBusinessConfigured": selected,
            "authority": "Kalp Business API", "engine": "Private Node engine; independent Python engine not implemented",
            "financialAccess": "Explicit module membership and profile/year grants are required, including for Superadmin",
            "ai": {"systemEnabled": os.environ.get("KALP_LEDGER_AI_SYSTEM_ENABLED") == "true", "businessEntitled": entitled,
                   "providerReady": None, "billingConnected": bool(ai_adapter.price_usage), "delegationConfigured": bool(ai_adapter.resolve_context), "notice": "Ledger has an adapter to Kalp Intelligence generation and existing commercial credits. Live readiness is checked per profile. A trusted queued-job identity/policy resolver and credit tariff must be registered before activation."},
            "commercialPath": "/platform/commercial", "filingAvailable": False}


@router.post("/internal/ai")
async def internal_ai(request: Request, db: Session = Depends(get_db_session)):
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > 64000:
            raise HTTPException(413, "Bounded AI context required")
        chunks.append(chunk)
    body = b"".join(chunks)
    principal = verify_worker(request.headers, body, request.url.path)
    try:
        payload = json.loads(body)
        operation, scope = payload["operation"], payload["scope"]
        if not isinstance(scope, dict) or not scope.get("ownerId") or not scope.get("periodId"):
            raise ValueError()
    except (ValueError, KeyError, TypeError):
        raise HTTPException(422, "Invalid private AI request")
    adapter = get_ledger_ai_adapter()
    if operation == "status":
        return await adapter.status(db, principal, scope)
    if operation == "analyze":
        return await adapter.analyze(db, principal, scope, payload)
    raise HTTPException(404, "Unknown private AI operation")


@router.post("/internal/access")
async def internal_access(request: Request, db: Session = Depends(get_db_session)):
    body = await request.body()
    if len(body) > 4096:
        raise HTTPException(413, "Bounded worker request required")
    principal = verify_worker(request.headers, body, request.url.path)
    session = job_session(db, principal)
    access = host_access(db, session)
    require_action(access, "snapshot")
    current = workspace_principal(session, ledger_configuration(), access)
    if current["tenantId"] != principal.get("tenantId"):
        raise HTTPException(403, "Import Business mapping changed")
    return current


@router.get("/v1/{action:path}")
@router.post("/v1/{action:path}")
async def ledger_request(action: str, request: Request, session: SessionContext = Depends(require_permission("finance.workspace.access")), db: Session = Depends(get_db_session)):
    allowed = GET_ACTIONS if request.method == "GET" else POST_ACTIONS
    if action not in allowed:
        raise HTTPException(404, "Unknown Ledger operation")
    access = host_access(db, session)
    require_action(access, action)
    from app.api.routes.finance_register import capabilities, check
    from app.db.models import BusinessAllocationModel
    assignment = db.get(BusinessAllocationModel, session.tenant_id)
    # Preserve legacy grants until an explicit Accounting allocation exists.
    if assignment and "accounting.workspace" in (assignment.modules_json or {}):
        check(await capabilities(session, db), "accounting.ledger")
    if action == "tax-source":
        # Read the existing Business billing record only. No new billing/profile record.
        result = {"businessId": access["businessId"], "source": "business_billing", "status": "unavailable"}
        if session.tenant_db_name:
            from app.core.config import get_settings
            from app.db.mongo import get_runtime_motor_database
            try:
                database = get_runtime_motor_database(get_settings(), database_name=session.tenant_db_name)
                row = await asyncio.wait_for(database["document_settings"].find_one({"_id": "billing"}, {"gstin": 1}), timeout=3)
                gstin = (row or {}).get("gstin")
                result.update(status="available" if gstin else "empty", gstin=gstin or "")
            except Exception:
                pass  # Explicit unavailable state; never log billing data or connection secrets.
        return Response(json.dumps(result), media_type="application/json", headers={"cache-control": "private, no-store", "vary": "Cookie, Authorization, X-Tenant-Slug"})
    chunks, length = [], 0
    async for chunk in request.stream():
        length += len(chunk)
        if length > 6 * 1024 * 1024:
            raise HTTPException(413, "Ledger request exceeds 6 MiB")
        chunks.append(chunk)
    if request.method == "POST" and request.headers.get("content-type", "").split(";")[0] != "application/json":
        raise HTTPException(415, "Use application/json")
    path = "/ledger/v1/" + action + ("?" + request.url.query if request.url.query else "")
    upstream = await forward_ledger(session=session, method=request.method, path=path, body=b"".join(chunks), origin=request.headers.get("origin"), access=access)
    headers = {key: value for key, value in upstream.headers.items() if key in {"content-type", "content-disposition", "x-content-type-options", "referrer-policy"}}
    headers.update({"cache-control": "private, no-store", "vary": "Cookie, Authorization, X-Tenant-Slug"})
    return Response(upstream.content, status_code=upstream.status_code, headers=headers)
