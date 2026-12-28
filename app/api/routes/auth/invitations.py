from __future__ import annotations

from datetime import UTC, datetime, timedelta
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.routes.auth.users import _serialize_user_session
from app.core.config import Settings, get_settings
from app.core.security import SessionContext, get_current_session
from app.db.models import UserModel
from app.db.session import get_db_session
from app.schemas.responses import LoginResponse
from app.services.auth import get_user_permissions
from app.services.invitations import (
    accept_invitation,
    get_user_accessible_workspaces,
    invite_or_assign_user,
    validate_invitation_token,
)

router = APIRouter(tags=["auth - Invitations & Multi-Project Access"])


class RoleContextInput(BaseModel):
    model_config = {"extra":"forbid"}
    role: str = Field(min_length=1,max_length=100)


@router.get('/role-contexts')
def role_context_options(request: Request, response: Response, session: SessionContext = Depends(get_current_session), db: Session = Depends(get_db_session)):
    from app.services.role_context import catalogue
    response.headers['Cache-Control']='private, no-store'
    return catalogue(db,session,request.headers.get('x-hotel-property-id'))


@router.post('/role-contexts')
def role_context_create(payload: RoleContextInput, request: Request, response: Response, session: SessionContext = Depends(get_current_session), db: Session = Depends(get_db_session)):
    from app.services.role_context import issue
    response.headers['Cache-Control']='private, no-store'
    return issue(db,session,payload.role,request.headers.get('x-hotel-property-id'))


@router.get("/invitations")
def invitation_list(response:Response,offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=100),
                    session: SessionContext = Depends(get_current_session), db: Session = Depends(get_db_session)):
    from app.services.invitation_management import list_invitations
    response.headers['Cache-Control']='private, no-store'
    return list_invitations(db, session, offset=offset, limit=limit)


@router.get("/invitations/roles")
def assignable_roles(session: SessionContext = Depends(get_current_session), db: Session = Depends(get_db_session)):
    from app.services.invitation_management import invitation_roles
    return invitation_roles(db, session)


@router.get("/workspace-access")
async def workspace_access(request: Request, session: SessionContext = Depends(get_current_session), db: Session = Depends(get_db_session)):
    from app.db.models import TenantModel
    from app.services.invitation_management import managed_tenant
    tenant = db.get(TenantModel, session.tenant_id)
    if not tenant or not session.user_id:
        raise HTTPException(403, "Select an authorized business.")
    try:
        managed_tenant(db, session)
        can_invite = True
    except HTTPException:
        can_invite = False
    from app.services.mobile_verticals import mobile_vertical_profile
    from app.services.business_allocations import read as read_allocation
    allocation = read_allocation(db, str(tenant.id))
    if allocation['modules'].get('events.workspace'):
        from app.services.business_allocations import SHARED, event_catalog_access
        active, choices = event_catalog_access(db)
        if 'hotel' in allocation['assignedPacks']:
            from app.services.kalp_hotel.business_features import snapshot
            active = active and bool(session.tenant_db_name) and (await snapshot(session.tenant_db_name))['flags']['events']
        allocation['modules']['events.workspace'] = active
        for key in SHARED['events.workspace']:
            allocation['features'][key] = active and key in choices and allocation['features'].get(key) is True
    return {"tenantId": tenant.id, "slug": tenant.slug, "name": tenant.display_name,
            "vertical": tenant.vertical_packs, "businessType": tenant.business_type,
            "verticalProfile": mobile_vertical_profile(tenant.vertical_packs, session.permissions or []),
            "businessAllocation": allocation,
            "permissions": session.permissions or [], "canManageInvitations": can_invite,
            "canViewBusinessAccess":can_invite or session.role=='platform_staff',
            "readOnly": bool(getattr(request.app.state, "mobile_read_only", False))}


class InviteUserRequest(BaseModel):
    email: str = Field(min_length=3, max_length=255)
    role: str = "tenant_staff"
    tenant_ids: list[str] = Field(default_factory=list)
    agency_id: str | None = None
    name: str | None = None
    first_name: str | None = None
    last_name: str | None = None
    origin: str | None = None


class AcceptInvitationRequest(BaseModel):
    token: str = Field(min_length=10)
    password: str = Field(min_length=6)
    name: str | None = None
    first_name: str | None = None
    last_name: str | None = None


@router.post("/invitations", summary="Invite a new user or grant project access to an existing user")
def create_invitation(
    payload: InviteUserRequest,
    session: SessionContext = Depends(get_current_session),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
):
    """Invite user to project(s) based on caller's delegated access."""
    return invite_or_assign_user(
        db,
        settings,
        session,
        email=payload.email,
        role_name=payload.role,
        tenant_ids=payload.tenant_ids,
        agency_id=payload.agency_id,
        first_name=payload.first_name,
        last_name=payload.last_name,
        name=payload.name,
        origin=payload.origin,
    )


@router.get("/invitations/validate", summary="Validate an invitation token")
def validate_invitation(
    token: str = Query(..., min_length=10),
    db: Session = Depends(get_db_session),
):
    """Validate token and return invitation recipient, role, and business details."""
    return validate_invitation_token(db, token)


@router.post("/invitations/accept", summary="Accept invitation and set account password")
def accept_user_invitation(
    payload: AcceptInvitationRequest,
    response: Response,
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
):
    """Accept invitation, set user password/name, activate memberships, and return authenticated session."""
    user, tenant, token = accept_invitation(
        db,
        settings,
        token=payload.token,
        password=payload.password,
        name=payload.name,
        first_name=payload.first_name,
        last_name=payload.last_name,
    )

    primary_tenant_id = str(tenant.id) if tenant else None
    permissions = get_user_permissions(db, user.id, primary_tenant_id, user.agency_id)
    session_payload = _serialize_user_session(db, user, tenant_id=primary_tenant_id, permissions=permissions)

    # Set auth cookie
    response.set_cookie(
        key="auth_token",
        value=token,
        httponly=False,
        secure=True,
        samesite="none",
        max_age=1440 * 60,
        path="/",
    )

    expires_at = datetime.now(tz=UTC) + timedelta(hours=8)
    workspaces = get_user_accessible_workspaces(db, user)

    return {
        "access_token": token,
        "expires_at": expires_at.isoformat(),
        "session": session_payload,
        "permissions": permissions,
        "workspaces": workspaces,
        "success": True,
    }


@router.get("/my-tenants", summary="List all workspaces/projects accessible by the authenticated user")
def list_my_tenants(
    session: SessionContext = Depends(get_current_session),
    db: Session = Depends(get_db_session),
):
    """Return all projects/businesses the current user is authorized to access."""
    if not session.user_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required.",
        )

    user = db.get(UserModel, session.user_id)
    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found.")

    from app.services.workspace_publication import add_publication_status
    from app.services.business_activity import add_business_dates
    workspaces = add_business_dates(db, add_publication_status(db, get_user_accessible_workspaces(db, user)))
    return {
        "items": workspaces,
        "total": len(workspaces),
        "success": True,
    }


@router.get("/invitations/{invitation_id}")
def get_invitation(invitation_id: str, session: SessionContext = Depends(get_current_session), db: Session = Depends(get_db_session)):
    from app.services.invitation_management import invitation_detail, serialize
    return serialize(invitation_detail(db, session, invitation_id))


@router.post("/invitations/{invitation_id}/revoke")
def revoke_user_invitation(invitation_id: str, session: SessionContext = Depends(get_current_session), db: Session = Depends(get_db_session)):
    from app.services.invitation_management import revoke_invitation
    return revoke_invitation(db, session, invitation_id)
