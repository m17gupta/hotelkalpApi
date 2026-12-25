"""Versioned, tenant-local configuration import. Apply requires Mongo transactions."""
from copy import deepcopy
from datetime import datetime, UTC
from hashlib import sha256
import json
from uuid import uuid5, NAMESPACE_URL
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from fastapi import HTTPException
from app.schemas.kalp_hotel.room_types import CreateRoomTypeRequest
from app.schemas.kalp_hotel.rooms import CreateRoomRequest
from app.schemas.kalp_hotel.hotel_settings import UpdateHotelSettingsRequest
from app.schemas.kalp_hotel.meal_plans import CreateMealPlanRequest
from app.schemas.kalp_hotel.amenities import CreateAmenityRequest
from app.schemas.kalp_hotel.pricing import CreatePricingRequest
from app.models.kalp_hotel.room_types import KalpHotelRoomType
from app.models.kalp_hotel.rooms import KalpHotelRoom
from app.models.kalp_hotel.hotel_settings import KalpHotelSettings
from app.models.kalp_hotel.meal_plans import KalpHotelMealPlan
from app.models.kalp_hotel.amenities import KalpHotelAmenity
from app.models.kalp_hotel.pricing import KalpHotelPricing
from app.repositories.kalp_hotel.compatibility import map_identity, storage_fields
from app.schemas.kalp_hotel.room_attributes import validate_attributes
from app.services.billing_defaults import BillingSettings, resolve_invoice

VERSION = 'kalp.hotel.config/v1'

