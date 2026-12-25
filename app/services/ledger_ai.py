"""Ledger adapter to existing Kalp Intelligence and commercial credit services.

The queued-job identity/policy resolver and credit tariff must be supplied by
trusted host configuration. No browser token is persisted or identity invented.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import importlib
import json
import math
import os
import time
from functools import lru_cache

import httpx
from fastapi import HTTPException

from app.core.config import get_settings
from app.services import commercial
from app.services.ledger import ledger_configuration, workspace_principal


def denied(code: str, message: str, status: int = 409):
    return HTTPException(status, {"code": code, "message": message})


class LedgerAIHostAdapter:
    def __init__(self, *, resolve_context=None, price_usage=None, transport=None, credits=commercial, base_url=None):
        self.resolve_context = resolve_context
        self.price_usage = price_usage
        self.transport = transport
        self.credits = credits
        self.base_url = (base_url or get_settings().intelligence_api_url).rstrip("/")

    async def _request(self, method, path, context, payload=None):
        headers = {"Authorization": context["authorization"], "X-Tenant-Context": str(context["session"].tenant_id), "Accept": "application/json"}
        try:
            async with httpx.AsyncClient(timeout=18, transport=self.transport, follow_redirects=False, trust_env=False) as client:
                async with client.stream(method, self.base_url + path, headers=headers, json=payload) as response:
                    chunks, size = [], 0
                    async for chunk in response.aiter_bytes():
                        size += len(chunk)
                        if size > 40000:
                            raise denied("AI_OUTPUT_LIMIT", "Kalp AI response exceeded the Ledger limit.", 502)
                        chunks.append(chunk)
                    value = json.loads(b"".join(chunks))
                    if response.status_code >= 400:
                        detail = value.get("detail", {})
                        code = detail.get("code", "AI_HOST_DENIED") if isinstance(detail, dict) else "AI_HOST_DENIED"
                        # Preserve the host status/code without exposing raw provider messages.
                        raise denied(str(code)[:80], "Kalp AI declined the request. Continue manually.", response.status_code)
                    return value
        except (httpx.HTTPError, ValueError) as exc:
            raise denied("AI_HOST_UNAVAILABLE", "Kalp Intelligence did not return a valid response.", 503) from exc

    async def _context(self, db, principal, scope):
        if not self.resolve_context:
            raise denied("LEDGER_AI_DELEGATION_NOT_CONFIGURED", "The host queued-job identity and effective AI-policy resolver is not registered.", 503)
        if not self.price_usage:
            raise denied("LEDGER_AI_TARIFF_NOT_CONFIGURED", "The host Ledger credit tariff is not registered.", 503)
        context = await self.resolve_context(db, principal, scope)
        session = context["session"]
        verified = workspace_principal(session, ledger_configuration())
        if any(verified[key] != principal.get(key) for key in ("actorId", "tenantId")):
            raise denied("LEDGER_AI_SCOPE_DENIED", "Host identity no longer matches the queued scope.", 403)
        if "ai.runtime.read" not in (session.permissions or []):
            raise denied("AI_PERMISSION_DENIED", "AI access is not assigned to this user.", 403)
        policy = context.get("policy", {})
        for gate in ("systemEnabled", "moduleEnabled", "profileEntitled", "externalAuthorized"):
            if policy.get(gate) is not True:
                raise denied("AI_POLICY_DENIED", f"Host AI gate is disabled: {gate}.", 403)
        snapshot = self.credits.account_snapshot(db, owner_type="business", owner_id=str(session.tenant_id))
        if not snapshot or not snapshot["plan"] or snapshot["plan"].status != "active" or snapshot["account"].status != "active" or (snapshot["plan"].entitlements_json or {}).get("ledger.ai") is not True:
            raise denied("AI_ENTITLEMENT_DENIED", "The existing business plan does not enable Ledger AI.", 403)
        ceiling = context.get("credit_ceiling")
        if type(ceiling) is not int or ceiling <= 0 or not snapshot["wallet"]:
            raise denied("LEDGER_AI_TARIFF_NOT_CONFIGURED", "An approved Ledger credit ceiling and wallet are required.", 503)
        if snapshot["wallet"].available_balance < ceiling:
            raise denied("AI_CREDITS_INSUFFICIENT", "The business has insufficient available AI credits.", 409)
        if not str(context.get("authorization", "")).startswith("Bearer "):
            raise denied("LEDGER_AI_DELEGATION_NOT_CONFIGURED", "A host-verified delegated AI credential is required.", 503)
        return {**context, "wallet": snapshot["wallet"]}

    async def status(self, db, principal, scope):
        base = {"systemEnabled": False, "moduleEnabled": False, "businessEntitled": False, "profileEntitled": False, "externalAuthorized": False, "providerReady": False, "commercialPath": "/platform/commercial"}
        try:
            context = await self._context(db, principal, scope)
            runtime = await self._request("GET", "/v1/ai/runtime", context)
            if runtime.get("configured") is not True or (runtime.get("capabilities") or {}).get("structured_output") is not True:
                raise denied("AI_PROVIDER_NOT_CONFIGURED", "The existing Kalp AI provider is unavailable.", 503)
            return {**base, **{key: True for key in base if key != "commercialPath"}, "reason": None, "code": None}
        except HTTPException as exc:
            return {**base, "reason": exc.detail["message"], "code": exc.detail["code"], "hostStatus": exc.status_code}

    async def analyze(self, db, principal, scope, payload):
        context = await self._context(db, principal, scope)
        data = payload.get("input", {})
        if data.get("contract") != "ledger-analysis-v1" or data.get("task") not in {"review_suggestions", "monthly_summary"} or data.get("scope") != scope:
            raise denied("LEDGER_AI_CONTEXT_INVALID", "Unexpected Ledger analysis scope or contract.", 422)
        encoded = json.dumps(data, separators=(",", ":"))
        if len(encoded) > 24000 or not 1 <= len(data.get("transactions", [])) <= 50:
            raise denied("LEDGER_AI_CONTEXT_LIMIT", "Ledger context exceeds the bounded contract.", 413)
        job_id, attempt = payload.get("jobId"), payload.get("attempt")
        if not isinstance(job_id, str) or len(job_id) != 64 or type(attempt) is not int or not 1 <= attempt <= 3:
            raise denied("LEDGER_AI_JOB_INVALID", "A bounded queued job identity is required.", 422)
        system = str(payload.get("systemPolicy", ""))[:2000]
        template = payload.get("template", {})
        system += "\nTask guidance: " + str(template.get("instruction", ""))[:2000]
        system += "\nRequired output: " + json.dumps(payload.get("outputSchema", {}))[:4000]
        key = f"ledger:{principal['tenantId']}:{job_id}:{attempt}"
        try:
            reservation = self.credits.reserve_credits(db, wallet_id=context["wallet"].id, amount=context["credit_ceiling"], capability_code="ledger.analysis", reference_type="ledger_job", reference_id=job_id, idempotency_key=key, requested_by=principal["actorId"], metadata={"attempt": attempt, "template_version": template.get("version")})
        except ValueError as exc:
            raise denied("AI_CREDITS_DENIED", "The existing commercial credit service declined the reservation.", 409) from exc
        if reservation.status != "reserved":
            raise denied("AI_ATTEMPT_ALREADY_SETTLED", "This attempt is already settled; no provider call was repeated.", 409)
        try:
            result = await self._request("POST", "/v1/ai/generate", context, {"messages": [{"role": "system", "content": system}, *[{"role": "user", "content": encoded[i:i+15000]} for i in range(0, len(encoded), 15000)]], "capability": "fast", "response_format": "json", "temperature": 0.2, "max_output_tokens": 1800, "metadata": {"module": "ledger", "job_id": job_id, "attempt": attempt}})
            if result.get("status") != "completed" or not isinstance(result.get("output", {}).get("structured"), dict):
                raise denied("AI_OUTPUT_INVALID", "Kalp AI did not return structured Ledger output.", 502)
            actual = self.price_usage(context, result.get("usage", {}), result.get("model", {}))
            if type(actual) is not int or not 0 <= actual <= context["credit_ceiling"]:
                raise denied("AI_COST_RECONCILIATION_REQUIRED", "Provider usage requires commercial reconciliation.", 409)
            self.credits.settle_reservation(db, reservation_id=reservation.id, actual_amount=actual, idempotency_key=key+":settle", actor_user_id=principal["actorId"], metadata={"provider_run_id": result.get("run_id")})
            usage = result.get("usage", {})
            return {"output": result["output"]["structured"], "usage": {"inputTokens": usage.get("input_tokens"), "outputTokens": usage.get("output_tokens")}, "hostAccounting": {"reservationId": reservation.id, "creditsConsumed": actual, "status": "settled"}}
        except HTTPException as exc:
            # Known denial before generation may be released. Unknown transport,
            # timeout, cancellation or invalid output can still have incurred cost.
            if exc.status_code in {401, 403, 429}:
                self.credits.release_reservation(db, reservation_id=reservation.id, idempotency_key=key+":release", actor_user_id=principal["actorId"], reason="Governed provider denied execution")
            raise
        except asyncio.CancelledError:
            raise


@lru_cache(maxsize=1)
def get_ledger_ai_adapter():
    module = os.environ.get("KALP_LEDGER_AI_CONTEXT_ADAPTER")
    if not module:
        return LedgerAIHostAdapter()
    # Trusted deployment code only; never a browser-selected module or path.
    factory = importlib.import_module(module).create_ledger_ai_context
    callbacks = factory()
    return LedgerAIHostAdapter(resolve_context=callbacks["resolve_context"], price_usage=callbacks["price_usage"])


_nonces: dict[str, float] = {}


def verify_worker(headers, body: bytes, path: str):
    config = ledger_configuration()
    stamp, nonce, encoded = (headers.get(key, "") for key in ("x-ledger-timestamp", "x-ledger-nonce", "x-ledger-context"))
    try:
        if not math.isfinite(float(stamp)) or abs(time.time()*1000-float(stamp)) > 30000 or len(nonce) != 32 or len(encoded) > 2048:
            raise ValueError()
        message = "\n".join([stamp, nonce, encoded, "POST", path, hashlib.sha256(body).hexdigest()])
        expected = hmac.new(config["secret"].encode(), message.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, headers.get("x-ledger-signature", "")):
            raise ValueError()
        current = time.time()
        for key, expires in list(_nonces.items()):
            if expires < current:
                _nonces.pop(key, None)
        if nonce in _nonces or len(_nonces) >= 10000:
            raise ValueError()
        principal = json.loads(base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)))
        if not isinstance(principal, dict) or principal.get("issuer") != "kalp-ledger-worker" or (principal.get("tenantId") not in config["bindings"].values() and principal.get("tenantId") != "biz_" + str(principal.get("businessId", ""))) or not isinstance(principal.get("actorId"), str):
            raise ValueError()
        _nonces[nonce] = current + 60
        return principal
    except (ValueError, TypeError):
        raise denied("LEDGER_WORKER_AUTH_DENIED", "Signed private worker authentication required.", 401)
