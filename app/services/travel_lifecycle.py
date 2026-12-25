"""Staff-only, tenant-local customers and reviewed Travel booking snapshots."""
from copy import deepcopy
from datetime import date, datetime, UTC
from typing import Literal
from uuid import uuid4
from bson import ObjectId
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator
from app.core.config import get_settings
from app.db import mongo
from app.services.kalp_hotel.inventory_lock import inventory_lock


def database(name):
    return mongo.get_runtime_motor_database(get_settings(), database_name=name)


def public(doc):
    if doc is None: return None
    return {**{k: v for k, v in doc.items() if k != '_id'}, 'id': str(doc['_id'])}


async def find(db, collection, identity):
    candidates = [identity]
    if ObjectId.is_valid(identity): candidates.append(ObjectId(identity))
    for candidate in candidates:
        doc = await db[collection].find_one({'_id': candidate})
        if doc: return doc
    raise HTTPException(404, f'{collection.removeprefix("travel_").replace("_", " ").title()} record not found.')


async def audit(db, action, identity, actor):
    await db['audit_events'].insert_one({'action': 'travel.' + action, 'recordId': identity, 'actorId': actor, 'at': datetime.now(UTC)})


class Strict(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)


class Customer(Strict):
    name: str = Field(min_length=1, max_length=180)
    email: str = Field(default='', max_length=250)
    phone: str = Field(default='', max_length=60)
    address: str = Field(default='', max_length=1500)
    notes: str = Field(default='', max_length=4000)
    active: bool = True
    revision: int = Field(default=0, ge=0)


class Traveler(Strict):
    id: str = Field(default_factory=lambda: str(uuid4()), min_length=1, max_length=80)
    customer_id: str | None = None
    name: str = Field(min_length=1, max_length=180)
    age_group: Literal['adult', 'child', 'infant'] = 'adult'
    date_of_birth: date | None = None
    phone: str = Field(default='', max_length=60)
    requirements: str = Field(default='', max_length=2000)


class Adjustment(Strict):
    label: str = Field(min_length=1, max_length=180)
    amount_minor: int = Field(ge=-100_000_000_000, le=100_000_000_000)


class Booking(Strict):
    customer_id: str = Field(min_length=1, max_length=80)
    package_id: str | None = None
    lead_id: str | None = None
    title: str = Field(min_length=1, max_length=250)
    departure_date: date | None = None
    return_date: date | None = None
    travelers: list[Traveler] = Field(min_length=1, max_length=200)
    base_amount_minor: int = Field(ge=0, le=100_000_000_000)
    currency: str = Field(default='INR', pattern=r'^[A-Z]{3}$')
    adjustments: list[Adjustment] = Field(default_factory=list, max_length=50)
    itinerary_days: list[dict] | None = Field(default=None, max_length=366)
    notes: str = Field(default='', max_length=10000)
    status: Literal['draft', 'quoted', 'confirmed', 'in_progress', 'completed', 'cancelled'] = 'draft'
    revision: int = Field(default=0, ge=0)

    @model_validator(mode='after')
    def coherent(self):
        if self.departure_date and self.return_date and self.return_date < self.departure_date:
            raise ValueError('Return date must follow departure date')
        if sum(a.amount_minor for a in self.adjustments) + self.base_amount_minor < 0:
            raise ValueError('Manual discounts cannot exceed the base amount and charges')
        if len({t.id for t in self.travelers}) != len(self.travelers):
            raise ValueError('Traveler IDs must be unique within a booking')
        if any(t.date_of_birth and t.date_of_birth > date.today() for t in self.travelers):
            raise ValueError('Traveler birth date cannot be in the future')
        return self


TRANSITIONS = {'draft': {'quoted', 'confirmed', 'cancelled'}, 'quoted': {'draft', 'confirmed', 'cancelled'}, 'confirmed': {'in_progress', 'cancelled'}, 'in_progress': {'completed', 'cancelled'}, 'completed': set(), 'cancelled': set()}


