from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.core.authz import require_permission
from app.core.security import SessionContext
from app.db.session import get_db_session
from app.schemas.requests import (
    CreateTravelDepartureRequest,
    CreateTravelLeadRequest,
    CreateTravelPackageRequest,
    TravelDepartureStatusRequest,
    TravelLeadStatusRequest,
)
from app.services.errors import ConflictError, NotFoundError
from app.services.travel import (
    create_departure,
    create_lead,
    create_package,
    delete_departure,
    delete_lead,
    delete_package,
    get_overview,
    list_departures,
    list_leads,
    list_packages,
    update_departure,
    update_departure_status,
    update_lead,
    update_lead_status,
    update_package,
)

from app.core.travel_access import require_travel_business
from app.api.routes.travel_catalog import router as catalog_router
from app.api.routes.travel_services import router as travel_services_router
from app.api.routes.travel_locations import router as locations_router
from app.api.routes.travel_lifecycle import router as lifecycle_router
from app.api.routes.travel_analytics import router as analytics_router

router = APIRouter(dependencies=[Depends(require_travel_business)])
router.include_router(catalog_router)
router.include_router(travel_services_router)
router.include_router(locations_router)
router.include_router(lifecycle_router)
router.include_router(analytics_router)


def _raise_http_error(exc: Exception) -> None:
    if isinstance(exc, NotFoundError):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    if isinstance(exc, ConflictError):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    raise exc


@router.get("/overview")
async def travel_overview(
    session: SessionContext = Depends(require_permission("travel.packages.read")),
    db: Session = Depends(get_db_session),
):
    try:
        return await get_overview(db, tenant_slug=session.tenant_id, db_name=session.tenant_db_name)
    except Exception as exc:
        _raise_http_error(exc)


@router.get("/packages")
async def travel_packages(
    q: str | None = None,
    package_status: str | None = None,
    destination: str | None = None,
    category: str | None = None,
    min_days: int | None = None,
    max_days: int | None = None,
    min_price: int | None = None,
    max_price: int | None = None,
    featured: bool | None = None,
    sort: str | None = None,
    session: SessionContext = Depends(require_permission("travel.packages.read")),
    db: Session = Depends(get_db_session),
):
    try:
        items = await list_packages(
            db,
            tenant_slug=session.tenant_id,
            db_name=session.tenant_db_name,
            q=q,
            status=package_status,
            destination=destination,
            category=category,
            min_days=min_days,
            max_days=max_days,
            min_price=min_price,
            max_price=max_price,
            featured=featured,
            sort=sort,
        )
        return {"tenant_id": session.tenant_id, "packages": items, "total": len(items)}
    except Exception as exc:
        _raise_http_error(exc)


@router.get('/packages/{package_id}/website-preview')
async def travel_package_website_preview(package_id: str,
    session: SessionContext = Depends(require_permission('travel.packages.read')),
    db: Session = Depends(get_db_session)):
    from app.repositories.travel import _find_one_by_id
    from app.services.travel_website_projection import project
    packages = await list_packages(db, tenant_slug=session.tenant_id, db_name=session.tenant_db_name)
    package = next((row for row in packages if row['id'] == package_id), None)
    if not package or package.get('status') == 'archived':
        raise HTTPException(404, 'Active or draft package not found in this business.')
    hotel_ids = {day.get('hotel_ref_id') for day in package.get('itinerary_days', []) if day.get('hotel_ref_id')}
    hotels = {}
    for hotel_id in hotel_ids:
        row = await _find_one_by_id(session.tenant_db_name, 'hotels', hotel_id)
        if not row or not row.get('enabled', True):
            raise HTTPException(409, 'An itinerary hotel is unavailable. Review the itinerary before publishing.')
        hotels[hotel_id] = row
    return project(package, hotels)


