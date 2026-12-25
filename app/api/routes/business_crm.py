from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response, status
from sqlalchemy.orm import Session
from datetime import date

from app.core.authz import require_permission
from app.core.security import SessionContext, get_current_session
from app.db.session import get_db_session
from app.schemas.requests import (
    BusinessCrmContactRequest,
    BusinessCrmCategoryRequest,
    BusinessCrmImportRequest,
    BusinessCrmExportRequest,
    BusinessCrmContactStageRequest,
    UpdateBusinessCrmContactRequest,
    CrmStaffAccessLinkRequest,
    CrmStaffAccessInviteRequest,
)
from app.services import business_crm
from app.services.errors import ConflictError, NotFoundError
from app.repositories import business_crm as crm_repository
from app.services.crm_policy import effective_policy,usage_view,require_workspace


def private(response: Response, request: Request):
    response.headers["Cache-Control"] = "private, no-store"
    read_command = request.url.path in {"/business/crm/contacts/import/preview", "/business/crm/contacts/export"}
    if request.method not in {"GET", "HEAD", "OPTIONS"} and not read_command and getattr(request.app.state, "mobile_read_only", False):
        raise HTTPException(403, "This connection is read-only.")


def crm_allocation(session: SessionContext = Depends(get_current_session), db: Session = Depends(get_db_session)):
    if not session.user_id:
        raise HTTPException(401, "Authentication required.")
    try:
        require_workspace(db, session.tenant_id)
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc


router = APIRouter(dependencies=[Depends(crm_allocation), Depends(private)])


@router.get("/workspace")
async def crm_workspace(search: str = Query(default="", max_length=160), session: SessionContext = Depends(require_permission("business.crm.read")), db: Session = Depends(get_db_session)):
    from app.services.crm_workspace import workspace
    try:
        return await workspace(db, session, search.strip())
    except Exception as exc:
        _raise_http_error(exc)


@router.get("/analytics")
async def crm_analytics(start: date | None = None, end: date | None = None,
        source: str = Query("", max_length=128), group: str = Query("", max_length=120), staff: str = Query("", max_length=120),
        session: SessionContext = Depends(require_permission("business.crm.read")), db: Session = Depends(get_db_session)):
    from app.services.crm_analytics import view
    return await view(db, session, start=start, end=end, source=source, group=group, staff=staff)


@router.get("/analytics/records")
async def crm_analytics_records(metric: str = Query(..., max_length=200), page: int = Query(1, ge=1, le=400),
        start: date | None = None, end: date | None = None, source: str = Query("", max_length=128),
        group: str = Query("", max_length=120), staff: str = Query("", max_length=120),
        session: SessionContext = Depends(require_permission("business.crm.read")), db: Session = Depends(get_db_session)):
    from app.services.crm_analytics import drilldown
    return await drilldown(db, session, metric, page, start=start, end=end, source=source, group=group, staff=staff)


@router.get("/sources")
def crm_sources(session: SessionContext = Depends(require_permission("business.crm.read")), db: Session = Depends(get_db_session)):
    from app.services.crm_sources import catalog
    return catalog(db, session)


@router.get("/sources/{source}")
async def crm_source_list(source: str, search: str = Query("", max_length=120), page: int = Query(1, ge=1, le=10000), session: SessionContext = Depends(require_permission("business.crm.read")), db: Session = Depends(get_db_session)):
    from app.services.crm_sources import listing
    return await listing(db, session, source, search.strip(), page)


@router.get("/sources/{source}/{record_id}")
async def crm_source_detail(source: str, record_id: str, session: SessionContext = Depends(require_permission("business.crm.read")), db: Session = Depends(get_db_session)):
    from app.services.crm_sources import detail
    return await detail(db, session, source, record_id)


def _raise_http_error(exc: Exception) -> None:
    if isinstance(exc, NotFoundError):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    if isinstance(exc, ConflictError):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    raise exc


@router.get("/assignment-options")
async def crm_assignment_options(search: str = Query("", max_length=120), page: int = Query(1, ge=1, le=10000),
        session: SessionContext = Depends(require_permission("business.crm.read")), db: Session = Depends(get_db_session)):
    from app.services.crm_relationships import assignment_options
    return await assignment_options(db, session, search=search, page=page)


@router.put("/contacts/{contact_id}/source-links/{source}/{record_id}")
async def crm_source_associate(contact_id: str, source: str, record_id: str,
        session: SessionContext = Depends(require_permission("business.crm.manage")), db: Session = Depends(get_db_session)):
    from app.services.crm_source_links import associate
    return await associate(db, session, contact_id, source, record_id)


@router.get("/contacts")
async def contacts_list(
    stage_filter: str | None = None,
    search: str | None = None,
    session: SessionContext = Depends(require_permission("business.crm.read")),
    db: Session = Depends(get_db_session),
):
    try:
        contacts = await business_crm.list_contacts(
            db,
            tenant_slug=session.tenant_id,
            db_name=session.tenant_db_name,
            stage=stage_filter,
            search=search,
        )
        return {"tenant_id": session.tenant_id, "contacts": contacts}
    except Exception as exc:
        _raise_http_error(exc)

@router.get("/usage")
async def crm_usage(session:SessionContext=Depends(require_permission("business.crm.read")),db:Session=Depends(get_db_session)):
    used=await crm_repository.count_contacts(session.tenant_db_name);return usage_view(effective_policy(db,session.tenant_id),used)

