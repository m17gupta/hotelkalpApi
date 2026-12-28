"""Business-owned numbering overrides. The Hotel series remains the fallback."""
from datetime import UTC, datetime

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from pymongo.errors import DuplicateKeyError

from app.services.hotel_invoice_numbering import HotelNumbering, next_number
from app.services.kalp_hotel.inventory_lock import inventory_lock


class NumberingUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=0)
    rooms: HotelNumbering
    restaurant: HotelNumbering | None = None
    events: HotelNumbering | None = None


def stream_for(document):
    if document.get("sourceType") == "order" and document.get("orderKind") == "kitchen":
        return "restaurant"
    if document.get("sourceType") == "event":
        return "events"
    return "rooms"


async def setup_for(db, billing, stream):
    if stream in ("restaurant", "events"):
        override = (billing.get("streamNumbering") or {}).get(stream)
        if override:
            return override, stream
    if billing.get("hotelNumbering"):
        return billing["hotelNumbering"], "rooms"
    year = str(datetime.now(UTC).year)
    legacy = await db["hotel_invoice_counters"].find_one({"_id": year}) or {}
    return {"fiscalYear": year, "gst": {"prefix": "HT-GST", "lastIssued": 0},
            "regular": {"prefix": "HT", "lastIssued": legacy.get("value", 0)}}, "rooms"


def counter_key(setup, kind, owner):
    key = f"{setup['fiscalYear']}:{kind}"
    return key if owner == "rooms" else f"{owner}:{key}"


async def current(db):
    billing = await db["document_settings"].find_one({"_id": "billing"}) or {}
    result = {"revision": billing.get("revision", 0)}
    for stream in ("rooms", "restaurant", "events"):
        setup, owner = await setup_for(db, billing, stream)
        if owner != stream:
            result[stream] = None
            continue
        for kind in ("regular", "gst"):
            counter = await db["hotel_invoice_counters"].find_one({"_id": counter_key(setup, kind, owner)})
            series = setup[kind]
            series["lastIssued"] = max(series["lastIssued"], (counter or {}).get("value", 0))
        result[stream] = setup
    return result


async def configure(db, payload, actor):
    async with inventory_lock(db.name):
        first = await db["document_settings"].find_one({"_id": "billing"}, {"revision": 1})
        if not first:
            if payload.revision:
                raise HTTPException(409, "Reload invoice settings before saving.")
            from app.services.billing_defaults import initialize_settings
            initialized = await initialize_settings(db, actor)
            if initialized["revision"] != 1:
                raise HTTPException(409, "Reload billing settings before saving.")
            payload = payload.model_copy(update={"revision": initialized["revision"]})
        existing = await current(db)
        if existing["revision"] != payload.revision:
            raise HTTPException(409, "Invoice settings changed. Reload before saving.")
        prefixes = set()
        for stream in ("rooms", "restaurant", "events"):
            setup = getattr(payload, stream)
            if not setup:
                continue
            for kind in ("regular", "gst"):
                series = getattr(setup, kind)
                prefix = series.prefix.upper()
                if prefix in prefixes:
                    raise HTTPException(422, "Choose different prefixes for each independent series.")
                prefixes.add(prefix)
                key = counter_key(setup.model_dump(), kind, stream)
                counter = await db["hotel_invoice_counters"].find_one({"_id": key})
                floor = (counter or {}).get("value", 0)
                previous = existing[stream]
                if previous and previous["fiscalYear"] == setup.fiscalYear:
                    floor = max(floor, previous[kind]["lastIssued"])
                if series.lastIssued < floor:
                    raise HTTPException(409, "Numbers have advanced. Reload the series.")
        changes = {"hotelNumbering": payload.rooms.model_dump(),
                   "streamNumbering": payload.model_dump(include={"restaurant", "events"}),
                   "updatedAt": datetime.now(UTC), "updatedBy": actor}
        try:
            result = await db["document_settings"].update_one(
                {"_id": "billing", "revision": payload.revision},
                {"$set": changes, "$inc": {"revision": 1}}, upsert=payload.revision == 0)
        except DuplicateKeyError:
            raise HTTPException(409, "Reload invoice settings before saving.") from None
        if not result.matched_count and result.upserted_id is None:
            raise HTTPException(409, "Reload invoice settings before saving.")
        return await current(db)


async def reserve(db, billing, stream, kind, identity):
    setup, owner = await setup_for(db, billing, stream)
    return await next_number(db, setup, kind, identity, stream=owner)
