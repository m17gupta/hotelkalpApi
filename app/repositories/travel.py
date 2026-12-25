from datetime import datetime, UTC
from bson import ObjectId
from typing import Any

from app.core.config import get_settings
from app.db import mongo

def get_runtime_motor_database(settings, *, database_name):
    return mongo.get_runtime_motor_database(settings, database_name=database_name)
from app.services.errors import ConflictError
from app.models.travel import (
    TravelPackage,
    TravelItineraryDay,
    TravelDeparture,
    TravelLead,
    TRAVEL_MODELS
)

def _map_id(doc: dict | None) -> dict | None:
    if doc is None:
        return None
    # Support both _id as ObjectId and _id as string
    doc["id"] = str(doc.pop("_id"))
    return doc

def _map_ids(docs: list[dict]) -> list[dict]:
    return [_map_id(doc) for doc in docs]


def _id_candidates(document_id: str) -> list[object]:
    candidates: list[object] = [document_id]
    try:
        from bson import ObjectId

        candidates.insert(0, ObjectId(document_id))
    except Exception:
        pass
    return candidates


async def _find_one_by_id(db_name: str, collection_name: str, document_id: str) -> dict[str, Any] | None:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    collection = db[collection_name]
    for candidate in _id_candidates(document_id):
        doc = await collection.find_one({"_id": candidate})
        if doc is not None:
            return _map_id(doc)
    return None


async def _update_by_id(
    db_name: str,
    collection_name: str,
    *,
    document_id: str,
    data: dict[str, Any],
) -> dict[str, Any] | None:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    collection = db[collection_name]
    update_data = dict(data)
    update_data["updatedAt"] = datetime.now(tz=UTC)
    for candidate in _id_candidates(document_id):
        result = await collection.update_one({"_id": candidate}, {"$set": update_data})
        if result.matched_count:
            return await _find_one_by_id(db_name, collection_name, document_id)
    return None


async def list_packages(db_name: str) -> list[TravelPackage]:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    cursor = db["travel_packages"].find().sort("createdAt", -1)
    packages = await cursor.to_list(length=1000)
    return [TravelPackage(**_map_id(doc)) for doc in packages]

async def get_package(db_name: str, *, package_id: str) -> TravelPackage | None:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    from bson import ObjectId
    try:
        oid = ObjectId(package_id)
        doc = await db["travel_packages"].find_one({"_id": oid})
    except Exception:
        doc = await db["travel_packages"].find_one({"_id": package_id})
    return TravelPackage(**_map_id(doc)) if doc else None

async def find_package_by_code(db_name: str, *, code: str) -> TravelPackage | None:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    doc = await db["travel_packages"].find_one({"code": code})
    return TravelPackage(**_map_id(doc)) if doc else None

async def find_package_by_slug(db_name: str, *, slug: str) -> TravelPackage | None:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    doc = await db["travel_packages"].find_one({"slug": slug})
    return TravelPackage(**_map_id(doc)) if doc else None

async def create_package(
    db_name: str,
    *,
    code: str,
    slug: str,
    title: str,
    summary: str | None,
    origin_city: str,
    destination_city: str,
    destination_country: str,
    duration_days: int,
    base_price_minor: int,
    currency: str,
    status: str,
    itinerary_days: list[dict] | None = None, source_details: dict | None = None, extra: dict[str, Any] | None = None) -> TravelPackage:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    pkg_id = ObjectId()
    doc = {
        "_id": pkg_id,
        "code": code,
        "slug": slug,
        "title": title,
        "summary": summary,
        "origin_city": origin_city,
        "destination_city": destination_city,
        "destination_country": destination_country,
        "duration_days": duration_days,
        "base_price_minor": base_price_minor,
        "currency": currency,
        "status": status,
        "itinerary_days": itinerary_days,
        "source_details": source_details,
        **(extra or {}),
        "createdAt": datetime.now(tz=UTC),
        "updatedAt": datetime.now(tz=UTC)
    }
    await db["travel_packages"].insert_one(doc)
    return TravelPackage(**_map_id(doc))

async def list_itinerary_days(
    db_name: str,
    *,
    package_ids: list[str]) -> list[TravelItineraryDay]:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    cursor = db["travel_itinerary_days"].find({"package_id": {"$in": package_ids}}).sort("day_number", 1)
    days = await cursor.to_list(length=1000)
    return [TravelItineraryDay(**_map_id(doc)) for doc in days]

