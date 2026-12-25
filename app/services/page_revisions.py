from datetime import UTC, datetime, timedelta
from hashlib import sha256
import json
from typing import Any
from uuid import uuid4

from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.security import SessionContext
from app.db.mongo import get_runtime_mongo_database
from app.repositories import page_revisions as repository
from app.repositories import platform as platform_repository
from app.services.errors import ConflictError, NotFoundError, ValidationError


TEMPORARY_DRAFT_LIMIT = 20
MILESTONE_STATES = {"review", "approved", "published", "superseded"}
TRANSITIONS = {
    "draft": {"review"},
    "review": {"draft", "approved"},
    "approved": {"draft", "published"},
    "published": {"draft"},
    "superseded": {"draft"},
}


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _database(session: SessionContext):
    if not session.tenant_id or not session.tenant_slug or not session.tenant_db_name:
        raise ValidationError("Select a Business before managing Page versions.")
    database = get_runtime_mongo_database(get_settings(), database_name=session.tenant_db_name)
    repository.initialize_page_revision_collections(database)
    return database


def _checksum(snapshot: dict[str, Any]) -> str:
    encoded = json.dumps(snapshot, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str).encode("utf-8")
    return "sha256:" + sha256(encoded).hexdigest()


def _actor(session: SessionContext) -> str:
    return str(session.user_id or session.email or "unknown")


def _record_audit(database: Any, session: SessionContext, *, page_slug: str, page_id: str | None, action: str,
                  result: str = "succeeded", retention: str = "audit", metadata: dict[str, Any] | None = None) -> None:
    now = datetime.now(UTC)
    event_id = f"cmsaudit_{uuid4().hex}"
    record = {
        "eventId": event_id, "tenantId": str(session.tenant_id), "tenantSlug": session.tenant_slug,
        "pageId": page_id, "entityType": "cms_page", "entityId": page_slug, "action": action,
        "actorId": _actor(session), "occurredAt": now, "correlationId": event_id, "result": result,
        "retentionClass": retention, "metadata": metadata or {},
    }
    if retention == "temporary":
        record["expiresAt"] = now + timedelta(days=90)
    database[repository.AUDIT_COLLECTION].insert_one(record)


def list_audit_events(session: SessionContext, page_slug: str, limit: int = 50, before: str | None = None) -> dict[str, Any]:
    database = _database(session)
    query: dict[str, Any] = {"tenantId": str(session.tenant_id), "entityType": "cms_page", "entityId": page_slug}
    if before:
        try: query["occurredAt"] = {"$lt": datetime.fromisoformat(before.replace("Z", "+00:00"))}
        except ValueError as exc: raise ValidationError("Audit cursor must be an ISO timestamp.") from exc
    rows = list(database[repository.AUDIT_COLLECTION].find(query, {"_id": 0}).sort("occurredAt", -1).limit(limit))
    for row in rows:
        if isinstance(row.get("occurredAt"), datetime): row["occurredAt"] = row["occurredAt"].isoformat()
        if isinstance(row.get("expiresAt"), datetime): row["expiresAt"] = row["expiresAt"].isoformat()
    return {"pageSlug": page_slug, "items": rows, "nextBefore": rows[-1]["occurredAt"] if len(rows) == limit else None}


def _page_query(session: SessionContext, page_slug: str) -> dict[str, Any]:
    return {"tenant_slug": session.tenant_slug, "document_key": page_slug}


def _find_head(database: Any, session: SessionContext, page_slug: str) -> dict[str, Any] | None:
    return database[repository.PAGE_COLLECTION].find_one(_page_query(session, page_slug)) or database[repository.PAGE_COLLECTION].find_one({"slug": page_slug})


def _head_filter(session: SessionContext, page_slug: str, head: dict[str, Any] | None) -> dict[str, Any]:
    return {"_id": head["_id"]} if head and head.get("_id") is not None else _page_query(session, page_slug)


def _revision_query(session: SessionContext, page_slug: str) -> dict[str, Any]:
    return {"tenantId": str(session.tenant_id), "pageSlug": page_slug}


