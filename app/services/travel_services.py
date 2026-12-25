"""Service layer for Travel agency-owned Hotels, Room Types, Transport, Tickets, Activities & Settings."""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from bson import ObjectId

from app.core.config import get_settings
from app.db.mongo import get_runtime_motor_database
from app.repositories.travel import _find_one_by_id, _id_candidates
from app.services.errors import ConflictError, NotFoundError


DEFAULT_SETTINGS: dict[str, Any] = {
    "default_currency": "INR",
    "default_markup_percent": 10.0,
    "default_meal_plan": "CP",
    "default_child_policy": "Children under 5 stay free without extra bed.",
    "default_cancellation_policy": "Free cancellation up to 15 days before departure.",
    "default_inclusions": ["Hotel accommodation", "Daily breakfast", "Local transfers"],
    "default_exclusions": ["Airfare unless listed in tickets", "Personal expenses", "Travel insurance"],
    "enabled_services": {
        "hotels": True,
        "transport": True,
        "tickets": True,
        "activities": True,
        "departures": True,
    },
    "custom_titles": {
        "packages": "Packages",
        "itinerary": "Itinerary Builder",
        "hotels": "Hotels & Stays",
        "transport": "Transport & Transfers",
        "tickets": "Tickets & Passes",
        "activities": "Activities",
    },
    "version": 1,
}


def _iso(val: Any) -> Any:
    return val.isoformat() if hasattr(val, "isoformat") else val


def _normalize_room_types(raw_list: list[dict[str, Any]] | None, currency: str) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for item in raw_list or []:
        row = dict(item)
        row["id"] = str(row.get("id") or f"rt-{uuid4().hex[:8]}")
        row.setdefault("currency", currency)
        row.setdefault("enabled", True)
        row.setdefault("bed_type", "King")
        row.setdefault("meal_plan", "CP")
        row.setdefault("max_adults", 2)
        row.setdefault("max_children", 1)
        row.setdefault("inventory_count", 1)
        row.setdefault("base_rate_minor", 0)
        row.setdefault("amenities", [])
        result.append(row)
    return result


def _hotel_storage_fields(data: dict[str, Any]) -> dict[str, Any]:
    out = dict(data)
    if "name" in out:
        out["hotelName"] = out["name"]
    if "city" in out:
        out["location"] = out["city"]
    if "star_rating" in out:
        out["starRating"] = out["star_rating"]
    if "room_types" in out and isinstance(out["room_types"], list):
        currency = str(out.get("currency") or "INR")
        normalized = _normalize_room_types(out["room_types"], currency)
        out["room_types"] = normalized
        out["roomTypes"] = [rt["name"] for rt in normalized if rt.get("name")]
        rates = [int(rt.get("base_rate_minor") or 0) for rt in normalized if rt.get("enabled", True)]
        if rates:
            out["price"] = round(min(rates) / 100, 2)
    return out


def _serialize_hotel(doc: dict[str, Any]) -> dict[str, Any]:
    room_types = doc.get("room_types")
    if room_types is None and isinstance(doc.get("roomTypes"), list):
        fallback_minor = int(round(float(doc.get("price") or 0) * 100))
        room_types = [
            {
                "id": f"rt-{idx}",
                "name": str(rt),
                "bed_type": "King",
                "max_adults": 2,
                "max_children": 1,
                "inventory_count": 1,
                "meal_plan": "CP",
                "base_rate_minor": fallback_minor,
                "currency": doc.get("currency") or "INR",
                "amenities": [],
                "enabled": True,
            }
            for idx, rt in enumerate(doc.get("roomTypes") or [], start=1)
        ]
    min_rate_minor = min((int(rt.get("base_rate_minor") or 0) for rt in (room_types or []) if rt.get("enabled", True)), default=int(round(float(doc.get("price") or 0) * 100)))
    return {
        "id": str(doc.get("_id") or doc.get("id")),
        "name": doc.get("name") or doc.get("hotelName") or "",
        "city": doc.get("city") or doc.get("location") or "",
        "country": doc.get("country") or "",
        "location_id": doc.get("location_id"),
        "address": doc.get("address") or "",
        "star_rating": str(doc.get("star_rating") or doc.get("starRating") or "4"),
        "property_category": doc.get("property_category") or "hotel",
        "check_in_time": doc.get("check_in_time") or "14:00",
        "check_out_time": doc.get("check_out_time") or "11:00",
        "amenities": list(doc.get("amenities") or []),
        "meal_plans_offered": list(doc.get("meal_plans_offered") or ["EP", "CP"]),
        "contact_phone": doc.get("contact_phone") or "",
        "contact_email": doc.get("contact_email") or "",
        "cancellation_policy": doc.get("cancellation_policy") or "",
        "description": doc.get("description") or "",
        "images": list(doc.get("images") or []),
        "currency": doc.get("currency") or "INR",
        "room_types": room_types or [],
        "roomTypes": [rt.get("name", "") for rt in (room_types or [])],
        "starting_rate_minor": min_rate_minor,
        "enabled": bool(doc.get("enabled", doc.get("isEnabled", True))),
        "created_at": _iso(doc.get("createdAt")),
        "updated_at": _iso(doc.get("updatedAt")),
    }


