"""Enquiries live in Bookings but never reserve inventory or accept receipts.

Submission is one Mongo insert. Its deterministic identity makes retries safe
on standalone Mongo too; accepting an enquiry uses the normal inventory lock.
"""
import json
from datetime import datetime, UTC
from decimal import Decimal
from hashlib import sha256
from fastapi import HTTPException
from app.services.kalp_hotel.business_compatibility import command_identity
from pymongo.errors import DuplicateKeyError
from app.core.config import get_settings
from app.db.hotel_scope import get_hotel_database, property_identity
from app.repositories.kalp_hotel import bookings, room_types, meal_plans
from app.repositories.kalp_hotel.booking_sources import validate_selection


async def options(name):
    from app.services.kalp_hotel.room_type_options import snapshot
    from app.services.kalp_hotel.business_features import enabled
    active = set((await snapshot(name))['activeRoomTypeIds'])
    types = await room_types.list_all(name)
    kitchen = await enabled(name, 'kitchen')
    plans_enabled = await enabled(name, 'mealPlans')
    meals = await meal_plans.list_all(name) if plans_enabled else []
    return {'roomTypes': [{'id': str(t.id), 'name': t.name} for t in types if str(t.id) in active],
            'meals': [{'id': str(m.id), 'code': m.code, 'name': m.name,'pricePerPersonPerNight':m.price_per_person_per_night} for m in meals if m.active and not m.is_test and not m.sample_data],
            'kitchenEnabled':kitchen, 'mealPlansEnabled':plans_enabled,
            'bulkEnabled': await enabled(name, 'bulkBooking')}


async def validate_preferences(name, data):
    result = dict(data)
    if result.get('room_type_id'):
        kind = await room_types.get_by_id(name, result['room_type_id'])
        if not kind or kind.is_test or kind.sample_data:
            raise HTTPException(422, 'Choose an available room preference.')
        if result.get('guests_per_room') and result['guests_per_room'] > kind.max_occupancy:
            raise HTTPException(422, 'Requested sharing exceeds this room type capacity.')
        from app.services.kalp_hotel.room_type_options import require_name
        await require_name(name, kind.name)
        result['room_type_name'] = kind.name
    if result.get('meal_plan_id'):
        from app.services.kalp_hotel.meal_plans import require_active
        meal = await require_active(name, result['meal_plan_id'])
        result['meal_plan_code'] = meal.code
    return result


async def create(name, payload, *, actor, public=False):
    values = payload.model_dump(mode='json', exclude={'request_key','website'})
    mode = values.pop('mode', 'single')
    count = values.pop('room_count', 1)
    preferences = values.pop('room_preferences', [])
    type_preferences = values.pop('room_type_preferences', [])
    sharing_preferences = values.pop('sharing_preferences', [])
    if mode == 'bulk':
        from app.services.kalp_hotel.business_features import require_enabled
        await require_enabled(name, 'bulkBooking')
    validated = []
    for preference in preferences:
        if preference.get('guests_per_room') is None:
            preference.pop('guests_per_room', None)
        checked = await validate_preferences(name, preference)
        validated.append(checked)
    values |= {'enquiry_mode': mode, 'enquiry_room_count': count, 'enquiry_room_preferences': validated}
    if type_preferences:
        values['enquiry_room_type_preferences'] = [
            await validate_preferences(name, {'room_type_id': kind}) for kind in type_preferences
        ]
    if sharing_preferences:
        values['enquiry_sharing_preferences'] = sorted(sharing_preferences)
    values = await validate_preferences(name, values)
    if public:
        values['booking_source'] = 'Website enquiry'
    else:
        values = await validate_selection(name, values)
    key = await command_identity(get_hotel_database(get_settings(), database_name=name), 'bookings', lambda scope: 'enquiry_' + sha256(f'{scope}:{actor}:{payload.request_key}'.encode()).hexdigest())
    fingerprint = sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()
    coll = get_hotel_database(get_settings(), database_name=name)['bookings']
    old = await coll.find_one({'_id':key})
    if not old:
        row = values | {'_id':key, 'is_enquiry':True, 'status':'pending',
            'nights':(payload.check_out-payload.check_in).days, 'room_number':None,
            'total_room_cost':0, 'total_meal_cost':0, 'grand_total':0,
            'booking_ref':'EN'+key[-10:].upper(), '_enquiryFingerprint':fingerprint,
            'enquiry_origin':'website' if public else 'staff'}
        try:
            saved = await bookings.create(name, row)
            return saved.model_dump(mode='json', by_alias=True)
        except DuplicateKeyError:
            old = await coll.find_one({'_id':key})
    if not old or old.get('_enquiryFingerprint') != fingerprint:
        raise HTTPException(409, 'This submission was already used for different details. Reload before trying again.')
    saved = await bookings.get_by_id(name, key)
    return saved.model_dump(mode='json', by_alias=True)


