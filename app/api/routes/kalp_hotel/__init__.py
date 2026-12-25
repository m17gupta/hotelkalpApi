from app.api.routes.kalp_hotel import enquiries, enquiry_form
from app.api.routes.kalp_hotel import website_draft
from fastapi import APIRouter, Depends
from app.api.routes.kalp_hotel import business_features
from app.core.hotel_access import require_hotel_business
from app.api.routes.kalp_hotel import mobile_editors
from app.api.routes.kalp_hotel import workspace, inventory_calendar, invoices, bootstrap, configuration, reservation_groups, properties, finance_ledger, reports, task_assignment, review_batch

from app.api.routes.kalp_hotel import (
    booking_sources,
    amenities,
    amenity_categories,
    availability,
    bookings,
    customers,
    gallery,
    health,
    hotel_settings,
    housekeeping,
    lost_found,
    maintenance,
    meal_plans,
    nearby_places,
    pages,
    pricing,
    pricing_rules,
    competitive_rates,
    room_types,
    rooms,
    staff,
    testimonials,
)

protected_router = APIRouter(dependencies=[Depends(require_hotel_business), Depends(business_features.guard)])
from app.api.routes.kalp_hotel.planning_calendar import router as planning_router
protected_router.include_router(planning_router)
protected_router.include_router(business_features.router)
protected_router.include_router(website_draft.router)
from app.api.routes.kalp_hotel.inventory_commands import router as inventory_commands_router
protected_router.include_router(inventory_commands_router)
from app.api.routes.kalp_hotel.coupons import router as coupons_router
protected_router.include_router(coupons_router)
from app.api.routes.kalp_hotel.estimates import router as estimates_router
protected_router.include_router(estimates_router)
protected_router.include_router(mobile_editors.router)
protected_router.include_router(reservation_groups.router)
protected_router.include_router(booking_sources.router)
protected_router.include_router(configuration.router)
protected_router.include_router(review_batch.router)
protected_router.include_router(bootstrap.router)
protected_router.include_router(workspace.router)
protected_router.include_router(invoices.router)
protected_router.include_router(finance_ledger.router)
protected_router.include_router(reports.router)
protected_router.include_router(task_assignment.router)
protected_router.include_router(hotel_settings.router)
protected_router.include_router(room_types.router)
protected_router.include_router(rooms.router)
protected_router.include_router(amenities.router)
protected_router.include_router(amenity_categories.router)
protected_router.include_router(enquiries.router)
protected_router.include_router(enquiry_form.router)
protected_router.include_router(bookings.router)
protected_router.include_router(customers.router)
protected_router.include_router(gallery.router)
protected_router.include_router(meal_plans.router)
protected_router.include_router(nearby_places.router)
protected_router.include_router(pages.router)
protected_router.include_router(pricing.router)
protected_router.include_router(pricing_rules.router)
protected_router.include_router(competitive_rates.router)
protected_router.include_router(inventory_calendar.router)
protected_router.include_router(availability.router)
protected_router.include_router(staff.router)
protected_router.include_router(testimonials.router)
protected_router.include_router(housekeeping.router)
protected_router.include_router(maintenance.router)
protected_router.include_router(lost_found.router)
router = APIRouter()
router.include_router(properties.router)
router.include_router(workspace.capabilities_router)
router.include_router(protected_router)
router.include_router(health.router)
