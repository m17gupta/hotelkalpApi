"""Selected WebsiteDocument proposals over shared AI jobs, never legacy CMS pages."""
from datetime import timedelta
import json
import httpx
from fastapi import HTTPException
from sqlalchemy import select
from app.db.models import AIOutputModel, AIJobModel
from app.db.mongo import get_runtime_mongo_database
from app.schemas.ai_connections import JobCreate
from app.schemas.ai_section_contract import SectionBrief, SectionSource, checked_output
from app.services.ai_connections import permission, now, aware
from app.services import ai_content_drafts, ai_preferences
from app.services.vertical_websites import VerticalWebsiteService
from app.services.kcp_canonical import canonical_checksum

PURPOSE = "website.section.proposal.v1"
FIELDS = ["eyebrow", "title", "body", "ctaLabel"]


def access(svc, *, generation=True, write=False):
    ai_content_drafts.access(svc, "templates.read", generation=generation)
    if write:
        permission(svc.session, "templates.manage")


def websites(svc):
    return VerticalWebsiteService(get_runtime_mongo_database(svc.settings), svc.session)


def selected(svc, site_id, page_id, section_id, *, revision=None):
    site = websites(svc).read(site_id, revision)
    document = site["package"]["document"]
    page = next((p for p in document["pages"] if p["id"] == page_id), None)
    section = next((s for s in page["sections"] if s["id"] == section_id), None) if page else None
    if section is None:
        raise HTTPException(404, "The selected website section was not found.")
    # Theme revision is pinned in the saved document; never resolve a latest theme.
    websites(svc).theme(document["themeRevisionId"])
    context = SectionSource(siteId=site_id, pageId=page_id, sectionId=section_id,
        sectionType=section["type"], themeRevisionId=document["themeRevisionId"], schemaVersion=document["schemaVersion"],
        baseRevision=site["revisionId"], baseChecksum=canonical_checksum(section, exclude_fields=()), allowedFields=FIELDS,
        copy={"eyebrow": section.get("eyebrow", ""), "title": section["title"], "body": section.get("body", ""), "ctaLabel": section["link"]["label"]})
    return site, section, context.model_dump()


def source(svc, site_id, page_id, section_id):
    access(svc)
    _, _, context = selected(svc, site_id, page_id, section_id)
    return {"contractVersion": 1, "businessId": svc.tenant_id, "source": context}


def intelligence(svc, path, body, authorization):
    url = getattr(svc.settings, "intelligence_api_url", "")
    if not url or not authorization.startswith("Bearer "):
        raise HTTPException(503, "The authenticated section proposal runtime is not configured.")
    try:
        with httpx.Client(timeout=10, follow_redirects=False) as client:
            response = client.post(url.rstrip("/") + "/v1/ai/website-section-proposals/" + path,
                headers={"Authorization": authorization}, json=body)
        if response.status_code == 422:
            raise HTTPException(422, "The section context or generated proposal failed validation.")
        if response.status_code != 200 or len(response.content) > 64000:
            raise ValueError("response")
        result = response.json()
        brief = body.get("brief", body)
        if not isinstance(result, dict) or result.get("contractVersion") != 1 or result.get("tenantId") != svc.tenant_id or result.get("sourceChecksum") != brief["source"]["baseChecksum"]:
            raise ValueError("contract")
        return result
    except (httpx.HTTPError, ValueError, KeyError):
        raise HTTPException(503, "Section proposal runtime is unavailable or incompatible. No fallback was used.") from None


def create(svc, payload, key, authorization):
    context = source(svc, payload.siteId, payload.pageId, payload.sectionId)["source"]
    if context["baseRevision"] != payload.baseRevision or context["baseChecksum"] != payload.baseChecksum:
        raise HTTPException(409, "Save and reload the current website draft before requesting a proposal.")
    preferences = ai_preferences.read(svc)
    prefs = preferences["preferences"]
    if not prefs["language"]:
        raise HTTPException(409, "Choose a language in AI preferences.")
    brief = SectionBrief(tenantId=svc.tenant_id, source=context, instruction=payload.instruction, language=prefs["language"],
        tone=prefs["tone"], maxInputChars=min(prefs["maxInputChars"], preferences["maxInputCharsCeiling"])).model_dump()
    svc.enforce("text", payload.billingSource)
    selected_connection = svc.selection(payload.connectionId, payload.model, "text", payload.billingSource)
    if selected_connection["provider"] != "openai":
        raise HTTPException(422, "This structured workflow supports verified OpenAI text connections only.")
    prepared = intelligence(svc, "prepare", brief, authorization)
    if prepared.get("supportedProviders") != ["openai"] or prepared.get("executionOwner") != "business_api_shared_jobs" or not isinstance(prepared.get("prompt"), str) or not 1 <= len(prepared["prompt"]) <= brief["maxInputChars"]:
        raise HTTPException(503, "Intelligence did not return a compatible section proposal contract.")
    return svc.create_job(JobCreate(purpose=PURPOSE, capability="text", prompt=prepared["prompt"],
        connectionId=payload.connectionId, model=payload.model, billingSource=payload.billingSource, maxCredits=payload.maxCredits), key,
        server_context={"contractVersion": 1, "brief": brief, "preferencesVersion": preferences["version"]})