async def conversion_quote(name, identity, room_type_id, room_number, source_id, status='pending'):
    from app.services.kalp_hotel.base_quote import quote
    stay = await bookings.get_by_id(name, identity)
    if not stay or not stay.is_enquiry:
        raise HTTPException(409, 'This enquiry has changed. Refresh the booking.')
    if stay.enquiry_mode == 'bulk':
        raise HTTPException(409, 'Review all requested rooms together to convert a bulk enquiry.')
    if stay.status != 'pending':
        raise HTTPException(409, 'Only a pending enquiry can become a booking.')
    if status=='confirmed' and not room_number.strip():
        raise HTTPException(422, 'Choose a room number to confirm, or keep the booking Pending.')
    data = stay.model_dump() | {'room_type_id':room_type_id, 'room_number':room_number,
        'booking_source_id':source_id, 'status':status, 'is_enquiry':False}
    data = await validate_preferences(name, data)
    data = await validate_selection(name, data)
    result = await quote(name, data)
    meal = await meal_plans.get_by_id(name, stay.meal_plan_id) if stay.meal_plan_id else None
    meal_total = Decimal(str(meal.price_per_person_per_night))*stay.nights*(stay.adults+stay.children) if meal else Decimal(0)
    if not meal_total.is_finite() or meal_total < 0:
        raise HTTPException(422, 'Review this meal plan price before booking.')
    result['mealTotal'] = float(meal_total.quantize(Decimal('.01')))
    result['total'] = float(Decimal(str(result['roomTotal'])) + Decimal(str(result['mealTotal'])))
    result['enquiryHash'] = sha256(json.dumps({'quote':result,'stay':stay.model_dump(mode='json'),'source':source_id,'status':status},sort_keys=True,default=str).encode()).hexdigest()
    return result, data


async def convert(name, identity, payload):
    from app.services.kalp_hotel.bookings import update
    result, data = await conversion_quote(name, identity, payload.room_type_id, payload.room_number, payload.booking_source_id, payload.status)
    if result['enquiryHash'] != payload.quote_hash:
        raise HTTPException(409, 'The enquiry or price changed. Review the charges again.')
    changes = {key:data[key] for key in ('room_type_id','room_type_name','room_number','booking_source_id','booking_source','status')}
    changes |= {'is_enquiry':False,'apply_base_quote':True,'base_quote_hash':result['quoteHash'],
        'total_meal_cost':result['mealTotal'],'registration_pending':True,'enquiry_converted_at':datetime.now(UTC).isoformat()}
    return await update(name, identity, changes, enquiry_quote_hash=payload.quote_hash)


async def bulk_quote(name, identity, payload):
    from app.services.kalp_hotel import reservation_groups as groups
    from app.services.kalp_hotel.business_features import require_enabled
    from app.schemas.kalp_hotel.reservation_groups import ReservationGroupInput
    await require_enabled(name, 'bulkBooking')
    stay = await bookings.get_by_id(name, identity)
    if not stay or not stay.is_enquiry or stay.enquiry_mode != 'bulk' or stay.status != 'pending':
        raise HTTPException(409, 'Only a pending bulk enquiry can become a group booking.')
    if len(payload.allocations) != stay.enquiry_room_count:
        raise HTTPException(422, 'Allocate every requested room before reviewing the group.')
    if sum(a.adults for a in payload.allocations) != stay.adults or sum(a.children for a in payload.allocations) != stay.children:
        raise HTTPException(422, 'Allocate the enquiry guest count across the rooms.')
    if payload.status == 'confirmed' and any(not a.room_number for a in payload.allocations):
        raise HTTPException(422, 'Choose room numbers to confirm, or keep the group Pending.')
    request = ReservationGroupInput(
        request_key='enquiry-' + sha256(identity.encode()).hexdigest(), revision=0,
        reference=stay.booking_ref, payer={'name': stay.guest_name, 'phone': stay.guest_phone, 'email': stay.guest_email},
        booking_source_id=payload.booking_source_id, booking_source_detail=stay.booking_source_detail or '',
        expected_guests=stay.adults + stay.children,
        allocations=[a.model_dump() | {'key':str(i+1), 'check_in':stay.check_in, 'check_out':stay.check_out,
            'meal_plan_id':stay.meal_plan_id, 'registration_pending':True, 'status':payload.status}
            for i,a in enumerate(payload.allocations)])
    _, _, _, quote = await groups.plan(name, request)
    quote['enquiryHash'] = sha256(json.dumps({'quote':quote,'stay':stay.model_dump(mode='json'),
        'request':request.model_dump(mode='json')},sort_keys=True,default=str).encode()).hexdigest()
    return quote, request, stay


async def bulk_convert(name, identity, payload, actor):
    from app.services.kalp_hotel import reservation_groups as groups
    from app.repositories.kalp_hotel.compatibility import identity_filter
    from app.services.kalp_hotel.business_features import require_enabled
    await require_enabled(name, 'bulkBooking')
    table = get_hotel_database(get_settings(), database_name=name)['bookings']
    stored = await table.find_one(await identity_filter(table, identity))
    if stored and stored.get('enquiryConversionHash') == payload.quote_hash and stored.get('enquiryGroupId'):
        saved = await groups.database(name)['hotel_reservation_groups'].find_one({'_id':stored['enquiryGroupId']})
        if saved: return groups.public(saved)
    quote, request, stay = await bulk_quote(name, identity, payload)
    if quote['enquiryHash'] != payload.quote_hash:
        raise HTTPException(409, 'The enquiry or prices changed. Review all room charges again.')
    request.quote_hash = quote['hash']
    async def converted(group, session):
        current = await bookings.get_by_id(name, identity)
        if not current or current.model_dump(mode='json') != stay.model_dump(mode='json'):
            raise HTTPException(409, 'The enquiry changed before booking. Review it again.')
        query = await identity_filter(table, identity)
        query['status'] = 'pending'
        result = await table.update_one(query, {'$set': {'status':'converted', 'enquiryGroupId':group['id'],
            'enquiryConversionHash':payload.quote_hash, 'enquiryConvertedAt':datetime.now(UTC).isoformat(),
            'updatedAt':datetime.now(UTC)}}, session=session)
        if not result.matched_count:
            raise HTTPException(409, 'This enquiry was already changed.')
    return await groups.save(name, request, actor, on_saved=converted)
