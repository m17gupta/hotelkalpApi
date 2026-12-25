"""Platform-admin agency creation and explicit, bounded business delegation."""
import secrets
from typing import Literal
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from app.core.permissions import PLATFORM_AUTHORITY_ROLES
from app.core.security import get_current_session
from app.db.models import AgencyBusinessAccessModel, AgencyModel, TenantModel, UserModel
from app.db.session import get_db_session
from app.repositories.platform import create_agency, create_audit_event
from app.services.agency_business_access import available
from app.services.auth import hash_password
from app.services.instant_access import InstantAccessInput, grant_instant
from app.services.identity_access import AGENCY_MANAGERS
from app.services.agency_accounts import change_agency_role

router = APIRouter(prefix='/platform-access/agencies')


def administrator(db, session, request, permission='platform.agencies.manage'):
    actor = db.get(UserModel, session.user_id) if session.user_id else None
    if (not actor or actor.role not in PLATFORM_AUTHORITY_ROLES or session.role not in PLATFORM_AUTHORITY_ROLES
            or permission not in (session.permissions or []) or getattr(session, 'role_context_role', None)):
        raise HTTPException(403, 'Platform admin authority is required.')
    if getattr(request.app.state, 'mobile_read_only', False):
        raise HTTPException(403, 'This connection is read-only.')


def agency_details(agency):
    return {'id': agency.id, 'name': agency.name, 'slug': agency.slug,
            'region': agency.region, 'status': agency.status}