def context(svc, job):
    ctx = job.selection.get("contentDraft")
    if job.purpose != PURPOSE or not isinstance(ctx, dict) or ctx.get("contractVersion") != 1:
        raise HTTPException(404, "This job is not a website section proposal.")
    if ctx["brief"]["tenantId"] != svc.tenant_id:
        raise HTTPException(403, "This proposal belongs to another business.")
    return ctx


def require_execution(svc, job, *, expiry=True):
    access(svc)
    ctx = context(svc, job)
    if expiry and aware(job.created_at) + timedelta(minutes=30) < now():
        raise HTTPException(409, "Review a new request against the current website draft.")
    if ai_preferences.read(svc)["version"] != ctx["preferencesVersion"]:
        raise HTTPException(409, "AI preferences changed. Review a new request.")
    src = ctx["brief"]["source"]
    if selected(svc, src["siteId"], src["pageId"], src["sectionId"])[2] != src or job.selection["provider"] != "openai":
        raise HTTPException(409, "The selected website revision or supported provider changed.")


def preview(svc, job_id, authorization):
    access(svc)
    job = svc.job(job_id)
    ctx = context(svc, job)
    view = svc.job_view(job)
    result = {"contractVersion": 1, "businessId": svc.tenant_id, "jobId": job_id, "status": view["status"],
        "source": ctx["brief"]["source"], "proposal": None, "reviewHash": None, "factsVerified": False, "saveAllowed": False}
    if view["status"] != "succeeded":
        return result
    src = ctx["brief"]["source"]
    if selected(svc, src["siteId"], src["pageId"], src["sectionId"], revision=src["baseRevision"])[2] != src:
        raise HTTPException(409, "The original proposal source could not be verified.")
    rows = list(svc.db.scalars(select(AIOutputModel).where(AIOutputModel.tenant_id == svc.tenant_id, AIOutputModel.job_id == job_id)))
    if len(rows) != 1 or rows[0].mime_type != "text/plain" or len(rows[0].content) > 16000:
        raise HTTPException(422, "Expected one bounded text proposal.")
    try:
        raw = rows[0].content.decode("utf-8")
        output = checked_output(SectionBrief.model_validate(ctx["brief"]), raw).model_dump(exclude_unset=True)
    except (ValueError, UnicodeError):
        raise HTTPException(422, "Generated section failed validation. No website was changed.") from None
    checked = intelligence(svc, "validate", {"brief": ctx["brief"], "output": raw}, authorization)
    if checked.get("output") != output or checked.get("factsVerified") is not False or checked.get("useAllowed") is not (not output.get("missingInputs")):
        raise HTTPException(503, "Intelligence validation could not be confirmed.")
    review = canonical_checksum({"jobId": job_id, "context": ctx, "output": output}).removeprefix("sha256:")
    return {**result, "proposal": output, "reviewHash": review, "saveAllowed": "templates.manage" in svc.session.permissions,
        "useAllowed": not output.get("missingInputs"), "provenance": {"origin": "ai", "jobId": job_id,
        "provider": job.selection["provider"], "model": job.selection["model"], "generatedAt": job.finished_at}}


def find(svc, key):
    access(svc)
    row = svc.db.scalar(select(AIJobModel).where(AIJobModel.tenant_id == svc.tenant_id, AIJobModel.actor_id == svc.actor,
        AIJobModel.idempotency_key == key, AIJobModel.purpose == PURPOSE))
    return {"contractVersion": 1, "businessId": svc.tenant_id, "job": svc.job_view(row) if row else None}