def _legacy_snapshot(page_slug: str, page: dict[str, Any]) -> dict[str, Any]:
    payload = dict(page.get("payload") or page)
    return {
        "title": payload.get("title") or page_slug.replace("-", " ").title(),
        "seo_title": payload.get("seo_title") or payload.get("metaTitle"),
        "seo_description": payload.get("seo_description") or payload.get("metaDescription"),
        "route_path": payload.get("route_path") or payload.get("route") or f"/{page_slug}",
        "layout": payload.get("layout") or "content",
        "blocks": payload.get("blocks") or payload.get("content") or [],
    }


def _ensure_baseline(session: SessionContext, page_slug: str) -> tuple[dict[str, Any], dict[str, Any] | None]:
    database = _database(session)
    head = _find_head(database, session, page_slug)
    if head and head.get("currentRevisionId"):
        # A revision inserted before a failed head CAS is pending evidence, not
        # current content. Never adopt the highest sequence as authoritative.
        current = database[repository.REVISION_COLLECTION].find_one({**_revision_query(session, page_slug), "revisionId": head["currentRevisionId"]})
        if not current:
            raise ConflictError("PAGE_REVISION_UNCERTAIN: The current revision requires reconciliation.")
        return head, repository.serialize(current)
    latest_rows = list(database[repository.REVISION_COLLECTION].find(_revision_query(session, page_slug)).sort("revisionNumber", -1).limit(1))
    latest = latest_rows[0] if latest_rows else None
    if latest:
        return head or {}, repository.serialize(latest)
    if not head:
        return {}, None
    snapshot = _legacy_snapshot(page_slug, head)
    now = _now()
    state = "published" if str((head.get("payload") or head).get("status")) in {"live", "published"} or (head.get("payload") or head).get("isPublished") else "draft"
    revision_id = f"pagerev_{uuid4().hex}"
    baseline = {
        "revisionId": revision_id, "tenantId": str(session.tenant_id), "tenantSlug": session.tenant_slug,
        "pageSlug": page_slug, "pageId": str((head.get("payload") or {}).get("id") or f"{session.tenant_slug}:{page_slug}"),
        "revisionNumber": 1, "state": state, "snapshot": snapshot, "checksum": _checksum(snapshot),
        "parentRevisionId": None, "operation": "legacy_baseline", "name": "Imported baseline",
        "reason": "Existing Page adopted into governed version history.", "createdAt": now, "createdBy": _actor(session),
        "retentionClass": "audit", "archivedAt": None,
    }
    database[repository.REVISION_COLLECTION].insert_one(baseline)
    _record_audit(database, session, page_slug=page_slug, page_id=baseline["pageId"], action="page_versioning_enabled", metadata={"baselineRevisionId": revision_id})
    database[repository.PAGE_COLLECTION].update_one(_head_filter(session, page_slug, head), {"$set": {
        "headVersion": 1, "currentRevisionId": revision_id,
        "publishedRevisionId": revision_id if state == "published" else None,
        "versioningAvailable": True,
    }})
    return _find_head(database, session, page_slug) or head, repository.serialize(baseline)


def _current(session: SessionContext, page_slug: str) -> tuple[Any, dict[str, Any], dict[str, Any]]:
    database = _database(session)
    head, latest = _ensure_baseline(session, page_slug)
    if not latest:
        raise NotFoundError(f"Page '{page_slug}' was not found.")
    return database, head, latest


def _assert_expected(head: dict[str, Any], latest: dict[str, Any], expected_head_version: int | None, expected_checksum: str | None) -> None:
    if expected_head_version is not None and int(head.get("headVersion") or latest["revisionNumber"]) != expected_head_version:
        raise ConflictError("PAGE_REVISION_CONFLICT: Page history changed; refresh and compare before saving.")
    if expected_checksum and latest.get("checksum") != expected_checksum:
        raise ConflictError("PAGE_REVISION_CONFLICT: The source revision checksum is stale.")


