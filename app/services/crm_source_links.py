"""Explicit, same-business relationship edges. Domain records stay domain-owned.

An edge asserts only a deliberate association, never identity equivalence,
marketing consent, staff assignment or a login grant. Creation is idempotent.
"""
from datetime import UTC, datetime
from hashlib import sha256
import json
from fastapi import HTTPException
from app.services import crm_sources
from app.repositories import business_crm, platform

VERSION = "business.crm.source-links.v1"


async def associate(db, session, contact_id, source, record_id):
    if "business.crm.manage" not in (session.permissions or []):
        raise HTTPException(403, "Managing CRM relationships requires CRM manage permission.")
    tenant, spec, database = crm_sources.authorized(db, session, source)
    return await associate_record(db, tenant, session.user_id, contact_id, source, record_id)


async def associate_record(db, tenant, actor_user_id, contact_id, source, record_id):
    """Canonical write used only after route authority or fixed operator seed guards."""
    if source not in crm_sources.SOURCES:
        raise HTTPException(404, "Unsupported CRM source.")
    database = crm_sources.mongo.get_runtime_motor_database(crm_sources.get_settings(), database_name=tenant.mongo_db_name)
    contact = await business_crm.get_contact(tenant.mongo_db_name, contact_id=contact_id)
    if not contact:
        raise HTTPException(404, "Contact was not found in this business.")
    # Revalidate the owning record and its permission before every write/replay.
    record = await database[crm_sources.collection(source)].find_one({
        **crm_sources.source_query(source, tenant.id), "_id": {"$in": crm_sources.ids(record_id)}})
    if not record:
        raise HTTPException(404, "Source record was not found in this business.")
    edge_id = sha256(json.dumps([str(tenant.id), contact_id, source, record_id]).encode()).hexdigest()
    result = await database["business_crm_source_links"].update_one({"_id": edge_id}, {"$setOnInsert": {
        "contact_id": contact_id, "source": source, "record_id": record_id,
        "createdAt": datetime.now(UTC), "createdBy": actor_user_id}}, upsert=True)
    platform.create_audit_event(db, tenant_id=str(tenant.id), actor_user_id=actor_user_id,
        action="business.crm.source.associated", subject_type="crm_contact", subject_id=contact_id,
        description="Confirmed an explicit association with a same-business source record.",
        metadata_json={"source": source, "recordId": record_id, "replayed": not bool(result.upserted_id)}, force=True)
    db.commit()
    return {"contractVersion": VERSION, "businessId": str(tenant.id), "contactId": contact_id,
            "source": source, "recordId": record_id, "associated": True}


async def for_contact(db, session, contact_id):
    tenant = crm_sources.scope(db, session)
    database = crm_sources.mongo.get_runtime_motor_database(crm_sources.get_settings(), database_name=tenant.mongo_db_name)
    edges = await database["business_crm_source_links"].find({"contact_id": contact_id}).sort("createdAt", -1).limit(100).to_list(100)
    # Resolve current policy once per request, never once per linked record.
    # This cache does not survive the request or replace the domain guards.
    controls = crm_sources.read_business_controls(tenant.id, tenant.slug, tenant.mongo_db_name) if edges else None
    allowed = {}
    result = []
    for edge in edges:
        source = edge["source"]
        spec = crm_sources.SOURCES.get(source)
        if source not in allowed:
            allowed[source] = bool(spec and crm_sources.access(db, session, tenant, spec, controls) == "available")
        if not allowed[source]:
            # No identifiers or counts from currently unauthorized domains.
            continue
        row = await database[crm_sources.collection(edge["source"])].find_one({
            **crm_sources.source_query(edge["source"], tenant.id), "_id": {"$in": crm_sources.ids(edge["record_id"])}})
        if row:
            result.append({"source": edge["source"], "id": edge["record_id"], "label": spec[5],
                           "name": row.get("name") or spec[5], "status": row.get("stage") or row.get("status"),
                           "linkedAt": edge["createdAt"].isoformat()})
    return result