@router.post("/packages", status_code=status.HTTP_201_CREATED)
async def travel_packages_create(
    payload: CreateTravelPackageRequest,
    session: SessionContext = Depends(require_permission("travel.packages.manage")),
    db: Session = Depends(get_db_session),
):
    try:
        return await create_package(
            db,
            tenant_slug=session.tenant_id, db_name=session.tenant_db_name,
            actor_user_id=session.user_id,
            code=payload.code,
            slug=payload.slug,
            title=payload.title,
            summary=payload.summary,
            origin_city=payload.origin_city,
            destination_city=payload.destination_city,
            destination_country=payload.destination_country,
            duration_days=payload.duration_days,
            base_price_minor=payload.base_price_minor,
            currency=payload.currency,
            status=payload.status,
            itinerary_days=[item.model_dump() for item in payload.itinerary_days],
            source_details=payload.source_details,
            extra={
                "category": payload.category,
                "markup_percent": payload.markup_percent,
                "pricing_breakdown": payload.pricing_breakdown,
                "tiered_options": payload.tiered_options,
                "inclusions": payload.inclusions,
                "exclusions": payload.exclusions,
                "featured": payload.featured,
                "min_pax": payload.min_pax,
                "max_pax": payload.max_pax,
            },
        )
    except Exception as exc:
        _raise_http_error(exc)


@router.get("/departures")
async def travel_departures(
    package_id: str | None = None,
    departure_status: str | None = None,
    sort: str | None = None,
    session: SessionContext = Depends(require_permission("travel.packages.read")),
    db: Session = Depends(get_db_session),
):
    try:
        return {
            "tenant_id": session.tenant_id,
            "departures": await list_departures(
                db,
                tenant_slug=session.tenant_id, db_name=session.tenant_db_name,
                package_id=package_id,
                status=departure_status,
                sort=sort,
            ),
        }
    except Exception as exc:
        _raise_http_error(exc)


@router.post("/departures", status_code=status.HTTP_201_CREATED)
async def travel_departures_create(
    payload: CreateTravelDepartureRequest,
    session: SessionContext = Depends(require_permission("travel.packages.manage")),
    db: Session = Depends(get_db_session),
):
    try:
        return await create_departure(
            db,
            tenant_slug=session.tenant_id, db_name=session.tenant_db_name,
            actor_user_id=session.user_id,
            package_id=payload.package_id,
            departure_date=payload.departure_date,
            return_date=payload.return_date,
            seats_total=payload.seats_total,
            seats_available=payload.seats_available,
            price_override_minor=payload.price_override_minor,
            status=payload.status,
        )
    except Exception as exc:
        _raise_http_error(exc)


@router.patch("/departures/{departure_id}/status")
@router.post("/departures/{departure_id}/status")
async def travel_departures_update_status(
    departure_id: str,
    payload: TravelDepartureStatusRequest,
    session: SessionContext = Depends(require_permission("travel.packages.manage")),
    db: Session = Depends(get_db_session),
):
    try:
        return await update_departure_status(
            db,
            tenant_slug=session.tenant_id, db_name=session.tenant_db_name,
            actor_user_id=session.user_id,
            departure_id=departure_id,
            status=payload.status,
        )
    except Exception as exc:
        _raise_http_error(exc)


@router.get("/leads")
async def travel_leads(
    lead_status: str | None = None,
    interested_package_id: str | None = None,
    source: str | None = None,
    q: str | None = None,
    sort: str | None = None,
    session: SessionContext = Depends(require_permission("travel.leads.read")),
    db: Session = Depends(get_db_session),
):
    try:
        return {
            "tenant_id": session.tenant_id,
            "leads": await list_leads(
                db,
                tenant_slug=session.tenant_id, db_name=session.tenant_db_name,
                status=lead_status,
                interested_package_id=interested_package_id,
                source=source,
                q=q,
                sort=sort,
            ),
        }
    except Exception as exc:
        _raise_http_error(exc)