def _insert_revision(database: Any, session: SessionContext, page_slug: str, *, snapshot: dict[str, Any], state: str,
                     parent: dict[str, Any] | None, operation: str, reason: str | None, name: str | None,
                     restored_from: str | None = None) -> dict[str, Any]:
    next_number = int(parent.get("revisionNumber") or 0) + 1 if parent else 1
    revision = {
        "revisionId": f"pagerev_{uuid4().hex}", "tenantId": str(session.tenant_id), "tenantSlug": session.tenant_slug,
        "pageSlug": page_slug, "pageId": str(parent.get("pageId") if parent else f"{session.tenant_slug}:{page_slug}"),
        "revisionNumber": next_number, "state": state, "snapshot": snapshot, "checksum": _checksum(snapshot),
        "parentRevisionId": parent.get("revisionId") if parent else None, "restoredFromRevisionId": restored_from,
        "operation": operation, "name": name, "reason": reason, "createdAt": _now(), "createdBy": _actor(session),
        "retentionClass": "audit" if operation == "manual_snapshot" or state in MILESTONE_STATES else "temporary",
        "archivedAt": None,
    }
    database[repository.REVISION_COLLECTION].insert_one(revision)
    return repository.serialize(revision) or revision


def _prune_temporary_drafts(database: Any, session: SessionContext, page_slug: str) -> None:
    query = {**_revision_query(session, page_slug), "retentionClass": "temporary", "state": "draft"}
    rows = list(database[repository.REVISION_COLLECTION].find(query).sort("revisionNumber", -1))
    for row in rows[TEMPORARY_DRAFT_LIMIT:]:
        database[repository.REVISION_COLLECTION].update_one({"_id": row["_id"]}, {"$set": {"archivedAt": _now(), "retentionClass": "archive"}})
    if len(rows) > TEMPORARY_DRAFT_LIMIT:
        _record_audit(database, session, page_slug=page_slug, page_id=str(rows[0].get("pageId") or ""), action="temporary_drafts_archived", retention="temporary", metadata={"archivedCount": len(rows) - TEMPORARY_DRAFT_LIMIT, "activeLimit": TEMPORARY_DRAFT_LIMIT})


def list_revisions(session: SessionContext, page_slug: str, limit: int = 100, before_revision: int | None = None) -> dict[str, Any]:
    database = _database(session)
    head, _ = _ensure_baseline(session, page_slug)
    if not head:
        raise NotFoundError(f"Page '{page_slug}' was not found.")
    query = _revision_query(session, page_slug)
    if before_revision is not None:
        query["revisionNumber"] = {"$lt": before_revision}
    rows = [repository.serialize(row) for row in database[repository.REVISION_COLLECTION].find(query, {"_id": 0, "snapshot": 0}).sort("revisionNumber", -1).limit(limit)]
    for row in rows:
        if row and row.get("state") == "published" and row.get("revisionId") != head.get("publishedRevisionId"):
            row["state"] = "superseded"
    return {"pageSlug": page_slug, "headVersion": int(head.get("headVersion") or 1), "currentRevisionId": head.get("currentRevisionId"), "publishedRevisionId": head.get("publishedRevisionId"), "nextBeforeRevision": rows[-1]["revisionNumber"] if len(rows) == limit else None, "retention": {"temporaryDraftLimit": TEMPORARY_DRAFT_LIMIT, "milestonesImmutable": True, "restoreCreatesRevision": True}, "items": rows}


def get_revision(session: SessionContext, page_slug: str, revision_id: str) -> dict[str, Any]:
    database = _database(session)
    row = database[repository.REVISION_COLLECTION].find_one({**_revision_query(session, page_slug), "revisionId": revision_id})
    if not row:
        raise NotFoundError("Page revision was not found.")
    return repository.serialize(row) or {}


