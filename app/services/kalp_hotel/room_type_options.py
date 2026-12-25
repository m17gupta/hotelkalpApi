"""Selectable room types; activation never creates/deletes inventory or rates."""
from datetime import datetime, UTC
from hashlib import sha256
import re
from fastapi import HTTPException
from app.services.kalp_hotel.business_compatibility import singleton_record
from pymongo.errors import DuplicateKeyError
from app.core.config import get_settings
from app.db.hotel_scope import get_hotel_database, property_identity
from app.repositories.kalp_hotel import room_types
from app.services.kalp_hotel.inventory_lock import serialized_inventory

CATALOG = (
    ('standard', 'Standard', 'A standard room for everyday stays.'),
    ('deluxe', 'Deluxe', 'An upgraded room with additional comfort.'),
    ('super-deluxe', 'Super Deluxe', 'A higher room category with more space or amenities.'),
    ('executive', 'Executive', 'A room suited to business travellers.'),
    ('suite', 'Suite', 'A suite with additional living space.'),
    ('junior-suite', 'Junior Suite', 'A smaller suite with a sitting area.'),
    ('family', 'Family', 'A room arranged for families or larger groups.'),
    ('single', 'Single', 'A room intended for one guest.'),
    ('double', 'Double', 'A room with a double bed.'),
    ('twin', 'Twin', 'A room with two separate beds.'),
    ('triple', 'Triple', 'A room intended for three guests.'),
    ('studio', 'Studio', 'An open-plan room with living space.'),
    ('apartment', 'Apartment', 'A self-contained accommodation unit.'),
    ('villa', 'Villa', 'An independent accommodation unit.'),
    ('cottage', 'Cottage', 'A separate cottage-style accommodation unit.'),
    ('dormitory', 'Dormitory', 'Shared accommodation with multiple beds.'),
)


def normalized(value):
    return re.sub(r'\s+', ' ', re.sub(r'[^\w\s]', ' ', str(value).casefold())).strip()


def key_for(value):
    name = normalized(value)
    for key, label, _ in CATALOG:
        if name in {normalized(label), normalized(label) + ' room', normalized(label) + ' rooms'}:
            return key
    return 'existing-' + sha256(name.encode()).hexdigest()[:24]


def store(name):
    return get_hotel_database(get_settings(), database_name=name)['hotel_room_type_controls']


async def snapshot(name):
    saved = await singleton_record(store(name), property_identity(name))
    types = [t for t in await room_types.list_all(name) if not t.is_test and not t.sample_data]
    items = {key: {'value': key, 'label': label, 'description': description, 'roomTypeIds': []}
             for key, label, description in CATALOG}
    for kind in types:
        key = key_for(kind.name)
        item = items.setdefault(key, {'value': key, 'label': kind.name,
            'description': 'An existing room type in this business.', 'roomTypeIds': []})
        item['roomTypeIds'].append(str(kind.id))
    selected = saved['selected'] if saved else list(dict.fromkeys(key_for(t.name) for t in types))
    return {'items': list(items.values()), 'selected': selected,
            'revision': (saved or {}).get('revision', 0), 'configured': saved is not None,
            'activeRoomTypeIds': [str(t.id) for t in types if key_for(t.name) in selected]}


@serialized_inventory
async def save(name, selected, revision, actor):
    current = await snapshot(name)
    if revision != current['revision']:
        raise HTTPException(409, 'Room types changed. Reload before saving.')
    known = {item['value'] for item in current['items']} | set(current['selected'])
    if any(value not in known for value in selected):
        raise HTTPException(422, 'Choose room types from the available list.')
    selected = list(dict.fromkeys(selected))
    document = {'selected': selected, 'updatedAt': datetime.now(UTC), 'updatedBy': actor}
    table = store(name)
    prior = await singleton_record(table, property_identity(name))
    identity = prior['_id'] if prior else property_identity(name)
    try:
        if not current['configured']:
            await table.insert_one({'_id': identity, 'revision': 1, **document})
        else:
            result = await table.update_one({'_id': identity, 'revision': revision},
                {'$set': document, '$inc': {'revision': 1}})
            if not result.matched_count:
                raise HTTPException(409, 'Room types changed. Reload before saving.')
    except DuplicateKeyError:
        raise HTTPException(409, 'Room types changed. Reload before saving.') from None
    return await snapshot(name)


async def require_name(name, label):
    saved = await singleton_record(store(name), property_identity(name))
    # Until configured, existing integrations keep their original behaviour.
    if saved is not None and key_for(label) not in saved['selected']:
        raise HTTPException(409, 'Activate this room type in Settings → Rooms & floors before selecting it.')


async def require_type(name, identity):
    kind = await room_types.get_by_id(name, identity)
    if not kind:
        raise HTTPException(422, 'Select a room type belonging to this hotel.')
    await require_name(name, kind.name)


async def validate_booking(name, data, previous=None):
    if str(data.get('status', '')).lower().replace('_', '-') in {'cancelled', 'canceled', 'checked-out', 'completed', 'no-show', 'rejected'}:
        return
    merged = (previous or {}) | data
    fields = ('room_type_id', 'room_number', 'check_in', 'check_out', 'arrival_time', 'departure_time')
    # Existing reservations remain readable, payable and editable without a new allocation.
    reactivating = previous and str(previous.get('status', '')).lower() in {'cancelled', 'canceled', 'rejected', 'no-show'}
    if not previous or reactivating or any(str(merged.get(k) or '') != str(previous.get(k) or '') for k in fields):
        await require_type(name, merged.get('room_type_id', ''))
