"""Governed CMS draft orchestration over shared AI jobs and CMS domain services."""
from datetime import timedelta
from hashlib import sha256
import json
import httpx
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import select

from app.db.models import AIJobModel, AIOutputModel, ScopeMembershipModel
from app.schemas.ai_connections import JobCreate
from app.schemas.ai_content_drafts import ContentDraft
from app.services.ai_connections import permission, now, aware
from app.services import ai_preferences
from app.services.cms import ai_drafts as cms

PURPOSE = "cms.content.draft.v1"


def access(svc, read_permission="publishing.pages.read", *, generation=True):
    permission(svc.session, read_permission)
    if generation:
        permission(svc.session, "ai.jobs.generate")
    # Refresh membership at every workflow step, including shared/personal keys.
    from app.services.ai_activation import can_manage_activation
    member = svc.db.scalar(select(ScopeMembershipModel).where(ScopeMembershipModel.user_id == svc.actor,
        ScopeMembershipModel.scope_type == "business", ScopeMembershipModel.scope_id == svc.tenant_id,
        ScopeMembershipModel.status == "active"))
    if not member and not can_manage_activation(svc.session):
        raise HTTPException(403, "Active membership in this business is required.")
    from app.services.capability_policy import tenant_capability_policy
    policy, _ = tenant_capability_policy(svc.db, svc.tenant)
    if "website" not in policy["codes"]:
        raise HTTPException(403, "The Website module is disabled. Platform Admin must review its activation.")


def intelligence(svc, path, body, authorization):
    url = getattr(svc.settings, "intelligence_api_url", "")
    if not url or not authorization.startswith("Bearer "):
        raise HTTPException(503, "Intelligence is not configured for this authenticated draft workflow.")
    try:
        with httpx.Client(timeout=10, follow_redirects=False) as client:
            response = client.post(url.rstrip("/") + "/v1/ai/content-drafts/" + path,
                headers={"Authorization": authorization, "Accept": "application/json"}, json=body)
        if response.status_code != 200:
            if response.status_code == 422:
                raise HTTPException(422, "Intelligence could not validate this context or output. No CMS content was saved.")
            raise HTTPException(503, "The reviewed-content runtime is unavailable or incompatible. No fallback provider was used.")
        if len(response.content) > 64000:
            raise ValueError("oversized")
        result = response.json()
        brief = body.get("brief", body)
        if not isinstance(result, dict) or result.get("contractVersion") != 1 or result.get("tenantId") != svc.tenant_id or result.get("sourceChecksum") != brief["source"]["checksum"]:
            raise ValueError("contract")
        return result
    except (httpx.HTTPError, ValueError, KeyError):
        raise HTTPException(503, "Intelligence could not be verified. Reload before continuing; no CMS content was saved.") from None


def source(svc, page_slug, block_id=None):
    access(svc)
    preferences = ai_preferences.read(svc)
    language = preferences["preferences"]["language"]
    if not language:
        raise HTTPException(409, "Choose a draft language in AI preferences before selecting content.")
    src = cms.projection(svc, page_slug, language, block_id)
    _, revision = cms.source(svc, page_slug)
    blocks = [{"id": b["id"], "label": str(b.get("headline") or b["id"])} for b in revision["snapshot"].get("blocks", [])
              if isinstance(b, dict) and isinstance(b.get("id"), str) and b.get("kind") == "rich_text"]
    targets = cms.translation_targets(svc, page_slug, language, block_id)
    return {"contractVersion": 1, "businessId": svc.tenant_id, "source": src, "language": language, "blocks": blocks,
        "translation": {"targetLocales": targets, "available": bool(targets),
        "reason": None if targets else "Configure another locale for every selected field in the Website editor before translating."}}


