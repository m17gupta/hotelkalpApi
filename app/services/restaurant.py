"""Restaurant application service over canonical business menu/order collections.

The Hotel storage names are compatibility identities, not a Hotel prerequisite.
Seating mutations carry audit evidence in the same atomic Mongo document write.
No provider ingestion, invoice tax, payment or settlement is inferred here.
"""
from datetime import UTC, datetime
import re
from urllib.parse import urlsplit
from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError
from app.db.models import BusinessAllocationModel
from app.services.kalp_hotel import mobile_operations as records
from app.services.kalp_hotel import business_features
from app.services.kalp_hotel.inventory_lock import inventory_lock
from app.services.brand_assets import owned_media, owned_media_many

VERSION = 'business.restaurant.v1'
ADMIN_ROLES = {'business_admin', 'tenant_admin', 'business_owner', 'hotel_admin', 'platform_admin', 'platform_owner', 'super_admin', 'agency_admin', 'agency_owner', 'agency'}


async def capabilities(control, session, tenant):
    allocation = control.get(BusinessAllocationModel, str(tenant.id))
    modules = (allocation.modules_json or {}) if allocation else {}
    features = (allocation.features_json or {}) if allocation else {}
    hotel = 'hotel' in str(tenant.vertical_packs).split(',')
    legacy = hotel and 'restaurant.workspace' not in modules
    if legacy:
        active = await business_features.enabled(tenant.mongo_db_name, 'kitchen')
        if allocation:
            active = active and modules.get('hotel.kitchen') is True and all(modules.get(key) is True for key in ('hotel.operations', 'hotel.finance'))
        flags = {'menu': active, 'orders': active and (not allocation or features.get('hotel.kitchen.orders') is True), 'tables': False}
    else:
        active = modules.get('restaurant.workspace') is True
        flags = {key: active and features.get('restaurant.'+key) is True for key in ('menu', 'orders', 'tables')}
    permissions = set(session.permissions or [])
    read = 'restaurant.read' in permissions or (hotel and 'hotel.operations.read' in permissions)
    manage = 'restaurant.orders.manage' in permissions or (hotel and 'hotel.operations.manage' in permissions)
    setup = ('restaurant.setup.manage' in permissions or (hotel and 'hotel.operations.manage' in permissions)) and session.role in ADMIN_ROLES
    if session.role in {'customer', 'guest', 'hotel_housekeeping'}:
        read = manage = setup = False
    from app.services.business_discounts import capabilities as discount_capabilities
    return {'contractVersion': VERSION, 'businessId': str(tenant.id), 'enabled': bool(active and read),
            'features': {key: bool(value and read) for key, value in flags.items()},
            'permissions': {'read': bool(read), 'manageOrders': bool(manage and read), 'manageSetup': bool(setup and read),
                            'manageTables': bool(manage and read), 'uploadPhotos': 'media.assets.manage' in permissions,
                            'roomOrders': hotel and 'hotel.reservations.read' in permissions,
                            'readBilling': 'restaurant.billing.read' in permissions or (hotel and 'hotel.finance.read' in permissions),
                            'manageBilling': 'restaurant.billing.manage' in permissions or (hotel and 'hotel.finance.manage' in permissions)},
            'legacyHotel': legacy, 'allocationRevision': allocation.revision if allocation else 0,
            'orderLinks': {'activeHotelStay': hotel, 'separateInvoices': True},
            'discounts': discount_capabilities(control,session,tenant),
            'sourceConnectors': {'swiggy': False, 'zomato': False}}


def require(capability, feature, permission='read'):
    if not capability['enabled'] or not capability['features'].get(feature) or not capability['permissions'].get(permission):
        raise HTTPException(403, 'Restaurant feature or permission is not available for this business.')


async def photo(database, media_id):
    if not media_id:
        return None
    return photo_projection(await owned_media(database, media_id))


def photo_projection(item):
    mime = str((item or {}).get('mimeType') or (item or {}).get('mime_type') or (item or {}).get('mimetype') or ((item or {}).get('branding') or {}).get('mimeType') or (item or {}).get('type') or '').lower()
    url = str((item or {}).get('url') or (item or {}).get('secure_url') or '')
    parsed = urlsplit(url)
    extension = mime.lstrip('.') or parsed.path.rsplit('.', 1)[-1].lower()
    image = mime.startswith('image/') or extension in {'jpg', 'jpeg', 'png', 'webp', 'avif', 'gif', 'svg', 'ico', 'image'} or str((item or {}).get('resource_type') or (item or {}).get('resourceType') or '') == 'image'
    if not item or item.get('deleted') or item.get('deletedAt') or item.get('isDeleted') or not image or parsed.scheme not in {'https', 'http'} or not parsed.netloc or parsed.username or parsed.password:
        raise HTTPException(422, 'Choose an image from this business Media Library.')
    return {'id': str(item['_id']), 'url': url}