async def create_itinerary_day(
    db_name: str,
    *,
    package_id: str,
    day_number: int,
    title: str,
    summary: str,
    hotel_ref_id: str | None,
    activity_ref_ids: list[str],
    transfer_ref_ids: list[str]) -> TravelItineraryDay:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    day_id = ObjectId()
    doc = {
        "_id": day_id,
        "package_id": package_id,
        "day_number": day_number,
        "title": title,
        "summary": summary,
        "hotel_ref_id": hotel_ref_id,
        "activity_ref_ids": activity_ref_ids,
        "transfer_ref_ids": transfer_ref_ids,
        "createdAt": datetime.now(tz=UTC),
        "updatedAt": datetime.now(tz=UTC)
    }
    await db["travel_itinerary_days"].insert_one(doc)
    return TravelItineraryDay(**_map_id(doc))

async def list_departures(
    db_name: str,
    *,
    package_id: str | None = None,
    status: str | None = None) -> list[TravelDeparture]:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    filter_query = {}
    if package_id:
        filter_query["package_id"] = package_id
    if status:
        filter_query["status"] = status
    cursor = db["travel_departures"].find(filter_query).sort("departure_date", 1)
    departures = await cursor.to_list(length=1000)
    return [TravelDeparture(**_map_id(doc)) for doc in departures]

async def get_departure(db_name: str, *, departure_id: str) -> TravelDeparture | None:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    from bson import ObjectId
    try:
        oid = ObjectId(departure_id)
        doc = await db["travel_departures"].find_one({"_id": oid})
    except Exception:
        doc = await db["travel_departures"].find_one({"_id": departure_id})
    return TravelDeparture(**_map_id(doc)) if doc else None

async def create_departure(
    db_name: str,
    *,
    package_id: str,
    departure_date: datetime,
    return_date: datetime,
    seats_total: int,
    seats_available: int,
    price_override_minor: int | None,
    status: str) -> TravelDeparture:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    dep_id = ObjectId()
    doc = {
        "_id": dep_id,
        "package_id": package_id,
        "departure_date": departure_date.isoformat() if hasattr(departure_date, "isoformat") else departure_date,
        "return_date": return_date.isoformat() if hasattr(return_date, "isoformat") else return_date,
        "seats_total": seats_total,
        "seats_available": seats_available,
        "price_override_minor": price_override_minor,
        "status": status,
        "createdAt": datetime.now(tz=UTC),
        "updatedAt": datetime.now(tz=UTC)
    }
    await db["travel_departures"].insert_one(doc)
    return TravelDeparture(**_map_id(doc))


async def update_departure(db_name: str, *, departure_id: str, data: dict[str, Any]) -> TravelDeparture | None:
    doc = await _update_by_id(db_name, "travel_departures", document_id=departure_id, data=data)
    return TravelDeparture(**doc) if doc else None

async def list_leads(
    db_name: str,
    *,
    status: str | None = None,
    interested_package_id: str | None = None) -> list[TravelLead]:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    filter_query = {}
    if status:
        filter_query["status"] = status
    if interested_package_id:
        filter_query["interested_package_id"] = interested_package_id
    cursor = db["travel_leads"].find(filter_query).sort("createdAt", -1)
    leads = await cursor.to_list(length=1000)
    return [TravelLead(**_map_id(doc)) for doc in leads]

async def get_lead(db_name: str, *, lead_id: str) -> TravelLead | None:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    from bson import ObjectId
    try:
        oid = ObjectId(lead_id)
        doc = await db["travel_leads"].find_one({"_id": oid})
    except Exception:
        doc = await db["travel_leads"].find_one({"_id": lead_id})
    return TravelLead(**_map_id(doc)) if doc else None

