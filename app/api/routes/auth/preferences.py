"""Personal preferences use the authenticated identity, never a caller-supplied user ID."""
from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.security import SessionContext, get_current_session
from app.db.models import AccountPreferenceModel, UserModel
from app.db.session import get_db_session
from app.services.invitations import get_user_accessible_workspaces

router = APIRouter(prefix="/preferences/business-favourites", tags=["auth - Preferences"])


class FavouriteWrite(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool


class LegacyFavourites(BaseModel):
    model_config = ConfigDict(extra="forbid")
    businessIds: list[str] = Field(default_factory=list, max_length=1000)


def account(db, session, *, lock=False):
    if not session.user_id:
        raise HTTPException(401, "Sign in to save favourites.")
    query = select(UserModel).where(UserModel.id == session.user_id)
    # Serialize first creation/import and per-business updates, including across devices.
    user = db.scalar(query.with_for_update() if lock else query)
    if not user:
        raise HTTPException(401, "Account is unavailable.")
    return user, {str(row['id']) for row in get_user_accessible_workspaces(db, user)}


def result(db, user, allowed, response):
    response.headers['Cache-Control'] = 'private, no-store'
    row = db.get(AccountPreferenceModel, user.id)
    return {'businessIds': [bid for bid in (row.favourite_business_ids if row else []) if bid in allowed],
            'initialized': row is not None}


@router.get("")
def read(response: Response, session: SessionContext = Depends(get_current_session), db: Session = Depends(get_db_session)):
    user, allowed = account(db, session)
    return result(db, user, allowed, response)


@router.post("/import")
def import_device(payload: LegacyFavourites, response: Response, session: SessionContext = Depends(get_current_session), db: Session = Depends(get_db_session)):
    user, allowed = account(db, session, lock=True)
    if db.get(AccountPreferenceModel, user.id) is None:
        db.add(AccountPreferenceModel(user_id=user.id, favourite_business_ids=list(dict.fromkeys(bid for bid in payload.businessIds if bid in allowed))))
        db.commit()
    return result(db, user, allowed, response)


@router.put("/{business_id}")
def write(business_id: str, payload: FavouriteWrite, response: Response, session: SessionContext = Depends(get_current_session), db: Session = Depends(get_db_session)):
    user, allowed = account(db, session, lock=True)
    if payload.enabled and business_id not in allowed:
        raise HTTPException(403, "This business is outside your access.")
    row = db.get(AccountPreferenceModel, user.id)
    if row is None:
        row = AccountPreferenceModel(user_id=user.id, favourite_business_ids=[])
        db.add(row)
    ids = list(row.favourite_business_ids)
    if payload.enabled and business_id not in ids:
        ids.append(business_id)
    if not payload.enabled:
        ids = [bid for bid in ids if bid != business_id]
    row.favourite_business_ids = ids
    db.commit()
    return result(db, user, allowed, response)
