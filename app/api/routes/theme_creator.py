from typing import Annotated
from fastapi import APIRouter, Depends, Header, Request, HTTPException
from sqlalchemy.orm import Session
from app.contracts.v2 import ApiEnvelope
from app.core.authz import require_permission
from app.core.config import Settings, get_settings
from app.core.security import SessionContext
from app.db.mongo import get_runtime_mongo_database
from app.db.session import get_db_session
from app.schemas.theme_creator import PackageWrite, ExportRequest, ImportPlanRequest, ApplyRequest, AnalysisRequest, ThemeVariationCreate
from app.services.theme_creator import ThemeCreatorService, CONTRACT, analyse
from app.services.kcp_api import execute_kcp_write
from app.services.errors import ConflictError
from fastapi.responses import Response
from starlette.concurrency import run_in_threadpool
from app.api.routes.scoped_contract import ScopedRoute
from app.services.website_authoring import WebsiteAuthoring
from app.schemas.vertical_website import VerticalWebsiteWrite

router = APIRouter(prefix="/v2/theme-creator", tags=["Theme Creator"])
RequestKey = Annotated[str, Header(alias="Idempotency-Key", min_length=8, max_length=120)]

drafts = APIRouter(route_class=ScopedRoute)


def authoring(session=Depends(require_permission("templates.read")), settings=Depends(get_settings), db=Depends(get_db_session)):
    return WebsiteAuthoring(db, settings, session)


@drafts.get('/starters')
async def website_starters(api=Depends(authoring)):
    rooms = []
    if api.can_read("hotel"):
        from app.services.kalp_hotel import room_type_options
        options = await room_type_options.snapshot(api.tenant.mongo_db_name)
        rooms = [(r["value"], r["label"]) for r in options["items"]
                 if r["value"] in options["selected"] and r["roomTypeIds"]][:24]
    return ApiEnvelope(data=await run_in_threadpool(api.catalog, rooms))


@router.get('/components')
def shared_components(session: SessionContext = Depends(require_permission('templates.read')), settings: Settings = Depends(get_settings)):
    from app.services.theme_components import component_catalog
    return ApiEnvelope(data=component_catalog(get_runtime_mongo_database(settings)))

@drafts.get('/websites')
def websites(siteId: str | None = None, revisionId: str | None = None, api=Depends(authoring)):
    if revisionId and not siteId:
        raise HTTPException(422, "Select a website for this revision.")
    return ApiEnvelope(data=api.sites.read(siteId, revisionId) if siteId else api.sites.list())


@drafts.get("/websites/{siteId}/real-estate-preview")
def estate_preview(siteId: str, api=Depends(authoring)):
    return ApiEnvelope(data=api.preview(siteId))


@drafts.post('/websites', status_code=201)
def save_website(payload: VerticalWebsiteWrite, request: Request, idempotency_key: RequestKey,
                 session: SessionContext = Depends(require_permission('templates.manage')),
                 settings: Settings = Depends(get_settings), db: Session = Depends(get_db_session)):
    api = WebsiteAuthoring(db, settings, session, write=True)
    document = api.check_write(payload)
    fingerprint = {**payload.model_dump(), "document": document, "actor": session.user_id}
    # Check access and reference eligibility before even a successful replay.
    def save():
        service(settings, session)
        return api.sites.save(payload.siteId, document, payload.expectedRevisionId, idempotency_key)
    return write(db, session, request, idempotency_key, fingerprint, 'save_website', save)


router.include_router(drafts)


def service(settings, session):
    # Constructor validates scope before resolving a tenant database.
    from app.services.theme_creator import scope
    scope(session)
    result = ThemeCreatorService(get_runtime_mongo_database(settings), get_runtime_mongo_database(settings, database_name=session.tenant_db_name), session)
    result.ensure_indexes()
    return result


def write(db, session, request, key, payload, operation, handler):
    from app.services.theme_creator import scope
    scope(session)
    try:
        result, replayed = execute_kcp_write(db, session=session, operation=f"theme_creator.{operation}", idempotency_key=key,
            request_payload=payload, subject_type="website_package", subject_id=payload.get("siteId", "import"), request_path=request.url.path,
            tenant_scoped=True, handler=lambda: (handler(), False), inactive=True)
    except ConflictError as exc:
        raise HTTPException(409, str(exc)) from exc
    return ApiEnvelope(data={**result, "replayed": replayed})