def _transport_storage_fields(data: dict[str, Any]) -> dict[str, Any]:
    out = dict(data)
    if "vehicle_category" in out or "service_mode" in out:
        out["vehicleType"] = out.get("vehicle_category") or out.get("service_mode") or ""
    if "pickup_location" in out:
        out["pickupLocation"] = out["pickup_location"]
    if "drop_location" in out:
        out["dropLocation"] = out["drop_location"]
    if "base_rate_minor" in out and out["base_rate_minor"] is not None:
        out["price"] = round(int(out["base_rate_minor"]) / 100, 2)
    return out


def _serialize_transport(doc: dict[str, Any]) -> dict[str, Any]:
    base_minor = doc.get("base_rate_minor")
    if base_minor is None and doc.get("price") is not None:
        base_minor = int(round(float(doc["price"]) * 100))
    return {
        "id": str(doc.get("_id") or doc.get("id")),
        "name": doc.get("name") or " ".join(filter(None, [doc.get("vehicleType") or doc.get("service_mode"), doc.get("pickupLocation") or doc.get("pickup_location")])),
        "service_mode": doc.get("service_mode") or "cab",
        "vehicle_category": doc.get("vehicle_category") or doc.get("vehicleType") or "",
        "pickup_location": doc.get("pickup_location") or doc.get("pickupLocation") or "",
        "drop_location": doc.get("drop_location") or doc.get("dropLocation") or "",
        "location_id": doc.get("location_id"),
        "seating_capacity": int(doc.get("seating_capacity") or 4),
        "luggage_capacity": int(doc.get("luggage_capacity") or 3),
        "ac": bool(doc.get("ac", True)),
        "driver_included": bool(doc.get("driver_included", True)),
        "pricing_unit": doc.get("pricing_unit") or "per_trip",
        "base_rate_minor": int(base_minor or 0),
        "extra_km_rate_minor": doc.get("extra_km_rate_minor"),
        "currency": doc.get("currency") or "INR",
        "vendor_name": doc.get("vendor_name") or "",
        "description": doc.get("description") or "",
        "images": list(doc.get("images") or []),
        "enabled": bool(doc.get("enabled", doc.get("isEnabled", True))),
        "created_at": _iso(doc.get("createdAt")),
        "updated_at": _iso(doc.get("updatedAt")),
    }


def _serialize_ticket(doc: dict[str, Any]) -> dict[str, Any]:
    fare = int(doc.get("fare_minor") or 0)
    markup = int(doc.get("markup_minor") or 0)
    selling = int(doc.get("selling_price_minor") if doc.get("selling_price_minor") is not None else fare + markup)
    return {
        "id": str(doc.get("_id") or doc.get("id")),
        "title": doc.get("title") or "",
        "ticket_type": doc.get("ticket_type") or "flight",
        "carrier": doc.get("carrier") or "",
        "route_code": doc.get("route_code") or "",
        "origin": doc.get("origin") or "",
        "destination": doc.get("destination") or "",
        "location_id": doc.get("location_id"),
        "departure_time": doc.get("departure_time") or "",
        "arrival_time": doc.get("arrival_time") or "",
        "travel_class": doc.get("travel_class") or "economy",
        "fare_minor": fare,
        "markup_minor": markup,
        "selling_price_minor": selling,
        "currency": doc.get("currency") or "INR",
        "seats_allotted": int(doc.get("seats_allotted") or 0),
        "seats_available": int(doc.get("seats_available") or 0),
        "refundable": bool(doc.get("refundable", True)),
        "pnr_reference": doc.get("pnr_reference") or "",
        "baggage_allowance": doc.get("baggage_allowance") or "",
        "notes": doc.get("notes") or "",
        "status": doc.get("status") or "active",
        "enabled": bool(doc.get("enabled", True)),
        "created_at": _iso(doc.get("createdAt")),
        "updated_at": _iso(doc.get("updatedAt")),
    }