def create(svc, payload, key, authorization):
    selected = source(svc, payload.pageSlug, payload.blockId)
    if selected["source"]["revisionId"] != payload.revisionId or selected["source"]["checksum"] != payload.checksum:
        raise HTTPException(409, "The selected page changed. Reload its context before generating.")
    preferences = ai_preferences.read(svc)
    settings = preferences["preferences"]
    if payload.task == "translate":
        if payload.targetLocale not in selected["translation"]["targetLocales"]:
            raise HTTPException(422, "Choose a configured target locale different from the source language.")
    elif payload.targetLocale is not None:
        raise HTTPException(422, "A target locale belongs to a translation request only.")
    svc.enforce("text", payload.billingSource)
    brief = {"contractVersion": 1, "tenantId": svc.tenant_id, "source": selected["source"],
        "task": payload.task, "sourceLanguage": settings["language"], "language": payload.targetLocale if payload.task == "translate" else settings["language"],
        "tone": settings["tone"], "brandGuidance": settings["brandGuidance"],
        "instruction": payload.instruction, "maxInputChars": min(settings["maxInputChars"], preferences["maxInputCharsCeiling"])}
    prepared = intelligence(svc, "prepare", brief, authorization)
    prompt = prepared.get("prompt")
    providers = prepared.get("supportedProviders")
    if payload.task == "translate" and "translate" not in (prepared.get("supportedTasks") or []):
        raise HTTPException(503, "This Intelligence runtime does not support reviewed translation drafts.")
    if not isinstance(prompt, str) or not 1 <= len(prompt) <= brief["maxInputChars"] or not isinstance(providers, list) or "openai" not in providers or prepared.get("executionOwner") != "business_api_shared_jobs":
        raise HTTPException(503, "Intelligence has no verified compatible content-draft contract.")
    # Current intersection is explicit; Google's/Anthropic's API support does not
    # establish Intelligence workflow support. No keys leave Business Core.
    selection = svc.selection(payload.connectionId, payload.model, "text", payload.billingSource)
    if selection["provider"] != "openai":
        raise HTTPException(422, "This Intelligence workflow currently supports OpenAI text connections only.")
    job = svc.create_job(JobCreate(purpose=PURPOSE, capability="text", prompt=prompt, connectionId=payload.connectionId,
        model=payload.model, billingSource=payload.billingSource, maxCredits=payload.maxCredits), key,
        server_context={"contractVersion": 1, "brief": brief, "preferencesVersion": preferences["version"], "supportedProviders": ["openai"]})
    return job


def context(svc, job):
    value = job.selection.get("contentDraft")
    if job.purpose != PURPOSE or not isinstance(value, dict) or value.get("contractVersion") != 1:
        raise HTTPException(404, "This job is not a governed CMS draft.")
    if value["brief"]["tenantId"] != svc.tenant_id:
        raise HTTPException(403, "The draft context does not match this business.")
    return value


def require_execution(svc, job, *, check_expiry=True):
    access(svc)
    ctx = context(svc, job)
    if check_expiry and aware(job.created_at) + timedelta(minutes=30) < now():
        raise HTTPException(409, "This draft request expired. Review the current source before a new request.")
    preferences = ai_preferences.read(svc)
    if preferences["version"] != ctx["preferencesVersion"]:
        raise HTTPException(409, "Business AI context changed. Review a new draft request.")
    current = cms.projection(svc, ctx["brief"]["source"]["pageSlug"], ctx["brief"].get("sourceLanguage", ctx["brief"]["language"]), ctx["brief"]["source"]["blockId"])
    if current != ctx["brief"]["source"] or job.selection["provider"] not in ctx["supportedProviders"]:
        raise HTTPException(409, "The selected source or supported provider changed.")