async def save_customer(name, payload, actor, identity=None):
    db = database(name)
    async with inventory_lock(name, 'travel'):
        prior = await find(db, 'travel_customers', identity) if identity else None
        if prior and prior.get('revision', 0) != payload.revision: raise HTTPException(409, 'Customer changed. Reload before saving.')
        identity = str(prior['_id']) if prior else str(uuid4())
        doc = payload.model_dump(mode='json') | {'revision': payload.revision + 1, 'updatedAt': datetime.now(UTC).isoformat(), 'updatedBy': actor}
        if not prior: doc['createdAt'] = doc['updatedAt']
        await db['travel_customers'].update_one({'_id': prior['_id'] if prior else identity}, {'$set': doc}, upsert=not prior)
        await audit(db, 'customer.saved', identity, actor)
        return public(await find(db, 'travel_customers', identity))


async def link_website_customer(name, lead_id, actor, tenant_id):
    """Link the authenticated website identity; never infer ownership from email."""
    db = database(name)
    async with inventory_lock(name, 'travel'):
        lead = await find(db, 'travel_leads', lead_id)
        portal_id = lead.get('portalCustomerId')
        if not portal_id or not ObjectId.is_valid(portal_id):
            raise HTTPException(422, 'This lead has no verified website customer identity.')
        portal = await db['customers'].find_one({'_id': ObjectId(portal_id), 'tenant_id': str(tenant_id), 'role': 'customer', 'status': 'active'})
        if not portal:
            raise HTTPException(409, 'The website customer is no longer active in this business.')
        identity = lead.get('customer_id') or 'portal:' + portal_id
        existing = await db['travel_customers'].find_one({'_id': identity})
        if existing and (existing.get('portalCustomerId') != portal_id or not existing.get('active', True)):
            raise HTTPException(409, 'The existing customer link needs review; it was not replaced.')
        if lead.get('customer_id') and not existing:
            raise HTTPException(409, 'The existing customer link is unavailable.')
        if not existing:
            payload = Customer(name=portal.get('name') or lead['contact_name'], email=portal.get('email', ''), phone=lead.get('contact_phone', ''))
            now = datetime.now(UTC).isoformat()
            await db['travel_customers'].insert_one({'_id': identity, **payload.model_dump(mode='json'),
                'portalCustomerId': portal_id, 'revision': 1, 'createdAt': now, 'updatedAt': now, 'updatedBy': actor})
        if not lead.get('customer_id'):
            await db['travel_leads'].update_one({'_id': lead['_id']}, {'$set': {'customer_id': identity}})
            await audit(db, 'lead.customer_linked', lead_id, actor)
        return {'customer': public(await find(db, 'travel_customers', identity)), 'customer_id': identity, 'lead_id': lead_id}


