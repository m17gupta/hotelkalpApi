"""Read-only CRM context ports over domain-owned records.

No matching by contact data, no writes, no consent inference. All keys below are
code-owned. Source access intersects CRM access with the owning domain's guards.
"""
from datetime import UTC, datetime, date
import re
from bson import ObjectId
from fastapi import HTTPException
from app.core.config import get_settings
from app.core.authz import is_operator
from app.db import mongo
from app.services.platform import get_tenant_or_raise
from app.services.capabilities import enabled_verticals
from app.services import business_allocations
from app.services.capability_policy import read_business_controls


# vertical, permission, module, feature, legacy feature, label, entity, fields
SOURCES = {
    "real_estate_site_visits": ("real_estate", "real_estate.visits.read", None, None, None, "Property site visits", "person", "lead_id property_id scheduled_at status outcome notes createdAt updatedAt"),
    "hotel_guests": ("hotel", "hotel.reservations.read", None, None, None, "Hotel guests", "person", "firstName lastName email phone company createdAt updatedAt"),
    "hotel_enquiries": ("hotel", "hotel.reservations.read", "hotel.reservations", "hotel.reservations.bookings", None, "Hotel enquiries", "person", "guest_name guest_email guest_phone booking_ref bookingRef check_in check_out status createdAt updatedAt customer_id"),
    "real_estate_enquiries": ("real_estate", "real_estate.crm.read", None, None, None, "Property enquiries", "person", "name email phone source status message property_id company_id lead_id createdAt updatedAt"),
    "real_estate_leads": ("real_estate", "real_estate.crm.read", None, None, None, "Property leads", "person", "name email phone source stage requirements message property_id company_id enquiry_id createdAt updatedAt activity"),
    "real_estate_companies": ("real_estate", "real_estate.resources.read", None, None, None, "Property developers (legacy records)", "company", "name email phone website short_intro status createdAt updatedAt"),
    "commerce_customers": ("commerce", "commerce.customers.read", None, None, None, "Store customers", "person", "name first_name last_name firstName lastName email contactEmail phone status created_at createdAt updatedAt"),
    "travel_customers": ("travel", "travel.customers.read", "travel.bookings", "travel.bookings.customers", "travel-customers", "Travel customers", "person", "name email phone active createdAt updatedAt"),
    "travel_leads": ("travel", "travel.leads.read", "travel.bookings", "travel.bookings.enquiries", "travel-leads", "Travel enquiries", "person", "contact_name contact_phone source status desired_departure_date travelers_count interested_package_id customer_id booking_id createdAt updatedAt"),
    "travel_suppliers": ("travel", "travel.packages.read", "travel.packages", "travel.packages.hotel_accommodations", "travel-hotels", "Partner hotels", "company", "name hotelName enabled createdAt updatedAt"),
}


def scope(db, session):
    tenant = get_tenant_or_raise(db, tenant_slug=session.tenant_id)
    if not session.user_id or tenant.mongo_db_name != session.tenant_db_name or session.role in {"customer", "guest"}:
        raise HTTPException(403, "Select an authorized business staff session.")
    return tenant


def access(db, session, tenant, spec, controls):
    vertical, permission, module, feature, legacy, *_ = spec
    if vertical not in enabled_verticals(tenant.vertical_packs):
        return "not_applicable"
    if vertical == "commerce" and not is_operator(session):
        return "permission_required"
    if permission not in (session.permissions or []) or (vertical == "hotel" and session.role == "hotel_housekeeping"):
        return "permission_required"
    modules, features, _ = controls
    if vertical in {"travel", "real_estate"} and isinstance(modules, list) and vertical not in modules:
        return "disabled"
    if legacy and isinstance(features, list) and legacy not in features:
        return "disabled"
    try:
        if module:
            business_allocations.require_module(db, str(tenant.id), module)
        if feature:
            business_allocations.require_feature(db, str(tenant.id), feature)
    except PermissionError:
        return "disabled"
    return "available"


def catalog(db, session):
    tenant = scope(db, session)
    controls = read_business_controls(tenant.id, tenant.slug, tenant.mongo_db_name)
    return {"contractVersion": "business.crm.sources.v1", "businessId": str(tenant.id),
            "sources": [{"id": key, "label": spec[5], "entityType": spec[6], "status": access(db, session, tenant, spec, controls)}
                        for key, spec in SOURCES.items() if spec[0] in enabled_verticals(tenant.vertical_packs)],
            "identityPolicy": "source_ids_only", "marketingConsent": "unavailable"}


def authorized(db, session, source):
    tenant = scope(db, session)
    spec = SOURCES.get(source)
    if not spec:
        raise HTTPException(404, "CRM source is not supported.")
    controls = read_business_controls(tenant.id, tenant.slug, tenant.mongo_db_name)
    if access(db, session, tenant, spec, controls) != "available":
        raise HTTPException(403, "This source is unavailable. Check module settings and source permissions.")
    return tenant, spec, mongo.get_runtime_motor_database(get_settings(), database_name=tenant.mongo_db_name)


def source_query(source, tenant_id):
    query = {"sample_data": {"$ne": True}, "sampleData": {"$ne": True}, "is_test": {"$ne": True}}
    if source == "hotel_enquiries":
        query["is_enquiry"] = True
    if source == "commerce_customers":
        query["tenant_id"] = str(tenant_id)
    if source == "travel_suppliers":
        query["hotel_binding.mode"] = "partner"
    return query


def collection(source):
    return {"hotel_enquiries": "bookings", "commerce_customers": "customers", "travel_suppliers": "hotels"}.get(source, source)