async def decorated(database, rows):
    # Resolve media ownership on reads too; an asset made private must disappear.
    assets = await owned_media_many(database, [row.get('photoId') for row in rows])
    for row in rows:
        row.pop('photo', None)
        if row.get('photoId'):
            try: row['photo'] = photo_projection(assets.get(str(row['photoId'])))
            except HTTPException: row['photo'] = None
    return rows


async def save_record(name, collection, identity, payload, actor, validate=None):
    if not re.fullmatch(r'[A-Za-z0-9_-]{8,100}', identity):
        raise HTTPException(422, 'Use a valid record identifier.')
    database = records.database(name)
    fingerprint = records.fingerprint(payload)
    async with inventory_lock(name):
        table = database[collection]
        old = await table.find_one(await records.identity_filter(table, identity))
        stored_id = old['_id'] if old else identity
        if old and old.get('mutationKey') == payload['requestKey']:
            if old.get('mutationHash') != fingerprint: raise HTTPException(409, 'This request key was used for different changes.')
            return records.public(old)
        if (old or {}).get('revision', 0) != payload['revision']:
            raise HTTPException(409, 'This record changed. Reload before saving.')
        value = {key: item for key, item in payload.items() if key not in {'requestKey', 'revision'}}
        if validate: await validate(database, old, value)
        if value.get('photoId'): await photo(database, value['photoId'])
        now = datetime.now(UTC)
        event = {'actor': actor, 'at': now, 'revision': payload['revision']+1, 'requestKey': payload['requestKey'], 'fields': sorted(value)}
        update = {**value, 'revision': payload['revision']+1, 'updatedAt': now, 'updatedBy': actor,
                  'mutationKey': payload['requestKey'], 'mutationHash': fingerprint}
        try:
            if old:
                match = {'_id': stored_id, 'revision': payload['revision']}
                if 'revision' not in old: match['revision'] = {'$exists': False}
                result = await table.update_one(match, {'$set': update, '$push': {'audit': event}})
                if not result.matched_count: raise HTTPException(409, 'This record changed. Reload before saving.')
            else:
                await table.insert_one({'_id': identity, **update, 'createdAt': now, 'createdBy': actor, 'audit': [event]})
        except DuplicateKeyError:
            raise HTTPException(409, 'This record was already saved. Reload to reconcile.') from None
        return records.public(await table.find_one({'_id': stored_id}))


async def validate_menu(db, old, value):
    if old and old.get('kind') != 'kitchen': raise HTTPException(409, 'This identity belongs to a service item.')
    query = {'kind':'kitchen','name':{'$regex':'^'+re.escape(value['name'].strip())+'$','$options':'i'}}
    if old: query['_id'] = {'$ne':old['_id']}
    if await db['hotel_service_catalog'].find_one(query): raise HTTPException(409, 'A menu item with this name already exists. Edit that item instead.')


async def service_profile(db):
    row = await db['restaurant_settings'].find_one({'_id': 'service-profile'}) or {}
    return {'revision': row.get('revision', 0), 'name': row.get('name', ''),
            'services': row.get('services', ['room', 'table', 'dine_in', 'takeaway', 'delivery'])}


async def save_service_profile(name, payload, actor):
    return await save_record(name, 'restaurant_settings', 'service-profile', payload, actor)


async def save_area(name, identity, payload, actor):
    async def validate(db, old, value):
        value['normalizedName'] = value['name'].strip().casefold()
        duplicate = await db['restaurant_areas'].find_one({'normalizedName': value['normalizedName'], '_id': {'$ne': identity}})
        if duplicate: raise HTTPException(409, 'A seating area with this name already exists.')
        if not value['active'] and await db['restaurant_tables'].find_one({'areaId': identity, 'active': True}):
            raise HTTPException(409, 'Move or deactivate the tables before archiving this area.')
    return await save_record(name, 'restaurant_areas', identity, payload, actor, validate)


