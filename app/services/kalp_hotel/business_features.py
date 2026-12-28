"""Business-wide visibility/access switches. No billing or destructive effects."""
from datetime import datetime, UTC
from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError
from app.core.config import get_settings
from app.core.permissions import PLATFORM_AUTHORITY_ROLES
from app.db.mongo import get_runtime_motor_database

FINANCIAL = {
    'finance': ('Finance', 'Collective register'),
    'expenses': ('Expenses', 'Manual expenses and receipts'),
    'accounting': ('Accounting', 'Ledger workspace'),
}
CATALOG = (
    *((key, *item) for key, item in FINANCIAL.items()),
    ('events', 'Events', 'Event planning, schedules, menus and passes.'),
    ('bulkBooking', 'Bulk booking', 'Select and reserve multiple rooms together.'),
    ('floors', 'Floors', 'Floor labels and filters for rooms.'),
    ('mealPlans', 'Meal plans', 'Room meal packages for hotel quotes and stays.'),
    ('kitchen', 'Restaurant', 'Restaurant menu items and orders.'),
    ('serviceOrders', 'Service orders', 'Additional services and guest orders.'),
    ('companies', 'Companies', 'Company directory and company billing selection.'),
    ('guestUploads', 'Guest photos & documents', 'Private attachments on guest profiles.'),
    ('visitors', 'Visitors', 'Visitor arrival and departure register.'),
    ('housekeeping', 'Housekeeping', 'Room readiness, tasks and notifications.'),
    ('maintenance', 'Maintenance', 'Maintenance tasks and work records.'),
    ('cms', 'CMS', 'Website content management in the app.'),
)
KEYS = {row[0] for row in CATALOG}


def collection(name):
    if not name: raise HTTPException(400, 'Select a business first.')
    return get_runtime_motor_database(get_settings(), database_name=name)['business_feature_controls']


def require_manager(session):
    if session.role not in PLATFORM_AUTHORITY_ROLES or getattr(session, 'role_context_role', None):
        raise HTTPException(403, 'Only Platform admin can change Business features.')


async def snapshot(name, stored=None):
    if stored is None: stored = await collection(name).find_one({'_id': 'hotel'}) or {}
    flags = {key: (stored.get('flags') or {}).get(key, key not in FINANCIAL) is True for key in KEYS}
    flags['mealPlans'] = meal_switch(stored)
    if 'floors' not in (stored.get('flags') or {}):
        from app.services.kalp_hotel.hotel_settings import get_first
        legacy = await get_first(name) or {}
        flags['floors'] = bool(legacy.get('useFloors'))
    return {'flags': flags, 'revision': stored.get('revision', 0)}


import time

_HOTEL_FLAGS_CACHE: dict[str, tuple[float, dict]] = {}
_HOTEL_FLAGS_TTL = 60.0  # 60 seconds


def meal_switch(stored):
    # Retain legacy explicit opt-outs until an administrator changes the hotel switch.
    flags = stored.get('flags') or {}
    return flags.get('mealPlans', flags.get('kitchen', True)) is True


async def enabled(name, feature):
    if feature not in KEYS: raise ValueError('Unknown Hotel feature')
    from app.db.session import get_session_factory
    from app.repositories.platform import get_tenant_by_db_name
    from app.db.models import BusinessAllocationModel
    with get_session_factory(get_settings().database_url)() as control:
        tenant = get_tenant_by_db_name(control, name)
        allocation = control.get(BusinessAllocationModel, str(tenant.id)) if tenant else None
        if allocation and feature == 'mealPlans':
            from app.services.business_allocations import require_feature, require_module
            try:
                require_module(control, str(tenant.id), 'hotel.properties')
                require_feature(control, str(tenant.id), 'hotel.properties.meal_plans')
            except PermissionError:
                return False
        if allocation and feature == 'kitchen':
            modules, choices = allocation.modules_json or {}, allocation.features_json or {}
            if 'restaurant.workspace' in modules:
                if modules.get('restaurant.workspace') is not True or choices.get('restaurant.menu') is not True:
                    return False
            elif modules.get('hotel.kitchen') is not True or choices.get('hotel.kitchen.menu') is not True or any(modules.get(parent) is not True for parent in ('hotel.operations', 'hotel.finance')):
                return False
    # Floors have a property-specific legacy default; other switches need one read.
    if feature == 'mealPlans':
        # A stale plan must never enter a new quote, including across workers.
        return meal_switch(await collection(name).find_one({'_id': 'hotel'}, {'flags': 1}) or {})
    if feature == 'events': return (await snapshot(name))['flags'][feature]
    if feature == 'floors': return (await snapshot(name))['flags'][feature]
    if feature == 'cms':
        # Legacy Nearby Places access must follow revocation across workers.
        stored = await collection(name).find_one({'_id':'hotel'}, {'flags':1}) or {}
        return (stored.get('flags') or {}).get('cms', True) is True
    now = time.time()
    cached = _HOTEL_FLAGS_CACHE.get(name)
    if cached and (now - cached[0] < _HOTEL_FLAGS_TTL):
        stored = cached[1]
    else:
        stored = await collection(name).find_one({'_id': 'hotel'}, {'flags': 1}) or {}
        _HOTEL_FLAGS_CACHE[name] = (now, stored)
    return (stored.get('flags') or {}).get(feature, True) is True