def preview(svc, job_id, authorization):
    access(svc)
    job = svc.job(job_id)
    ctx = context(svc, job)
    view = svc.job_view(job)
    base = {"contractVersion": 1, "businessId": svc.tenant_id, "jobId": job_id, "status": view["status"],
        "task": ctx["brief"].get("task", "rewrite"), "sourceLanguage": ctx["brief"].get("sourceLanguage", ctx["brief"]["language"]), "language": ctx["brief"]["language"],
        "source": ctx["brief"]["source"], "draft": None, "saveAllowed": False, "reviewHash": None, "factsVerified": False}
    if view["status"] != "succeeded":
        return {**base, "message": "Generation is not confirmed. Check the job status; do not submit a replacement after an uncertain result."}
    require_execution(svc, job, check_expiry=False)
    outputs = list(svc.db.scalars(select(AIOutputModel).where(AIOutputModel.tenant_id == svc.tenant_id, AIOutputModel.job_id == job_id)))
    if len(outputs) != 1 or outputs[0].mime_type != "text/plain" or len(outputs[0].content) > 64000:
        raise HTTPException(422, "This job did not return one supported text draft.")
    try:
        raw = outputs[0].content.decode("utf-8")
        draft = ContentDraft.model_validate_json(raw)
    except (ValueError, UnicodeError):
        raise HTTPException(422, "Generated output failed validation. No CMS content was saved.") from None
    if draft.citations != [ctx["brief"]["source"]["revisionId"]] or (draft.bodyText is None) != (ctx["brief"]["source"]["blockId"] is None):
        raise HTTPException(422, "Generated output does not match the selected record and field.")
    if ctx["brief"].get("task") == "translate":
        import re
        import unicodedata
        def numbers(value):
            text = "".join(str(unicodedata.decimal(c)) if c.isdecimal() else c for c in (value or ""))
            return sorted(re.findall(r"\d+(?:[.,]\d+)*", text))
        for key in ("title", "seoTitle", "seoDescription", "bodyText"):
            if numbers(ctx["brief"]["source"].get(key)) != numbers(getattr(draft, key)):
                raise HTTPException(422, "The translation changed a numeric fact. Review a new proposal.")
    checked = intelligence(svc, "validate", {"brief": ctx["brief"], "output": raw}, authorization)
    if checked.get("draft") != draft.model_dump() or checked.get("saveAllowed") is not (not draft.missingInputs) or checked.get("factsVerified") is not False:
        raise HTTPException(503, "Intelligence validation could not be confirmed.")
    review_hash = sha256(json.dumps({"jobId": job_id, "context": ctx, "draft": draft.model_dump()}, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return {**base, "draft": draft.model_dump(), "reviewHash": review_hash,
        "saveAllowed": not draft.missingInputs and bool(set(svc.session.permissions or []).intersection({"publishing.pages.draft", "publishing.pages.manage"})),
        "message": "Answer the missing questions before saving." if draft.missingInputs else "Schema and source references validated. Review every fact before saving a draft. Publication is unchanged."}


def save(svc, job_id, payload, key, authorization):
    access(svc)
    job = svc.job(job_id)
    ctx = context(svc, job)
    if not payload.reviewed:
        raise HTTPException(422, "Explicit review is required before saving.")
    # A known operation is reconciled before looking at now-stale source data.
    prior = cms.receipt(svc, job_id)
    if prior["status"] != "not_submitted":
        return cms.save(svc, job_id, ctx, {}, payload.reviewHash, key)
    svc.enforce("text", job.selection["billingSource"])
    current_selection = svc.selection(job.selection["connectionId"], job.selection["model"], "text", job.selection["billingSource"])
    if current_selection["credentialRevision"] != job.selection["credentialRevision"]:
        raise HTTPException(409, "The selected AI connection changed. Review the connection before saving.")
    checked = preview(svc, job_id, authorization)
    if not checked["saveAllowed"] or checked["reviewHash"] != payload.reviewHash:
        raise HTTPException(409, "The reviewed preview is missing, changed, or needs clarification.")
    return cms.save(svc, job_id, ctx, checked["draft"], payload.reviewHash, key)


def find(svc, request_key):
    access(svc)
    row = svc.db.scalar(select(AIJobModel).where(AIJobModel.tenant_id == svc.tenant_id, AIJobModel.actor_id == svc.actor,
        AIJobModel.idempotency_key == request_key, AIJobModel.purpose == PURPOSE))
    return {"contractVersion": 1, "businessId": svc.tenant_id, "job": svc.job_view(row) if row else None}
