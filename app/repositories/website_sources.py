"""Bounded read models for the selected tenant. No guest, lead or submission queries."""
from bson import ObjectId


class WebsiteSources:
    def __init__(self, database, tenant):
        self.database = database
        self.tenant = tenant

    def scope(self):
        return {
            "tenant_slug": {"$in": [None, self.tenant.slug]},
            "tenantSlug": {"$in": [None, self.tenant.slug]},
            "tenantId": {"$in": [None, self.tenant.id]},
            "tenant_id": {"$in": [None, self.tenant.id]},
            "sampleData": {"$ne": True}, "sample_data": {"$ne": True},
            "isTest": {"$ne": True}, "is_test": {"$ne": True},
            "isDeleted": {"$ne": True}, "is_deleted": {"$ne": True}, "deletedAt": None, "deleted_at": None,
        }

    def forms(self, ids=None):
        query = {**self.scope(), "tenant_slug": self.tenant.slug, "enabled": {"$ne": False}, "settings.enabled": {"$ne": False},
                 "status": {"$nin": ["archived", "deleted", "disabled"]}}
        if ids is not None:
            query["_id"] = {"$in": [ObjectId(i) if ObjectId.is_valid(i) else i for i in ids]}
        rows = self.database["forms"].find(query, {"settings.purpose": 1}).sort("_id", 1).limit(20)
        return [{"id": str(row["_id"]), "leadWorkflow": (row.get("settings") or {}).get("purpose") == "lead_enquiry"}
                for row in rows]

    def listings(self, key):
        collection, status, field = {
            "commerce": ("commerce_products", "active", "name"),
            "travel": ("travel_packages", "active", "title"),
            "portfolio": ("cms_projects", "published", "title"),
            "rental": ("rental_vehicles", "available", "model"),
        }[key]
        rows = self.database[collection].find({**self.scope(), "status": status}, {field: 1}).sort("_id", 1).limit(24)
        return [(str(r["_id"]), r[field]) for r in rows if isinstance(r.get(field), str) and r[field].strip()]

    def properties(self):
        # 'purchase' is a private buyer requirement even if its operational status is active.
        query = {**self.scope(), "status": "active", "transaction_type": {"$in": ["sale", "rent", "lease"]},
                 "title": {"$type": "string", "$regex": r"\S"}}
        fields = {key: 1 for key in (
            "title", "description", "category", "property_type", "transaction_type", "location.locality",
            "location.city", "currency", "listed_price_minor", "bedrooms", "bathrooms", "area_value",
            "area_unit", "amenities", "project_name", "developer_name", "possession_status", "updatedAt",
            "rera_registered", "rera_id", "media.mediaId", "media.media_id",
        )}
        collection = self.database["real_estate_properties"]
        cursor = collection.find(query, fields).sort([("featured", -1), ("createdAt", -1), ("_id", -1)])
        return list(cursor.limit(24)), collection.count_documents(query)
