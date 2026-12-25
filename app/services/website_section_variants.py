"""Immutable named section variants in the existing Template Library revisions.

Variants never advance the website head. Preparing use is read-only: the editor
must separately save through the existing website revision/CAS/audit boundary.
"""
from copy import deepcopy
from hashlib import sha256
from fastapi import HTTPException
from sqlalchemy import select
from app.db.models import KcpApiExecutionModel, AuditEventModel
from app.repositories.template_library import TEMPLATES, REVISIONS
from app.services.ai_connections import now
from app.services import ai_section_proposals as proposals
from app.services.kcp_canonical import canonical_checksum
from app.schemas.ai_section_contract import SectionCopy

KIND = "kalp.website-section-variant"
LIMIT = 200  # Shared per-site cap, including rename revisions; no silent pruning.


def receipt(svc, key):
    proposals.access(svc, generation=False)
    row = svc.db.scalar(select(KcpApiExecutionModel).where(KcpApiExecutionModel.scope_key == f"tenant:{svc.tenant_id}",
        KcpApiExecutionModel.actor_user_id == svc.actor, KcpApiExecutionModel.idempotency_key == key))
    base = {"contractVersion": 1, "businessId": svc.tenant_id, "retryAllowed": False}
    if row is None:
        return {**base, "status": "not_submitted"}
    if not row.operation.startswith("theme_creator.section_variant."):
        raise HTTPException(404, "This key does not identify a section version operation.")
    if row.status != "succeeded":
        return {**base, "status": "outcome_unknown"}
    result = row.response_json or {}
    record = result.get("record") or {}
    audit = svc.db.scalar(select(AuditEventModel).where(AuditEventModel.id == row.audit_event_id,
        AuditEventModel.tenant_id == svc.tenant_id, AuditEventModel.actor_user_id == svc.actor, AuditEventModel.action == row.operation))
    if not audit or not record.get("source") or not record.get("variantRevisionId") or (audit.metadata_json or {}).get("recordChecksum") != record.get("checksum"):
        return {**base, "status": "outcome_unknown"}
    verified = read(svc, record["source"]["siteId"], record["variantRevisionId"])
    if verified != record:
        return {**base, "status": "outcome_unknown"}
    return {**base, "status": "saved", "record": verified, "auditId": str(audit.id)}


def asset(svc, site_id):
    api = proposals.websites(svc)
    result = api.control[TEMPLATES].find_one(api.identity(site_id))
    if not result:
        raise HTTPException(404, "Website not found in this business.")
    return api.control, result


def view(svc, row):
    if canonical_checksum(row["payload"]) != row["checksum"]:
        raise HTTPException(409, "Saved variant evidence does not match its checksum.")
    return {"contractVersion": 1, "businessId": svc.tenant_id, "variantRevisionId": row["revisionId"],
        "checksum": row["checksum"], "createdAt": row["createdAt"].isoformat(), **row["payload"]}


def read(svc, site_id, revision_id):
    proposals.access(svc, generation=False)
    db, parent = asset(svc, site_id)
    row = db[REVISIONS].find_one({"templateId": parent["templateId"], "revisionId": revision_id, "payload.kind": KIND})
    if not row:
        raise HTTPException(404, "Saved section version not found in this business.")
    return view(svc, row)


def listing(svc, site_id, page_id, section_id, offset=0):
    proposals.access(svc, generation=False)
    db, parent = asset(svc, site_id)
    query = {"templateId": parent["templateId"], "payload.kind": KIND,
        "payload.source.pageId": page_id, "payload.source.sectionId": section_id}
    rows = list(db[REVISIONS].find(query).sort([("createdAt", -1), ("revisionId", 1)]).skip(offset).limit(51))
    return {"contractVersion": 1, "businessId": svc.tenant_id, "items": [view(svc, row) for row in rows[:50]],
        "nextOffset": offset + 50 if len(rows) > 50 else None, "siteVersionLimit": LIMIT}


