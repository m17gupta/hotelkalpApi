from fastapi import Depends, HTTPException
from app.core.security import get_current_session
from app.db.session import get_db_session
from app.services import business_allocations


def require_business_module(key: str):
    def dependency(session=Depends(get_current_session), db=Depends(get_db_session)):
        try:
            business_allocations.require_module(db, session.tenant_id, key)
        except PermissionError as exc:
            raise HTTPException(403, str(exc)) from exc
        return session
    return dependency


def require_business_feature(key: str):
    def dependency(session=Depends(get_current_session), db=Depends(get_db_session)):
        try:
            business_allocations.require_feature(db, session.tenant_id, key)
        except PermissionError as exc:
            raise HTTPException(403, str(exc)) from exc
        return session
    return dependency
