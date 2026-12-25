"""CRM identity/assignment eligibility. This module never grants account access."""
from fastapi import HTTPException
from app.core.config import get_settings
from app.db import mongo
from app.repositories import business_crm as records
from app.services.platform import get_tenant_or_raise


def staff_eligible(contact: dict) -> bool:
    return (
        contact.get("entity_type", "person") == "person"
        and "staff" in (contact.get("relationship_types") or [])
        and not contact.get("sampleData")
        and contact.get("status", "active") not in {"draft", "archived", "inactive", "deleted"}
    )


def business_scope(db, *, tenant_id: str, db_name: str):
    tenant = get_tenant_or_raise(db, tenant_slug=tenant_id)
    if tenant.mongo_db_name != db_name:
        raise HTTPException(403, "Select an authorized business.")
    return tenant


async def require_staff_contact(db, *, tenant_id: str, db_name: str, contact_id: str) -> dict:
    """Domain callers must also enforce their own write permission/allocation.

    IDs are canonical business_crm_contacts IDs, never legacy assigned_to text,
    group IDs, company IDs or login user IDs. Recheck on each assignment write.
    """
    business_scope(db, tenant_id=tenant_id, db_name=db_name)
    contact = await records.get_contact(db_name, contact_id=contact_id)
    if not contact or not staff_eligible(contact):
        raise HTTPException(409, "Choose a saved Employee / Staff person in this business.")
    return contact


async def assignment_options(db, session, *, search: str = "", page: int = 1) -> dict:
    import re
    tenant = business_scope(db, tenant_id=session.tenant_id, db_name=session.tenant_db_name)
    database = mongo.get_runtime_motor_database(get_settings(), database_name=session.tenant_db_name)
    query = {"entity_type": {"$ne": "company"}, "relationship_types": "staff",
             "sampleData": {"$ne": True}, "status": {"$nin": ["draft", "archived", "inactive", "deleted"]}}
    if search.strip():
        query["name"] = {"$regex": re.escape(search.strip()), "$options": "i"}
    collection = database["business_crm_contacts"]
    total = await collection.count_documents(query)
    rows = await collection.find(query, {"name": 1, "company_id": 1, "relationship_types": 1}).sort("name", 1).skip((page - 1) * 25).to_list(25)
    return {"contractVersion": "business.crm.assignment-options.v1", "businessId": str(tenant.id),
            "items": [records._serialize(row) for row in rows], "page": page, "pageSize": 25, "total": total}
