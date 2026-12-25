"""Narrow CMS port: read a selected revision and save one reviewed plain-text draft.

Uses existing Page revision/operation/audit collections. A partial Mongo write is
uncertain, never silently retried; immutable operation identity enables readback.
"""
from copy import deepcopy
from datetime import UTC, datetime
from hashlib import sha256
import json
from uuid import uuid4

from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError, PyMongoError
from app.db.mongo import get_runtime_mongo_database
from app.repositories import page_revisions as repo
from app.services.page_revisions import _checksum


def database(svc):
    return get_runtime_mongo_database(svc.settings, database_name=svc.tenant.mongo_db_name)


def source(svc, slug):
    db = database(svc)
    head = db[repo.PAGE_COLLECTION].find_one({"tenant_slug": svc.tenant.slug, "document_key": slug})
    if not head:
        raise HTTPException(404, "The selected page is not available in this business.")
    revision = db[repo.REVISION_COLLECTION].find_one({"tenantId": svc.tenant_id, "pageSlug": slug, "revisionId": head.get("currentRevisionId")})
    if not revision or not head.get("headVersion"):
        raise HTTPException(409, "Save a versioned draft in Website settings before requesting AI assistance.")
    if revision["checksum"] != _checksum(revision["snapshot"]):
        raise HTTPException(409, "The page revision could not be verified. Reload the Website editor.")
    return head, revision


def pages(svc):
    # Read-only: do not create baselines, indexes or migration state from GET.
    rows = database(svc)[repo.PAGE_COLLECTION].find({"tenant_slug": svc.tenant.slug}, {"document_key": 1, "currentRevisionId": 1, "headVersion": 1}).sort("document_key", 1).limit(100)
    return [{"pageSlug": row["document_key"], "revisionId": row.get("currentRevisionId"), "versioned": bool(row.get("currentRevisionId") and row.get("headVersion"))} for row in rows if row.get("document_key")]


def field(value, language):
    if isinstance(value, dict):
        if language not in value:
            raise HTTPException(409, "The selected language is not present in this CMS record. Configure it in the Website editor first.")
        value = value[language]
    if value is None:
        return ""
    if not isinstance(value, str):
        raise HTTPException(409, "This CMS content shape is not supported for AI drafting.")
    return value


def projection(svc, slug, language, block_id=None):
    head, revision = source(svc, slug)
    snapshot = revision["snapshot"]
    block = None
    if block_id:
        matches = [b for b in snapshot.get("blocks", []) if isinstance(b, dict) and b.get("id") == block_id and b.get("kind") == "rich_text"]
        if len(matches) != 1:
            raise HTTPException(422, "Select one existing plain-text content block.")
        block = matches[0]
    result = {"pageSlug": slug, "revisionId": revision["revisionId"], "checksum": revision["checksum"], "headVersion": head["headVersion"],
        "title": field(snapshot.get("title"), language), "seoTitle": field(snapshot.get("seo_title"), language),
        "seoDescription": field(snapshot.get("seo_description"), language), "blockId": block_id,
        "bodyText": field(block.get("body"), language) if block else None}
    if len(result["title"]) > 255 or len(result["seoTitle"]) > 255 or len(result["seoDescription"]) > 2000 or len(result["bodyText"] or "") > 6000:
        raise HTTPException(422, "The selected content is too large for this bounded draft. Shorten the selected field first.")
    return result


def translation_targets(svc, slug, source_language, block_id=None):
    """Translate only already-owned locale slots; never turn plain text into a locale map."""
    _, revision = source(svc, slug)
    snapshot = revision["snapshot"]
    values = [snapshot.get(key) for key in ("title", "seo_title", "seo_description")]
    if block_id:
        block = next((b for b in snapshot.get("blocks", []) if b.get("id") == block_id and b.get("kind") == "rich_text"), None)
        values.append(block.get("body") if block else None)
    if any(not isinstance(value, dict) or source_language not in value for value in values):
        return []
    common = set.intersection(*(set(value) for value in values)) - {source_language}
    import re
    return sorted(locale for locale in common if re.fullmatch(r"[a-zA-Z]{2,8}(?:-[a-zA-Z0-9]{1,8})*", locale)
                  and len(locale) <= 35 and all(isinstance(value[locale], str) for value in values))[:50]


def snapshot_with_draft(svc, context, draft):
    src = context["brief"]["source"]
    head, revision = source(svc, src["pageSlug"])
    if head["headVersion"] != src["headVersion"] or revision["revisionId"] != src["revisionId"] or revision["checksum"] != src["checksum"]:
        raise HTTPException(409, "The source page changed. Review a new draft before saving.")
    snapshot = deepcopy(revision["snapshot"])
    language = context["brief"]["language"]
    if context["brief"].get("task") == "translate" and language not in translation_targets(svc, src["pageSlug"], context["brief"]["sourceLanguage"], src["blockId"]):
        raise HTTPException(409, "The target locale is no longer configured for these fields. Reload the Website editor.")
    for target, key in (("title", "title"), ("seo_title", "seoTitle"), ("seo_description", "seoDescription")):
        if isinstance(snapshot.get(target), dict):
            if language not in snapshot[target]:
                raise HTTPException(409, "The source language changed. Reload before saving.")
            snapshot[target][language] = draft[key]
        else:
            snapshot[target] = draft[key]
    if src["blockId"]:
        block = next(b for b in snapshot["blocks"] if b.get("id") == src["blockId"])
        if isinstance(block.get("body"), dict):
            block["body"][language] = draft["bodyText"]
        else:
            block["body"] = draft["bodyText"]
    return head, revision, snapshot