def save_draft(session: SessionContext, page_slug: str, snapshot: dict[str, Any], *, expected_head_version: int | None,
               expected_checksum: str | None, reason: str | None, name: str | None, manual: bool = False) -> dict[str, Any]:
    database = _database(session)
    head, latest = _ensure_baseline(session, page_slug)
    if latest:
        _assert_expected(head, latest, expected_head_version, expected_checksum)
    revision = _insert_revision(database, session, page_slug, snapshot=snapshot, state="draft", parent=latest,
                                operation="manual_snapshot" if manual else "draft_saved", reason=reason, name=name)
    head_updates = {
        "tenant_slug": session.tenant_slug, "document_key": page_slug, "slug": page_slug,
        "pageId": str(head.get("pageId") or f"{session.tenant_slug}:{page_slug}"), "status": "draft",
        "currentRevisionId": revision["revisionId"], "headVersion": revision["revisionNumber"], "versioningAvailable": True,
        "updatedAt": _now(),
    }
    if head.get("publishedRevisionId"):
        head_updates["status"] = "changed"
    database[repository.PAGE_COLLECTION].update_one(_head_filter(session, page_slug, head), {"$set": head_updates}, upsert=True)
    _prune_temporary_drafts(database, session, page_slug)
    return revision


def transition(db: Session, session: SessionContext, page_slug: str, target: str, *, expected_head_version: int,
               expected_checksum: str, reason: str) -> dict[str, Any]:
    database, head, latest = _current(session, page_slug)
    _assert_expected(head, latest, expected_head_version, expected_checksum)
    has_map = any(isinstance(block, dict) and block.get("type") == "business-map"
                  for block in latest["snapshot"].get("blocks", []))
    if target == "published" and has_map and (
        "publishing.pages.publish" not in (session.permissions or []) or session.role_context_role
        or not session.user_id or session.role in {"guest", "customer"}
    ):
        raise ValidationError("Publishing a Business Map block requires page publication access.")
    if target not in TRANSITIONS.get(str(latest["state"]), set()):
        raise ConflictError(f"Cannot transition Page revision from {latest['state']} to {target}.")
    revision = _insert_revision(database, session, page_slug, snapshot=dict(latest["snapshot"]), state=target, parent=latest,
                                operation=f"transition_{target}", reason=reason, name=None)
    updates: dict[str, Any] = {"currentRevisionId": revision["revisionId"], "headVersion": revision["revisionNumber"], "updatedAt": _now()}
    if target == "published":
        previous_published = head.get("publishedRevisionId")
        updates["publishedRevisionId"] = revision["revisionId"]
        updates["status"] = "published"
        if has_map:
            updates["isPublished"] = True
    database[repository.PAGE_COLLECTION].update_one(_head_filter(session, page_slug, head), {"$set": updates})
    if target == "published":
        # PostgreSQL receives only the consequential control-plane boundary.
        # Draft/review/approval history is already immutable tenant-local metadata.
        platform_repository.create_audit_event(db, tenant_id=str(session.tenant_id), actor_user_id=_actor(session), action="publishing.page.published", subject_type="page_revision", subject_id=revision["revisionId"], metadata_json={"pageSlug": page_slug, "beforeRevisionId": latest["revisionId"], "beforeChecksum": latest["checksum"], "afterRevisionId": revision["revisionId"], "afterChecksum": revision["checksum"], "correlationId": revision["revisionId"], "result": "succeeded"})
        platform_repository.enqueue_outbox_event(db, tenant_id=str(session.tenant_id), aggregate_id=page_slug, event_name="publishing.content.published", payload_json={"contract": "publishing.content.published/v2", "page_slug": page_slug, "revisionId": revision["revisionId"], "previousRevisionId": head.get("publishedRevisionId"), "checksum": revision["checksum"], "route_path": revision["snapshot"].get("route_path")})
        _record_audit(database, session, page_slug=page_slug, page_id=revision["pageId"], action="publication_propagation_queued", result="queued", metadata={"revisionId": revision["revisionId"], "checksum": revision["checksum"]})
    db.commit()
    from app.services.publishing import _invalidate_publishing_pages_cache
    _invalidate_publishing_pages_cache(str(session.tenant_slug), page_slug)
    return revision