def _activity_storage_fields(data: dict[str, Any]) -> dict[str, Any]:
    out = dict(data)
    if "name" in out:
        out["title"] = out["name"]
    if "kind" in out:
        out["activityType"] = out["kind"]
    if "enabled" in out:
        out["isEnabled"] = out["enabled"]
    if "price_minor" in out and out["price_minor"] is not None:
        out["price"] = round(int(out["price_minor"]) / 100, 2)
    return out


def _serialize_activity(doc: dict[str, Any]) -> dict[str, Any]:
    price_minor = doc.get("price_minor")
    if price_minor is None and doc.get("price") is not None:
        price_minor = int(round(float(doc["price"]) * 100))
    return {
        "id": str(doc.get("_id") or doc.get("id")),
        "name": doc.get("name") or doc.get("title") or "",
        "location": doc.get("location") or "",
        "location_id": doc.get("location_id"),
        "kind": doc.get("kind") or doc.get("activityType") or "sightseeing",
        "default_duration": doc.get("default_duration") or doc.get("defaultDuration") or "2 hours",
        "default_start_time": doc.get("default_start_time") or doc.get("defaultStartTime") or "09:00",
        "default_end_time": doc.get("default_end_time") or doc.get("defaultEndTime") or "11:00",
        "price_minor": int(price_minor or 0),
        "currency": doc.get("currency") or "INR",
        "highlights": list(doc.get("highlights") or []),
        "description": doc.get("description") or "",
        "images": list(doc.get("images") or []),
        "enabled": bool(doc.get("enabled", doc.get("isEnabled", True))),
        "created_at": _iso(doc.get("createdAt")),
        "updated_at": _iso(doc.get("updatedAt")),
    }


def _db(db_name: str):
    return get_runtime_motor_database(get_settings(), database_name=db_name)


async def _validate_location(db_name: str, location_id: str | None) -> None:
    if location_id:
        loc = await _find_one_by_id(db_name, "travel_locations", location_id)
        if not loc or not loc.get("enabled", True):
            raise ConflictError("Choose an active Travel location in this business.")


def _paginate(items: list[dict[str, Any]], page: int, page_size: int) -> dict[str, Any]:
    total = len(items)
    start = (page - 1) * page_size
    return {
        "items": items[start : start + page_size],
        "total": total,
        "page": page,
        "page_size": page_size,
    }


# ---------------- Hotels + Room Types ----------------

async def list_hotels(
    db_name: str,
    *,
    q: str | None = None,
    city: str | None = None,
    location_id: str | None = None,
    star_rating: str | None = None,
    meal_plan: str | None = None,
    enabled: bool | None = None,
    sort: str | None = None,
    page: int = 1,
    page_size: int = 50,
) -> dict[str, Any]:
    docs = await _db(db_name)["hotels"].find().sort("createdAt", -1).to_list(length=1000)
    rows = [_serialize_hotel(d) for d in docs]
    needle = (q or "").strip().lower()
    city_f = (city or "").strip().lower()
    filtered = []
    for r in rows:
        if enabled is not None and r["enabled"] != enabled:
            continue
        if location_id and r.get("location_id") != location_id:
            continue
        if star_rating and str(r.get("star_rating")) != str(star_rating):
            continue
        if meal_plan and meal_plan not in (r.get("meal_plans_offered") or []) and not any(rt.get("meal_plan") == meal_plan for rt in r["room_types"]):
            continue
        if city_f and city_f not in f"{r.get('city', '')} {r.get('country', '')}".lower():
            continue
        if needle and needle not in f"{r['name']} {r['city']} {r['property_category']} {' '.join(r['roomTypes'])}".lower():
            continue
        filtered.append(r)
    if sort == "name_asc":
        filtered.sort(key=lambda r: r["name"].lower())
    elif sort == "name_desc":
        filtered.sort(key=lambda r: r["name"].lower(), reverse=True)
    elif sort == "price_low":
        filtered.sort(key=lambda r: int(r["starting_rate_minor"]))
    elif sort == "price_high":
        filtered.sort(key=lambda r: int(r["starting_rate_minor"]), reverse=True)
    elif sort == "star_high":
        filtered.sort(key=lambda r: str(r.get("star_rating") or ""), reverse=True)
    return _paginate(filtered, page, page_size)