def receipt(svc, job_id):
    db = database(svc)
    operation = db[repo.OPERATION_COLLECTION].find_one({"tenantId": svc.tenant_id, "operationId": "ai:" + job_id, "actorId": svc.actor})
    if not operation:
        return {"status": "not_submitted", "jobId": job_id}
    revision = db[repo.REVISION_COLLECTION].find_one({"tenantId": svc.tenant_id, "revisionId": operation["revisionId"]})
    head = db[repo.PAGE_COLLECTION].find_one({"tenant_slug": svc.tenant.slug, "document_key": operation["pageSlug"]})
    audit = db[repo.AUDIT_COLLECTION].find_one({"_id": operation["operationId"], "tenantId": svc.tenant_id})
    confirmed = bool(revision and revision["checksum"] == operation["checksum"] and _checksum(revision["snapshot"]) == operation["checksum"] and audit and
        (operation.get("status") == "saved" or (head and head.get("currentRevisionId") == revision["revisionId"] and head.get("publishedRevisionId") == operation["publishedRevisionId"])))
    return {"status": "saved" if confirmed else "outcome_unknown", "jobId": job_id, "pageSlug": operation["pageSlug"],
            "revisionId": operation["revisionId"], "checksum": operation["checksum"],
            "publishedRevisionIdAtSave": operation["publishedRevisionId"], "retryAllowed": False,
            "draft": revision["snapshot"] if confirmed else None}


def save(svc, job_id, context, draft, review_hash, idempotency_key):
    permissions = set(svc.session.permissions or [])
    if not permissions.intersection({"publishing.pages.draft", "publishing.pages.manage"}):
        raise HTTPException(403, "Your role cannot save CMS drafts.")
    if not idempotency_key or len(idempotency_key) > 120:
        raise HTTPException(422, "A bounded Idempotency-Key is required.")
    db = database(svc)
    operation_id = "ai:" + job_id
    request_hash = sha256(json.dumps([svc.actor, job_id, review_hash, idempotency_key]).encode()).hexdigest()
    existing = db[repo.OPERATION_COLLECTION].find_one({"tenantId": svc.tenant_id, "operationId": operation_id})
    if existing:
        if existing["requestHash"] != request_hash or existing["actorId"] != svc.actor:
            raise HTTPException(409, "This reviewed draft already has a different save request. Check its receipt.")
        return receipt(svc, job_id)
    head, parent, snapshot = snapshot_with_draft(svc, context, draft)
    revision_id, checksum = "pagerev_" + uuid4().hex, _checksum(snapshot)
    operation = {"tenantId": svc.tenant_id, "operationId": operation_id, "actorId": svc.actor, "pageSlug": parent["pageSlug"],
        "revisionId": revision_id, "checksum": checksum, "requestHash": request_hash, "status": "pending",
        "publishedRevisionId": head.get("publishedRevisionId"), "createdAt": datetime.now(UTC)}
    try:
        # The existing migration owns these unique indexes; no new collection.
        repo.ensure_page_revision_indexes(db)
        db[repo.OPERATION_COLLECTION].insert_one(operation)
    except DuplicateKeyError:
        winner = db[repo.OPERATION_COLLECTION].find_one({"tenantId": svc.tenant_id, "operationId": operation_id})
        if not winner or winner["requestHash"] != request_hash or winner["actorId"] != svc.actor:
            raise HTTPException(409, "Another save request owns this draft. Check its receipt.") from None
        return receipt(svc, job_id)
    try:
        revision = {"revisionId": revision_id, "tenantId": svc.tenant_id, "tenantSlug": svc.tenant.slug, "pageId": parent["pageId"],
            "pageSlug": parent["pageSlug"], "revisionNumber": head["headVersion"] + 1, "state": "draft", "snapshot": snapshot,
            "checksum": checksum, "parentRevisionId": parent["revisionId"], "restoredFromRevisionId": None,
            "operation": "reviewed_ai_draft", "operationId": operation_id, "name": "Reviewed AI draft", "reason": "Explicitly reviewed AI proposal",
            "createdAt": datetime.now(UTC).isoformat(), "createdBy": svc.actor, "retentionClass": "audit", "archivedAt": None}
        db[repo.REVISION_COLLECTION].insert_one(revision)
        changed = db[repo.PAGE_COLLECTION].update_one({"_id": head["_id"], "headVersion": head["headVersion"], "currentRevisionId": parent["revisionId"], "publishedRevisionId": head.get("publishedRevisionId")},
            {"$set": {"currentRevisionId": revision_id, "headVersion": revision["revisionNumber"], "status": "changed" if head.get("publishedRevisionId") else "draft", "updatedAt": revision["createdAt"]}})
        if changed.modified_count != 1:
            raise HTTPException(409, "The page changed during save. Check the save receipt; do not resubmit.")
        db[repo.AUDIT_COLLECTION].insert_one({"_id": operation_id, "eventId": operation_id, "tenantId": svc.tenant_id, "pageId": parent["pageId"],
            "entityType": "cms_page", "entityId": parent["pageSlug"], "action": "reviewed_ai_draft_saved", "actorId": svc.actor,
            "occurredAt": datetime.now(UTC), "correlationId": job_id, "result": "succeeded", "retentionClass": "audit",
            "metadata": {"revisionId": revision_id, "sourceRevisionId": parent["revisionId"], "reviewHash": review_hash,
                         "task": context["brief"].get("task", "rewrite"), "sourceLanguage": context["brief"].get("sourceLanguage", context["brief"]["language"]), "targetLanguage": context["brief"]["language"]}})
        db[repo.OPERATION_COLLECTION].update_one({"tenantId": svc.tenant_id, "operationId": operation_id}, {"$set": {"status": "saved"}})
    except (PyMongoError, HTTPException):
        raise HTTPException(503, "Draft save could not be confirmed. Check its receipt before any further change.") from None
    return receipt(svc, job_id)
