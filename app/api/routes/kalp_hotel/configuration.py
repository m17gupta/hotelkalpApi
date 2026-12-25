from fastapi import APIRouter, Depends, Response, HTTPException
from app.core.hotel_access import require_hotel_business
from app.core.security import SessionContext
from app.core.config import get_settings
from app.db.hotel_scope import get_hotel_database as get_runtime_motor_database
from app.services.kalp_hotel.configuration import Configuration, export_configuration, plan_configuration, apply_configuration

router = APIRouter(prefix='/workspace/configuration', tags=['Hotel configuration JSON'])

@router.get('/starter-options')
async def starter_options(session: SessionContext = Depends(require_hotel_business)):
    from app.services.kalp_hotel.starter_options import ROOM_CATEGORIES, BOOKING_SOURCES
    if 'hotel.properties.read' not in (session.permissions or []): raise HTTPException(403, 'Hotel configuration read access is required.')
    return {'roomCategories': ROOM_CATEGORIES, 'bookingSources': BOOKING_SOURCES, 'version': 1,
            'notice': 'Category templates only. Confirm rates, currency, capacity and physical rooms before accepting reservations.'}

@router.post('/starter-options')
async def apply_starters(session: SessionContext = Depends(require_hotel_business)):
    from app.services.kalp_hotel.starter_options import starter_sections
    if 'hotel.properties.manage' not in (session.permissions or []): raise HTTPException(403, 'Hotel configuration management access is required.')
    db = database(session)
    current = await export_configuration(db, session.tenant_id, set(session.permissions or []))
    current['sections'] = starter_sections(current['sections'])
    return await apply_configuration(db, session.tenant_id, set(session.permissions or []), Configuration(**current), session.user_id)

def database(session):
    return get_runtime_motor_database(get_settings(), database_name=session.tenant_db_name)

@router.get('')
async def export(response: Response, session: SessionContext = Depends(require_hotel_business)):
    response.headers['Cache-Control'] = 'private, no-store'
    return await export_configuration(database(session), session.tenant_id, set(session.permissions or []))

@router.post('/validate')
async def validate(payload: Configuration, session: SessionContext = Depends(require_hotel_business)):
    plan = await plan_configuration(database(session), session.tenant_id, set(session.permissions or []), payload)
    return {'valid':True,'changes':plan['changes'],'baseRevision':plan['baseRevision']}

@router.post('/apply')
async def apply(payload: Configuration, session: SessionContext = Depends(require_hotel_business)):
    return await apply_configuration(database(session), session.tenant_id, set(session.permissions or []), payload, session.user_id)
