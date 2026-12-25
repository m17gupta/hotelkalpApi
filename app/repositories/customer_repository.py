from datetime import datetime, UTC
from typing import Any, Optional
from bson import ObjectId
from pymongo.database import Database
from pymongo.errors import PyMongoError
from app.db.mongo_serialization import serialize_mongo

COLLECTION_NAME = "customers"


def _to_object_id(id_str: str) -> ObjectId | str:
    """Safely convert a string to BSON ObjectId, returning original string if invalid."""
    if isinstance(id_str, ObjectId):
        return id_str
    if not isinstance(id_str, str):
        return id_str
    try:
        if ObjectId.is_valid(id_str):
            return ObjectId(id_str)
    except Exception:
        pass
    return id_str


def ensure_customer_indexes(db: Database) -> None:
    """Ensure optimized indexes on the customers collection."""
    try:
        collection = db[COLLECTION_NAME]
        collection.create_index([("email", 1), ("tenant_id", 1)], unique=True)
        collection.create_index([("tenant_id", 1)])
        collection.create_index([("created_at", -1)])
    except PyMongoError:
        pass


def find_customer_by_id(db: Database, customer_id: str) -> Optional[dict[str, Any]]:
    """Retrieve a single customer document by _id."""
    doc = db[COLLECTION_NAME].find_one({"_id": _to_object_id(customer_id)})
    return serialize_mongo(doc) if doc else None


def find_customer_by_email(db: Database, email: str, tenant_id: Optional[str] = None) -> Optional[dict[str, Any]]:
    """Retrieve a customer document by email (case-insensitive) and optionally tenant_id."""
    normalized_email = (email or "").strip().lower()
    query: dict[str, Any] = {"email": normalized_email}
    if tenant_id:
        query["tenant_id"] = str(tenant_id)
    doc = db[COLLECTION_NAME].find_one(query)
    return serialize_mongo(doc) if doc else None


def create_customer(db: Database, data: dict[str, Any]) -> dict[str, Any]:
    """Insert a new customer document into the tenant MongoDB collection."""
    doc = dict(data)
    now = datetime.now(UTC)
    
    # Ensure native ObjectId for primary key
    if "_id" not in doc and "id" not in doc:
        doc["_id"] = ObjectId()
    elif "id" in doc and "_id" not in doc:
        doc["_id"] = _to_object_id(doc.pop("id"))

    if "email" in doc:
        doc["email"] = str(doc["email"]).strip().lower()
    if "role" not in doc:
        doc["role"] = "customer"
    if "status" not in doc:
        doc["status"] = "active"
    if "addresses" not in doc:
        doc["addresses"] = []
    if "wishlist" not in doc:
        doc["wishlist"] = []
    if "created_at" not in doc and "createdAt" not in doc:
        doc["created_at"] = now
    if "updated_at" not in doc and "updatedAt" not in doc:
        doc["updated_at"] = now

    db[COLLECTION_NAME].insert_one(doc)
    return serialize_mongo(doc)


def update_customer(db: Database, customer_id: str, update_data: dict[str, Any]) -> Optional[dict[str, Any]]:
    """Update a customer document by _id."""
    update = dict(update_data)
    update.pop("_id", None)
    update.pop("id", None)
    update["updated_at"] = datetime.now(UTC)

    if "email" in update:
        update["email"] = str(update["email"]).strip().lower()

    res = db[COLLECTION_NAME].find_one_and_update(
        {"_id": _to_object_id(customer_id)},
        {"$set": update},
        return_document=True,
    )
    return serialize_mongo(res) if res else None


def update_customer_wishlist(
    db: Database,
    customer_id: str,
    product_id: str,
    *,
    add: bool,
) -> Optional[dict[str, Any]]:
    operation = {"$addToSet": {"wishlist": product_id}} if add else {"$pull": {"wishlist": product_id}}
    operation["$set"] = {"updated_at": datetime.now(UTC)}
    doc = db[COLLECTION_NAME].find_one_and_update(
        {"_id": _to_object_id(customer_id)},
        operation,
        return_document=True,
    )
    return serialize_mongo(doc) if doc else None


def delete_customer(db: Database, customer_id: str) -> bool:
    """Delete a customer document by _id."""
    res = db[COLLECTION_NAME].delete_one({"_id": _to_object_id(customer_id)})
    return res.deleted_count > 0


def list_customers(
    db: Database,
    tenant_id: Optional[str] = None,
    skip: int = 0,
    limit: int = 50,
    search: Optional[str] = None,
) -> tuple[list[dict[str, Any]], int]:
    """List customer documents with pagination and optional search filter."""
    query: dict[str, Any] = {}
    if tenant_id:
        query["tenant_id"] = str(tenant_id)

    if search and search.strip():
        import re

        s = re.escape(search.strip())
        query["$or"] = [
            {"email": {"$regex": s, "$options": "i"}},
            {"name": {"$regex": s, "$options": "i"}},
            {"first_name": {"$regex": s, "$options": "i"}},
            {"last_name": {"$regex": s, "$options": "i"}},
            {"phone": {"$regex": s, "$options": "i"}},
        ]

    total = db[COLLECTION_NAME].count_documents(query)
    cursor = (
        db[COLLECTION_NAME]
        .find(query)
        .sort([("created_at", -1), ("createdAt", -1)])
        .skip(skip)
        .limit(limit)
    )
    docs = [serialize_mongo(d) for d in cursor]
    return docs, total
