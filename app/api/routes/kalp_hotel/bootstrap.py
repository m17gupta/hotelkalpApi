"""Bounded model-projected reads for the in-memory Hotel workspace cache."""
import json
from datetime import datetime, UTC
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from fastapi.encoders import jsonable_encoder
from app.core.hotel_access import require_hotel_business
from app.core.security import SessionContext
from app.core.config import get_settings
from app.db.hotel_scope import get_hotel_database as get_runtime_motor_database
from app.repositories.kalp_hotel.compatibility import map_identity
from app.models.kalp_hotel.rooms import KalpHotelRoom
from app.models.kalp_hotel.room_types import KalpHotelRoomType
from app.models.kalp_hotel.bookings import KalpHotelBooking
from app.schemas.kalp_hotel.business_scope import HotelBusinessBootstrap
from app.services.kalp_hotel.room_attributes import effective_room

router = APIRouter(prefix='/workspace/bootstrap', tags=['Hotel workspace bootstrap'])
RESOURCES = {
    'rooms': ('rooms', 'hotel.rooms.read', KalpHotelRoom),
    'room-types': ('room_types', 'hotel.rooms.read', KalpHotelRoomType),
    'bookings': ('bookings', 'hotel.reservations.read', KalpHotelBooking),
}


@router.get('/{resource}',response_model=HotelBusinessBootstrap)
async def bootstrap(resource: str, response: Response,
                    offset: int = Query(0, ge=0, le=10000), limit: int = Query(200, ge=1, le=200), include_test: bool = False,
                    session: SessionContext = Depends(require_hotel_business)):
    if resource not in RESOURCES:
        raise HTTPException(404, 'No bulk cache adapter for this resource.')
    collection, grant, model = RESOURCES[resource]
    permissions = session.permissions or []
    # Match canonical room-type reads without granting property readers access
    # to operational rooms or bookings.
    can_read = grant in permissions or (
        resource == 'room-types' and 'hotel.properties.read' in permissions
    )
    if not can_read:
        raise HTTPException(403, 'This hotel resource is not permitted.')
    response.headers['Cache-Control'] = 'private, no-store'
    db = get_runtime_motor_database(get_settings(), database_name=session.tenant_db_name)
    query = {} if include_test else {key: {'$ne': True} for key in ['sampleData', 'sample_data', 'isTest', 'is_test']}
    total = await db[collection].count_documents(query)
    if total > 10000:
        raise HTTPException(409, 'This dataset exceeds the 10,000-record workspace limit. Use a narrower operational view.')
    # List metadata must never transport embedded room photography. Full media
    # remains available on the existing room-type detail endpoint.
    projection = {'images': 0} if resource == 'room-types' else None
    docs = await db[collection].find(query, projection).sort('_id', 1).skip(offset).limit(limit).to_list(length=limit)
    items = [model(**map_identity(doc)) for doc in docs]
    if resource == 'rooms':
        type_docs = await db['room_types'].find({}, {'images': 0}).limit(10001).to_list(length=10001)
        if len(type_docs) > 10000:
            raise HTTPException(409, 'Room types exceed the workspace limit.')
        types = {}
        for doc in type_docs:
            room_type = KalpHotelRoomType(**map_identity(doc))
            types[room_type.id] = room_type
            types[str(doc['_id'])] = room_type
        result = [effective_room(item, types.get(item.room_type_id)) for item in items]
        from app.services.kalp_hotel.reservation_status import room_rows
        result = await room_rows(session.tenant_db_name, result)
    else:
        result = [item.model_dump(by_alias=True, exclude={'images'} if resource == 'room-types' else set()) | ({'roomAttributesVersion': 1, 'mediaInDetail': True} if resource == 'room-types' else {}) for item in items]
    encoded = jsonable_encoder(result)
    if resource == 'bookings':
        for row in encoded:
            for key in ['primaryAadharNo', 'primaryAadharFileUrl', 'specialRequests']:
                row.pop(key, None)
            if isinstance(row.get('coGuests'), list):
                row['coGuests'] = [{'customerId': guest.get('customerId') or guest.get('customer_id'), 'kind': guest.get('kind')} for guest in row['coGuests']]
    if len(json.dumps(encoded).encode('utf-8')) > 2_000_000:
        raise HTTPException(409, 'This page is too large for workspace caching.')
    return {'items': encoded, 'total': total, 'nextOffset': offset + len(items) if offset + len(items) < total else None,
            'tenantId': session.tenant_id, 'businessId':session.tenant_id, 'propertyId':None,
            'scopeModel':'hotel.business.v1', 'observedAt': datetime.now(UTC).isoformat(), 'bootstrapVersion': 2}