async def import_menu(name, payload, actor):
    """Bounded, replayable import. Existing prices/availability are never overwritten."""
    db = records.database(name)
    if any(item['kind'] != 'kitchen' for item in payload['items']):
        raise HTTPException(422, 'Import Restaurant menu items only.')
    names = [item['name'].strip().casefold() for item in payload['items']]
    if len(set(names)) != len(names): raise HTTPException(422, 'Combine duplicate names before importing.')
    for item in payload['items']:
        if item.get('photoId'): await photo(db, item['photoId'])
    results = []
    for item in payload['items']:
        identity = records.fingerprint(['restaurant-menu-import', payload['requestKey'], item['name'].strip().casefold()])
        old = await db['hotel_service_catalog'].find_one({'kind': 'kitchen', 'name': {'$regex': '^'+re.escape(item['name'].strip())+'$', '$options':'i'}})
        if old:
            identity = str(old['_id'])
            changes = {key: item[key] for key in ('category', 'photoId') if item.get(key) and not old.get(key)}
            if not changes:
                results.append({'name': item['name'], 'id': identity, 'status': 'kept'})
                continue
            value = {key: old[key] for key in ('name','description','kind','unit','currency','active','rateMinor') if key in old}
            value.update(category=old.get('category') or item['category'], photoId=old.get('photoId') or item.get('photoId'), revision=old.get('revision',0), requestKey=payload['requestKey']+'-'+str(len(results)))
        else:
            value = {**item, 'revision': 0, 'active': False, 'requestKey': payload['requestKey']+'-'+str(len(results))}
        try:
            await save_record(name, 'hotel_service_catalog', identity, value, actor, validate_menu)
            results.append({'name': item['name'], 'id': identity, 'status': 'updated' if old else 'created'})
        except HTTPException as exc:
            results.append({'name': item['name'], 'status': 'failed', 'message': str(exc.detail)})
    return {'items': results, 'complete': all(row['status'] != 'failed' for row in results)}


async def save_table(name, identity, payload, actor):
    async def validate(db, old, value):
        area = await db['restaurant_areas'].find_one({'_id': value['areaId'], 'active': True})
        if not area: raise HTTPException(422, 'Choose an active seating area in this business.')
        value['normalizedName'] = value['name'].strip().casefold()
        duplicate = await db['restaurant_tables'].find_one({'areaId': value['areaId'], 'normalizedName': value['normalizedName'], '_id': {'$ne': identity}})
        if duplicate: raise HTTPException(409, 'This table number already exists in the seating area.')
        if old and (not value['active'] or value['areaId'] != old.get('areaId')) and await db['hotel_service_orders'].find_one({'tableId': identity, 'status': {'$in': ['open', 'in_progress']}}):
            raise HTTPException(409, 'Complete this table’s open orders before moving or archiving it.')
        if not old: value['status'] = 'available'
    return await save_record(name, 'restaurant_tables', identity, payload, actor, validate)


async def save_status(name, identity, payload, actor):
    async def validate(db, old, value):
        if not old or not old.get('active'): raise HTTPException(404, 'Active table not found in this business.')
        if value['status'] == 'available' and await db['hotel_service_orders'].find_one({'tableId': identity, 'status': {'$in': ['open', 'in_progress']}}):
            raise HTTPException(409, 'Complete the open table orders before marking it available.')
    return await save_record(name, 'restaurant_tables', identity, payload, actor, validate)


