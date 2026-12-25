"""Immutable, property-scoped offers. Never reserve rooms or create financial records."""
from datetime import datetime, UTC
from decimal import Decimal
from hashlib import sha256
import json
from fastapi import HTTPException
from app.services.kalp_hotel.business_compatibility import command_identity
from pymongo.errors import DuplicateKeyError
from app.core.config import get_settings
from app.db.hotel_scope import get_hotel_database, property_identity
from app.repositories.kalp_hotel import bookings, hotel_settings
from app.services.kalp_hotel import base_quote, enquiries
from app.schemas.kalp_hotel.enquiry_proposals import ProposalInput


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def collection(name):
    return get_hotel_database(get_settings(), database_name=name)['hotel_enquiry_proposals']


async def enquiry(name, identity):
    row = await bookings.get_by_id(name, identity)
    if not row or not (row.is_enquiry or row.enquiry_origin):
        raise HTTPException(404, 'Enquiry not found in this business.')
    return row


async def preview(name, identity, payload, business_name):
    stay = await enquiry(name, identity)
    if not stay.is_enquiry or stay.status != 'pending':
        raise HTTPException(409, 'Create proposals from an open enquiry.')
    if stay.enquiry_mode == 'bulk':
        from app.services.kalp_hotel.business_features import require_enabled
        await require_enabled(name, 'bulkBooking')
    if payload.valid_until < datetime.now(UTC).date():
        raise HTTPException(422, 'Proposal validity cannot be in the past.')
    if sum(r.count for r in payload.rooms) != stay.enquiry_room_count:
        raise HTTPException(422, 'Proposal rooms must match the enquiry room count.')
    if sum(r.count*r.guests_per_room for r in payload.rooms) != stay.adults+stay.children:
        raise HTTPException(422, 'Proposal sharing must match the enquiry guest count.')
    lines, currency, room_total, meal_total = [], '', Decimal(0), Decimal(0)
    for room in payload.rooms:
        checked = await enquiries.validate_preferences(name, room.model_dump())
        quoted = await base_quote.quote(name, {'room_type_id':room.room_type_id,
            'adults':room.guests_per_room, 'children':0, 'check_in':stay.check_in,
            'check_out':stay.check_out, 'meal_plan_id':payload.meal_plan_id})
        if currency and currency != quoted['currency']:
            raise HTTPException(422, 'All proposal rooms must use the same currency.')
        currency = quoted['currency']
        room_amount = Decimal(str(quoted['roomTotal']))*room.count
        meal_amount = Decimal(str(quoted['mealTotal']))*room.count
        room_total += room_amount
        meal_total += meal_amount
        lines.append({'roomTypeId':room.room_type_id,'roomType':checked['room_type_name'],
            'count':room.count,'guestsPerRoom':room.guests_per_room,
            'nightlyRate':quoted['nightlyRate'],'roomTotal':float(room_amount),
            'mealTotal':float(meal_amount),'mealPlan':quoted.get('mealPlanName','Without meal'),
            'extraOccupancyTotal':quoted['extraOccupancyTotal']*room.count,'quote':quoted})
    total = room_total+meal_total-payload.discount
    if total < 0 or payload.advance_requested > total:
        raise HTTPException(422, 'Discount and requested advance cannot exceed the proposal amount.')
    hotel = await hotel_settings.get_first(name)
    result = {'enquiryId':identity,'enquiryReference':stay.booking_ref,'mode':stay.enquiry_mode,
        'business':{'name':business_name,'propertyName':hotel.name if hotel else '',
            'address':hotel.address if hotel else '', 'phone':(hotel.phone or hotel.contact_number) if hotel else '',
            'email':hotel.email if hotel else ''},
        'guest':{'name':stay.guest_name,'phone':stay.guest_phone,'email':stay.guest_email},
        'checkIn':stay.check_in,'checkOut':stay.check_out,'nights':stay.nights,
        'rooms':stay.enquiry_room_count,'guests':stay.adults+stay.children,
        'lines':lines,'currency':currency,'roomTotal':float(room_total),'mealTotal':float(meal_total),
        'discount':float(payload.discount),'discountReason':payload.discount_reason,'total':float(total),
        'advanceRequested':float(payload.advance_requested),'validUntil':payload.valid_until.isoformat(),
        'terms':payload.terms,'taxNote':'Amount excludes applicable taxes. Applicable taxes will be itemized on the final invoice.',
        'notice':'This proposal does not reserve rooms or confirm a booking. Availability and rates must be confirmed before booking.'}
    result['quoteHash'] = digest({'proposal':result,'enquiry':stay.model_dump(mode='json')})
    return result


def public(row):
    return row['snapshot'] | {'id':row['_id'],'number':row['number'],'createdAt':row['createdAt']}


async def save(name, identity, payload, actor, business_name):
    await enquiry(name, identity)
    request = payload.model_dump(mode='json', exclude={'request_key'})
    fingerprint = digest(request)
    key = await command_identity(get_hotel_database(get_settings(), database_name=name), 'hotel_enquiry_proposals', lambda scope: 'proposal_'+digest([scope,identity,actor,payload.request_key]))
    table = collection(name)
    old = await table.find_one({'_id':key,'enquiryId':identity})
    if old:
        if old['fingerprint'] != fingerprint:
            raise HTTPException(409, 'This request already saved a different proposal. Review again.')
        return public(old)
    data = ProposalInput.model_validate(payload.model_dump(exclude={'request_key','quote_hash'}))
    snapshot = await preview(name, identity, data, business_name)
    if snapshot['quoteHash'] != payload.quote_hash:
        raise HTTPException(409, 'Enquiry details or prices changed. Review the proposal again.')
    row = {'_id':key,'enquiryId':identity,'fingerprint':fingerprint,'snapshot':snapshot,
        'number':'PROP-'+key[-10:].upper(),'createdAt':datetime.now(UTC).isoformat(),'createdBy':actor}
    try:
        await table.insert_one(row)
    except DuplicateKeyError:
        old = await table.find_one({'_id':key,'enquiryId':identity})
        if not old or old['fingerprint'] != fingerprint:
            raise HTTPException(409, 'A different proposal was saved. Review again.') from None
        return public(old)
    return public(row)


async def list_saved(name, identity):
    await enquiry(name, identity)
    rows = await collection(name).find({'enquiryId':identity}).sort('createdAt',-1).limit(20).to_list(length=20)
    return {'items':[public(row) for row in rows]}