async def get_hotel(db_name: str, hotel_id: str) -> dict[str, Any]:
    doc = await _find_one_by_id(db_name, "hotels", hotel_id)
    if not doc:
        raise NotFoundError(f"Travel hotel '{hotel_id}' was not found.")
    return _serialize_hotel(doc)


async def create_hotel(db_name: str, data: dict[str, Any]) -> dict[str, Any]:
    await _validate_location(db_name, data.get("location_id"))
    now = datetime.now(tz=UTC)
    doc = {
        "_id": ObjectId(),
        **_hotel_storage_fields(data),
        "createdAt": now,
        "updatedAt": now,
    }
    await _db(db_name)["hotels"].insert_one(doc)
    return _serialize_hotel(doc)


async def update_hotel(db_name: str, hotel_id: str, data: dict[str, Any]) -> dict[str, Any]:
    existing = await _find_one_by_id(db_name, "hotels", hotel_id)
    if not existing:
        raise NotFoundError(f"Travel hotel '{hotel_id}' was not found.")
    if data.get("location_id"):
        await _validate_location(db_name, data["location_id"])
    payload = _hotel_storage_fields({**data, "currency": data.get("currency") or existing.get("currency", "INR")})
    payload["updatedAt"] = datetime.now(tz=UTC)
    await _db(db_name)["hotels"].update_one({"_id": {"$in": _id_candidates(hotel_id)}}, {"$set": payload})
    updated = await _find_one_by_id(db_name, "hotels", hotel_id)
    return _serialize_hotel(updated)


async def delete_hotel(db_name: str, hotel_id: str) -> dict[str, Any]:
    existing = await _find_one_by_id(db_name, "hotels", hotel_id)
    if not existing:
        raise NotFoundError(f"Travel hotel '{hotel_id}' was not found.")
    pkgs = await _db(db_name)["travel_packages"].find({"itinerary_days": {"$exists": True}}).to_list(length=500)
    for pkg in pkgs:
        for day in pkg.get("itinerary_days") or []:
            if day.get("hotel_ref_id") == hotel_id or any(s.get("hotelRef") == hotel_id for s in (day.get("hotel_stays") or [])):
                raise ConflictError("Hotel is referenced in an active package itinerary. Remove or disable it instead.")
    await _db(db_name)["hotels"].delete_one({"_id": {"$in": _id_candidates(hotel_id)}})
    return {"deleted": True, "hotel_id": str(existing.get("_id") or existing.get("id"))}


async def add_hotel_room_type(db_name: str, hotel_id: str, room_data: dict[str, Any]) -> dict[str, Any]:
    hotel = await get_hotel(db_name, hotel_id)
    rooms = list(hotel["room_types"])
    new_room = _normalize_room_types([room_data], hotel["currency"])[0]
    if any(r["name"].lower() == new_room["name"].lower() for r in rooms):
        raise ConflictError(f"Room type '{new_room['name']}' already exists on this hotel.")
    rooms.append(new_room)
    return await update_hotel(db_name, hotel_id, {"room_types": rooms})


async def update_hotel_room_type(db_name: str, hotel_id: str, room_type_id: str, room_data: dict[str, Any]) -> dict[str, Any]:
    hotel = await get_hotel(db_name, hotel_id)
    rooms = list(hotel["room_types"])
    idx = next((i for i, r in enumerate(rooms) if r["id"] == room_type_id), None)
    if idx is None:
        raise NotFoundError(f"Room type '{room_type_id}' was not found on hotel '{hotel_id}'.")
    merged = {**rooms[idx], **{k: v for k, v in room_data.items() if v is not None}, "id": room_type_id}
    rooms[idx] = merged
    return await update_hotel(db_name, hotel_id, {"room_types": rooms})