def has_business_allocation(name):
    """Compatibility boundary: saved allocation supersedes only mapped legacy switches."""
    from app.db.session import get_session_factory
    from app.repositories.platform import get_tenant_by_db_name
    from app.db.models import BusinessAllocationModel
    with get_session_factory(get_settings().database_url)() as control:
        tenant = get_tenant_by_db_name(control, name)
        return bool(tenant and control.get(BusinessAllocationModel, str(tenant.id)))


async def require_enabled(name, feature):
    if not await enabled(name, feature):
        title = next(row[1] for row in CATALOG if row[0] == feature)
        raise HTTPException(403, f'{title} is turned off for this business.')


async def save(name, feature, value, revision, actor):
    if feature not in KEYS: raise HTTPException(422, 'Unknown business feature.')
    if type(value) is not bool: raise HTTPException(422, 'Choose On or Off.')
    table = collection(name)
    current = await table.find_one({'_id': 'hotel'})
    if revision != (current or {}).get('revision', 0):
        raise HTTPException(409, 'Business features changed. Reload and retry.')
    stamp = {'updatedAt': datetime.now(UTC), 'updatedBy': actor}
    updates = {feature: value}
    if feature == 'kitchen' and 'mealPlans' not in ((current or {}).get('flags') or {}):
        updates['mealPlans'] = meal_switch(current or {})
    try:
        if current is None:
            await table.insert_one({'_id': 'hotel', 'flags': updates, 'revision': 1, **stamp})
        else:
            result = await table.update_one({'_id': 'hotel', 'revision': revision}, {
                '$set': {**{f'flags.{k}': v for k, v in updates.items()}, **stamp}, '$inc': {'revision': 1}})
            if not result.matched_count:
                raise HTTPException(409, 'Business features changed. Reload and retry.')
    except DuplicateKeyError:
        raise HTTPException(409, 'Business features changed. Reload and retry.') from None
    _HOTEL_FLAGS_CACHE.pop(name, None)
    saved = (current or {}) | {'flags':((current or {}).get('flags') or {}) | updates,'revision':revision+1}
    return await snapshot(name, saved)


async def require_order_items(name, payload):
    from app.services.kalp_hotel.mobile_operations import database
    from app.repositories.kalp_hotel.compatibility import identity_filter
    table = database(name)['hotel_service_catalog']
    kinds = set()
    for line in payload.get('lines', []):
        row = await table.find_one(await identity_filter(table, line['itemId']))
        if row: kinds.add(row.get('kind', 'service'))
    for kind in kinds:
        await require_enabled(name, 'kitchen' if kind == 'kitchen' else 'serviceOrders')
        if kind == 'kitchen' and not restaurant_orders_enabled(name):
            raise HTTPException(403, 'Restaurant orders are disabled for this business.')


def restaurant_orders_enabled(name):
    """The shared allocation also governs compatibility order endpoints."""
    from app.db.session import get_session_factory
    from app.repositories.platform import get_tenant_by_db_name
    from app.db.models import BusinessAllocationModel
    with get_session_factory(get_settings().database_url)() as control:
        tenant = get_tenant_by_db_name(control, name)
        row = control.get(BusinessAllocationModel, str(tenant.id)) if tenant else None
        if not row: return True
        modules, choices = row.modules_json or {}, row.features_json or {}
        if 'restaurant.workspace' in modules:
            return modules.get('restaurant.workspace') is True and choices.get('restaurant.orders') is True
        return modules.get('hotel.kitchen') is True and choices.get('hotel.kitchen.orders') is True
