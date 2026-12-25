from fastapi import APIRouter, Depends, HTTPException, status, BackgroundTasks
from pydantic import BaseModel
import logging

logger = logging.getLogger(__name__)
from sqlalchemy.orm import Session
from app.db.models import AgencyModel
from app.core.authz import require_permission
from app.core.security import SessionContext, get_current_session
from app.db.session import get_db_session
from app.schemas.requests import CreateAgencyRequest, AgencyDelete
from app.services.errors import ConflictError, ValidationError, NotFoundError
from app.core.config import Settings, get_settings
from app.services.deployment_pipeline import WebsiteProvisioningError
from app.services.platform import (
    create_agency,
    get_agency_by_id,
    list_all_agencies,
    serialize_agency,
    update_agency_whitelabel_domains,
)

router = APIRouter()


class UpdateAgencyRequest(BaseModel):
    name: str | None = None
    languages: list[str] | None = None
    currencies: list[str] | None = None
    whitelabel_domain: str | None = None
    whitelabel_domains: list[str] | None = None


class UpdateAgencyWhitelabelDomainsRequest(BaseModel):
    domains: list[str]


def _assert_agency_access(session: SessionContext, agency_id: str) -> None:
    agency_roles = {"agency", "agency_admin", "agency_owner", "agency_staff"}
    if session.role in agency_roles and session.agency_id != agency_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied")


def _sync_whitelabel_domains(
    *,
    db: Session,
    settings: Settings,
    agency: AgencyModel,
    domains: list[str],
    actor_user_id: str,
):
    try:
        return update_agency_whitelabel_domains(
            db,
            settings,
            agency=agency,
            domains=domains,
            actor_user_id=actor_user_id,
        )
    except ValidationError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except ConflictError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except WebsiteProvisioningError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(exc)) from exc



@router.get("/agencies")
def agencies(
    session: SessionContext = Depends(require_permission("platform.agencies.manage")),
    db: Session = Depends(get_db_session),
):
    return {"agencies": list_all_agencies(db)}


@router.get("/agencies/{agency_id}")
def agencies_get_by_id(
    agency_id: str,
    session: SessionContext = Depends(get_current_session),
    db: Session = Depends(get_db_session),
):
    try:
        return get_agency_by_id(db, agency_id=agency_id)
    except NotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.post("/agencies", status_code=status.HTTP_201_CREATED)
def agencies_create(
    payload: CreateAgencyRequest,
    session: SessionContext = Depends(require_permission("platform.agencies.manage")),
    db: Session = Depends(get_db_session),
):
    try:
        return create_agency(
            db, actor_user_id=session.user_id, slug=payload.slug,
            name=payload.name, region=payload.region,
            owner_user_id=payload.owner_user_id, password=payload.password,
            associate_actor_legacy=False,
        )
    except ValidationError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except ConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc


@router.put("/agencies/{agency_id}")
def agencies_update(
    agency_id: str,
    payload: UpdateAgencyRequest,
    session: SessionContext = Depends(get_current_session),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
):
    _assert_agency_access(session, agency_id)

    agency = db.get(AgencyModel, agency_id)
    if not agency:
        raise HTTPException(status_code=404, detail="Agency not found")

    if payload.name is not None:
        agency.name = payload.name
    if payload.languages is not None:
        agency.languages = payload.languages
    if payload.currencies is not None:
        agency.currencies = payload.currencies
    requested_domains: list[str] | None = None
    if payload.whitelabel_domains is not None:
        requested_domains = payload.whitelabel_domains
    elif "whitelabel_domain" in payload.model_fields_set:
        requested_domains = [payload.whitelabel_domain] if payload.whitelabel_domain else []

    if requested_domains is not None:
        return _sync_whitelabel_domains(
            db=db,
            settings=settings,
            agency=agency,
            domains=requested_domains,
            actor_user_id=session.user_id,
        )

    db.commit()
    db.refresh(agency)

    return serialize_agency(agency)


@router.put("/agencies/{agency_id}/whitelabel-domains")
def agencies_update_whitelabel_domains(
    agency_id: str,
    payload: UpdateAgencyWhitelabelDomainsRequest,
    session: SessionContext = Depends(require_permission("platform.agencies.manage")),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
):
    _assert_agency_access(session, agency_id)
    agency = db.get(AgencyModel, agency_id)
    if not agency:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Agency not found")
    return _sync_whitelabel_domains(
        db=db,
        settings=settings,
        agency=agency,
        domains=payload.domains,
        actor_user_id=session.user_id,
    )


def bg_delete_agency(
    settings: Settings,
    agency_id: str,
    tenant_to_transfer: list,
    governed_ids: list[str],
):
    from app.db.session import get_session_factory
    from app.services.platform import transfer_tenant_multiple, delete_agency_docs

    session_factory = get_session_factory(settings.database_url)
    db = session_factory()
    try:
        if tenant_to_transfer:
            transfer_tenant_multiple(db, settings, tenantIds=tenant_to_transfer, target_agent_id=agency_id)
        delete_agency_docs(db, settings, agency_id)
        db.commit()
    except Exception:
        db.rollback()
        logger.exception(f"Background agency deletion failed for agency {agency_id}")
        return
    finally:
        db.close()


@router.delete("/agency/{id}", status_code=status.HTTP_202_ACCEPTED)
def agency_delete(
    id: str,
    payload: AgencyDelete,
    background_tasks: BackgroundTasks,
    session: SessionContext = Depends(require_permission("platform.tenants.manage")),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
):
    from sqlalchemy import select
    from app.db.models import OperationalJobModel

    agency = db.get(AgencyModel, id)
    if not agency:
        raise HTTPException(status_code=404, detail="Agency not found")

    tenant_data = payload.tenants
    tenant_to_delete = [t for t in tenant_data if t.permanentDelete is True]
    tenant_to_transfer = [t for t in tenant_data if t.permanentDelete is not True]

    ungoverned_ids: list[str] = []
    governed_ids: list[str] = []
    for item in tenant_to_delete:
        bid = str(item.id)
        prefix = f"business-deletion:{bid}:"
        has_request = db.scalar(
            select(OperationalJobModel.id).where(
                OperationalJobModel.job_key.like(f"{prefix}%")
            )
        )
        if has_request:
            governed_ids.append(bid)
        else:
            ungoverned_ids.append(bid)

    if ungoverned_ids:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "GOVERNED_BUSINESS_DELETION_REQUIRED",
                "message": "Agency deletion cannot permanently delete Businesses. Create and complete a governed deletion request for each Business first.",
                "businessIds": sorted(ungoverned_ids),
            },
        )

    if settings.env in {"test", "testing"}:
        from app.services.platform import transfer_tenant_multiple, delete_agency_docs
        try:
            if tenant_to_transfer:
                transfer_tenant_multiple(db, settings, tenantIds=tenant_to_transfer, target_agent_id=id)
            delete_agency_docs(db, settings, id)
            db.commit()
        except Exception as exc:
            db.rollback()
            if isinstance(exc, (NotFoundError, ValidationError, ConflictError, ValueError)):
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
        return {"message": "Agency and associated tenants processed successfully in test.", "success": True}

    background_tasks.add_task(
        bg_delete_agency,
        settings=settings,
        agency_id=id,
        tenant_to_transfer=tenant_to_transfer,
        governed_ids=governed_ids,
    )

    return {"message": "Agency deletion and transfer has been queued in the background.", "success": True}