async def delete_hotel_room_type(db_name: str, hotel_id: str, room_type_id: str) -> dict[str, Any]:
    hotel = await get_hotel(db_name, hotel_id)
    rooms = [r for r in hotel["room_types"] if r["id"] != room_type_id]
    if len(rooms) == len(hotel["room_types"]):
        raise NotFoundError(f"Room type '{room_type_id}' was not found on hotel '{hotel_id}'.")
    return await update_hotel(db_name, hotel_id, {"room_types": rooms})


# ---------------- Transport ----------------

async def list_transport(
    db_name: str,
    *,
    q: str | None = None,
    service_mode: str | None = None,
    pricing_unit: str | None = None,
    location_id: str | None = None,
    enabled: bool | None = None,
    sort: str | None = None,
    page: int = 1,
    page_size: int = 50,
) -> dict[str, Any]:
    docs = await _db(db_name)["transfers"].find().sort("createdAt", -1).to_list(length=1000)
    rows = [_serialize_transport(d) for d in docs]
    needle = (q or "").strip().lower()
    filtered = []
    for r in rows:
        if enabled is not None and r["enabled"] != enabled:
            continue
        if service_mode and r["service_mode"] != service_mode:
            continue
        if pricing_unit and r["pricing_unit"] != pricing_unit:
            continue
        if location_id and r.get("location_id") != location_id:
            continue
        if needle and needle not in f"{r['name']} {r['vehicle_category']} {r['pickup_location']} {r['drop_location']} {r['vendor_name']}".lower():
            continue
        filtered.append(r)
    if sort == "name_asc":
        filtered.sort(key=lambda r: r["name"].lower())
    elif sort == "rate_low":
        filtered.sort(key=lambda r: int(r["base_rate_minor"]))
    elif sort == "rate_high":
        filtered.sort(key=lambda r: int(r["base_rate_minor"]), reverse=True)
    elif sort == "capacity_high":
        filtered.sort(key=lambda r: int(r["seating_capacity"]), reverse=True)
    return _paginate(filtered, page, page_size)


async def create_transport(db_name: str, data: dict[str, Any]) -> dict[str, Any]:
    await _validate_location(db_name, data.get("location_id"))
    now = datetime.now(tz=UTC)
    doc = {"_id": ObjectId(), **_transport_storage_fields(data), "createdAt": now, "updatedAt": now}
    await _db(db_name)["transfers"].insert_one(doc)
    return _serialize_transport(doc)


async def update_transport(db_name: str, transport_id: str, data: dict[str, Any]) -> dict[str, Any]:
    existing = await _find_one_by_id(db_name, "transfers", transport_id)
    if not existing:
        raise NotFoundError(f"Travel transport '{transport_id}' was not found.")
    if data.get("location_id"):
        await _validate_location(db_name, data["location_id"])
    payload = _transport_storage_fields(data)
    payload["updatedAt"] = datetime.now(tz=UTC)
    await _db(db_name)["transfers"].update_one({"_id": {"$in": _id_candidates(transport_id)}}, {"$set": payload})
    updated = await _find_one_by_id(db_name, "transfers", transport_id)
    return _serialize_transport(updated)


async def delete_transport(db_name: str, transport_id: str) -> dict[str, Any]:
    existing = await _find_one_by_id(db_name, "transfers", transport_id)
    if not existing:
        raise NotFoundError(f"Travel transport '{transport_id}' was not found.")
    await _db(db_name)["transfers"].delete_one({"_id": {"$in": _id_candidates(transport_id)}})
    return {"deleted": True, "transport_id": str(existing.get("_id") or existing.get("id"))}


# ---------------- Tickets ----------------