async def create_lead(
    db_name: str,
    *,
    source: str,
    interested_package_id: str | None,
    departure_id: str | None,
    customer_id: str | None,
    contact_name: str,
    contact_phone: str,
    travelers_count: int,
    desired_departure_date: datetime | None,
    budget_minor: int | None,
    currency: str,
    status: str,
    notes: str | None) -> TravelLead:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    lead_id = ObjectId()
    doc = {
        "_id": lead_id,
        "source": source,
        "interested_package_id": interested_package_id,
        "departure_id": departure_id,
        "customer_id": customer_id,
        "contact_name": contact_name,
        "contact_phone": contact_phone,
        "travelers_count": travelers_count,
        "desired_departure_date": desired_departure_date.isoformat() if hasattr(desired_departure_date, "isoformat") else desired_departure_date,
        "budget_minor": budget_minor,
        "currency": currency,
        "status": status,
        "notes": notes,
        "createdAt": datetime.now(tz=UTC),
        "updatedAt": datetime.now(tz=UTC)
    }
    await db["travel_leads"].insert_one(doc)
    return TravelLead(**_map_id(doc))


async def update_package(db_name: str, *, package_id: str, data: dict[str, Any]) -> TravelPackage | None:
    doc = await _update_by_id(db_name, "travel_packages", document_id=package_id, data=data)
    return TravelPackage(**doc) if doc else None


async def delete_package(db_name: str, *, package_id: str) -> bool:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    from bson import ObjectId
    for candidate in _id_candidates(package_id):
        result = await db["travel_packages"].delete_one({"_id": candidate})
        if result.deleted_count:
            await db["travel_itinerary_days"].delete_many({"package_id": str(candidate)})
            return True
    return False


async def delete_departure(db_name: str, *, departure_id: str) -> bool:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    for candidate in _id_candidates(departure_id):
        result = await db["travel_departures"].delete_one({"_id": candidate})
        if result.deleted_count:
            return True
    return False


async def delete_lead(db_name: str, *, lead_id: str) -> bool:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    for candidate in _id_candidates(lead_id):
        result = await db["travel_leads"].delete_one({"_id": candidate})
        if result.deleted_count:
            return True
    return False


async def update_lead(db_name: str, *, lead_id: str, data: dict[str, Any]) -> TravelLead | None:
    doc = await _update_by_id(db_name, "travel_leads", document_id=lead_id, data=data)
    return TravelLead(**doc) if doc else None


async def validate_itinerary_references(db_name, days, prior_days=None):
    for day in days:
        location_id = day.get('location_id')
        if location_id:
            location = await _find_one_by_id(db_name, 'travel_locations', location_id)
            if not location or not location.get('enabled', True):
                raise ConflictError('Choose an active itinerary location in this business.')
        prior = next((item for item in prior_days or [] if (item.get('id') and item.get('id') == day.get('id')) or (not item.get('id') and item.get('day_number') == day.get('day_number'))), {})
        previous_ids = set(prior.get('activity_ref_ids', [])) | {item['activityRef'] for item in prior.get('activities', []) if item.get('activityRef')}
        activity_ids = set(day.get('activity_ref_ids', [])) | {item['activityRef'] for item in day.get('activities', []) if item.get('activityRef')}
        for identity in activity_ids:
            activity = await _find_one_by_id(db_name, 'activities', str(identity))
            legacy_unchanged = identity in previous_ids and not location_id and not prior.get('location_id')
            if not legacy_unchanged and (not location_id or not activity or activity.get('location_id') != location_id):
                raise ConflictError('Choose a day location and attach only activities mapped to that location. Existing selections must be resolved explicitly.')
        references = [('hotels', [day['hotel_ref_id']] if day.get('hotel_ref_id') else []), ('activities', day.get('activity_ref_ids', [])), ('transfers', day.get('transfer_ref_ids', [])), ('travel_tickets', day.get('ticket_ref_ids', []))]
        references.extend([
            ('hotels', [entry['hotelRef'] for entry in day.get('hotel_stays', []) if entry.get('hotelRef')]),
            ('activities', [entry['activityRef'] for entry in day.get('activities', []) if entry.get('activityRef')]),
            ('transfers', [entry['transferId'] for entry in day.get('transfers', []) if entry.get('transferId')]),
            ('travel_tickets', [entry['ticketId'] for entry in day.get('tickets', []) if entry.get('ticketId')]),
        ])
        for resource, ids in references:
            for identity in ids:
                row = await _find_one_by_id(db_name, resource, str(identity))
                if row is None or row.get('enabled',row.get('isEnabled',True)) is False:
                    raise ConflictError(f'Itinerary {resource} reference is missing, disabled or outside this business.')
