"""Mobile projection of the existing CRM and authorised booking enquiry source.

Reading the workspace never imports contacts, modifies enquiries or grants consent.
"""
from __future__ import annotations

import re
from datetime import UTC, datetime
from fastapi import HTTPException
from app.core.config import get_settings
from app.db import mongo
from app.repositories import business_crm as records
from app.services.crm_policy import effective_policy, usage_view
from app.services.platform import get_tenant_or_raise
from app.services.capabilities import enabled_verticals


async def workspace(db, session, search: str = "") -> dict:
    tenant = get_tenant_or_raise(db, tenant_slug=session.tenant_id)
    if not session.user_id or tenant.mongo_db_name != session.tenant_db_name:
        raise HTTPException(403, "Select an authorized business.")
    permissions = set(session.permissions or [])
    from app.services.crm_staff_access import authority
    try:
        authority(db, session)
        can_manage_access = True
    except HTTPException:
        can_manage_access = False
    contacts = await records.list_contacts(session.tenant_db_name, search=search or None)
    enquiries = []
    enquiry_total = 0
    from app.services.crm_sources import access, SOURCES, read_business_controls
    can_read_enquiries = access(db, session, tenant, SOURCES["hotel_enquiries"], read_business_controls(tenant.id, tenant.slug, tenant.mongo_db_name)) == "available"
    if can_read_enquiries:
        database = mongo.get_runtime_motor_database(get_settings(), database_name=session.tenant_db_name)
        query = {"is_enquiry": True, "sample_data": {"$ne": True}, "sampleData": {"$ne": True}, "is_test": {"$ne": True}}
        if search:
            expression = {"$regex": re.escape(search), "$options": "i"}
            query["$or"] = [{key: expression} for key in ("guest_name", "guest_phone", "guest_email", "booking_ref")]
        enquiry_total = await database["bookings"].count_documents(query)
        fields = {key: 1 for key in ("guest_name", "guest_email", "guest_phone", "booking_ref", "bookingRef", "check_in", "check_out", "status", "createdAt", "updatedAt")}
        for row in await database["bookings"].find(query, fields).sort("updatedAt", -1).to_list(100):
            enquiries.append({"id": str(row["_id"]), "name": row.get("guest_name") or "Booking enquiry", "email": row.get("guest_email"),
                              "phone": row.get("guest_phone"), "reference": row.get("booking_ref") or row.get("bookingRef") or "",
                              "checkIn": row.get("check_in"), "checkOut": row.get("check_out"), "status": row.get("status") or "pending"})
    return {"contractVersion": "business.crm.mobile.v1", "businessId": str(tenant.id), "contacts": contacts,
            "categories": await records.list_categories(session.tenant_db_name, enabled_verticals(tenant.vertical_packs)),
            "observedAt": datetime.now(UTC),
            "companyRelationshipVersion": "business.crm.company.v1",
            "relationshipTypesVersion": "business.crm.relationships.v1",
            "transferVersion": "business.crm.transfer.v1",
            "consent": {"status": "unavailable", "reason": "CRM has no verified marketing consent contract. Group membership does not grant consent."},
            "usage": usage_view(effective_policy(db, str(tenant.id)), await records.count_contacts(session.tenant_db_name)),
            "contactLimit": 500, "enquiries": enquiries, "enquiryTotal": enquiry_total,
            "permissions": {"manage": "business.crm.manage" in permissions, "import": "business.crm.import" in permissions,
                            "enquiries": can_read_enquiries, "growth": "growth.posts.read" in permissions,
                            "access": can_manage_access}}


async def contact_detail(db, session, contact_id: str) -> dict:
    tenant = get_tenant_or_raise(db, tenant_slug=session.tenant_id)
    if not session.user_id or tenant.mongo_db_name != session.tenant_db_name:
        raise HTTPException(403, "Select an authorized business.")
    contact = await records.get_contact(session.tenant_db_name, contact_id=contact_id)
    if not contact:
        raise HTTPException(404, "Contact was not found in this business.")
    database = mongo.get_runtime_motor_database(get_settings(), database_name=session.tenant_db_name)
    company = None
    people = []
    total = 0
    if contact.get("company_id"):
        linked = await records.get_contact(session.tenant_db_name, contact_id=contact["company_id"])
        if linked and linked.get("entity_type") == "company":
            company = linked
    if contact.get("entity_type") == "company":
        query = {"company_id": contact_id, "entity_type": {"$ne": "company"}}
        total = await database["business_crm_contacts"].count_documents(query)
        people = [records._serialize(row) for row in await database["business_crm_contacts"].find(query).sort("name", 1).to_list(100)]
    from app.services.crm_source_links import for_contact
    return {"contractVersion": "business.crm.contact.v1", "businessId": str(tenant.id),
            "linkedSources": await for_contact(db, session, contact_id),
            "contact": contact, "company": company, "people": people, "peopleTotal": total,
            "associationStatus": "associated" if company else "unavailable" if contact.get("company_id") else "not_associated",
            "history": [{"kind": "created", "at": contact.get("createdAt")}, {"kind": "updated", "at": contact.get("updatedAt")}],
            "historyStatus": "record_timestamps_only", "marketingConsent": "unavailable"}
