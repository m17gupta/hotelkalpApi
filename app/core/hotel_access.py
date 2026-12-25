"""Hotel routes require a registered business and an explicit domain grant."""
from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session
from app.core.security import SessionContext, get_current_session
from app.db.session import get_db_session
from app.db.models import TenantModel
from app.repositories.platform import get_tenant_by_db_name, get_tenant_by_slug

RESOURCE_GRANTS = {
    'enquiry-form': 'hotel.reservations',
    'operations': 'hotel.operations',
    'assets': 'media.assets',
    'reservation-groups': 'hotel.reservations',
    'invoices': 'hotel.finance',
    'finance-ledger': 'hotel.finance',
    'booking-invoices': 'hotel.finance',
    'floors': 'hotel.rooms', 'rooms': 'hotel.rooms', 'room-types': 'hotel.properties',
    'bookings': 'hotel.reservations', 'customers': 'hotel.reservations',
    'staff': 'hotel.staff', 'housekeeping': 'hotel.operations',
    'maintenance': 'hotel.operations', 'lost-found': 'hotel.operations',
    'coupons': 'hotel.finance', 'pricing': 'hotel.finance', 'pricing-rules': 'hotel.finance',
    'competitive-rates': 'hotel.finance',
    'availability': 'hotel.rooms',
    'reports': 'hotel.reservations',
}

