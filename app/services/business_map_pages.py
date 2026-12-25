"""Idempotent CMS draft provisioning and live, tenant-scoped block resolution."""

import hashlib
import logging
from datetime import UTC, datetime

from bson import ObjectId
from pymongo.errors import DuplicateKeyError

from app.db.models import TenantModel
from app.repositories import business_map as store
from app.repositories import page_revisions as revisions
from app.schemas.cms import PageBlock, PageCreate
from app.services import page_revisions
from app.services.errors import NotFoundError

log = logging.getLogger(__name__)
SPECS = {
    "location": ("location", "How to reach us"),
    "nearby": ("nearby-places", "Nearby places"),
}


def _available_slug(database, base):
    for index in range(1, 101):
        slug = base if index == 1 else f"{base}-{index}"
        paths = [slug, "/" + slug, "/" + slug + "/", slug + "/"]
        query = {
            "$or": [
                {field: {"$in": paths}}
                for field in (
                    "slug",
                    "document_key",
                    "route_path",
                    "route",
                    "payload.slug",
                    "payload.route_path",
                    "payload.route",
                )
            ]
        }
        if not any(
            database[name].find_one(query, {"_id": 1})
            for name in ("site_pages", "pages")
        ) and not database["cms_page_revisions"].find_one(
            {
                "$or": [
                    {"pageSlug": {"$in": paths}},
                    {"snapshot.route_path": {"$in": paths}},
                ]
            },
            {"_id": 1},
        ):
            return slug
    raise ValueError("No free map page path")


def _identity(tenant, view):
    return hashlib.sha256(f"map.workspace:{tenant.id}:{view}".encode()).hexdigest()


def linked_page(database, tenant, view, actor=None):
    key = _identity(tenant, view)
    oid = ObjectId(key[:24])
    collection = database[revisions.PAGE_COLLECTION]
    head = collection.find_one({"_id": oid})
    if head is None and actor:
        # A deleted linked page needs a deliberate recovery decision.
        if database[revisions.REVISION_COLLECTION].find_one(
            {"tenantId": tenant.id, "revisionId": "pagerev_" + key[:32]}
        ):
            return None
        base, title = SPECS[view]
        slug = _available_slug(database, base)
        now = datetime.now(UTC)
        block = PageBlock(
            id="business-map-" + view,
            type="business-map",
            adminTitle=title,
            props={"view": view},
            dataSource={"module": "map.workspace"},
        )
        doc = PageCreate(
            title={"en": title},
            slug=slug,
            status="draft",
            content=[block],
            provenance={"source": "map.workspace", "view": view},
        ).model_dump()
        doc.update(
            _id=oid,
            tenant_slug=tenant.slug,
            document_key=slug,
            createdAt=now,
            updatedAt=now,
            createdBy=actor.user_id,
            pageId=f"{tenant.slug}:{slug}",
            mapBinding={"tenantId": tenant.id, "view": view},
        )
        try:
            collection.insert_one(doc)
        except DuplicateKeyError:
            if not collection.find_one({"_id": oid}):
                raise
        head = collection.find_one({"_id": oid})
    if head:
        if (
            head.get("tenant_slug") != tenant.slug
            or head.get("mapBinding") != {"tenantId": tenant.id, "view": view}
            or head.get("slug") != head.get("document_key")
        ):
            raise NotFoundError("CMS binding unavailable")
        if actor and not head.get("currentRevisionId"):
            page_revisions.initialize_module_draft(database, actor, head, key)
            head = collection.find_one({"_id": oid})
    return head


def _revision(database, tenant, head, pointer):
    if not head or not head.get(pointer) or not head.get("pageId"):
        return None
    return database[revisions.REVISION_COLLECTION].find_one(
        {
            "tenantId": str(tenant.id),
            "pageSlug": head["document_key"],
            "pageId": head["pageId"],
            "revisionId": head[pointer],
        }
    )


def _has_block(revision, view):
    return bool(
        revision
        and any(
            isinstance(b, dict)
            and b.get("enabled", True) is True
            and b.get("type") == "business-map"
            and isinstance(b.get("props"), dict)
            and b["props"].get("view") == view
            and isinstance(b.get("dataSource"), dict)
            and b.get("dataSource", {}).get("module") == "map.workspace"
            for b in revision["snapshot"].get("blocks", [])
        )
    )