def public_fields(row, fields):
    """Bounded scalar projection; nested legacy documents are not a CRM contract."""
    result = {}
    for key in fields.split():
        if key not in row:
            continue
        value = row[key]
        if isinstance(value, (datetime, date)):
            result[key] = value.isoformat()
        elif isinstance(value, ObjectId):
            result[key] = str(value)
        elif value is None or isinstance(value, (str, bool, int, float)):
            result[key] = value
    return result


def project(source, row):
    spec = SOURCES[source]
    name = row.get("name") or row.get("guest_name") or row.get("contact_name") or row.get("hotelName") or " ".join(filter(None, [row.get("firstName") or row.get("first_name"), row.get("lastName") or row.get("last_name")])) or spec[5]
    return {"id": str(row["_id"]), "source": source, "sourceLabel": spec[5], "entity_type": spec[6],
            "name": name, "email": row.get("contactEmail", row.get("email", row.get("guest_email"))),
            "phone": row.get("phone") or row.get("guest_phone") or row.get("contact_phone"),
            "stage": row.get("stage") or row.get("status") or "unspecified",
            "acquisition_source": row.get("source") if row.get("source") not in {None, "manual", "import"} else None,
            "savedInCrm": False, "marketingConsent": "unavailable",
            "details": public_fields(row, spec[7])}


async def listing(db, session, source, search="", page=1):
    tenant, spec, database = authorized(db, session, source)
    query = source_query(source, tenant.id)
    if search:
        pattern = {"$regex": re.escape(search), "$options": "i"}
        query["$or"] = [{key: pattern} for key in spec[7].split() if key in {"name", "guest_name", "contact_name", "hotelName", "firstName", "lastName", "email", "contactEmail", "guest_email", "phone", "guest_phone", "contact_phone"}]
    store = database[collection(source)]
    rows = await store.find(query, {key: 1 for key in spec[7].split()}).sort("_id", -1).skip((page - 1) * 25).limit(25).to_list(25)
    return {"contractVersion": "business.crm.sources.v1", "businessId": str(tenant.id), "source": source,
            "items": [project(source, row) for row in rows], "total": await store.count_documents(query), "page": page, "pageSize": 25}


def ids(identity):
    return [identity, ObjectId(identity)] if ObjectId.is_valid(identity) else [identity]


async def detail(db, session, source, identity):
    tenant, spec, database = authorized(db, session, source)
    row = await database[collection(source)].find_one({**source_query(source, tenant.id), "_id": {"$in": ids(identity)}}, {key: 1 for key in spec[7].split()})
    if not row:
        raise HTTPException(404, "Source record was not found in this business.")
    related = []
    unavailable = []
    # These are stable, domain-owned references, never email/phone comparisons.
    links = []
    if source == "hotel_guests":
        links.append(("Hotel stays and enquiries", "bookings", {"$or": [{"customer_id": {"$in": ids(identity)}}, {"co_guests.customerId": identity}]}, "hotel.reservations.read", "hotel.reservations", "hotel.reservations.bookings", "booking_ref status check_in check_out is_enquiry createdAt"))
    if source == "real_estate_leads":
        links.append(("Site visits", "real_estate_site_visits", {"lead_id": identity}, "real_estate.visits.read", None, None, "status scheduled_at outcome property_id"))
    if source in {"real_estate_enquiries", "real_estate_leads"} and row.get("company_id"):
        links.append(("Associated property company", "real_estate_companies", {"_id": {"$in": ids(str(row["company_id"]))}}, "real_estate.resources.read", None, None, "name email phone status"))
    if source == "real_estate_companies":
        for label, coll in [("Property enquiries", "real_estate_enquiries"), ("Property leads", "real_estate_leads")]:
            links.append((label, coll, {"company_id": {"$in": ids(identity)}}, "real_estate.crm.read", None, None, "name email phone stage status"))
    if source == "commerce_customers":
        links.append(("Orders", "commerce_orders", {"tenant_id": str(tenant.id), "customer_id": {"$in": ids(identity)}}, "commerce.orders.read", None, None, "order_number status createdAt"))
    if source == "travel_customers":
        links.append(("Trips as billing customer", "travel_bookings", {"customer_id": identity}, "travel.bookings.read", "travel.bookings", "travel.bookings.bookings", "title status departure_date return_date createdAt"))
    for label, coll, query, permission, module, feature, fields in links:
        allowed = permission in (session.permissions or [])
        try:
            if module: business_allocations.require_module(db, str(tenant.id), module)
            if feature: business_allocations.require_feature(db, str(tenant.id), feature)
        except PermissionError:
            allowed = False
        if source == "travel_customers":
            _, features, _ = read_business_controls(tenant.id, tenant.slug, tenant.mongo_db_name)
            allowed = allowed and (not isinstance(features, list) or "travel-bookings" in features)
        if not allowed:
            unavailable.append(label)
            continue
        query = {**query, "sampleData": {"$ne": True}, "sample_data": {"$ne": True}, "is_test": {"$ne": True}}
        rows = await database[coll].find(query, {key: 1 for key in fields.split()}).sort("_id", -1).limit(25).to_list(25)
        related.append({"label": label, "total": await database[coll].count_documents(query), "items": [{"id": str(item["_id"]), **public_fields(item, fields)} for item in rows]})
    history = [{"note": str(a.get("note") or "")[:2000], "at": str(a.get("at") or ""), "stage": str(a.get("stage") or "")}
               for a in (row.get("activity") or [])[-20:] if isinstance(a, dict) and a.get("note")] if source == "real_estate_leads" else []
    return {"contractVersion": "business.crm.sources.v1", "businessId": str(tenant.id), "record": project(source, row), "history": history,
            "related": related, "unavailable": unavailable, "observedAt": datetime.now(UTC), "identityPolicy": "source_ids_only"}
