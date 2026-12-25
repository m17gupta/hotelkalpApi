from fastapi import APIRouter, Depends, Header, HTTPException, Response, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from sqlalchemy.exc import OperationalError, ProgrammingError
from pymongo.errors import PyMongoError
from app.core.config import get_settings
from app.core.security import get_current_session
from app.db.session import get_db_session
from app.db.models import AIOutputModel
from app.schemas.ai_connections import ConnectionCreate, ConnectionEdit, DefaultWrite, VersionRequest, JobCreate, Capability, AISettingsWrite, AISettingsView, AIAnalyticsView
from app.services.ai_connections import AIConnections, permission
from app.schemas.ai_connections import AIPreferencesView, AIPreferencesWrite


class PrivateAIRoute(APIRoute):
    def get_route_handler(self):
        original = super().get_route_handler()
        async def handle(request):
            try:
                response = await original(request)
            except HTTPException as error:
                code = {401: "authentication_required", 403: "permission_denied", 404: "not_found", 409: "conflict", 422: "validation_failed", 429: "limit_reached", 503: "dependency_unavailable"}.get(error.status_code, "request_failed")
                uncertain = request.method not in {"GET", "HEAD"} and error.status_code >= 500
                response = JSONResponse(status_code=error.status_code, content={"detail": error.detail,
                    "contractVersion": 1, "code": code, "message": error.detail if isinstance(error.detail, str) else "AI request could not be completed.",
                    "correlationId": None, "retryable": False, "outcomeUncertain": uncertain,
                    "guidance": "Read the saved state or job receipt before trying again." if uncertain else "Review the reason and current settings before continuing."})
            except RequestValidationError as error:
                # Pydantic's default 'input' field could echo a submitted API key.
                response = JSONResponse(status_code=422, content={"detail": [{"loc": e["loc"], "msg": e["msg"], "type": e["type"]} for e in error.errors()], "contractVersion": 1, "code": "validation_failed", "message": "Check the submitted fields.", "correlationId": None, "retryable": False, "outcomeUncertain": False})
            except (OperationalError, ProgrammingError):
                response = JSONResponse(status_code=503, content={"detail": "AI connection storage is unavailable. Apply the reviewed API schema update or restore the database connection.", "contractVersion": 1, "code": "dependency_unavailable", "message": "AI storage is unavailable. Read the saved state before trying again.", "correlationId": None, "retryable": False, "outcomeUncertain": request.method not in {"GET", "HEAD"}})
            except PyMongoError:
                response = JSONResponse(status_code=503, content={"detail": "Business AI settings are unavailable. Reload to check the saved state before trying again.", "contractVersion": 1, "code": "dependency_unavailable", "message": "Business AI settings are unavailable. Read the saved state before trying again.", "correlationId": None, "retryable": False, "outcomeUncertain": request.method not in {"GET", "HEAD"}})
            response.headers["Cache-Control"] = "private, no-store"
            return response
        return handle


router = APIRouter(prefix="/ai", tags=["AI Connections"], route_class=PrivateAIRoute)


def service(session=Depends(get_current_session), db=Depends(get_db_session), settings=Depends(get_settings)):
    return AIConnections(db, session, settings)


@router.get("/connections")
def overview(svc=Depends(service)):
    return svc.overview()


@router.get("/draft-runtime")
def runtime_readiness(authorization: str = Header(default=""), svc=Depends(service)):
    from app.services.ai_runtime_readiness import inspect
    return inspect(svc, authorization)


@router.post("/connections", status_code=201)
def create(payload: ConnectionCreate, svc=Depends(service)):
    return svc.create(payload)


@router.patch("/connections/{key}")
def edit(key: str, payload: ConnectionEdit, svc=Depends(service)):
    return svc.edit(key, payload)


@router.post("/connections/{key}/verify")
def verify(key: str, payload: VersionRequest, svc=Depends(service)):
    return svc.verify(key, payload.expectedVersion)


@router.post("/connections/{key}/disconnect")
def disconnect(key: str, payload: VersionRequest, svc=Depends(service)):
    return svc.disconnect(key, payload.expectedVersion)


@router.put("/defaults/{capability}")
def defaults(capability: Capability, payload: DefaultWrite, svc=Depends(service)):
    return svc.set_default(capability, payload)


@router.post("/jobs", status_code=201)
def create_job(payload: JobCreate, key: str = Header(alias="Idempotency-Key"), svc=Depends(service)):
    return svc.create_job(payload, key)


@router.get("/jobs/{key}")
def get_job(key: str, svc=Depends(service)):
    permission(svc.session, "ai.usage.read")
    return svc.job_view(svc.job(key))


@router.post("/jobs/{key}/execute")
def execute(key: str, svc=Depends(service)):
    return svc.execute(key)