def published(database, tenant, view, page=None):
    head = (
        linked_page(database, tenant, view)
        if not page
        else database[revisions.PAGE_COLLECTION].find_one(
            {"tenant_slug": tenant.slug, "document_key": page}
        )
    )
    if (
        not head
        or head.get("isPublished") is False
        or head.get("status") not in ("published", "live", "changed")
    ):
        return None
    revision = _revision(database, tenant, head, "publishedRevisionId")
    if (
        not revision
        or revision.get("state") != "published"
        or revision.get("operation") != "transition_published"
        or not _has_block(revision, view)
    ):
        return None
    title = revision["snapshot"].get("title")
    if isinstance(title, dict):
        title = title.get("en")
    return {
        "slug": head["document_key"],
        "title": title or SPECS[view][1],
        "version": revision["revisionNumber"],
    }


def pages(database, tenant, flags, actor=None):
    result = []
    for view, (_, title) in SPECS.items():
        if view == "nearby" and not flags["nearby"]:
            continue
        head = linked_page(database, tenant, view, actor)
        current = _revision(database, tenant, head, "currentRevisionId")
        live = published(database, tenant, view)
        status = "pending" if head else "missing"
        if not head and database[revisions.REVISION_COLLECTION].find_one(
            {
                "tenantId": tenant.id,
                "revisionId": "pagerev_" + _identity(tenant, view)[:32],
            }
        ):
            status = "removed"
        if current:
            status = current["state"] if _has_block(current, view) else "block missing"
            if status == "published" and not live:
                status = "inactive"
        result.append(
            {
                "view": view,
                "title": title,
                "slug": head["document_key"] if head else None,
                "status": status,
                "publishedVersion": live["version"] if live else None,
                "revisionId": current["revisionId"] if current else None,
                "version": current["revisionNumber"] if current else None,
                "checksum": current["checksum"] if current else None,
            }
        )
    return result


def after_hotel_place(db, session):
    """The place is already saved. Reconcile only its linked draft, never map data."""
    from fastapi import HTTPException
    from app.core.business_scope import active_business
    from app.db.models import BusinessAllocationModel
    from app.services.capability_policy import require_tenant_capability
    from app.services.business_allocations import require_module

    try:
        tenant = active_business(db, session, "publishing.pages.read", "publishing.pages.manage",
                                 "hotel.properties.manage")
        allocation = db.get(BusinessAllocationModel, tenant.id)
        if (not allocation or (allocation.modules_json or {}).get("hotel.nearby") is not True
                or (allocation.features_json or {}).get("hotel.nearby.places") is not True):
            return {"state": "unavailable"}
        require_module(db, tenant.id, "hotel.nearby")
        tenant, database, flags = store.resolve(db, tenant.slug, session, website=True)
        if not flags["nearby"]:
            return {"state": "unavailable"}
        require_tenant_capability(db, session, "website")
        head = linked_page(database, tenant, "nearby", session)
        if not head:
            return {"state": "removed"}
        return {"state": "linked" if head.get("currentRevisionId") else "pending", "slug": head["document_key"]}
    except (HTTPException, PermissionError, NotFoundError):
        return {"state": "unavailable"}
    except Exception as exc:
        log.warning("Hotel place saved, map draft pending (%s)", type(exc).__name__)
        return {"state": "pending"}


def after_allocation(db, session, tenant_id, updated, *, platform=False):
    if updated.get("modules", {}).get("map.workspace") is not True:
        return {"state": "disabled"}
    permissions = session.permissions or []
    if (
        not session.user_id
        or getattr(session, "role_context_role", None)
        or session.role in ("guest", "customer")
        or "publishing.pages.manage" not in permissions
        or "publishing.pages.read" not in permissions
        or (
            platform
            and (
                "platform.tenants.manage" not in permissions
                or session.role
                not in {"platform_owner", "platform_admin", "super_admin"}
            )
        )
        or (not platform and session.tenant_id != tenant_id)
    ):
        return {"state": "permission_required"}
    if (
        updated["modules"].get("cms.workspace") is not True
        or updated.get("features", {}).get("cms.website") is not True
    ):
        return {"state": "cms_required"}
    try:
        target = db.get(TenantModel, tenant_id)
        actor = session.model_copy(
            update={
                "tenant_id": target.id,
                "tenant_slug": target.slug,
                "tenant_db_name": target.mongo_db_name,
            }
        )
        tenant, database, flags = store.resolve(db, target.slug, actor, website=True)
        items = pages(database, tenant, flags, actor)
        return {
            "state": "pending"
            if any(p["status"] in ("pending", "missing", "removed") for p in items)
            else "ready",
            "pages": items,
        }
    except Exception as exc:  # noqa: BLE001 - SQL is committed. Reconcile any CMS failure separately.
        # SQL committed separately. Reconcile missing pages without replaying allocation.
        log.warning("Map CMS sync pending (%s)", type(exc).__name__)
        return {"state": "pending"}
