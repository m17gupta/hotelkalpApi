"""Business-scoped visitor arrivals, with atomic idempotent saves."""
from datetime import UTC, datetime
from fastapi import HTTPException
from app.services.kalp_hotel.business_compatibility import command_identity
from pymongo.errors import DuplicateKeyError
from app.db.hotel_scope import property_identity
from app.services.kalp_hotel.mobile_operations import database, booking, fingerprint, public


async def arrive(name, payload, actor):
    identity = await command_identity(database(name), 'hotel_visitors', lambda scope: fingerprint([scope, 'visitor', payload['requestKey']]))
    signature = fingerprint(payload)
    collection = database(name)['hotel_visitors']
    previous = await collection.find_one({'_id': identity})
    if previous:
        if previous['requestFingerprint'] != signature:
            raise HTTPException(409, 'This visitor request was already used. Reload the visitor log.')
        return public(previous)
    stay = await booking(name, payload['bookingId'])
    if stay.status not in {'checked_in', 'checked-in'} or stay.is_test or getattr(stay, 'sample_data', False):
        raise HTTPException(409, 'Choose a checked-in booking for this visitor.')
    now = datetime.now(UTC)
    row = {**payload, '_id': identity, 'requestFingerprint': signature, 'room': str(stay.room_number or ''),
           'guest': stay.guest_name, 'status': 'visiting', 'arrivedAt': now, 'departedAt': None,
           'revision': 1, 'updatedAt': now, 'createdBy': actor}
    row.pop('requestKey')
    try:
        await collection.insert_one(row)
    except DuplicateKeyError:
        previous = await collection.find_one({'_id': identity})
        if not previous or previous.get('requestFingerprint') != signature:
            raise HTTPException(409, 'This visitor request changed. Reload the visitor log.') from None
        return public(previous)
    return public(row)


async def depart(name, identity, revision, actor):
    collection = database(name)['hotel_visitors']
    row = await collection.find_one({'_id': identity})
    if not row: raise HTTPException(404, 'Visitor not found in this business.')
    if row['status'] == 'departed': return public(row)
    now = datetime.now(UTC)
    result = await collection.update_one({'_id': identity, 'revision': revision, 'status': 'visiting'},
        {'$set': {'status': 'departed', 'departedAt': now, 'updatedAt': now, 'updatedBy': actor}, '$inc': {'revision': 1}})
    if result.matched_count != 1: raise HTTPException(409, 'Visitor details changed. Reload before saving.')
    return public(await collection.find_one({'_id': identity}))