@router.post("/leads", status_code=status.HTTP_201_CREATED)
async def travel_leads_create(
    payload: CreateTravelLeadRequest,
    session: SessionContext = Depends(require_permission("travel.leads.manage")),
    db: Session = Depends(get_db_session),
):
    try:
        return await create_lead(
            db,
            tenant_slug=session.tenant_id, db_name=session.tenant_db_name,
            actor_user_id=session.user_id,
            source=payload.source,
            interested_package_id=payload.interested_package_id,
            departure_id=payload.departure_id,
            customer_id=payload.customer_id,
            contact_name=payload.contact_name,
            contact_phone=payload.contact_phone,
            travelers_count=payload.travelers_count,
            desired_departure_date=payload.desired_departure_date,
            budget_minor=payload.budget_minor,
            currency=payload.currency,
            status=payload.status,
            notes=payload.notes,
        )
    except Exception as exc:
        _raise_http_error(exc)


@router.patch("/leads/{lead_id}/status")
@router.post("/leads/{lead_id}/status")
async def travel_leads_update_status(
    lead_id: str,
    payload: TravelLeadStatusRequest,
    session: SessionContext = Depends(require_permission("travel.leads.manage")),
    db: Session = Depends(get_db_session),
):
    try:
        return await update_lead_status(
            db,
            tenant_slug=session.tenant_id, db_name=session.tenant_db_name,
            actor_user_id=session.user_id,
            lead_id=lead_id,
            status=payload.status,
        )
    except Exception as exc:
        _raise_http_error(exc)


@router.put("/packages/{package_id}")
async def travel_packages_update(
    package_id: str,
    payload: dict,
    session: SessionContext = Depends(require_permission("travel.packages.manage")),
    db: Session = Depends(get_db_session),
):
    try:
        return await update_package(
            db,
            tenant_slug=session.tenant_id, db_name=session.tenant_db_name,
            actor_user_id=session.user_id,
            package_id=package_id,
            data=payload,
        )
    except Exception as exc:
        _raise_http_error(exc)


@router.delete("/packages/{package_id}")
async def travel_packages_delete(
    package_id: str,
    session: SessionContext = Depends(require_permission("travel.packages.manage")),
    db: Session = Depends(get_db_session),
):
    try:
        return await delete_package(
            db,
            tenant_slug=session.tenant_id, db_name=session.tenant_db_name,
            package_id=package_id,
        )
    except Exception as exc:
        _raise_http_error(exc)


@router.put("/departures/{departure_id}")
async def travel_departures_update(
    departure_id: str,
    payload: dict,
    session: SessionContext = Depends(require_permission("travel.packages.manage")),
    db: Session = Depends(get_db_session),
):
    try:
        return await update_departure(
            db,
            tenant_slug=session.tenant_id, db_name=session.tenant_db_name,
            actor_user_id=session.user_id,
            departure_id=departure_id,
            data=payload,
        )
    except Exception as exc:
        _raise_http_error(exc)


@router.delete("/departures/{departure_id}")
async def travel_departures_delete(
    departure_id: str,
    session: SessionContext = Depends(require_permission("travel.packages.manage")),
    db: Session = Depends(get_db_session),
):
    try:
        return await delete_departure(
            db,
            tenant_slug=session.tenant_id, db_name=session.tenant_db_name,
            departure_id=departure_id,
        )
    except Exception as exc:
        _raise_http_error(exc)


@router.put("/leads/{lead_id}")
async def travel_leads_update(
    lead_id: str,
    payload: dict,
    session: SessionContext = Depends(require_permission("travel.leads.manage")),
    db: Session = Depends(get_db_session),
):
    try:
        return await update_lead(
            db,
            tenant_slug=session.tenant_id, db_name=session.tenant_db_name,
            actor_user_id=session.user_id,
            lead_id=lead_id,
            data=payload,
        )
    except Exception as exc:
        _raise_http_error(exc)


@router.delete("/leads/{lead_id}")
async def travel_leads_delete(
    lead_id: str,
    session: SessionContext = Depends(require_permission("travel.leads.manage")),
    db: Session = Depends(get_db_session),
):
    try:
        return await delete_lead(
            db,
            tenant_slug=session.tenant_id, db_name=session.tenant_db_name,
            lead_id=lead_id,
        )
    except Exception as exc:
        _raise_http_error(exc)