@router.get("/usage")
def usage(svc=Depends(service)):
    return svc.usage()


@router.get("/analytics", response_model=AIAnalyticsView)
def analytics(days: int = Query(default=30, ge=1, le=90), business: bool = False, svc=Depends(service)):
    return svc.analytics(days, business)


@router.get("/settings", response_model=AISettingsView)
def settings_view(svc=Depends(service)):
    from app.services.ai_business_settings import read
    return read(svc)


@router.get("/preferences", response_model=AIPreferencesView)
def preferences_view(svc=Depends(service)):
    from app.services.ai_preferences import read
    return read(svc)


@router.put("/preferences", response_model=AIPreferencesView)
def preferences_save(payload: AIPreferencesWrite, svc=Depends(service)):
    from app.services.ai_preferences import save
    return save(svc, payload)


@router.put("/settings", response_model=AISettingsView)
def settings_save(payload: AISettingsWrite, svc=Depends(service)):
    from app.services.ai_business_settings import save
    return save(svc, payload)


@router.get("/jobs/{key}/outputs/{output_id}")
def output(key: str, output_id: str, svc=Depends(service)):
    permission(svc.session, "ai.usage.read")
    svc.job(key)
    row = svc.db.get(AIOutputModel, output_id)
    if not row or row.job_id != key or row.tenant_id != svc.tenant_id:
        raise HTTPException(404, "Output not found in your authorized scope.")
    ext = {"text/plain": "txt", "image/png": "png", "image/jpeg": "jpg", "image/webp": "webp"}[row.mime_type]
    return Response(row.content, media_type=row.mime_type, headers={"Content-Disposition": f'attachment; filename="kalptree-{row.id}.{ext}"', "X-Content-Type-Options": "nosniff"})


def platform_scope(session=Depends(get_current_session)):
    if session.role not in {"platform_owner", "platform_admin", "super_admin"}:
        raise HTTPException(403, "Platform AI governance requires platform authority.")
    permission(session, "companion.policy.manage")
    return session


@router.get("/governance/platform")
def governance(session=Depends(platform_scope), db=Depends(get_db_session), settings=Depends(get_settings)):
    from app.services.agent_policy import view
    from app.services.ai_providers import CATALOGS, PROVIDERS
    result = view(db, session, "platform", "root")
    return {**result, "managedCredentialConfigured": bool(getattr(settings, "ai_managed_openai_key", None)),
            "managedProvider": "openai", "managedLabel": "Kalp AI",
            "managedRates": {k: v for k, v in settings.ai_managed_rates.items() if k in CATALOGS["openai"] and type(v) is int and v > 0},
            "providers": PROVIDERS,
            "unavailable": ["Video/reels", "OAuth connection", "Provider-account billing totals", "Self-service credit checkout"],
            "featureAuthority": "Commercial package grants + business activation; Intelligence managed/BYOK flags also required"}


from app.schemas.agent_policy import AgentPolicyUpdate


@router.put("/governance/platform")
def save_governance(payload: AgentPolicyUpdate, session=Depends(platform_scope), db=Depends(get_db_session), settings=Depends(get_settings)):
    from app.services.agent_policy import save
    save(db, session, "platform", "root", payload)
    return governance(session, db, settings)


from app.schemas.ai_content_drafts import ContentDraftCreate, ContentDraftSave, ContentDraftPreview
from app.services import ai_content_drafts


@router.get("/content-drafts/pages")
def content_pages(svc=Depends(service)):
    ai_content_drafts.access(svc)
    return {"contractVersion": 1, "businessId": svc.tenant_id, "items": ai_content_drafts.cms.pages(svc), "limit": 100}


@router.get("/content-drafts/source")
def content_source(pageSlug: str = Query(min_length=1, max_length=255), blockId: str | None = Query(default=None, max_length=100), svc=Depends(service)):
    return ai_content_drafts.source(svc, pageSlug, blockId)


@router.get("/content-drafts")
def content_find(requestKey: str = Query(min_length=1, max_length=120), svc=Depends(service)):
    return ai_content_drafts.find(svc, requestKey)


@router.post("/content-drafts", status_code=201)
def content_create(payload: ContentDraftCreate, key: str = Header(alias="Idempotency-Key"), authorization: str = Header(default=""), svc=Depends(service)):
    return ai_content_drafts.create(svc, payload, key, authorization)


@router.get("/content-drafts/{job_id}/preview", response_model=ContentDraftPreview)
def content_preview(job_id: str, authorization: str = Header(default=""), svc=Depends(service)):
    return ai_content_drafts.preview(svc, job_id, authorization)