def require_hotel_business(request: Request, session: SessionContext = Depends(get_current_session),
                           db: Session = Depends(get_db_session)) -> SessionContext:
    path = request.url.path.split('/kalp-hotel/api/')[-1] if '/kalp-hotel/api/' in request.url.path else request.url.path.split('/hotel/')[-1]
    resource = path.split('/')[0]
    if request.method not in {'GET', 'HEAD', 'OPTIONS'} and (
        resource in {'floors', 'rooms', 'room-types', 'hotel-settings', 'pricing', 'pricing-rules',
                     'amenities', 'amenity-categories', 'meal-plans', 'booking-sources', 'pages',
                     'gallery', 'testimonials', 'nearby-places', 'website-draft'}
        or path.startswith('workspace/mobile/catalog')
    ):
        from app.core.hotel_admin import require_hotel_admin
        require_hotel_admin(session)
    if session.role == 'hotel_housekeeping' and not (
        path in {'property-listings','business-features'} and request.method == 'GET'
        or path == 'workspace/mobile/housekeeping-rooms' and request.method == 'GET'
        or path.startswith('workspace/mobile/housekeeping-rooms/') and request.method == 'PUT'
        or path == 'workspace/mobile/housekeeping-notifications' and request.method == 'GET'
        or path.startswith('workspace/mobile/housekeeping-notifications/') and request.method == 'POST'
    ):
        raise HTTPException(403, 'Housekeeping can access only room status and its notifications.')
    if session.role in {'tenant_staff','staff'}:
        # Legacy Hotel staff sessions are projected to Housekeeping. Front desk
        # cannot use either the older task routes or the minimal status routes.
        if resource == 'housekeeping' or path.startswith(('workspace/mobile/tasks/housekeeping','workspace/mobile/housekeeping-')):
            raise HTTPException(403, 'Housekeeping requires a Housekeeping role.')
        if resource in {'maintenance','staff','reports','lost-found'} or path.startswith('workspace/mobile/tasks/maintenance'):
            raise HTTPException(403, 'This section requires a different Hotel role.')
        if request.method not in {'GET','HEAD','OPTIONS'} and (
            resource in {'floors','coupons','rooms','room-types','hotel-settings','amenities','amenity-categories','pricing','pricing-rules','meal-plans','booking-sources'}
            or path.startswith('workspace/mobile/catalog')
        ):
            raise HTTPException(403, 'Business staff cannot change Hotel configuration or room inventory.')
    is_public_read = resource == 'room-types' and request.method in {'GET', 'HEAD'}

    if not session.user_id or session.role == 'guest':
        if is_public_read:
            req_db = request.headers.get('x-tenant-db') or session.tenant_db_name
            req_slug = request.headers.get('x-tenant-slug') or session.tenant_slug
            tenant = None
            if req_db:
                tenant = get_tenant_by_db_name(db, req_db)
                if not tenant and "-" in req_db:
                    tenant = get_tenant_by_db_name(db, req_db.replace("-", "_"))
                if not tenant and "_" in req_db:
                    tenant = get_tenant_by_db_name(db, req_db.replace("_", "-"))
            if not tenant and req_slug:
                tenant = get_tenant_by_slug(db, str(req_slug))
                if not tenant and "-" in req_slug:
                    tenant = get_tenant_by_slug(db, req_slug.replace("-", "_"))
                if not tenant and "_" in req_slug:
                    tenant = get_tenant_by_slug(db, req_slug.replace("_", "-"))
                if not tenant:
                    tenant = db.get(TenantModel, str(req_slug))
            if not tenant and session.tenant_id:
                tenant = db.get(TenantModel, session.tenant_id)
            if not tenant and not req_db:
                raise HTTPException(400, 'Tenant context (x-tenant-db or x-tenant-slug) is required.')
            if tenant:
                from app.services.capabilities import enabled_verticals
                packs = enabled_verticals(tenant.vertical_packs)
                if 'hotel' not in packs:
                    raise HTTPException(403, 'Hotel is not enabled for this business.')
                session.tenant_id = str(tenant.id)
                session.tenant_slug = str(tenant.slug)
                session.tenant_db_name = str(tenant.mongo_db_name)
            else:
                raise HTTPException(403, 'Select a registered Hotel business.')
            return session
        raise HTTPException(401, 'Sign in to access hotel operations.')
    if not session.tenant_id or session.tenant_id == 'platform_control':
        raise HTTPException(403, 'Select a registered hotel business.')
    tenant = db.get(TenantModel, session.tenant_id)
    if not tenant or not tenant.mongo_db_name or session.tenant_db_name != tenant.mongo_db_name:
        raise HTTPException(403, 'Hotel database does not match the registered business.')
    req_slug = request.headers.get('x-tenant-slug')
    if req_slug is not None and req_slug not in (tenant.slug, tenant.slug.replace("-", "_"), tenant.slug.replace("_", "-")):
        raise HTTPException(403, 'Hotel identifiers do not match.')
    req_db = request.headers.get('x-tenant-db')
    if req_db is not None and req_db not in (tenant.mongo_db_name, tenant.mongo_db_name.replace("_", "-"), tenant.mongo_db_name.replace("-", "_")):
        raise HTTPException(403, 'Hotel identifiers do not match.')
    from app.services.capabilities import enabled_verticals
    packs = enabled_verticals(tenant.vertical_packs)
    if 'hotel' not in packs:
        raise HTTPException(403, 'Hotel is not enabled for this business.')
    # Workspace sections enforce their individual read grants in the endpoint.
    path = request.url.path.split('/kalp-hotel/api/')[-1] if '/kalp-hotel/api/' in request.url.path else request.url.path.split('/hotel/')[-1]
    resource = path.split('/')[0]
    from app.services import business_allocations
    allocation = {
        'floors': ('hotel.properties', 'hotel.properties.rooms'),
        'rooms': ('hotel.properties', 'hotel.properties.rooms'),
        'room-types': ('hotel.properties', 'hotel.properties.room_types'),
        'amenities': ('hotel.properties', 'hotel.properties.hotel_amenities'),
        'amenity-categories': ('hotel.properties', 'hotel.properties.hotel_amenities'),
        'meal-plans': ('hotel.properties', 'hotel.properties.meal_plans'),
        'bookings': ('hotel.reservations', 'hotel.reservations.bookings'),
        'booking-sources': ('hotel.reservations', 'hotel.reservations.booking_sources'),
        'reservation-groups': ('hotel.reservations', 'hotel.reservations.bookings'),
        'housekeeping': ('hotel.operations', 'hotel.operations.housekeeping'),
        'maintenance': ('hotel.operations', 'hotel.operations.maintenance'),
        'nearby-places': ('hotel.nearby', 'hotel.nearby.places'),
        'coupons': ('hotel.finance', 'hotel.finance.pricing_rules'),
        'pricing': ('hotel.finance', 'hotel.finance.pricing_rules'),
        'pricing-rules': ('hotel.finance', 'hotel.finance.pricing_rules'),
        'competitive-rates': ('hotel.finance', 'hotel.finance.pricing_rules'),
        'invoices': ('hotel.finance', 'hotel.finance.stay_invoices'),
        'booking-invoices': ('hotel.finance', 'hotel.finance.stay_invoices'),
        'finance-ledger': ('hotel.finance', 'hotel.finance.payments'),
        'reports': ('hotel.analytics', 'hotel.analytics.bookings'),
        'competitive-rates': ('hotel.rate_benchmarking', 'hotel.rate_benchmarking.competitive_rates'),
    }.get(resource)
    if resource == 'hotel-settings':
        if path.startswith('hotel-settings/amenities'):
            allocation = ('hotel.properties', 'hotel.properties.room_amenities' if request.query_params.get('kind') == 'room' else 'hotel.properties.hotel_amenities')
        elif path.startswith('hotel-settings/room-types'):
            allocation = ('hotel.properties', 'hotel.properties.room_types')
        else:
            allocation = ('hotel.properties', 'hotel.properties.rooms')
    if allocation:
        try:
            business_allocations.require_module(db, session.tenant_id, allocation[0])
            business_allocations.require_feature(db, session.tenant_id, allocation[1])
        except PermissionError as exc:
            raise HTTPException(403, str(exc)) from exc
    if resource == 'property-listings' and request.method in {'GET','HEAD'}:
        if any(p.startswith('hotel.') and p.endswith('.read') for p in (session.permissions or [])):
            return session
    if path.strip('/') in {'hotel-settings/floors', 'hotel-settings/room-types'} and request.method in {'GET','HEAD'} and any(p in (session.permissions or []) for p in ('hotel.rooms.read', 'hotel.reservations.read')):
        return session
    if resource == 'booking-sources' and request.method in {'GET', 'HEAD'} and 'hotel.reservations.read' in (session.permissions or []):
        return session
    if resource == 'room-types' and request.method in {'GET','HEAD'} and 'hotel.rooms.read' in (session.permissions or []):
        return session
    if resource == 'business-features':
        if request.method not in {'GET','HEAD'}:
            from app.services.kalp_hotel.business_features import require_manager
            require_manager(session)
        return session
    if resource != 'workspace':
        permission = RESOURCE_GRANTS.get(resource, 'hotel.properties') + ('.read' if request.method in {'GET','HEAD'} else '.manage')
        if permission not in (session.permissions or []):
            raise HTTPException(403, 'You do not have permission for this hotel action.')
    if resource in {'bookings', 'reservation-groups'} and request.method not in {'GET', 'HEAD', 'OPTIONS'}:
        from app.core.hotel_booking_access import can_create_backdated_bookings
        if not can_create_backdated_bookings(session):
            raise HTTPException(403, 'Reservation operations require an authorized Hotel operator.')
    return session