def restore_as_draft(session: SessionContext, page_slug: str, target_revision_id: str, *, expected_head_version: int,
                     expected_checksum: str, reason: str, name: str | None) -> dict[str, Any]:
    database, head, latest = _current(session, page_slug)
    _assert_expected(head, latest, expected_head_version, expected_checksum)
    target = get_revision(session, page_slug, target_revision_id)
    revision = _insert_revision(database, session, page_slug, snapshot=dict(target["snapshot"]), state="draft", parent=latest,
                                operation="restore", reason=reason, name=name, restored_from=target_revision_id)
    database[repository.PAGE_COLLECTION].update_one(_head_filter(session, page_slug, head), {"$set": {"currentRevisionId": revision["revisionId"], "headVersion": revision["revisionNumber"], "updatedAt": _now()}})
    _prune_temporary_drafts(database, session, page_slug)
    return revision


def compare_revisions(session: SessionContext, page_slug: str, base_id: str, target_id: str) -> dict[str, Any]:
    base = get_revision(session, page_slug, base_id)
    target = get_revision(session, page_slug, target_id)
    before, after = base["snapshot"], target["snapshot"]
    fields = sorted(set(before) | set(after))
    changes = [{"path": field, "before": before.get(field), "after": after.get(field)} for field in fields if before.get(field) != after.get(field)]
    return {"pageSlug": page_slug, "base": {"revisionId": base_id, "revisionNumber": base["revisionNumber"]}, "target": {"revisionId": target_id, "revisionNumber": target["revisionNumber"]}, "changes": changes, "changed": bool(changes)}


def initialize_module_draft(database, session, head, key):
    """Recover the same baseline after a competing insert or interrupted setup."""
    slug = head["document_key"]
    snapshot = _legacy_snapshot(slug, head)
    revision_id = "pagerev_" + key[:32]
    query = {"_id":revision_id, "tenantId":str(session.tenant_id), "pageSlug":slug}
    baseline = dict(query, revisionId=revision_id, tenantSlug=session.tenant_slug, pageId=head["pageId"],
                    revisionNumber=1, state="draft", snapshot=snapshot, checksum=_checksum(snapshot),
                    parentRevisionId=None, operation="module_draft", name="Module draft",
                    reason="Business Map setup", createdAt=head["createdAt"].isoformat(),
                    createdBy=head["createdBy"], retentionClass="audit", archivedAt=None)
    database[repository.REVISION_COLLECTION].update_one(query, {"$setOnInsert":baseline}, upsert=True)
    saved = database[repository.REVISION_COLLECTION].find_one(query)
    if not saved or saved["checksum"] != baseline["checksum"]:
        raise ConflictError("Page changed during setup.")
    database[repository.PAGE_COLLECTION].update_one(
        {"_id":head["_id"], "tenant_slug":session.tenant_slug,"document_key":slug, "currentRevisionId":None},
        {"$set":{"headVersion":1,"currentRevisionId":revision_id,"publishedRevisionId":None,"versioningAvailable":True}})


def withdraw_module_page(database, session, head):
    """Withdraw only the linked page. Preserve newer drafts and every revision."""
    published = head["publishedRevisionId"]
    updates = {"publishedRevisionId":None, "status":"draft", "isPublished":False, "updatedAt":_now()}
    if head["currentRevisionId"] == published:
        current = database[repository.REVISION_COLLECTION].find_one({
            **_revision_query(session,head["document_key"]), "revisionId":published, "state":"published"})
        if not current:
            raise ConflictError("Page publication requires reconciliation.")
        draft = _insert_revision(database,session,head["document_key"],snapshot=current["snapshot"],state="draft",
                                 parent=current,operation="withdraw_publication",reason="Withdraw Business Map page",name=None)
        updates.update(currentRevisionId=draft["revisionId"], headVersion=draft["revisionNumber"])
    result = database[repository.PAGE_COLLECTION].update_one(
        {"_id":head["_id"], "tenant_slug":session.tenant_slug, "currentRevisionId":head["currentRevisionId"],
         "publishedRevisionId":published},
        {"$set":updates,"$push":{"publicationHistory":{"action":"withdraw","actor":_actor(session),
                 "publishedRevisionId":published,"at":_now()}}})
    if not result.matched_count:
        raise ConflictError("Page changed. Reload the page.")
    from app.services.publishing import _invalidate_publishing_pages_cache
    _invalidate_publishing_pages_cache(str(session.tenant_slug), head["document_key"])