def persist(svc, payload, key):
    src = payload["source"]
    db, parent = asset(svc, src["siteId"])
    digest = sha256(f"section-variant:{svc.tenant_id}:{svc.actor}:{src['siteId']}:{key}".encode()).hexdigest()
    revision_id = "tplrev_variant_" + digest
    checksum = canonical_checksum(payload)
    prior = db[REVISIONS].find_one({"_id": revision_id, "templateId": parent["templateId"]})
    if prior:
        if prior["checksum"] != checksum:
            raise HTTPException(409, "Request key already saved a different named version.")
        return view(svc, prior)
    # Reserve a bounded slot atomically. Interrupted reservations retain the same
    # deterministic ID for reconciliation; a new key cannot exceed the site cap.
    reserved = db[TEMPLATES].update_one({"templateId": parent["templateId"], "$or": [
        {"sectionVariantRefs": revision_id}, {f"sectionVariantRefs.{LIMIT - 1}": {"$exists": False}}]},
        {"$addToSet": {"sectionVariantRefs": revision_id}})
    if not reserved.matched_count:
        raise HTTPException(409, "This website reached its saved section version limit. Existing history is preserved.")
    row = {"_id": revision_id, "templateId": parent["templateId"], "revisionId": revision_id,
        "version": "0.0.0-variant-" + digest, "status": "draft", "changeSummary": "Saved section version: " + payload["name"],
        "payload": payload, "checksum": checksum, "kcpRelease": None,
        "preview": {"renderer": "kalp-section-site/1", "publishable": False}, "createdAt": now(),
        "createdBy": svc.actor, "expectedParentRevision": src["baseRevision"]}
    db[REVISIONS].update_one({"_id": revision_id}, {"$setOnInsert": row}, upsert=True)
    stored = db[REVISIONS].find_one({"_id": revision_id})
    if stored["checksum"] != checksum:
        raise HTTPException(409, "Request key already saved different content.")
    return view(svc, stored)


def save_ai(svc, job_id, payload, key, authorization):
    proposals.access(svc, write=True)
    if payload.reviewed is not True:
        raise HTTPException(422, "Review the proposal before saving a named version.")
    job = svc.job(job_id)
    svc.enforce("text", job.selection["billingSource"])
    checked = proposals.preview(svc, job_id, authorization)
    if not checked["saveAllowed"] or checked["reviewHash"] != payload.reviewHash:
        raise HTTPException(409, "The reviewed proposal changed or is unavailable.")
    # Preserve unresolved proposals too, but they cannot be used until clarified.
    provenance = {**checked["provenance"], "generatedAt": checked["provenance"]["generatedAt"].isoformat(),
        "reviewHash": payload.reviewHash, "reviewedBy": svc.actor}
    return persist(svc, {"kind": KIND, "schemaVersion": 1, "name": payload.name,
        "source": checked["source"], "patch": checked["proposal"]["patch"],
        "missingInputs": checked["proposal"].get("missingInputs", []), "provenance": provenance}, key)


def save_user(svc, payload, key):
    proposals.access(svc, generation=False, write=True)
    _, _, src = proposals.selected(svc, payload.siteId, payload.pageId, payload.sectionId)
    if src["baseRevision"] != payload.baseRevision or src["baseChecksum"] != payload.baseChecksum:
        raise HTTPException(409, "The current website section changed. Reload before saving this version.")
    return persist(svc, {"kind": KIND, "schemaVersion": 1, "name": payload.name, "source": src,
        "patch": payload.copy.model_dump(), "missingInputs": [], "provenance": {"origin": "user", "actor": svc.actor}}, key)


def rename(svc, site_id, variant_id, name, key):
    proposals.access(svc, generation=False, write=True)
    original = read(svc, site_id, variant_id)
    payload = {k: deepcopy(original[k]) for k in ("kind", "schemaVersion", "name", "source", "patch", "missingInputs", "provenance")}
    payload.update(name=name, supersedes=variant_id)
    return persist(svc, payload, key)


def prepare_use(svc, variant_id, payload):
    proposals.access(svc, generation=False, write=True)
    saved = read(svc, payload.siteId, variant_id)
    if not payload.reviewed or saved["checksum"] != payload.variantChecksum or saved["missingInputs"]:
        raise HTTPException(409, "Review this exact version and resolve its questions before use.")
    _, section, current = proposals.selected(svc, payload.siteId, payload.pageId, payload.sectionId)
    if current["baseRevision"] != payload.baseRevision or current["baseChecksum"] != payload.baseChecksum:
        raise HTTPException(409, "The website changed. Reload and compare before using this version.")
    for field in ("siteId", "pageId", "sectionId", "sectionType", "schemaVersion", "themeRevisionId"):
        if current[field] != saved["source"][field]:
            raise HTTPException(409, "This version needs a compatible section and pinned theme. Automatic migration is not supported.")
    copy = SectionCopy.model_validate({**current["copy"], **saved["patch"]}).model_dump()
    result = deepcopy(section)
    result.update({k: copy[k] for k in ("eyebrow", "title", "body")})
    result["link"]["label"] = copy["ctaLabel"]
    return {"contractVersion": 1, "businessId": svc.tenant_id, "variantRevisionId": variant_id,
        "expectedRevisionId": current["baseRevision"], "sourceChecksum": current["baseChecksum"],
        "section": result, "saveRequired": True, "publicationChanged": False, "factsVerified": False}