@router.get("/contracts")
def contracts(session: SessionContext = Depends(require_permission("templates.read"))):
    return ApiEnvelope(data=CONTRACT)


@router.post("/analyses")
def analysis(payload: AnalysisRequest, session: SessionContext = Depends(require_permission("templates.read"))):
    return ApiEnvelope(data=analyse(payload.document))


@router.get("/catalog")
def catalog(session: SessionContext = Depends(require_permission("templates.read")), settings: Settings = Depends(get_settings)):
    from app.services.theme_creator_library import catalog as read_catalog
    return ApiEnvelope(data=read_catalog(get_runtime_mongo_database(settings), session))


@router.post("/themes", status_code=201)
def create_theme(payload: ThemeVariationCreate, request: Request, idempotency_key: RequestKey,
                 session: SessionContext = Depends(require_permission("templates.manage")), settings: Settings = Depends(get_settings), db: Session = Depends(get_db_session)):
    from app.services.theme_creator_library import create_variation
    return write(db, session, request, idempotency_key, payload.model_dump(), "create_variation",
                 lambda: create_variation(service(settings, session).control, session, payload.name, payload.sourceRevisionId, payload.tokens, idempotency_key, payload.verticals))


@router.get("/packages/{site_id}")
def get_package(site_id: str, session: SessionContext = Depends(require_permission("templates.read")), settings: Settings = Depends(get_settings)):
    return ApiEnvelope(data=service(settings, session).current(site_id))


@router.post("/packages", status_code=201)
def save_package(payload: PackageWrite, request: Request, idempotency_key: RequestKey,
                 session: SessionContext = Depends(require_permission("templates.manage")), settings: Settings = Depends(get_settings), db: Session = Depends(get_db_session)):
    return write(db, session, request, idempotency_key, payload.model_dump(), "save", lambda: service(settings, session).save(payload.siteId, payload.document, payload.expectedRevisionId, idempotency_key))


@router.post("/packages/{site_id}/exports")
def export_package(site_id: str, payload: ExportRequest, session: SessionContext = Depends(require_permission("templates.read")), settings: Settings = Depends(get_settings)):
    return ApiEnvelope(data=service(settings, session).export(site_id, payload.revisionId, payload.mode))


@router.post("/packages/{site_id}/archive")
def project_archive(site_id: str, payload: ExportRequest, request: Request, session: SessionContext = Depends(require_permission("templates.read")), settings: Settings = Depends(get_settings)):
    from app.services.theme_creator_archive import build_project_archive
    root = getattr(request.app.state, "theme_creator_export_root", None)
    if not root or payload.mode != "project":
        raise HTTPException(409, "A registered source artifact is required for a full project archive.")
    package = service(settings, session).export(site_id, payload.revisionId, "project")
    return Response(build_project_archive(root, package), media_type="application/zip", headers={"Content-Disposition": 'attachment; filename="kalp-project.zip"', "Cache-Control": "no-store"})


@router.post("/import-plans", status_code=201)
def import_plan(payload: ImportPlanRequest, request: Request, idempotency_key: RequestKey,
                session: SessionContext = Depends(require_permission("templates.use")), settings: Settings = Depends(get_settings), db: Session = Depends(get_db_session)):
    return write(db, session, request, idempotency_key, payload.model_dump(), "plan", lambda: service(settings, session).plan(payload.siteId, payload.expectedRevisionId, payload.package))


@router.post("/import-plans/{plan_id}/apply")
def apply_plan(plan_id: str, payload: ApplyRequest, request: Request, idempotency_key: RequestKey,
               session: SessionContext = Depends(require_permission("templates.manage")), settings: Settings = Depends(get_settings), db: Session = Depends(get_db_session)):
    return write(db, session, request, idempotency_key, {"planId": plan_id, **payload.model_dump()}, "apply", lambda: service(settings, session).apply(plan_id, payload.checksum, idempotency_key))
