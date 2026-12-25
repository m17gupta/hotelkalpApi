"""Scoped single-document writes. A revision conflict requires a fresh read."""

from datetime import UTC, datetime

from pymongo.errors import DuplicateKeyError
from sqlalchemy import select

from app.core.config import get_settings
from app.db.models import BusinessAllocationModel, BusinessLifecycleModel, TenantModel
from app.db.mongo import get_runtime_mongo_database
from app.services.errors import ConflictError, NotFoundError


def resolve(db, slug, session=None, *, website=False):
    if session is not None and (
        not session.user_id
        or session.role in {"guest", "customer"}
        or session.role_context_role
        or session.tenant_slug != slug
        or not session.tenant_id
    ):
        raise PermissionError("Business access required")
    tenant = db.scalar(select(TenantModel).where(TenantModel.slug == slug))
    if not tenant or not tenant.mongo_db_name:
        raise NotFoundError("Map unavailable")
    if session is not None and (
        session.tenant_id != tenant.id or session.tenant_db_name != tenant.mongo_db_name
    ):
        raise PermissionError("Business access required")
    state = db.get(BusinessLifecycleModel, tenant.id)
    row = db.get(BusinessAllocationModel, tenant.id)
    if (
        (state and state.status != "active")
        or not row
        or (row.modules_json or {}).get("map.workspace") is not True
    ):
        raise NotFoundError("Map unavailable")
    features = row.features_json or {}
    if website and (
        row.modules_json.get("cms.workspace") is not True
        or features.get("cms.website") is not True
    ):
        raise NotFoundError("Website pages unavailable")
    flags = {
        key: features.get("map." + key) is True
        for key in ("directions", "nearby", "3d")
    }
    database = get_runtime_mongo_database(
        get_settings(), database_name=tenant.mongo_db_name
    )
    return tenant, database, flags


def read(database, tenant, *, public=False):
    fields = {"public": 1} if public else {"history": 0}
    return database["business_maps"].find_one({"_id": tenant.id}, fields) or {}


def save(database, tenant, session, revision, changes, action):
    try:
        result = database["business_maps"].update_one(
            {"_id": tenant.id, "revision": revision},
            {
                "$inc": {"revision": 1},
                "$set": changes,
                "$push": {
                    "history": {
                        "actor": session.user_id,
                        "action": action,
                        "at": datetime.now(UTC),
                        "revision": revision + 1,
                    }
                },
            },
            upsert=revision == 0,
        )
        if result.matched_count or result.upserted_id is not None:
            return {"revision": revision + 1}
    except DuplicateKeyError:
        pass
    raise ConflictError("Map changed. Reload before saving.")