async def save_booking(name, payload, actor, identity=None):
    db = database(name)
    async with inventory_lock(name, 'travel'):
        prior = await find(db, 'travel_bookings', identity) if identity else None
        # A deterministic lead key makes retries and concurrent conversion idempotent.
        if not prior and payload.lead_id:
            existing = await db['travel_bookings'].find_one({'_id': 'lead:' + payload.lead_id})
            if existing: return public(existing)
        if prior and prior.get('revision', 0) != payload.revision: raise HTTPException(409, 'Booking changed. Reload before saving.')
        if prior and prior['status'] in {'completed', 'cancelled'}: raise HTTPException(409, 'Completed and cancelled bookings retain their historical details.')
        if prior and payload.status != prior['status'] and payload.status not in TRANSITIONS[prior['status']]: raise HTTPException(409, 'Unsupported booking status transition.')
        if not prior and payload.status != 'draft': raise HTTPException(422, 'Create a draft booking before confirming it.')
        if prior and (payload.lead_id != prior.get('lead_id') or payload.package_id != prior.get('package_id')): raise HTTPException(409, 'Booking provenance cannot change. Create a separate booking for another trip.')
        customer = await find(db, 'travel_customers', payload.customer_id)
        if not customer.get('active', True): raise HTTPException(422, 'Select an active billing customer.')
        for traveler in payload.travelers:
            if traveler.customer_id: await find(db, 'travel_customers', traveler.customer_id)
        package = await find(db, 'travel_packages', payload.package_id) if payload.package_id else None
        lead = await find(db, 'travel_leads', payload.lead_id) if payload.lead_id else None
        if lead and lead.get('interested_package_id') and lead['interested_package_id'] != payload.package_id: raise HTTPException(422, 'The booking must retain the lead package.')
        if lead and lead.get('customer_id') and lead['customer_id'] != payload.customer_id: raise HTTPException(422, 'The booking must retain the lead customer.')
        portal_owner = (prior or {}).get('portalCustomerId') or (lead or {}).get('portalCustomerId')
        if portal_owner and customer.get('portalCustomerId') != portal_owner:
            raise HTTPException(422, 'Link the verified website customer before converting this request.')
        if package and package.get('currency', 'INR') != payload.currency: raise HTTPException(422, 'Booking currency must match the package; currency conversion is not automatic.')
        if payload.status in {'confirmed', 'in_progress', 'completed'} and (not payload.departure_date or not payload.return_date): raise HTTPException(422, 'Set the travel dates before confirmation.')
        identity = str(prior['_id']) if prior else 'lead:' + payload.lead_id if payload.lead_id else str(uuid4())
        doc = payload.model_dump(mode='json')
        if prior:
            from app.services.travel_supplier_stays import guard_booking_change as guard_supplier_change
            guard_supplier_change(prior, doc)
        if prior and prior['status'] != 'confirmed' and payload.status == 'confirmed':
            if await db['travel_hotel_allocation_plans'].find_one({'booking_id': identity, 'status': 'planned'}):
                raise HTTPException(409, 'Reserve every saved Hotel plan before confirming this trip. Completed room reservations remain in place while you finish the remaining stays.')
        if prior and await db['travel_hotel_allocation_plans'].find_one({'booking_id': identity, 'status': 'reserved'}):
            protected = ('customer_id', 'departure_date', 'return_date', 'travelers', 'currency')
            if any(doc[key] != prior.get(key) for key in protected) or payload.status == 'cancelled':
                raise HTTPException(409, 'This trip has reserved Hotel rooms. Reconcile its allocations before changing travellers, dates, payer, currency or cancelling.')
        if doc['itinerary_days'] is None:
            doc['itinerary_days'] = deepcopy((prior or package or {}).get('itinerary_days') or [])
        if not doc['itinerary_days']: raise HTTPException(422, 'Select a prepared package or add a custom itinerary.')
        from app.schemas.requests import CreateTravelItineraryDayRequest
        from pydantic import ValidationError
        import json
        try:
            for day in doc['itinerary_days']: CreateTravelItineraryDayRequest.model_validate(day)
        except ValidationError as exc:
            raise HTTPException(422, 'Each itinerary day needs a valid day number and title.') from exc
        numbers = [day['day_number'] for day in doc['itinerary_days']]
        if len(numbers) != len(set(numbers)) or sorted(numbers) != list(range(1, len(numbers) + 1)):
            raise HTTPException(422, 'Booking itinerary days must be consecutive and unique.')
        if len(json.dumps(doc, default=str)) > 1_000_000: raise HTTPException(422, 'Booking details exceed the supported size.')
        if prior:
            from app.services.travel_customer_quotes import guard_booking_change
            await guard_booking_change(name, db, prior, doc)
        doc.update(travelers_count=len(payload.travelers), total_amount_minor=payload.base_amount_minor + sum(a.amount_minor for a in payload.adjustments), pricing_policy='base_plus_manual_adjustments', revision=payload.revision + 1, updatedAt=datetime.now(UTC).isoformat(), updatedBy=actor)
        doc['customer_snapshot'] = public(customer)
        if not prior:
            doc.update(createdAt=doc['updatedAt'], package_snapshot=public(package), lead_snapshot=public(lead), payment_status='unreconciled')
            if portal_owner: doc['portalCustomerId'] = portal_owner
        await db['travel_bookings'].update_one({'_id': identity}, {'$set': doc}, upsert=not prior)
        if lead:
            lead_update = {'booking_id': identity, 'customer_id': payload.customer_id}
            if payload.status in {'confirmed', 'in_progress', 'completed'}: lead_update['status'] = 'won'
            await db['travel_leads'].update_one({'_id': lead['_id']}, {'$set': lead_update})
        await audit(db, 'booking.saved', identity, actor)
        return public(await find(db, 'travel_bookings', identity))
