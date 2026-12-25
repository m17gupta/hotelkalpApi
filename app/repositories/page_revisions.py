from typing import Any

from pymongo import ASCENDING, DESCENDING


REVISION_COLLECTION = "cms_page_revisions"
PAGE_COLLECTION = "site_pages"
OPERATION_COLLECTION = "cms_page_revision_operations"
AUDIT_COLLECTION = "cms_audit_events"

PAGE_REVISION_JSON_SCHEMA = {"bsonType": "object", "required": ["revisionId", "tenantId", "pageId", "pageSlug", "revisionNumber", "state", "snapshot", "checksum", "operation", "createdAt", "createdBy", "retentionClass"], "properties": {"revisionId": {"bsonType": "string"}, "tenantId": {"bsonType": "string"}, "pageId": {"bsonType": "string"}, "pageSlug": {"bsonType": "string"}, "revisionNumber": {"bsonType": "int"}, "state": {"enum": ["draft", "review", "approved", "published", "superseded"]}, "snapshot": {"bsonType": "object"}, "checksum": {"bsonType": "string"}, "retentionClass": {"enum": ["temporary", "archive", "audit"]}}}
CMS_AUDIT_JSON_SCHEMA = {"bsonType": "object", "required": ["eventId", "tenantId", "entityType", "entityId", "action", "actorId", "occurredAt", "correlationId", "result", "retentionClass"], "properties": {"eventId": {"bsonType": "string"}, "tenantId": {"bsonType": "string"}, "pageId": {"bsonType": ["string", "null"]}, "entityType": {"bsonType": "string"}, "entityId": {"bsonType": "string"}, "action": {"bsonType": "string"}, "actorId": {"bsonType": "string"}, "occurredAt": {"bsonType": "date"}, "correlationId": {"bsonType": "string"}, "result": {"enum": ["succeeded", "failed", "queued"]}, "retentionClass": {"enum": ["temporary", "audit"]}, "expiresAt": {"bsonType": ["date", "null"]}}}


def initialize_page_revision_collections(database: Any) -> None:
    """Additive, idempotent tenant initialization with explicit validators."""
    existing = set(database.list_collection_names())
    definitions = ((REVISION_COLLECTION, PAGE_REVISION_JSON_SCHEMA), (AUDIT_COLLECTION, CMS_AUDIT_JSON_SCHEMA))
    for name, schema in definitions:
        if name not in existing:
            database.create_collection(name, validator={"$jsonSchema": schema})
        else:
            try:
                database.command({"collMod": name, "validator": {"$jsonSchema": schema}, "validationLevel": "moderate"})
            except (AttributeError, TypeError):
                # Lightweight test adapters do not implement collMod.
                pass
    ensure_page_revision_indexes(database)


def ensure_page_revision_indexes(database: Any) -> None:
    database[REVISION_COLLECTION].create_index(
        [("tenantId", ASCENDING), ("pageId", ASCENDING), ("revisionNumber", DESCENDING)],
        unique=True,
        name="uq_cms_page_revision_number",
    )
    database[REVISION_COLLECTION].create_index(
        [("tenantId", ASCENDING), ("pageSlug", ASCENDING), ("createdAt", DESCENDING)],
        name="ix_cms_page_revision_history",
    )
    database[REVISION_COLLECTION].create_index(
        [("tenantId", ASCENDING), ("pageId", ASCENDING), ("createdAt", DESCENDING)],
        name="ix_cms_page_revision_page_time",
    )
    database[REVISION_COLLECTION].create_index(
        [("tenantId", ASCENDING), ("revisionId", ASCENDING)], unique=True, name="uq_cms_page_revision_id"
    )
    database[OPERATION_COLLECTION].create_index(
        [("tenantId", ASCENDING), ("operationId", ASCENDING)], unique=True, name="uq_cms_page_revision_operation"
    )
    database[AUDIT_COLLECTION].create_index(
        [("tenantId", ASCENDING), ("entityType", ASCENDING), ("entityId", ASCENDING), ("occurredAt", DESCENDING)],
        name="ix_cms_audit_tenant_entity_time",
    )
    database[AUDIT_COLLECTION].create_index(
        [("tenantId", ASCENDING), ("pageId", ASCENDING), ("occurredAt", DESCENDING)],
        name="ix_cms_audit_tenant_page_time",
    )
    database[AUDIT_COLLECTION].create_index("expiresAt", expireAfterSeconds=0, name="ttl_cms_audit_temporary")


def serialize(document: dict[str, Any] | None) -> dict[str, Any] | None:
    if document is None:
        return None
    result = dict(document)
    result.pop("_id", None)
    return result
