"""Travel supplier listings, shared by itinerary authoring in both Admins."""
from datetime import UTC, datetime
from typing import Literal
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, ConfigDict, model_validator
from sqlalchemy.orm import Session
from app.db.session import get_db_session
from app.core.authz import require_permission
from app.core.security import SessionContext
from app.core.travel_access import require_travel_business, read_travel_controls
from app.core.config import get_settings
from app.db import mongo
from app.repositories.travel import _update_by_id, _find_one_by_id

router = APIRouter(dependencies=[Depends(require_travel_business)])
Resource = Literal['hotels', 'activities', 'transfers']

@router.get('/authoring-capabilities')
def authoring_capabilities(session: SessionContext = Depends(require_travel_business), db: Session = Depends(get_db_session)):
    _,features=read_travel_controls(session.tenant_id,session.tenant_slug,session.tenant_db_name)
    supported = {
        **{f'travel-{key}': 'travel.packages' for key in ('packages', 'hotels', 'activities', 'transfers', 'locations', 'departures')},
        'travel-leads': 'travel.leads', 'travel-customers': 'travel.customers',
        'travel-bookings': 'travel.bookings', 'travel-invoices': 'travel.finance',
        'travel-invoice-settings': 'travel.finance',
    }
    permissions = session.permissions or []
    if not any(f'{permission}.read' in permissions for permission in supported.values()):
        raise HTTPException(403, 'Travel read permission is required.')
    visible = [key for key, permission in supported.items()
               if f'{permission}.read' in permissions and (not isinstance(features, list) or key in features)]
    from app.db.models import TenantModel
    from app.services.capabilities import enabled_verticals
    tenant = db.get(TenantModel, session.tenant_id)
    operated = bool(tenant and 'hotel' in enabled_verticals(tenant.vertical_packs)
                    and 'travel-bookings' in visible
                    and {'travel.bookings.manage', 'hotel.reservations.manage'}.issubset(permissions))
    return {'features': visible, 'manageable_features': [key for key in visible if f'{supported[key]}.manage' in permissions],
            'can_manage_operated_stays': operated,
            'can_manage': 'travel.packages.manage' in permissions, 'itinerary_schema_version': 3, 'navigation_schema_version': 1}