class AgencyEdit(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    name: str = Field(min_length=2, max_length=255)


@router.put('/{agency_id}')
def edit_agency(agency_id: str, payload: AgencyEdit, request: Request, response: Response,
        session=Depends(get_current_session), db: Session=Depends(get_db_session)):
    administrator(db, session, request)
    agency = db.scalar(select(AgencyModel).where(AgencyModel.id == agency_id).with_for_update())
    if not agency:
        raise HTTPException(404, 'Agency not found.')
    agency.name = payload.name
    create_audit_event(db, tenant_id=None, actor_user_id=session.user_id,
        action='platform.agency.updated', subject_type='agency', subject_id=agency.id,
        metadata_json={'changedFields': ['name']}, force=True)
    db.commit()
    response.headers['Cache-Control'] = 'private, no-store'
    return agency_details(agency)


class AgencyAccountEdit(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=255)
    expectedRole: str = Field(min_length=1, max_length=32)
    role: Literal['agency_admin', 'agency_staff'] | None = None


@router.put('/{agency_id}/accounts/{user_id}')
def edit_agency_account(agency_id: str, user_id: str, payload: AgencyAccountEdit,
        request: Request, response: Response,
        session=Depends(get_current_session), db: Session=Depends(get_db_session)):
    administrator(db, session, request, 'platform.users.manage')
    agency = db.scalar(select(AgencyModel).where(AgencyModel.id == agency_id).with_for_update())
    if not agency:
        raise HTTPException(404, 'Agency not found.')
    user = db.scalar(select(UserModel).where(UserModel.id == user_id,
        UserModel.agency_id == agency_id, UserModel.tenant_id.is_(None),
        UserModel.role.in_(AGENCY_MANAGERS | {'agency_staff'})).with_for_update())
    if not user:
        raise HTTPException(404, 'Agency account not found.')
    if user.role != payload.expectedRole:
        raise HTTPException(409, 'This account role changed. Reload the agency team before editing.')
    previous_role = user.role
    if payload.role is not None:
        change_agency_role(db, session, user, payload.role)
    user.name = payload.name
    create_audit_event(db, tenant_id=None, actor_user_id=session.user_id,
        action='platform.agency_account.updated', subject_type='user', subject_id=user.id,
        metadata_json={'agencyId': agency_id, 'previousRole': previous_role, 'role': user.role,
                       'changedFields': ['name'] + (['role'] if user.role != previous_role else [])}, force=True)
    db.commit()
    response.headers['Cache-Control'] = 'private, no-store'
    return {'id': user.id, 'name': user.name, 'loginId': user.email,
            'agencyId': user.agency_id, 'role': user.role}


class NewAgency(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    name: str = Field(min_length=2, max_length=255)
    slug: str = Field(min_length=3, max_length=120, pattern=r'^[a-z0-9]+(?:-[a-z0-9]+)*$')
    region: str = Field(default='in', min_length=2, max_length=32)


@router.post('')
def add_agency(payload: NewAgency, request: Request, response: Response,
        session=Depends(get_current_session), db: Session=Depends(get_db_session)):
    administrator(db, session, request)
    if db.scalar(select(AgencyModel.id).where(AgencyModel.slug == payload.slug)):
        raise HTTPException(409, 'This agency code already exists.')
    try:
        agency = create_agency(db, slug=payload.slug, name=payload.name, region=payload.region,
            owner_user_id=session.user_id, hashed_password=hash_password(secrets.token_urlsafe(32)))
        create_audit_event(db, tenant_id=None, actor_user_id=session.user_id,
            action='platform.agency.created', subject_type='agency', subject_id=agency.id, force=True)
        db.commit()
    except IntegrityError as exc:
        db.rollback(); raise HTTPException(409, 'This agency code already exists.') from exc
    except Exception as exc:
        db.rollback(); raise HTTPException(503, 'Agency could not be saved.') from exc
    response.headers['Cache-Control']='private, no-store'
    return {**agency_details(agency), 'businessCount':0}


@router.post('/{agency_id}/access/instant')
def add_agency_account(agency_id: str, payload: InstantAccessInput, request: Request, response: Response,
        session=Depends(get_current_session), db: Session=Depends(get_db_session)):
    administrator(db, session, request, 'platform.users.manage')
    agency=db.get(AgencyModel,agency_id)
    if not agency:raise HTTPException(404,'Agency not found.')
    response.headers['Cache-Control']='private, no-store'
    return grant_instant(db,session,payload,agency=agency)


class BusinessDelegation(BaseModel):
    model_config=ConfigDict(extra='forbid')
    role: Literal['business_admin','tenant_staff','hotel_frontdesk','hotel_housekeeping']='tenant_staff'
    active: bool=True


@router.put('/{agency_id}/businesses/{business_id}')
def delegate_business(agency_id:str,business_id:str,payload:BusinessDelegation,request:Request,response:Response,
        session=Depends(get_current_session),db:Session=Depends(get_db_session)):
    administrator(db,session,request,'platform.tenants.manage')
    if not available(db):raise HTTPException(503,'Shared agency access requires the agency-access database update.')
    agency,business=db.get(AgencyModel,agency_id),db.get(TenantModel,business_id)
    if not agency or not business:raise HTTPException(404,'Agency or business not found.')
    if str(business.agency_id)==str(agency.id):raise HTTPException(409,'This is the primary agency. Shared access does not change ownership.')
    if payload.role.startswith('hotel_') and 'hotel' not in (business.vertical_packs or ''):
        raise HTTPException(422,'Choose a role for this business type.')
    try:
        row=db.scalar(select(AgencyBusinessAccessModel).where(AgencyBusinessAccessModel.agency_id==agency_id,
            AgencyBusinessAccessModel.tenant_id==business_id).with_for_update())
        if row is None:
            row=AgencyBusinessAccessModel(agency_id=agency_id,tenant_id=business_id,assigned_by=session.user_id)
            db.add(row)
        row.role_name=payload.role;row.status='active' if payload.active else 'revoked';row.assigned_by=session.user_id
        create_audit_event(db,tenant_id=business_id,actor_user_id=session.user_id,
            action='platform.agency_business_access.updated',subject_type='agency',subject_id=agency_id,
            metadata_json={'role':payload.role,'active':payload.active},force=True)
        db.commit()
    except IntegrityError as exc:
        db.rollback();raise HTTPException(409,'Access changed at the same time. Refresh and retry.') from exc
    except Exception as exc:
        db.rollback();raise HTTPException(503,'Agency access could not be saved.') from exc
    response.headers['Cache-Control']='private, no-store'
    return {'success':True,'agencyId':agency_id,'businessId':business_id,'role':payload.role,'active':payload.active}
