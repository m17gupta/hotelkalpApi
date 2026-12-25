from app.services.business_activity import recent_businesses, add_business_dates
"""Read-only, bounded hierarchy directory for canonical platform administrators."""
from typing import Literal
from fastapi import APIRouter,Depends,HTTPException,Query,Request,Response
from sqlalchemy import func,select,or_
from sqlalchemy.orm import Session
from app.core.security import get_current_session
from app.db.models import AgencyModel,TenantModel,UserModel,AgencyBusinessAccessModel
from app.core.permissions import PLATFORM_AUTHORITY_ROLES
from app.services.agency_business_access import available, shared_businesses, SHARED_BUSINESS_ROLES
from app.api.routes.mobile_agencies import agency_details
from app.services.directory_verticals import vertical_codes, vertical_options
from app.db.session import get_db_session
from app.services.identity_access import PLATFORM_ROLES,AGENCY_MANAGERS
from app.services.temporary_passwords import can_reset
from app.api.routes.mobile_access import PasswordReset, perform_password_reset

router=APIRouter()


@router.get('/platform-access')
def directory(response:Response,request:Request,section:Literal['people','agencies','businesses']='people',agencyId:str|None=Query(None,max_length=36),search:str=Query('',max_length=100),vertical:str=Query('',max_length=120),
              offset:int=Query(0,ge=0),limit:int=Query(30,ge=1,le=100),session=Depends(get_current_session),db:Session=Depends(get_db_session)):
    principal=db.get(UserModel,session.user_id) if session.user_id else None
    if not principal or principal.role not in PLATFORM_ROLES or 'platform.registry.read' not in (session.permissions or []):
        raise HTTPException(403,'Platform access overview requires platform administrator authority.')
    response.headers['Cache-Control']='private, no-store'
    counts=dict(db.execute(select(UserModel.role,func.count()).where(UserModel.role.in_(PLATFORM_ROLES)).group_by(UserModel.role)).all())
    summary={'platformOwners':counts.get('platform_owner',0),'superAdmins':counts.get('super_admin',0),'platformAdmins':counts.get('platform_admin',0),
             'platformStaff':counts.get('platform_staff',0),'agencies':db.scalar(select(func.count()).select_from(AgencyModel)),'businesses':db.scalar(select(func.count()).select_from(TenantModel))}
    agency = db.get(AgencyModel,agencyId) if agencyId else None
    if agencyId and agency is None:raise HTTPException(404,'Agency not found.')
    managing=principal.role in PLATFORM_AUTHORITY_ROLES and session.role in PLATFORM_AUTHORITY_ROLES and not getattr(session,'role_context_role',None) and not getattr(request.app.state,'mobile_read_only',False)
    can_edit_accounts = managing and 'platform.users.manage' in session.permissions
    filters = []
    if section=='people':
        query=select(UserModel).where(UserModel.agency_id==agencyId,UserModel.role.in_(AGENCY_MANAGERS|{'agency_staff'})) if agencyId else select(UserModel).where(UserModel.role.in_(PLATFORM_ROLES))
        total=db.scalar(select(func.count()).select_from(query.subquery()))
        rows=db.scalars(query.order_by(UserModel.role,UserModel.email).offset(offset).limit(limit)).all()
        items=[{'id':row.id,'name':row.name or row.email,'loginId':row.email,'role':row.role,'scope':'agency' if agencyId else 'platform','isSelf':row.id==session.user_id,'canResetPassword':can_reset(db,session,row)} for row in rows]
        for row, item in zip(rows, items):
            item['canEdit'] = bool(agencyId and can_edit_accounts and row.tenant_id is None)
            item['editableRoles'] = ['agency_admin', 'agency_staff'] if item['canEdit'] and row.role != 'agency_owner' and row.id != session.user_id else []
    elif section=='agencies':
        total=summary['agencies']
        rows=db.scalars(select(AgencyModel).order_by(AgencyModel.name,AgencyModel.id).offset(offset).limit(limit)).all()
        business_counts=dict(db.execute(select(TenantModel.agency_id,func.count()).where(TenantModel.agency_id.in_([row.id for row in rows])).group_by(TenantModel.agency_id)).all())
        if available(db):
            delegated_counts=dict(db.execute(select(AgencyBusinessAccessModel.agency_id,func.count()).join(TenantModel,TenantModel.id==AgencyBusinessAccessModel.tenant_id).where(
                AgencyBusinessAccessModel.agency_id.in_([row.id for row in rows]),AgencyBusinessAccessModel.status=='active',AgencyBusinessAccessModel.role_name.in_(SHARED_BUSINESS_ROLES),TenantModel.agency_id!=AgencyBusinessAccessModel.agency_id).group_by(AgencyBusinessAccessModel.agency_id)).all())
            for key,count in delegated_counts.items():business_counts[key]=business_counts.get(key,0)+count
        items=[{**agency_details(row),'businessCount':business_counts.get(row.id,0)} for row in rows]
    else:
        query=select(TenantModel)
        delegated={row.tenant_id:row.role_name for row in shared_businesses(db,agencyId)} if agencyId else {}
        if agencyId:query=query.where(or_(TenantModel.agency_id==agencyId,TenantModel.id.in_(delegated)))
        packs = db.scalars(query.with_only_columns(TenantModel.vertical_packs).distinct()).all()
        filters = vertical_options(packs)
        if vertical:
            if vertical == 'portfolio': vertical = 'cms'
            query = query.where(TenantModel.vertical_packs.in_([pack for pack in packs if vertical in vertical_codes(pack)]))
        if search.strip():query=query.where(TenantModel.display_name.icontains(search.strip(),autoescape=True))
        total=db.scalar(select(func.count()).select_from(query.subquery()))
        rows=db.scalars(recent_businesses(query).offset(offset).limit(limit)).all()
        items=[{'id':row.id,'slug':row.slug,'name':row.display_name,'vertical':row.vertical_packs,'agencyId':row.agency_id,'role':principal.role,
                'association':'primary' if str(row.agency_id)==str(agencyId) else 'shared' if row.id in delegated else None,'delegatedRole':delegated.get(row.id)} for row in rows]
    if section=='businesses':
        items=add_business_dates(db,items)
        from app.db.models import BusinessLifecycleModel
        states={row.tenant_id:row.status for row in db.scalars(select(BusinessLifecycleModel).where(BusinessLifecycleModel.tenant_id.in_([item['id'] for item in items]))).all()}
        for item in items:
            item['status']=states.get(item['id'],'active')
            item['canManageLifecycle']=managing and bool(set(session.permissions or []) & {'platform.tenants.lifecycle.manage','platform.tenants.deletion.read'})
    assignable=['platform_admin','platform_staff'] if can_edit_accounts else []
    from app.services.platform_infrastructure import is_platform_actor
    return {'canReadInfrastructure':is_platform_actor(db,session),'items':items,'total':total,'offset':offset,'limit':limit,'summary':summary,'assignablePlatformRoles':assignable,
        'agency': agency_details(agency) if agency else None, 'businessTypes': filters,
        'canEditAgency': managing and 'platform.agencies.manage' in session.permissions,
        'canCreateAgency':managing and 'platform.agencies.manage' in session.permissions,
        'canOnboardBusiness':managing and 'platform.onboarding.manage' in session.permissions,
        'canManageAgencyAccess':managing and 'platform.users.manage' in session.permissions,
        'canShareBusiness':managing and 'platform.tenants.manage' in session.permissions and available(db)}


@router.post('/platform-access/{user_id}/reset-password')
def reset_platform_password(user_id: str, payload: PasswordReset, request: Request, response: Response,
        session=Depends(get_current_session), db: Session=Depends(get_db_session)):
    if session.role not in PLATFORM_ROLES or 'platform.registry.read' not in (session.permissions or []):
        raise HTTPException(403, 'Platform access is required.')
    user = db.get(UserModel, user_id)
    if not user or user.role not in PLATFORM_ROLES | AGENCY_MANAGERS | {'agency_staff'}:
        raise HTTPException(404, 'Platform or agency account not found.')
    return perform_password_reset(db, session, user, payload, request, response)
