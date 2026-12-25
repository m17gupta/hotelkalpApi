"""Hotel configuration authority, separate from operational room status grants."""
from fastapi import HTTPException
from app.core.permissions import PLATFORM_AUTHORITY_ROLES

def is_hotel_admin(session):
    role = getattr(session, 'role_context_role', None) or session.role
    return role in PLATFORM_AUTHORITY_ROLES | {'tenant_admin'}

def require_hotel_admin(session):
    if not is_hotel_admin(session):
        raise HTTPException(403, 'Only Platform or Business admin can change Hotel configuration and rates.')
    return session