class BookingSource(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    active: bool = True
    category: str = Field(default="", max_length=80)
    otaProvider: str | None = Field(default=None,max_length=60)

# Export only editable configuration schema fields; never raw Mongo documents.
SECTIONS = {
    'amenities': ('amenities', 'hotel.properties', CreateAmenityRequest, KalpHotelAmenity),
    'roomTypes': ('room_types', 'hotel.properties', CreateRoomTypeRequest, KalpHotelRoomType),
    'rooms': ('rooms', 'hotel.rooms', CreateRoomRequest, KalpHotelRoom),
    'pricing': ('pricing', 'hotel.finance', CreatePricingRequest, KalpHotelPricing),
    'mealPlans': ('meal_plans', 'hotel.properties', CreateMealPlanRequest, KalpHotelMealPlan),
    'bookingSources': ('hotel_booking_sources', 'hotel.properties', BookingSource, None),
    'hotelProfile': ('hotel_settings', 'hotel.properties', UpdateHotelSettingsRequest, KalpHotelSettings),
    'policies': ('hotel_settings', 'hotel.properties', UpdateHotelSettingsRequest, KalpHotelSettings),
    'invoiceSettings': ('document_settings', 'templates', BillingSettings, None),
}
POLICIES = {'cancellation_policy', 'child_policy', 'pet_policy'}
SINGLETONS = {'hotelProfile', 'policies', 'invoiceSettings'}

class Configuration(BaseModel):
    model_config = ConfigDict(extra='forbid')
    schemaVersion: str
    tenantId: str
    baseRevision: str
    sections: dict


def normalize(section, raw):
    _, _, schema, model = SECTIONS[section]
    source = model(**map_identity(raw)).model_dump(mode="json") if model else raw
    fields = schema.model_fields
    values = {}
    for name, field in fields.items():
        if section == 'hotelProfile' and name in POLICIES: continue
        if section == 'policies' and name not in POLICIES: continue
        source_name = 'name' if section == 'roomTypes' and name == 'room_name' else name
        if source_name in source: values[name] = source[source_name]
        elif field.alias and field.alias in source: values[name] = source[field.alias]
    if section == 'invoiceSettings':
        values.pop('revision', None)
        # Invoice embedded logos are configuration, but large data URLs are not bulk JSON.
        values.pop('logoData', None)
        values.pop('taxChoicesConfirmed', None)
        if values.get('logoMode') == 'custom': values.pop('logoMode', None)
    return json.loads(json.dumps(values, default=lambda obj: obj.model_dump() if hasattr(obj, 'model_dump') else str(obj)))


async def read_raw(db, session=None):
    result = {}
    for collection in {config[0] for config in SECTIONS.values()}:
        query = {'_id': 'billing'} if collection == 'document_settings' else {}
        rows = await db[collection].find(query, session=session).sort('_id', 1).limit(2001).to_list(length=2001)
        if len(rows) > 2000: raise HTTPException(409, 'Configuration exceeds 2,000 records in a section. Use individual editors.')
        result[collection] = rows
    return result


def fingerprint(raw):
    return sha256(json.dumps(raw, sort_keys=True, default=str).encode()).hexdigest()


def project(raw, permissions):
    result = {}
    for section, (collection, grant, _, _) in SECTIONS.items():
        if grant + '.read' not in permissions: continue
        rows = raw[collection]
        if section in SINGLETONS:
            if not rows: result[section] = {}
            else:
                row = min(rows, key=lambda row: str(row.get('createdAt', ''))) if collection == 'hotel_settings' else rows[0]
                result[section] = normalize(section, row)
        else:
            result[section] = [dict(id=str(row.get('id') or row['_id']), **normalize(section, row)) for row in rows if not row.get('isTest') and not row.get('sampleData') and not row.get('is_test') and not row.get('sample_data')]
    return result


async def export_configuration(db, tenant_id, permissions):
    raw = await read_raw(db)
    result = {'schemaVersion': VERSION, 'tenantId': tenant_id, 'baseRevision': fingerprint(raw), 'sections': project(raw, permissions)}
    if len(json.dumps(result).encode()) > 4_000_000: raise HTTPException(409, 'Configuration export exceeds 4 MB.')
    return result


def fail(path, message):
    raise HTTPException(422, {'path': path, 'message': message})


async def plan_configuration(db, tenant_id, permissions, payload, raw=None):
    identity_owner=tenant_id
    if len(payload.model_dump_json().encode()) > 4_000_000: raise HTTPException(413, 'Configuration exceeds 4 MB.')
    if payload.schemaVersion != VERSION: fail('schemaVersion', 'Unsupported configuration version.')
    if payload.tenantId != tenant_id: raise HTTPException(403, 'Configuration belongs to a different business.')
    if set(payload.sections) - set(SECTIONS): fail('sections', 'Unknown configuration section.')
    raw = raw if raw is not None else await read_raw(db)
    if payload.baseRevision != fingerprint(raw): raise HTTPException(409, 'Configuration changed. Reload and review your changes again.')
    current = project(raw, {grant + '.read' for _, grant, _, _ in SECTIONS.values()})
    merged = deepcopy(current)
    refs = {}; identities = {}; operations = []; changes = []
    for section, incoming in payload.sections.items():
        if SECTIONS[section][1] + '.read' not in permissions: raise HTTPException(403, f'No read permission for {section}.')
        if SECTIONS[section][1] + '.manage' not in permissions and incoming != current[section]: raise HTTPException(403, f'No manage permission for {section}.')
        if section in SINGLETONS:
            if not isinstance(incoming, dict): fail(f'sections.{section}', 'Expected an object.')
            merged[section] = current[section] | incoming
            continue
        if not isinstance(incoming, list) or len(incoming) > 2000: fail(f'sections.{section}', 'Expected an array of at most 2,000 records.')
        existing = {row['id']: row for row in current[section]}; seen = set()
        for index, row in enumerate(incoming):
            path = f'sections.{section}[{index}]'
            if not isinstance(row, dict): fail(path, 'Expected an object.')
            identity, key = row.get('id'), row.get('key')
            if identity and identity not in existing: fail(path + '.id', 'Record does not belong to this business; new rows require a key instead of id.')
            if not identity:
                if not isinstance(key, str) or not key.strip() or len(key) > 80: fail(path + '.key', 'New records require a stable key (up to 80 characters).')
                identity = str(uuid5(NAMESPACE_URL, f'{identity_owner}:{section}:{key}'))
                refs[f'{section}:{key}'] = identity
            if identity in seen: fail(path, 'Duplicate record id/key.')
            seen.add(identity);identities[(section, identity)] = index
            existing[identity] = existing.get(identity, {}) | {k:v for k,v in row.items() if k != 'key'} | {'id':identity}
        merged[section] = list(existing.values())
    for section in payload.sections:
        collection, _, schema, model = SECTIONS[section]
        rows = [merged[section]] if section in SINGLETONS else merged[section]
        for row in rows:
            identity = row.get('id') if section not in SINGLETONS else None
            if section not in SINGLETONS and (section, identity) not in identities: continue
            path = f'sections.{section}' + (f'[{identities[(section,identity)]}]' if identity else '')
            values = {k:v for k,v in row.items() if k != 'id'}
            allowed = set(schema.model_fields)
            if section == 'hotelProfile': allowed -= POLICIES
            if section == 'policies': allowed = POLICIES
            if section == 'invoiceSettings': allowed -= {'revision','logoData','taxChoicesConfirmed'}
            if set(values) - allowed: fail(path, 'Unknown or read-only fields: ' + ', '.join(sorted(set(values)-allowed)))
            for key, target in [('room_type_id','roomTypes'),('room_id','rooms')]:
                if isinstance(values.get(key), str) and values[key].startswith('@'):
                    ref = f'{target}:{values[key][1:]}'
                    if ref not in refs: fail(path+'.'+key, 'Unknown new-record reference.')
                    values[key] = refs[ref]
            if section == 'roomTypes':
                values['amenity_ids'] = [refs.get('amenities:'+ref[1:], ref) if ref.startswith('@') else ref for ref in values.get('amenity_ids', [])]
            try:
                if section == 'invoiceSettings':
                    stored = raw['document_settings'][0] if raw['document_settings'] else {}
                    validated = BillingSettings.model_validate(stored | values)
                    for kind, template in validated.templates.items(): await resolve_invoice(db, template, kind)
                    # Numbering counters and issued snapshots are never imported.
                    if values.get('hotelNumbering') != current[section].get('hotelNumbering'): fail(path+'.hotelNumbering', 'Use Invoice Settings to change series; JSON import preserves counters and numbering.')
                else: validated = schema.model_validate(values)
                canonical = validated.model_dump(mode="json")
                if section == 'bookingSources':
                    from app.services.kalp_hotel.ota_catalog import validate as validate_ota
                    canonical['otaProvider']=validate_ota(canonical['name'],canonical['category'],canonical.get('otaProvider'),canonical['active'])
            except ValidationError as error:
                detail = error.errors()[0];fail(path+'.'+'.'.join(map(str,detail['loc'])), detail['msg'])
            if section in {'hotelProfile','policies','invoiceSettings'}:
                canonical = {k:v for k,v in canonical.items() if k in values}
            row.update(canonical)
            before = current[section] if section in SINGLETONS else next((r for r in current[section] if r['id'] == identity), None)
            desired = {k:v for k,v in row.items() if k != 'id'}
            compare = {k:v for k,v in (before or {}).items() if k != 'id'}
            if desired == compare: continue
            storage = storage_fields(model, desired) if model else desired
            target = next((r for r in raw[collection] if str(r.get('id') or r['_id']) == identity), None) if identity else (min(raw[collection],key=lambda r:str(r.get('createdAt',''))) if raw[collection] else None)
            storage_id = target['_id'] if target else 'billing' if section == 'invoiceSettings' else identity or str(uuid5(NAMESPACE_URL, f'{identity_owner}:hotel-profile'))
            operations.append((collection, storage_id, storage, target is None))
            changes.append({'section':section,'id':identity,'action':'update' if before else 'create','fields':sorted(k for k in desired if desired[k] != compare.get(k))})
    types = {r['id']: r for r in merged['roomTypes']}; rooms = {r['id']:r for r in merged['rooms']}; amenities = {r['id'] for r in merged['amenities']}
    numbers = set()
    for index, row in enumerate(merged['roomTypes']):
        try: validate_attributes(row.get('attributes', []))
        except ValueError as error: fail(f'sections.roomTypes[{index}].attributes', str(error))
        if set(row.get('amenity_ids', [])) - amenities: fail(f'sections.roomTypes[{index}].amenity_ids', 'Unknown amenity reference.')
    for index, room in enumerate(merged['rooms']):
        rt = types.get(room.get('room_type_id'))
        if not rt: fail(f'sections.rooms[{index}].room_type_id', 'Unknown room type reference.')
        number = str(room['room_number'])
        if number in numbers: fail(f'sections.rooms[{index}].room_number', 'Duplicate room number.')
        numbers.add(number)
        try: validate_attributes(rt.get('attributes', []), room.get('attribute_overrides', {}))
        except ValueError as error: fail(f'sections.rooms[{index}].attribute_overrides', str(error))
    for index, rate in enumerate(merged['pricing']):
        if rate.get('room_id') not in rooms: fail(f'sections.pricing[{index}].room_id', 'Unknown room reference.')
        if rate.get('base_price') is None or rate['base_price'] < 0: fail(f'sections.pricing[{index}].base_price', 'Enter a non-negative base rate.')
    if any(change['section'] in {'rooms','roomTypes'} for change in changes):
        from app.services.kalp_hotel.room_attributes import future_bookings, validate_capacity_availability
        bookings = [b.model_dump() for b in await future_bookings(db.name)]
        for booking in bookings:
            rt = types.get(booking.get('room_type_id'))
            if not rt: fail('sections.roomTypes', 'A future reservation references a missing room type.')
            try: validate_capacity_availability(booking, list(rooms.values()), bookings, rt['max_occupancy'], booking['id'])
            except HTTPException as error: fail('sections.rooms', str(error.detail))
    order = {collection:index for index, (collection,_,_,_) in enumerate(SECTIONS.values())}
    operations.sort(key=lambda operation:order[operation[0]])
    return {'changes':changes,'operations':operations,'baseRevision':payload.baseRevision}


async def apply_configuration(db, tenant_id, permissions, payload, actor):
    from app.services.kalp_hotel.inventory_lock import inventory_lock
    async with inventory_lock(db.name):
        return await _apply_configuration(db, tenant_id, permissions, payload, actor)


async def _apply_configuration(db, tenant_id, permissions, payload, actor):
    plan = await plan_configuration(db, tenant_id, permissions, payload)
    if not plan['operations']: return {'applied':False,'changes':[], 'configuration':await export_configuration(db,tenant_id,permissions)}
    try:
        async with await db.client.start_session() as session:
            async with session.start_transaction():
                raw = await read_raw(db, session)
                if fingerprint(raw) != payload.baseRevision: raise HTTPException(409, 'Configuration changed before apply. Reload and review again.')
                for collection, identity, values, create in plan['operations']:
                    update = deepcopy(values) | {'updatedAt':datetime.now(UTC), 'updatedBy':actor}
                    if collection == 'document_settings': update['revision'] = (raw[collection][0].get('revision',0) if raw[collection] else 0) + 1
                    await db[collection].update_one({'_id':identity},{'$set':update,'$setOnInsert':{'createdAt':datetime.now(UTC)}},upsert=create,session=session)
                await db['hotel_configuration_audit'].insert_one({'tenantId':tenant_id,'actor':actor,'at':datetime.now(UTC),'baseRevision':payload.baseRevision,'changes':plan['changes']},session=session)
    except HTTPException: raise
    except Exception as error:
        # Mongo aborts the transaction on failure. Never silently fall back to sequential writes.
        raise HTTPException(503, 'Atomic apply could not be confirmed, or transactions are unavailable. Reload saved configuration to verify the outcome before retrying.') from error
    try:
        saved = await export_configuration(db,tenant_id,permissions)
    except Exception as error:
        raise HTTPException(503, 'Configuration committed, but readback failed. Reload saved configuration before making further changes.') from error
    return {'applied':True,'changes':plan['changes'],'configuration':saved}
