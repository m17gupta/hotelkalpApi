"""Role changes within a single canonical agency account (never a transfer)."""
from fastapi import HTTPException
from sqlalchemy import select
from app.db.models import UserModel
from app.services.identity_access import AGENCY_MANAGERS


def change_agency_role(db, session, user, role):
    # Callers hold the agency row lock before locking the account. This serializes
    # competing demotions, including the existing instant-access path.
    if role == user.role:
        return
    if user.role == 'agency_owner':
        raise HTTPException(409, 'Agency ownership cannot be changed in this form.')
    if user.id == session.user_id:
        raise HTTPException(409, 'You cannot change your own agency role.')
    if role not in {'agency_admin', 'agency_staff'}:
        raise HTTPException(403, 'Choose an agency role.')
    if user.role in AGENCY_MANAGERS and role == 'agency_staff':
        other_manager = db.scalar(select(UserModel.id).where(
            UserModel.agency_id == user.agency_id, UserModel.tenant_id.is_(None),
            UserModel.id != user.id, UserModel.role.in_(AGENCY_MANAGERS)).limit(1))
        if not other_manager:
            raise HTTPException(409, 'Keep at least one agency administrator. Assign another administrator first.')
    user.role = role