async def list_tickets(
    db_name: str,
    *,
    q: str | None = None,
    ticket_type: str | None = None,
    status: str | None = None,
    origin: str | None = None,
    destination: str | None = None,
    refundable: bool | None = None,
    enabled: bool | None = None,
    sort: str | None = None,
    page: int = 1,
    page_size: int = 50,
) -> dict[str, Any]:
    docs = await _db(db_name)["travel_tickets"].find().sort("createdAt", -1).to_list(length=1000)
    rows = [_serialize_ticket(d) for d in docs]
    needle = (q or "").strip().lower()
    orig_f = (origin or "").strip().lower()
    dest_f = (destination or "").strip().lower()
    filtered = []
    for r in rows:
        if enabled is not None and r["enabled"] != enabled:
            continue
        if ticket_type and r["ticket_type"] != ticket_type:
            continue
        if status and r["status"] != status:
            continue
        if refundable is not None and r["refundable"] != refundable:
            continue
        if orig_f and orig_f not in r["origin"].lower():
            continue
        if dest_f and dest_f not in r["destination"].lower():
            continue
        if needle and needle not in f"{r['title']} {r['carrier']} {r['route_code']} {r['origin']} {r['destination']} {r['pnr_reference']}".lower():
            continue
        filtered.append(r)
    if sort == "title_asc":
        filtered.sort(key=lambda r: r["title"].lower())
    elif sort == "price_low":
        filtered.sort(key=lambda r: int(r["selling_price_minor"]))
    elif sort == "price_high":
        filtered.sort(key=lambda r: int(r["selling_price_minor"]), reverse=True)
    return _paginate(filtered, page, page_size)


async def create_ticket(db_name: str, data: dict[str, Any]) -> dict[str, Any]:
    await _validate_location(db_name, data.get("location_id"))
    now = datetime.now(tz=UTC)
    doc = {"_id": ObjectId(), **data, "createdAt": now, "updatedAt": now}
    await _db(db_name)["travel_tickets"].insert_one(doc)
    return _serialize_ticket(doc)


async def update_ticket(db_name: str, ticket_id: str, data: dict[str, Any]) -> dict[str, Any]:
    existing = await _find_one_by_id(db_name, "travel_tickets", ticket_id)
    if not existing:
        raise NotFoundError(f"Travel ticket '{ticket_id}' was not found.")
    if data.get("location_id"):
        await _validate_location(db_name, data["location_id"])
    merged = {**existing, **data}
    if merged.get("seats_available", 0) > merged.get("seats_allotted", 0):
        raise ConflictError("Available seats cannot exceed allotted seats.")
    if "selling_price_minor" not in data and ("fare_minor" in data or "markup_minor" in data):
        data["selling_price_minor"] = int(merged.get("fare_minor") or 0) + int(merged.get("markup_minor") or 0)
    data["updatedAt"] = datetime.now(tz=UTC)
    await _db(db_name)["travel_tickets"].update_one({"_id": {"$in": _id_candidates(ticket_id)}}, {"$set": data})
    updated = await _find_one_by_id(db_name, "travel_tickets", ticket_id)
    return _serialize_ticket(updated)


async def delete_ticket(db_name: str, ticket_id: str) -> dict[str, Any]:
    existing = await _find_one_by_id(db_name, "travel_tickets", ticket_id)
    if not existing:
        raise NotFoundError(f"Travel ticket '{ticket_id}' was not found.")
    await _db(db_name)["travel_tickets"].delete_one({"_id": {"$in": _id_candidates(ticket_id)}})
    return {"deleted": True, "ticket_id": str(existing.get("_id") or existing.get("id"))}


# ---------------- Activities ----------------

async def list_activities(
    db_name: str,
    *,
    q: str | None = None,
    location_id: str | None = None,
    kind: str | None = None,
    enabled: bool | None = None,
    sort: str | None = None,
    page: int = 1,
    page_size: int = 50,
) -> dict[str, Any]:
    docs = await _db(db_name)["activities"].find().sort("createdAt", -1).to_list(length=1000)
    rows = [_serialize_activity(d) for d in docs]
    needle = (q or "").strip().lower()
    filtered = [
        r for r in rows
        if (enabled is None or r["enabled"] == enabled)
        and (not location_id or r.get("location_id") == location_id)
        and (not kind or r["kind"].lower() == kind.lower())
        and (not needle or needle in f"{r['name']} {r['location']} {r['kind']}".lower())
    ]
    if sort == "name_asc":
        filtered.sort(key=lambda r: r["name"].lower())
    elif sort == "price_low":
        filtered.sort(key=lambda r: int(r["price_minor"]))
    elif sort == "price_high":
        filtered.sort(key=lambda r: int(r["price_minor"]), reverse=True)
    return _paginate(filtered, page, page_size)


