"""Ceiling for the two built-in staff roles in a Hotel business."""
HOTEL_STAFF_GRANTS = frozenset({
    'hotel.properties.read', 'hotel.rooms.read',
    'hotel.reservations.read', 'hotel.reservations.manage',
    'hotel.operations.read', 'hotel.operations.manage',
    'hotel.finance.read', 'hotel.finance.manage',
    'media.assets.read', 'media.assets.manage',
})


def staff_permissions(role, permissions, vertical):
    from app.services.capabilities import enabled_verticals
    packs = enabled_verticals(vertical)
    if role not in {'tenant_staff', 'staff', 'hotel_housekeeping'} or 'hotel' not in packs:
        return list(permissions or [])
    if role in {'staff','hotel_housekeeping'}:
        return sorted(set(permissions or []).intersection({'hotel.properties.read','hotel.rooms.read','hotel.operations.read','hotel.operations.manage'}))
    # Other enabled operational verticals keep their own grants in a mixed
    # business. Shared publishing, AI and business administration stay excluded.
    prefixes = tuple(pack+'.' for pack in ('commerce','travel') if pack in packs)
    return sorted(p for p in permissions or [] if p in HOTEL_STAFF_GRANTS or prefixes and p.startswith(prefixes))


def apply(db, session):
    if session.role not in {'tenant_staff','staff','hotel_housekeeping'} or not session.tenant_id: return session
    from app.db.models import TenantModel
    tenant = db.get(TenantModel, session.tenant_id)
    vertical = tenant.vertical_packs if tenant else ''
    role = 'hotel_housekeeping' if session.role == 'staff' and 'hotel' in str(vertical).lower() else session.role
    return session.model_copy(update={'role':role,'permissions':staff_permissions(role, session.permissions, vertical)})
