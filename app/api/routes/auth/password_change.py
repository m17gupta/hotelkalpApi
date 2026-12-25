from datetime import UTC, datetime, timedelta
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, SecretStr
from sqlalchemy import select
from sqlalchemy.orm import Session
from app.core.config import get_settings
from app.core.security import create_access_token, get_current_session
from app.db.models import UserModel
from app.db.session import get_db_session
from app.repositories.platform import create_audit_event
from app.services.account_sessions import revoke_all, credential_revision
from app.services.auth import hash_password, verify_password
from app.services.security_audit import request_context
from app.services.temporary_passwords import pending_change, require_temporary_reset
from app.api.routes.auth.users import _serialize_user_session

router = APIRouter(tags=['auth - Password change'])


class PasswordChange(BaseModel):
    model_config = ConfigDict(extra='forbid')
    password: SecretStr


@router.post('/change-temporary-password')
def change_password(payload: PasswordChange, request: Request, response: Response,
        session=Depends(get_current_session), db: Session=Depends(get_db_session)):
    require_temporary_reset()
    if not session.user_id:
        raise HTTPException(401, 'Sign in before choosing your password.')
    if getattr(request.app.state, 'mobile_read_only', False):
        raise HTTPException(403, 'This connection is read-only.')
    password = payload.password.get_secret_value()
    if len(password) < 12 or len(password.encode('utf-8')) > 72:
        raise HTTPException(422, 'Use at least 12 characters and at most 72 UTF-8 bytes.')
    try:
        user = db.scalar(select(UserModel).where(UserModel.id == session.user_id).with_for_update().execution_options(populate_existing=True))
        if user is None:
            raise HTTPException(401, 'Account not available.')
        if session.credential_revision != credential_revision(user.hashed_password, get_settings()):
            raise HTTPException(401, 'Your password changed. Sign in again.')
        pending = pending_change(db, user.id)
        if pending is None:
            raise HTTPException(409, 'No temporary password change is pending.')
        if verify_password(password, user.hashed_password):
            raise HTTPException(422, 'Choose a password different from the temporary password.')
        # A freshly authenticated OTP session is sufficient; the temporary
        # password is deliberately not required a second time.
        user.hashed_password = hash_password(password)
        revoke_all(db, user.id)
        db.delete(pending)
        create_audit_event(db, tenant_id=user.tenant_id, actor_user_id=user.id, actor_email=user.email,
            action='auth.temporary_password_changed', subject_type='user', subject_id=user.id,
            description='Account holder completed the mandatory password change.',
            metadata_json={'sessionsRevoked': True}, status_code=200, force=True, **request_context(request))
        db.commit()
    except HTTPException:
        db.rollback()
        raise
    except Exception as error:
        db.rollback()
        raise HTTPException(503, 'The password change could not be saved.') from error
    token = create_access_token(id=user.id, email=user.email, role=user.role,
        tenant_id=user.tenant_id, agency_id=user.agency_id,
        settings=get_settings(), password_hash=user.hashed_password)
    response.headers['Cache-Control'] = 'private, no-store'
    # API clients replace their session; existing browser-cookie clients also
    # receive the new credential-bound session.
    for key in ['auth_token'] + ([f'auth_token_{session.tenant_db_name}', f'{session.tenant_db_name}_auth_token'] if session.tenant_db_name else []):
        response.set_cookie(key, token, httponly=True, secure=get_settings().env not in {'development','test','testing'}, samesite='lax', path='/')
    return {'access_token': token, 'expires_at': (datetime.now(UTC) + timedelta(hours=8)).isoformat(),
        'session': _serialize_user_session(db, user)}