async def create_activity(db_name: str, data: dict[str, Any]) -> dict[str, Any]:
    await _validate_location(db_name, data.get("location_id"))
    now = datetime.now(tz=UTC)
    doc = {"_id": ObjectId(), **_activity_storage_fields(data), "createdAt": now, "updatedAt": now}
    await _db(db_name)["activities"].insert_one(doc)
    return _serialize_activity(doc)


async def update_activity(db_name: str, activity_id: str, data: dict[str, Any]) -> dict[str, Any]:
    existing = await _find_one_by_id(db_name, "activities", activity_id)
    if not existing:
        raise NotFoundError(f"Travel activity '{activity_id}' was not found.")
    if data.get("location_id"):
        await _validate_location(db_name, data["location_id"])
    payload = _activity_storage_fields(data)
    payload["updatedAt"] = datetime.now(tz=UTC)
    await _db(db_name)["activities"].update_one({"_id": {"$in": _id_candidates(activity_id)}}, {"$set": payload})
    updated = await _find_one_by_id(db_name, "activities", activity_id)
    return _serialize_activity(updated)


async def delete_activity(db_name: str, activity_id: str) -> dict[str, Any]:
    existing = await _find_one_by_id(db_name, "activities", activity_id)
    if not existing:
        raise NotFoundError(f"Travel activity '{activity_id}' was not found.")
    await _db(db_name)["activities"].delete_one({"_id": {"$in": _id_candidates(activity_id)}})
    return {"deleted": True, "activity_id": str(existing.get("_id") or existing.get("id"))}


# ---------------- Agency Settings ----------------

async def get_settings_record(db_name: str) -> dict[str, Any]:
    db = _db(db_name)
    doc = await db["travel_settings"].find_one({"key": "agency_settings"})
    if not doc:
        return {**DEFAULT_SETTINGS, "updated_at": None}
    return {
        "default_currency": doc.get("default_currency", DEFAULT_SETTINGS["default_currency"]),
        "default_markup_percent": float(doc.get("default_markup_percent", DEFAULT_SETTINGS["default_markup_percent"])),
        "default_meal_plan": doc.get("default_meal_plan", DEFAULT_SETTINGS["default_meal_plan"]),
        "default_child_policy": doc.get("default_child_policy", DEFAULT_SETTINGS["default_child_policy"]),
        "default_cancellation_policy": doc.get("default_cancellation_policy", DEFAULT_SETTINGS["default_cancellation_policy"]),
        "default_inclusions": list(doc.get("default_inclusions", DEFAULT_SETTINGS["default_inclusions"])),
        "default_exclusions": list(doc.get("default_exclusions", DEFAULT_SETTINGS["default_exclusions"])),
        "enabled_services": {**DEFAULT_SETTINGS["enabled_services"], **(doc.get("enabled_services") or {})},
        "custom_titles": {**DEFAULT_SETTINGS["custom_titles"], **(doc.get("custom_titles") or {})},
        "version": int(doc.get("version") or 1),
        "updated_at": _iso(doc.get("updatedAt")),
    }


async def upsert_settings_record(db_name: str, data: dict[str, Any]) -> dict[str, Any]:
    db = _db(db_name)
    existing = await db["travel_settings"].find_one({"key": "agency_settings"})
    current_version = int(existing.get("version", 1)) if existing else 0
    expected = data.pop("expected_version", None)
    if existing and expected is not None and expected != current_version:
        raise ConflictError(f"Travel settings version conflict: expected {current_version}, got {expected}.")
    now = datetime.now(tz=UTC)
    next_version = current_version + 1 if existing else 1
    doc = {
        "key": "agency_settings",
        **DEFAULT_SETTINGS,
        **(existing or {}),
        **data,
        "enabled_services": {**DEFAULT_SETTINGS["enabled_services"], **(existing.get("enabled_services") if existing else {}), **(data.get("enabled_services") or {})},
        "custom_titles": {**DEFAULT_SETTINGS["custom_titles"], **(existing.get("custom_titles") if existing else {}), **(data.get("custom_titles") or {})},
        "version": next_version,
        "updatedAt": now,
    }
    doc.pop("_id", None)
    if existing:
        await db["travel_settings"].update_one({"_id": existing["_id"]}, {"$set": doc})
    else:
        await db["travel_settings"].insert_one({"_id": ObjectId(), "createdAt": now, **doc})
    return await get_settings_record(db_name)
