"""Registered business and explicit feature boundaries for Travel authoring."""
from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session
from app.core.security import get_current_session, SessionContext
from app.db.session import get_db_session
from app.db.models import TenantModel
from app.db import mongo
from app.core.config import get_settings

def read_travel_controls(tenant_id, tenant_slug, database_name):
    from app.services.capability_policy import read_business_controls
    modules, features, _ = read_business_controls(tenant_id, tenant_slug, database_name)
    return modules, features


def require_travel_business(request: Request, session: SessionContext = Depends(get_current_session), db: Session = Depends(get_db_session)):
    if not session.user_id or session.role in {"customer", "guest"}:
        raise HTTPException(401, "Staff sign-in is required.")
    tenant = db.get(TenantModel, session.tenant_id) if session.tenant_id else None
    if not tenant or not tenant.mongo_db_name or tenant.mongo_db_name != session.tenant_db_name:
        raise HTTPException(403, "Select a registered Travel business.")
    from app.services.capabilities import enabled_verticals
    if 'travel' not in enabled_verticals(tenant.vertical_packs):
        raise HTTPException(403, "Travel is not enabled for this business.")
    # Read current persisted governance, without cached default substitution.
    modules,features = read_travel_controls(tenant.id,tenant.slug,tenant.mongo_db_name)
    if isinstance(modules, list) and 'travel' not in modules:
        raise HTTPException(403, "Travel module is disabled in this business Blueprint.")
    path = request.url.path
    resource = path.split('/catalog/')[-1].split('/')[0] if '/catalog/' in path else path.split('/kalp-travel/api/')[-1].split('/')[0] if '/kalp-travel/api/' in path else path.split('/travel/')[-1].split('/')[0]
    key = {'analytics': 'travel-bookings', 'booking-history': 'travel-bookings', 'roster-import': 'travel-bookings', 'finance-ledger': 'travel-invoices', 'credit-notes': 'travel-invoices', 'finance-review': 'travel-invoices', 'customers': 'travel-customers', 'bookings': 'travel-bookings', 'invoices': 'travel-invoices', 'invoice-settings': 'travel-invoice-settings', 'locations': 'travel-locations', 'day-types': 'travel-locations', 'hotels': 'travel-hotels', 'activities': 'travel-activities', 'transfers': 'travel-transfers', 'transport': 'travel-transfers', 'packages': 'travel-packages', 'tickets': 'travel-packages', 'settings': 'travel-packages', 'departures': 'travel-departures', 'leads': 'travel-leads'}.get(resource)
    if key and isinstance(features, list) and key not in features:
        raise HTTPException(403, "This Travel feature is disabled in the business Blueprint.")
    from app.services import business_allocations
    allocation = {
        'packages': ('travel.packages', 'travel.packages.packages'),
        'departures': ('travel.packages', 'travel.packages.departures'),
        'locations': ('travel.packages', 'travel.packages.locations'),
        'day-types': ('travel.packages', 'travel.packages.day_types'),
        'hotels': ('travel.packages', 'travel.packages.hotel_accommodations'),
        'tickets': ('travel.packages', 'travel.packages.packages'),
        'settings': ('travel.packages', 'travel.packages.packages'),
        'transfers': ('travel.transfers', 'travel.transfers.catalog'),
        'transport': ('travel.transfers', 'travel.transfers.catalog'),
        'leads': ('travel.bookings', 'travel.bookings.enquiries'),
        'customers': ('travel.bookings', 'travel.bookings.customers'),
        'bookings': ('travel.bookings', 'travel.bookings.bookings'),
        'invoices': ('travel.finance', 'travel.finance.invoices'),
        'invoice-settings': ('travel.finance', 'travel.finance.invoice_settings'),
        'finance-ledger': ('travel.finance', 'travel.finance.invoices'),
        'finance-review': ('travel.finance', 'travel.finance.invoices'),
        'credit-notes': ('travel.finance', 'travel.finance.invoices'),
        'analytics': ('travel.analytics', 'travel.analytics.bookings'),
    }.get(resource)
    if '/supplier-stays' in path or '/hotel-allocation-' in path:
        allocation = ('travel.hotel_allocations', 'travel.hotel_allocations.supplier_stays' if '/supplier-stays' in path else 'travel.hotel_allocations.reservations')
    if allocation:
        try:
            business_allocations.require_module(db, session.tenant_id, allocation[0])
            business_allocations.require_feature(db, session.tenant_id, allocation[1])
        except PermissionError as exc:
            raise HTTPException(403, str(exc)) from exc
    return session

def guard_legacy_listing_writes(request: Request, session: SessionContext = Depends(get_current_session), db: Session = Depends(get_db_session)):
    if request.method not in {'GET','HEAD'}:
        require_travel_business(request,session,db)
        if 'travel.packages.manage' not in (session.permissions or []):
            raise HTTPException(403,'Travel listing management permission is required.')