@router.get("/categories")
async def categories_list(session:SessionContext=Depends(require_permission("business.crm.read")),db:Session=Depends(get_db_session)):
    return await business_crm.list_categories(db,tenant_slug=session.tenant_id,db_name=session.tenant_db_name)

@router.post("/categories",status_code=status.HTTP_201_CREATED)
async def categories_create(payload:BusinessCrmCategoryRequest,session:SessionContext=Depends(require_permission("business.crm.manage")),db:Session=Depends(get_db_session)):
    try:return await business_crm.create_category(db,tenant_slug=session.tenant_id,db_name=session.tenant_db_name,actor_user_id=session.user_id,name=payload.name)
    except Exception as exc:_raise_http_error(exc)


@router.post("/contacts", status_code=status.HTTP_201_CREATED)
async def contacts_create(
    payload: BusinessCrmContactRequest,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key", min_length=8, max_length=160),
    session: SessionContext = Depends(require_permission("business.crm.manage")),
    db: Session = Depends(get_db_session),
):
    try:
        return await business_crm.create_contact(
            db,
            tenant_slug=session.tenant_id,
            db_name=session.tenant_db_name,
            actor_user_id=session.user_id,
            data=payload.model_dump(),
            request_key=idempotency_key,
        )
    except Exception as exc:
        _raise_http_error(exc)

@router.post("/contacts/import")
async def contacts_import(payload:BusinessCrmImportRequest,idempotency_key:str=Header(alias="Idempotency-Key",min_length=8,max_length=160),session:SessionContext=Depends(require_permission("business.crm.import")),db:Session=Depends(get_db_session)):
    try:return await business_crm.import_contacts(db,tenant_slug=session.tenant_id,db_name=session.tenant_db_name,actor_user_id=session.user_id,idempotency_key=idempotency_key,rows=[row.model_dump() for row in payload.rows],duplicate_mode=payload.duplicate_mode)
    except Exception as exc:_raise_http_error(exc)


@router.post("/contacts/import/preview")
async def contacts_import_preview(payload: BusinessCrmImportRequest, session: SessionContext = Depends(require_permission("business.crm.import")), db: Session = Depends(get_db_session)):
    from app.services.crm_transfer import preview
    return await preview(db, session, [row.model_dump() for row in payload.rows], payload.duplicate_mode)


@router.post("/contacts/export")
async def contacts_export(payload: BusinessCrmExportRequest, session: SessionContext = Depends(require_permission("business.crm.read")), db: Session = Depends(get_db_session)):
    from app.services.crm_transfer import export
    return await export(db, session, payload.ids)


@router.put("/contacts/{contact_id}")
async def contacts_update(
    contact_id: str,
    payload: UpdateBusinessCrmContactRequest,
    session: SessionContext = Depends(require_permission("business.crm.manage")),
    db: Session = Depends(get_db_session),
):
    try:
        return await business_crm.update_contact(
            db,
            tenant_slug=session.tenant_id,
            db_name=session.tenant_db_name,
            actor_user_id=session.user_id,
            contact_id=contact_id,
            data=payload.model_dump(exclude_unset=True),
        )
    except Exception as exc:
        _raise_http_error(exc)


@router.get("/contacts/{contact_id}")
async def contacts_detail(contact_id: str, session: SessionContext = Depends(require_permission("business.crm.read")), db: Session = Depends(get_db_session)):
    from app.services.crm_workspace import contact_detail
    return await contact_detail(db, session, contact_id)


@router.get("/contacts/{contact_id}/access")
async def crm_staff_access(contact_id: str, search: str = Query("", max_length=100),
        session: SessionContext = Depends(require_permission("business.crm.read")), db: Session = Depends(get_db_session)):
    from app.services.crm_staff_access import view
    return await view(db, session, contact_id, search)


@router.put("/contacts/{contact_id}/access-link")
async def crm_staff_link(contact_id: str, payload: CrmStaffAccessLinkRequest,
        session: SessionContext = Depends(require_permission("business.crm.manage")), db: Session = Depends(get_db_session)):
    from app.services.crm_staff_access import link
    try:
        return await link(db, session, contact_id, **payload.model_dump())
    except Exception as exc:
        _raise_http_error(exc)


@router.post("/contacts/{contact_id}/access-invitation")
async def crm_staff_invite(contact_id: str, payload: CrmStaffAccessInviteRequest,
        idempotency_key: str = Header(alias="Idempotency-Key", min_length=8, max_length=160),
        session: SessionContext = Depends(require_permission("business.crm.manage")), db: Session = Depends(get_db_session)):
    from app.services.crm_staff_access import invite
    try:
        return await invite(db, session, contact_id, key=idempotency_key, **payload.model_dump())
    except Exception as exc:
        _raise_http_error(exc)


@router.patch("/contacts/{contact_id}/stage")
async def contacts_update_stage(
    contact_id: str,
    payload: BusinessCrmContactStageRequest,
    session: SessionContext = Depends(require_permission("business.crm.manage")),
    db: Session = Depends(get_db_session),
):
    try:
        return await business_crm.update_contact(
            db,
            tenant_slug=session.tenant_id,
            db_name=session.tenant_db_name,
            actor_user_id=session.user_id,
            contact_id=contact_id,
            data={"stage": payload.stage},
        )
    except Exception as exc:
        _raise_http_error(exc)