@router.post("/content-drafts/{job_id}/save")
def content_save(job_id: str, payload: ContentDraftSave, key: str = Header(alias="Idempotency-Key"), authorization: str = Header(default=""), svc=Depends(service)):
    return ai_content_drafts.save(svc, job_id, payload, key, authorization)


@router.get("/content-drafts/{job_id}/receipt")
def content_receipt(job_id: str, svc=Depends(service)):
    ai_content_drafts.access(svc)
    ai_content_drafts.context(svc, svc.job(job_id))
    return {"contractVersion": 1, "businessId": svc.tenant_id, **ai_content_drafts.cms.receipt(svc, job_id)}


from app.schemas.ai_section_proposals import SectionProposalCreate, SectionVariantSave, UserSectionVariantSave, SectionVariantRename, SectionVariantUse
from app.services import ai_section_proposals, website_section_variants


@router.get("/website-section-proposals/source")
def section_source(siteId: str = Query(min_length=3, max_length=64), pageId: str = Query(min_length=1, max_length=70), sectionId: str = Query(min_length=1, max_length=70), svc=Depends(service)):
    return ai_section_proposals.source(svc, siteId, pageId, sectionId)


@router.get("/website-section-proposals")
def section_find(requestKey: str = Query(min_length=1, max_length=120), svc=Depends(service)):
    return ai_section_proposals.find(svc, requestKey)


@router.post("/website-section-proposals", status_code=201)
def section_create(payload: SectionProposalCreate, key: str = Header(alias="Idempotency-Key"), authorization: str = Header(default=""), svc=Depends(service)):
    return ai_section_proposals.create(svc, payload, key, authorization)


@router.get("/website-section-proposals/{job_id}/preview")
def section_preview(job_id: str, authorization: str = Header(default=""), svc=Depends(service)):
    return ai_section_proposals.preview(svc, job_id, authorization)


def variant_write(svc, request, key, payload, operation, handler):
    # Reuse the domain's SQL operation receipt and audit. Mongo revision IDs are
    # deterministic too, covering a timeout between Mongo and SQL acknowledgement.
    from app.api.routes.theme_creator import write
    ai_section_proposals.access(svc, generation=False, write=True)
    return write(svc.db, svc.session, request, key, payload, "section_variant." + operation, handler)


@router.post("/website-section-proposals/{job_id}/versions", status_code=201)
def section_save_version(job_id: str, payload: SectionVariantSave, request: Request, key: str = Header(alias="Idempotency-Key", min_length=8, max_length=120), authorization: str = Header(default=""), svc=Depends(service)):
    src = ai_section_proposals.context(svc, svc.job(job_id))["brief"]["source"]
    return variant_write(svc, request, key, {**payload.model_dump(), "siteId": src["siteId"], "jobId": job_id}, "save_ai",
        lambda: website_section_variants.save_ai(svc, job_id, payload, key, authorization))


@router.get("/website-section-versions")
def section_versions(siteId: str = Query(min_length=3, max_length=64), pageId: str = Query(min_length=1, max_length=70), sectionId: str = Query(min_length=1, max_length=70), offset: int = Query(default=0, ge=0, le=200), svc=Depends(service)):
    return website_section_variants.listing(svc, siteId, pageId, sectionId, offset)


@router.post("/website-section-versions", status_code=201)
def section_save_user(payload: UserSectionVariantSave, request: Request, key: str = Header(alias="Idempotency-Key", min_length=8, max_length=120), svc=Depends(service)):
    return variant_write(svc, request, key, payload.model_dump(), "save_user",
        lambda: website_section_variants.save_user(svc, payload, key))


@router.get("/website-section-versions/receipt")
def section_version_receipt(requestKey: str = Query(min_length=8, max_length=120), svc=Depends(service)):
    return website_section_variants.receipt(svc, requestKey)


@router.get("/website-section-versions/{variant_id}")
def section_version(variant_id: str, siteId: str = Query(min_length=3, max_length=64), svc=Depends(service)):
    return website_section_variants.read(svc, siteId, variant_id)


@router.post("/website-section-versions/{variant_id}/rename", status_code=201)
def section_rename(variant_id: str, payload: SectionVariantRename, request: Request, siteId: str = Query(min_length=3, max_length=64), key: str = Header(alias="Idempotency-Key", min_length=8, max_length=120), svc=Depends(service)):
    return variant_write(svc, request, key, {**payload.model_dump(), "siteId": siteId, "variantRevisionId": variant_id}, "rename",
        lambda: website_section_variants.rename(svc, siteId, variant_id, payload.name, key))


@router.post("/website-section-versions/{variant_id}/prepare-use")
def section_use(variant_id: str, payload: SectionVariantUse, svc=Depends(service)):
    return website_section_variants.prepare_use(svc, variant_id, payload)