class HotelBinding(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    mode: Literal['operated', 'partner', 'catalogue_only']
    property_id: str | None = Field(default=None, min_length=1, max_length=120)
    supplier_label: str | None = Field(default=None, min_length=2, max_length=180)

    @model_validator(mode='after')
    def validate_binding(self):
        # Historical property_id is optional provenance, never access authority.
        if self.mode != 'operated' and self.property_id:
            raise ValueError('Partner/catalogue listings do not reference operated inventory.')
        if self.mode == 'partner' and not self.supplier_label:
            raise ValueError('Partner hotels require a supplier label.')
        return self


class Listing(BaseModel):
    model_config = ConfigDict(extra='forbid')
    name: str = Field(min_length=2, max_length=180)
    location: str = Field(default='', max_length=180)
    location_id: str | None = Field(default=None, max_length=120)
    images: list[str] = Field(default_factory=list, max_length=100)
    starRating: str = Field(default='', max_length=30)
    roomTypes: list[str] = Field(default_factory=list, max_length=100)
    amenities: list[str] = Field(default_factory=list, max_length=100)
    tags: list[str] = Field(default_factory=list, max_length=100)
    highlights: list[str] = Field(default_factory=list, max_length=100)
    defaultDuration: str = Field(default='', max_length=120)
    defaultStartTime: str = Field(default='', max_length=30)
    defaultEndTime: str = Field(default='', max_length=30)
    price: float | None = Field(default=None, ge=0)
    discountPrice: float | None = Field(default=None, ge=0)
    currency: str = Field(default='', max_length=8)
    description: str = Field(default='', max_length=5000)
    kind: str = Field(default='', max_length=60)
    vehicle_type: str = Field(default='', max_length=80)
    pickup_location: str = Field(default='', max_length=180)
    drop_location: str = Field(default='', max_length=180)
    enabled: bool = True
    hotel_binding: HotelBinding | None = None


async def validate_hotel_binding(resource, payload, session, db):
    binding = payload.hotel_binding
    if binding is None:
        return
    if resource != 'hotels':
        raise HTTPException(422, 'Hotel bindings apply only to hotel listings.')
    if binding.mode != 'operated':
        return
    from app.db.models import TenantModel
    from app.services.capabilities import enabled_verticals
    if 'hotel.properties.manage' not in (session.permissions or []):
        raise HTTPException(403,'Hotel business configuration permission is required.')
    tenant=db.get(TenantModel,session.tenant_id)
    if not tenant or tenant.mongo_db_name!=session.tenant_db_name or 'hotel' not in enabled_verticals(tenant.vertical_packs):
        raise HTTPException(403,'Operated Hotel inventory belongs to this registered Hotel business.')


def listing_storage(resource, payload):
    row=payload.model_dump(exclude_unset=True)
    aliases={'hotels':{'name':'hotelName','location':'city'},'activities':{'name':'title','kind':'activityType','enabled':'isEnabled'},'transfers':{'vehicle_type':'vehicleType','pickup_location':'pickupLocation','drop_location':'dropLocation'}}
    for key,alias in aliases[resource].items():
        if key in row: row[alias]=row[key]
    return row

async def validate_location(database_name, location_id):
    if location_id:
        row = await _find_one_by_id(database_name, 'travel_locations', location_id)
        if not row or not row.get('enabled', True):
            raise HTTPException(422, 'Choose an active location in this business.')

@router.get('/catalog/{resource}')
async def list_listings(resource: Resource, session: SessionContext = Depends(require_permission('travel.packages.read'))):
    runtime = mongo.get_runtime_motor_database(get_settings(), database_name=session.tenant_db_name)
    rows = await runtime[resource].find().to_list(length=1000)
    return {'items': [{**r, '_id': str(r['_id']), 'id': str(r['_id']),
                       'name': r.get('name') or r.get('hotelName') or r.get('title') or ' '.join(filter(None, [r.get('vehicleType'), r.get('pickupLocation'), r.get('dropLocation')])),
                       'location': r.get('location') or r.get('city', ''),
                       'kind': r.get('kind') or r.get('activityType', ''),
                       'vehicle_type': r.get('vehicle_type') or r.get('vehicleType', ''),
                       'pickup_location': r.get('pickup_location') or r.get('pickupLocation', ''),
                       'drop_location': r.get('drop_location') or r.get('dropLocation', ''),
                       'enabled': r.get('enabled', r.get('isEnabled', True))} for r in rows]}

@router.post('/catalog/{resource}', status_code=201)
async def create_listing(resource: Resource, payload: Listing, session: SessionContext = Depends(require_permission('travel.packages.manage')), db: Session = Depends(get_db_session)):
    await validate_hotel_binding(resource, payload, session, db)
    await validate_location(session.tenant_db_name, payload.location_id)
    from app.services.travel_media import index_record_media
    from app.services.errors import ConflictError
    try:
        await index_record_media(session.tenant_db_name,resource,'',payload.model_dump(),validate_only=True)
    except ConflictError as exc:
        raise HTTPException(422,str(exc)) from exc
    runtime = mongo.get_runtime_motor_database(get_settings(), database_name=session.tenant_db_name)
    row = {**listing_storage(resource,payload), 'createdAt': datetime.now(UTC), 'updatedAt': datetime.now(UTC)}
    result = await runtime[resource].insert_one(row)
    from app.services.travel_media import index_record_media
    await index_record_media(session.tenant_db_name,resource,str(result.inserted_id),row)
    return {**payload.model_dump(), 'id': str(result.inserted_id)}

@router.put('/catalog/{resource}/{listing_id}')
async def update_listing(resource: Resource, listing_id: str, payload: Listing, session: SessionContext = Depends(require_permission('travel.packages.manage')), db: Session = Depends(get_db_session)):
    await validate_hotel_binding(resource, payload, session, db)
    await validate_location(session.tenant_db_name, payload.location_id)
    from app.services.travel_media import index_record_media
    from app.services.errors import ConflictError
    try:
        await index_record_media(session.tenant_db_name,resource,listing_id,payload.model_dump(),validate_only=True)
    except ConflictError as exc:
        raise HTTPException(422,str(exc)) from exc
    row = await _update_by_id(session.tenant_db_name, resource, document_id=listing_id, data=listing_storage(resource,payload))
    if not row:
        raise HTTPException(404, 'Listing not found in this business.')
    from app.services.travel_media import index_record_media
    await index_record_media(session.tenant_db_name,resource,listing_id,row)
    return row
