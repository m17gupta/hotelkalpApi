"""Owned customer Travel offers; staff cannot accept on a customer's behalf."""
from bson import ObjectId
from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session
from app.core.security import get_current_session, SessionContext
from app.core.travel_access import read_travel_controls
from app.db.models import TenantModel
from app.db.session import get_db_session
from app.services import travel_lifecycle as travel, travel_customer_quotes as quotes
from app.services import travel_cancellation_requests as cancellations
from app.services.capabilities import enabled_verticals

router = APIRouter(prefix='/customer/travel', tags=['Customer Travel'])


async def customer_scope(session: SessionContext = Depends(get_current_session), sql: Session = Depends(get_db_session)):
    if not session.user_id:
        raise HTTPException(401, 'Customer sign-in is required.')
    if session.role != 'customer' or not ObjectId.is_valid(session.user_id):
        raise HTTPException(403, 'Sign in to your customer account.')
    tenant = sql.get(TenantModel, session.tenant_id)
    if not tenant or tenant.mongo_db_name != session.tenant_db_name or 'travel' not in enabled_verticals(tenant.vertical_packs):
        raise HTTPException(403, 'Travel is unavailable in this account.')
    modules, features = read_travel_controls(tenant.id, tenant.slug, tenant.mongo_db_name)
    if (isinstance(modules, list) and 'travel' not in modules) or (isinstance(features, list) and 'travel-bookings' not in features):
        raise HTTPException(403, 'Travel bookings are disabled for this business.')
    db = travel.database(tenant.mongo_db_name)
    customer = await db['customers'].find_one({'_id': ObjectId(session.user_id), 'tenant_id': str(tenant.id), 'role': 'customer', 'status': 'active'})
    if not customer:
        raise HTTPException(403, 'An active customer account is required.')
    return session


async def owned_booking(session, identity):
    db = travel.database(session.tenant_db_name)
    booking = await db['travel_bookings'].find_one({'_id': identity, 'portalCustomerId': session.user_id})
    if not booking:
        raise HTTPException(404, 'Trip booking not found in your account.')
    return db, booking


class Acceptance(BaseModel):
    model_config = ConfigDict(extra='forbid')
    content_hash: str = Field(pattern=r'^[a-f0-9]{64}$')


@router.get('/bookings/{identity}/quote')
async def current_quote(identity: str, response: Response, session=Depends(customer_scope)):
    response.headers['Cache-Control'] = 'private, no-store'
    db, booking = await owned_booking(session, identity)
    return await quotes.current_offer(db, booking, session.user_id)


@router.post('/bookings/{identity}/quotes/{offer_id}/accept')
async def accept_quote(identity: str, offer_id: str, payload: Acceptance, response: Response, session=Depends(customer_scope)):
    response.headers['Cache-Control'] = 'private, no-store'
    return await quotes.accept(session.tenant_db_name, identity, offer_id, payload.content_hash, session.user_id)


@router.get('/bookings/{identity}/cancellation')
async def read_cancellation(identity: str, response: Response, session=Depends(customer_scope)):
    response.headers['Cache-Control'] = 'private, no-store'
    _, booking = await owned_booking(session, identity)
    return cancellations.public_request(booking)


@router.post('/bookings/{identity}/cancellation')
async def request_cancellation(identity: str, payload: cancellations.Request, response: Response, session=Depends(customer_scope)):
    response.headers['Cache-Control'] = 'private, no-store'
    return await cancellations.request(session.tenant_db_name, identity, session.user_id, payload)
