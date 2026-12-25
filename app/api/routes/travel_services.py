"""REST routes for Travel agency Hotels, Room Types, Transport, Tickets, Activities & Settings."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.core.authz import require_permission
from app.core.security import SessionContext
from app.core.travel_access import require_travel_business
from app.schemas.travel_services import (
    HotelRoomTypeInput,
    HotelRoomTypeUpdate,
    TravelActivityCreate,
    TravelActivityUpdate,
    TravelHotelCreate,
    TravelHotelUpdate,
    TravelSettingsUpdate,
    TravelTicketCreate,
    TravelTicketUpdate,
    TravelTransportCreate,
    TravelTransportUpdate,
)
from app.services.errors import ConflictError, NotFoundError
from app.services.travel_services import (
    add_hotel_room_type,
    create_activity,
    create_hotel,
    create_ticket,
    create_transport,
    delete_activity,
    delete_hotel,
    delete_hotel_room_type,
    delete_ticket,
    delete_transport,
    get_hotel,
    get_settings_record,
    list_activities,
    list_hotels,
    list_tickets,
    list_transport,
    update_activity,
    update_hotel,
    update_hotel_room_type,
    update_ticket,
    update_transport,
    upsert_settings_record,
)

router = APIRouter(dependencies=[Depends(require_travel_business)])


def _handle(exc: Exception) -> None:
    if isinstance(exc, NotFoundError):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    if isinstance(exc, ConflictError):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    raise exc


# ---------------- Hotels + Room Types ----------------

@router.get("/hotels")
async def travel_hotels_list(
    q: str | None = None,
    city: str | None = None,
    location_id: str | None = None,
    star_rating: str | None = None,
    meal_plan: str | None = None,
    enabled: bool | None = None,
    sort: str | None = None,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=100),
    session: SessionContext = Depends(require_permission("travel.packages.read")),
):
    try:
        return await list_hotels(
            session.tenant_db_name,
            q=q,
            city=city,
            location_id=location_id,
            star_rating=star_rating,
            meal_plan=meal_plan,
            enabled=enabled,
            sort=sort,
            page=page,
            page_size=page_size,
        )
    except Exception as exc:
        _handle(exc)


@router.get("/hotels/{hotel_id}")
async def travel_hotels_get(
    hotel_id: str,
    session: SessionContext = Depends(require_permission("travel.packages.read")),
):
    try:
        return await get_hotel(session.tenant_db_name, hotel_id)
    except Exception as exc:
        _handle(exc)


@router.post("/hotels", status_code=status.HTTP_201_CREATED)
async def travel_hotels_create(
    payload: TravelHotelCreate,
    session: SessionContext = Depends(require_permission("travel.packages.manage")),
):
    try:
        return await create_hotel(session.tenant_db_name, payload.model_dump())
    except Exception as exc:
        _handle(exc)


@router.put("/hotels/{hotel_id}")
@router.patch("/hotels/{hotel_id}")
async def travel_hotels_update(
    hotel_id: str,
    payload: TravelHotelUpdate,
    session: SessionContext = Depends(require_permission("travel.packages.manage")),
):
    try:
        return await update_hotel(session.tenant_db_name, hotel_id, payload.model_dump(exclude_unset=True))
    except Exception as exc:
        _handle(exc)


@router.delete("/hotels/{hotel_id}")
async def travel_hotels_delete(
    hotel_id: str,
    session: SessionContext = Depends(require_permission("travel.packages.manage")),
):
    try:
        return await delete_hotel(session.tenant_db_name, hotel_id)
    except Exception as exc:
        _handle(exc)


@router.post("/hotels/{hotel_id}/room-types", status_code=status.HTTP_201_CREATED)
async def travel_hotel_room_type_add(
    hotel_id: str,
    payload: HotelRoomTypeInput,
    session: SessionContext = Depends(require_permission("travel.packages.manage")),
):
    try:
        return await add_hotel_room_type(session.tenant_db_name, hotel_id, payload.model_dump())
    except Exception as exc:
        _handle(exc)


@router.put("/hotels/{hotel_id}/room-types/{room_type_id}")
@router.patch("/hotels/{hotel_id}/room-types/{room_type_id}")
async def travel_hotel_room_type_update(
    hotel_id: str,
    room_type_id: str,
    payload: HotelRoomTypeUpdate,
    session: SessionContext = Depends(require_permission("travel.packages.manage")),
):
    try:
        return await update_hotel_room_type(
            session.tenant_db_name,
            hotel_id,
            room_type_id,
            payload.model_dump(exclude_unset=True),
        )
    except Exception as exc:
        _handle(exc)


@router.delete("/hotels/{hotel_id}/room-types/{room_type_id}")
async def travel_hotel_room_type_delete(
    hotel_id: str,
    room_type_id: str,
    session: SessionContext = Depends(require_permission("travel.packages.manage")),
):
    try:
        return await delete_hotel_room_type(session.tenant_db_name, hotel_id, room_type_id)
    except Exception as exc:
        _handle(exc)


# ---------------- Transport ----------------

@router.get("/transport")
async def travel_transport_list(
    q: str | None = None,
    service_mode: str | None = None,
    pricing_unit: str | None = None,
    location_id: str | None = None,
    enabled: bool | None = None,
    sort: str | None = None,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=100),
    session: SessionContext = Depends(require_permission("travel.packages.read")),
):
    try:
        return await list_transport(
            session.tenant_db_name,
            q=q,
            service_mode=service_mode,
            pricing_unit=pricing_unit,
            location_id=location_id,
            enabled=enabled,
            sort=sort,
            page=page,
            page_size=page_size,
        )
    except Exception as exc:
        _handle(exc)


@router.post("/transport", status_code=status.HTTP_201_CREATED)
async def travel_transport_create(
    payload: TravelTransportCreate,
    session: SessionContext = Depends(require_permission("travel.packages.manage")),
):
    try:
        return await create_transport(session.tenant_db_name, payload.model_dump())
    except Exception as exc:
        _handle(exc)


@router.put("/transport/{transport_id}")
@router.patch("/transport/{transport_id}")
async def travel_transport_update(
    transport_id: str,
    payload: TravelTransportUpdate,
    session: SessionContext = Depends(require_permission("travel.packages.manage")),
):
    try:
        return await update_transport(session.tenant_db_name, transport_id, payload.model_dump(exclude_unset=True))
    except Exception as exc:
        _handle(exc)


@router.delete("/transport/{transport_id}")
async def travel_transport_delete(
    transport_id: str,
    session: SessionContext = Depends(require_permission("travel.packages.manage")),
):
    try:
        return await delete_transport(session.tenant_db_name, transport_id)
    except Exception as exc:
        _handle(exc)


# ---------------- Tickets ----------------

@router.get("/tickets")
async def travel_tickets_list(
    q: str | None = None,
    ticket_type: str | None = None,
    ticket_status: str | None = Query(default=None, alias="status"),
    origin: str | None = None,
    destination: str | None = None,
    refundable: bool | None = None,
    enabled: bool | None = None,
    sort: str | None = None,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=100),
    session: SessionContext = Depends(require_permission("travel.packages.read")),
):
    try:
        return await list_tickets(
            session.tenant_db_name,
            q=q,
            ticket_type=ticket_type,
            status=ticket_status,
            origin=origin,
            destination=destination,
            refundable=refundable,
            enabled=enabled,
            sort=sort,
            page=page,
            page_size=page_size,
        )
    except Exception as exc:
        _handle(exc)


@router.post("/tickets", status_code=status.HTTP_201_CREATED)
async def travel_tickets_create(
    payload: TravelTicketCreate,
    session: SessionContext = Depends(require_permission("travel.packages.manage")),
):
    try:
        return await create_ticket(session.tenant_db_name, payload.model_dump())
    except Exception as exc:
        _handle(exc)


@router.put("/tickets/{ticket_id}")
@router.patch("/tickets/{ticket_id}")
async def travel_tickets_update(
    ticket_id: str,
    payload: TravelTicketUpdate,
    session: SessionContext = Depends(require_permission("travel.packages.manage")),
):
    try:
        return await update_ticket(session.tenant_db_name, ticket_id, payload.model_dump(exclude_unset=True))
    except Exception as exc:
        _handle(exc)


@router.delete("/tickets/{ticket_id}")
async def travel_tickets_delete(
    ticket_id: str,
    session: SessionContext = Depends(require_permission("travel.packages.manage")),
):
    try:
        return await delete_ticket(session.tenant_db_name, ticket_id)
    except Exception as exc:
        _handle(exc)


# ---------------- Activities ----------------

@router.get("/activities")
async def travel_activities_list(
    q: str | None = None,
    location_id: str | None = None,
    kind: str | None = None,
    enabled: bool | None = None,
    sort: str | None = None,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=100),
    session: SessionContext = Depends(require_permission("travel.packages.read")),
):
    try:
        return await list_activities(
            session.tenant_db_name,
            q=q,
            location_id=location_id,
            kind=kind,
            enabled=enabled,
            sort=sort,
            page=page,
            page_size=page_size,
        )
    except Exception as exc:
        _handle(exc)


@router.post("/activities", status_code=status.HTTP_201_CREATED)
async def travel_activities_create(
    payload: TravelActivityCreate,
    session: SessionContext = Depends(require_permission("travel.packages.manage")),
):
    try:
        return await create_activity(session.tenant_db_name, payload.model_dump())
    except Exception as exc:
        _handle(exc)


@router.put("/activities/{activity_id}")
@router.patch("/activities/{activity_id}")
async def travel_activities_update(
    activity_id: str,
    payload: TravelActivityUpdate,
    session: SessionContext = Depends(require_permission("travel.packages.manage")),
):
    try:
        return await update_activity(session.tenant_db_name, activity_id, payload.model_dump(exclude_unset=True))
    except Exception as exc:
        _handle(exc)


@router.delete("/activities/{activity_id}")
async def travel_activities_delete(
    activity_id: str,
    session: SessionContext = Depends(require_permission("travel.packages.manage")),
):
    try:
        return await delete_activity(session.tenant_db_name, activity_id)
    except Exception as exc:
        _handle(exc)


# ---------------- Travel Settings ----------------

@router.get("/settings")
async def travel_settings_get(
    session: SessionContext = Depends(require_permission("travel.packages.read")),
):
    try:
        return await get_settings_record(session.tenant_db_name)
    except Exception as exc:
        _handle(exc)


@router.put("/settings")
@router.patch("/settings")
async def travel_settings_put(
    payload: TravelSettingsUpdate,
    session: SessionContext = Depends(require_permission("travel.packages.manage")),
):
    try:
        return await upsert_settings_record(session.tenant_db_name, payload.model_dump(exclude_unset=True))
    except Exception as exc:
        _handle(exc)