async def quote(name, payload, capability):
    db = records.database(name)
    if payload['target'] not in (await service_profile(db))['services']:
        raise HTTPException(409, 'This order type is switched off. Choose another service.')
    linked_dining = bool(payload.get('bookingId')) and payload['target'] in {'table', 'dine_in'}
    if payload.get('bookingId') and payload['target'] not in {'room', 'table', 'dine_in'}:
        raise HTTPException(422, 'Only room service or dine-in orders can link to a Hotel stay.')
    if payload['target'] == 'room' or linked_dining:
        if not capability['permissions']['roomOrders']: raise HTTPException(403, 'Room orders require Hotel booking access.')
        base = await records.quote_order(name, payload)
        if any(line['kind'] != 'kitchen' for line in base['lines']):
            raise HTTPException(422, 'Choose Restaurant menu items for this order.')
        if linked_dining:
            # Keep the same operational-menu boundary as unlinked dining.
            available = await db['hotel_service_catalog'].count_documents({
                '_id': {'$in': [line['itemId'] for line in payload['lines']]},
                'kind': 'kitchen', 'active': True, **records.OPERATIONAL,
            })
            if available != len(payload['lines']):
                raise HTTPException(409, 'A menu item is unavailable. Reload the menu.')
    if payload['target'] == 'table':
        require(capability, 'tables')
        table = await db['restaurant_tables'].find_one({'_id': payload['tableId'], 'active': True})
        if not table or table.get('status') == 'unavailable': raise HTTPException(409, 'Choose an available table.')
        area = await db['restaurant_areas'].find_one({'_id': table['areaId'], 'active': True})
        if not area: raise HTTPException(409, 'This seating area is unavailable.')
    else: table = area = None
    if payload['target'] != 'room' and not linked_dining:
        if len({line['itemId'] for line in payload['lines']}) != len(payload['lines']): raise HTTPException(422, 'Combine duplicate menu items.')
        lines = []; currency = None
        for line in payload['lines']:
            item = await db['hotel_service_catalog'].find_one({'_id': line['itemId'], 'kind': 'kitchen', 'active': True, **records.OPERATIONAL})
            if not item: raise HTTPException(409, 'A menu item is unavailable. Reload the menu.')
            if currency and currency != item['currency']: raise HTTPException(422, 'All items must use the same currency.')
            currency = item['currency']
            lines.append({key: item[key] for key in ('name', 'kind', 'unit', 'rateMinor')} | {'itemId': line['itemId'], 'quantity': line['quantity'], 'amountMinor': item['rateMinor']*line['quantity']})
        base = {'bookingId': None, 'guest': payload['guest'], 'room': '', 'currency': currency, 'lines': lines,
                'subtotalMinor': sum(line['amountMinor'] for line in lines), 'notes': payload['notes'],
                'tableId': payload['tableId'], 'tableName': (table or {}).get('name'), 'areaName': (area or {}).get('name')}
    if linked_dining:
        base.update(tableId=payload.get('tableId'), tableName=(table or {}).get('name'), areaName=(area or {}).get('name'))
    base.pop('quoteHash', None)
    from app.services.business_discounts import for_order
    discount=await for_order(name,payload,base['subtotalMinor'],base['currency'],capability.get('discounts',{}).get('manual',False))
    if discount:
        base['discount']=discount
        base['subtotalBeforeDiscountMinor']=base['subtotalMinor']
        base['subtotalMinor']-=discount['amountMinor']
    base.update(target=payload['target'], source=payload['source'], externalReference=payload['externalReference'],
                customer={'name': (payload['guest'].strip() or base.get('guest')) if linked_dining else base.get('guest') or payload['guest'], 'phone': payload.get('phone', ''), 'email': payload.get('email', ''), 'address': payload.get('address', '')},
                basis='Configured menu prices. Tax, invoice and settlement are separate.')
    return {**base, 'quoteHash': records.fingerprint(base)}


async def create_order(name, payload, actor, capability):
    if payload.get('bookingId') and not capability['permissions'].get('roomOrders'):
        raise HTTPException(403, 'Room orders require Hotel booking access.')
    db = records.database(name)
    identity = records.fingerprint(['restaurant-order', payload['requestKey']])
    signature = records.fingerprint(payload)
    async with inventory_lock(name):
        old = await db['hotel_service_orders'].find_one({'_id': identity})
        if old:
            if old.get('requestFingerprint') != signature: raise HTTPException(409, 'This request key belongs to another order.')
            return records.public(old)
        value = await quote(name, payload, capability)
        if payload['quoteHash'] != value['quoteHash']: raise HTTPException(409, 'Prices or table details changed. Review a new quote.')
        from app.services.kalp_hotel.order_numbering import next_reference
        reference = await next_reference(db, value['lines'], identity)
        now = datetime.now(UTC)
        record = {'_id': identity, **value, 'reference': reference, 'status': 'open', 'revision': 1,
                  'createdAt': now, 'updatedAt': now, 'createdBy': actor, 'requestFingerprint': signature,
                  'history': [{'status': 'open', 'actorId': actor, 'at': now}]}
        try: await db['hotel_service_orders'].insert_one(record)
        except DuplicateKeyError: raise HTTPException(409, 'Order already submitted. Reload to reconcile.') from None
        return records.public(record)
