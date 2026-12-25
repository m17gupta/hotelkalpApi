from __future__ import annotations

import json

import hashlib
import re
from pathlib import Path
from datetime import UTC, datetime
from typing import Any

from fastapi import HTTPException
from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from app.core.security import SessionContext
from app.schemas.knowledge import KnowledgeDocumentUpsert
from app.db.models import (
    KnowledgeDocumentModel, KnowledgeSourceModel, KnowledgeSpaceModel,
    KnowledgeWorkItemModel, TenantModel, WebsiteInstallationModel, WebsiteReleaseModel,
    WebsiteUpgradeRunModel,
)

# The Operations worker is a non-human platform executor. It can manage
# platform Knowledge only when its short-lived token also carries the explicit
# knowledge permission required by the route dependency.
PLATFORM_ROLES = {"platform_owner", "super_admin", "platform_admin", "operations_worker"}
DOCUMENT_STATUSES = {
    "draft", "canonical", "reference", "planned", "implemented", "verified",
    "superseded", "conflicting", "stale", "archived",
}
SOURCE_EXCLUDES = {
    ".git", ".venv", "node_modules", ".next", "dist", "build", ".cache",
    "__pycache__", "uploads", "_backup", "archive", "Archive", "DB-Visualizer/public/reports",
}
SECRET_PATTERNS = [
    re.compile(r"(?i)(api[_-]?key|secret|password|token|authorization)\s*[:=]\s*[^\s,;]+"),
    re.compile(r"(?i)bearer\s+[a-z0-9._~+/-]+"),
    re.compile(r"(?i)(mongodb(?:\+srv)?://)[^\s]+"),
]
SEARCH_STOP_WORDS = {
    "about", "after", "also", "and", "are", "business", "can", "could",
    "does", "enabled", "explain", "for", "from", "have", "how", "into",
    "its", "show", "that", "the", "their", "this", "what", "when", "where",
    "which", "with", "would", "you",
}
KNOWLEDGE_SUFFIXES = {".md", ".mdx", ".json", ".yaml", ".yml"}
FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n", re.DOTALL)
REQUIRED_DOCUMENT_METADATA = {
    "id", "title", "category", "owner", "status", "audience", "visibility",
    "version", "reviewedAt", "lastEditedAt", "sourceOfTruth",
}


def _now() -> datetime:
    return datetime.now(UTC)


def sanitize_content(value: str) -> str:
    result = value
    for pattern in SECRET_PATTERNS:
        result = pattern.sub(lambda match: f"{match.group(1) if match.lastindex else ''}[REDACTED]", result)
    return result


def _normalized_verticals(value: str | list[str] | None, *, include_composed_cms: bool = False) -> set[str]:
    if isinstance(value, list):
        values = value
    else:
        values = re.split(r"[,|+\s]+", value or "")
    verticals = {str(item).strip().lower() for item in values if str(item).strip()}
    if include_composed_cms and verticals & {"commerce", "ecommerce"}:
        verticals.update({"cms", "commerce", "ecommerce"})
    return verticals


def _scope_record(db: Session, session: SessionContext) -> dict[str, Any]:
    selected_tenant = None
    if session.tenant_id and session.tenant_id != "platform_control":
        selected_tenant = db.get(TenantModel, session.tenant_id)
    verticals = _normalized_verticals(
        selected_tenant.vertical_packs if selected_tenant else None,
        include_composed_cms=True,
    )
    return {
        "selectedTenant": selected_tenant,
        "verticals": verticals,
        "mode": "business" if selected_tenant else "platform",
    }


def _space_visible(space: KnowledgeSpaceModel, session: SessionContext, scope: dict[str, Any]) -> bool:
    if space.visibility == "public":
        return True
    selected_tenant = scope["selectedTenant"]
    if space.visibility == "shared":
        required = _normalized_verticals(space.verticals)
        return not required or bool(required & scope["verticals"]) or selected_tenant is None
    if session.role in PLATFORM_ROLES and space.visibility == "internal":
        return True
    if space.visibility == "internal":
        return False
    if space.visibility == "agency":
        agency_id = selected_tenant.agency_id if selected_tenant else session.agency_id
        return bool(agency_id and str(space.agency_id) == str(agency_id))
    if space.visibility == "business":
        tenant_id = selected_tenant.id if selected_tenant else session.tenant_id
        return bool(tenant_id and tenant_id != "platform_control" and str(space.tenant_id) == str(tenant_id))
    return False


def require_visible_space(db: Session, space_id: str, session: SessionContext) -> KnowledgeSpaceModel:
    space = db.get(KnowledgeSpaceModel, space_id)
    if not space or not space.active or not _space_visible(space, session, _scope_record(db, session)):
        raise HTTPException(status_code=404, detail="Knowledge space not found.")
    return space


def require_manageable_space(db: Session, space_id: str, session: SessionContext) -> KnowledgeSpaceModel:
    space = require_visible_space(db, space_id, session)
    if session.role in PLATFORM_ROLES:
        return space
    if space.visibility == "agency" and session.agency_id and str(space.agency_id) == str(session.agency_id):
        return space
    if space.visibility == "business" and session.tenant_id and str(space.tenant_id) == str(session.tenant_id):
        return space
    raise HTTPException(status_code=403, detail="This knowledge space is read-only in the active scope.")


def list_spaces(db: Session, session: SessionContext) -> list[KnowledgeSpaceModel]:
    scope = _scope_record(db, session)
    return [row for row in db.scalars(select(KnowledgeSpaceModel).where(KnowledgeSpaceModel.active.is_(True))).all() if _space_visible(row, session, scope)]


def serialize_space(row: KnowledgeSpaceModel) -> dict[str, Any]:
    return {
        "id": row.id, "key": row.key, "name": row.name, "category": row.category,
        "visibility": row.visibility, "tenantId": row.tenant_id, "agencyId": row.agency_id,
        "verticals": row.verticals or [], "description": row.description, "active": row.active,
        "createdAt": row.created_at, "updatedAt": row.updated_at,
    }


def serialize_source(row: KnowledgeSourceModel) -> dict[str, Any]:
    return {
        "id": row.id, "spaceId": row.space_id, "sourceKey": row.source_key, "name": row.name,
        "sourceType": row.source_type, "sourceUri": row.source_uri, "status": row.status,
        "syncMode": row.sync_mode, "lastRevision": row.last_revision, "lastSyncedAt": row.last_synced_at,
        "lastError": row.last_error, "config": row.config_json or {},
        "createdAt": row.created_at, "updatedAt": row.updated_at,
    }


def serialize_document(row: KnowledgeDocumentModel, *, content: str | None = None) -> dict[str, Any]:
    payload = {
        "id": row.id, "spaceId": row.space_id, "sourceId": row.source_id,
        "documentKey": row.document_key, "title": row.title, "summary": row.summary,
        "category": row.category, "status": row.status, "visibility": row.visibility,
        "owner": row.owner, "version": row.version, "sourcePath": row.source_path,
        "sourceRevision": row.source_revision, "keywords": row.keywords or [],
        "verticals": row.verticals or [], "audience": row.audience or [],
        "relationships": row.relationships or [], "findings": row.findings or [],
        "sourceOfTruth": row.source_of_truth, "reviewedAt": row.reviewed_at,
        "createdAt": row.created_at, "updatedAt": row.updated_at,
        "lastEditedAt": row.updated_at, "checksum": row.checksum,
    }
    if content is not None:
        payload["content"] = content
    return payload


def search_documents(
    db: Session, session: SessionContext, *, q: str | None = None, category: str | None = None,
    status: str | None = None, space_id: str | None = None, limit: int = 50,
) -> list[KnowledgeDocumentModel]:
    visible_ids = [space.id for space in list_spaces(db, session)]
    if not visible_ids:
        return []
    query = select(KnowledgeDocumentModel).where(KnowledgeDocumentModel.space_id.in_(visible_ids))
    if space_id:
        if space_id not in visible_ids:
            return []
        query = query.where(KnowledgeDocumentModel.space_id == space_id)
    if category:
        query = query.where(KnowledgeDocumentModel.category == category)
    if status:
        query = query.where(KnowledgeDocumentModel.status == status)
    else:
        query = query.where(KnowledgeDocumentModel.status != "archived")
    if q:
        # Natural-language questions rarely occur verbatim in a document. Use
        # meaningful terms for the authorized SQL pre-filter; KalpBodh performs
        # relevance ranking only after this tenant-safe candidate retrieval.
        terms = [
            token for token in re.findall(r"[a-z0-9][a-z0-9_-]{2,}", q.lower())
            if token not in SEARCH_STOP_WORDS
        ][:12]
        if not terms:
            terms = [q.strip()]
        predicates = []
        for token in terms:
            term = f"%{token}%"
            predicates.extend((KnowledgeDocumentModel.title.ilike(term), KnowledgeDocumentModel.summary.ilike(term)))
        query = query.where(or_(*predicates))
    return list(db.scalars(query.order_by(KnowledgeDocumentModel.updated_at.desc()).limit(limit)))


def smart_search_documents(
    db: Session, mongo, session: SessionContext, *, q: str | None = None,
    category: str | None = None, status: str | None = None,
    space_id: str | None = None, limit: int = 50,
) -> list[tuple[KnowledgeDocumentModel, dict[str, Any]]]:
    """Rank only authorized documents, including their governed Markdown bodies."""
    candidates = search_documents(
        db, session, category=category, status=status, space_id=space_id, limit=10_000,
    )
    status_order = {
        "canonical": 0, "verified": 1, "implemented": 2, "reference": 3,
        "planned": 4, "draft": 5, "conflicting": 6, "stale": 7,
        "superseded": 8, "archived": 9,
    }
    if not q or not q.strip():
        ordered = sorted(candidates, key=lambda row: (
            status_order.get(row.status, 99), row.category.lower(),
            (row.source_path or "").lower(), row.title.lower(),
        ))
        return [(row, {"score": 0, "matchReason": "canonical order", "excerpt": row.summary}) for row in ordered[:limit]]

    phrase = q.strip().lower()
    terms = [
        token for token in re.findall(r"[a-z0-9][a-z0-9_-]{1,}", phrase)
        if token not in SEARCH_STOP_WORDS
    ][:16] or [phrase]
    ranked: list[tuple[KnowledgeDocumentModel, dict[str, Any]]] = []
    for row in candidates:
        content = document_content(mongo, row)
        fields = {
            "title": row.title or "", "summary": row.summary or "",
            "keywords": " ".join(row.keywords or []), "source path": row.source_path or "",
            "content": content,
        }
        lowered = {key: value.lower() for key, value in fields.items()}
        score = 0
        matches: list[str] = []
        weights = {"title": 16, "keywords": 12, "summary": 8, "source path": 6, "content": 3}
        for name, value in lowered.items():
            field_score = sum(weights[name] for term in terms if term in value)
            if phrase in value:
                field_score += weights[name] * 3
            if field_score:
                score += field_score
                matches.append(name)
        if not score:
            continue
        if row.source_of_truth:
            score += 2
        excerpt = row.summary or ""
        content_lower = content.lower()
        positions = [content_lower.find(term) for term in terms if content_lower.find(term) >= 0]
        if positions:
            start = max(0, min(positions) - 100)
            excerpt = re.sub(r"\s+", " ", FRONTMATTER_RE.sub("", content, count=1)[start:start + 320]).strip()
        ranked.append((row, {
            "score": score, "matchReason": ", ".join(matches),
            "excerpt": excerpt,
        }))
    ranked.sort(key=lambda item: (
        -item[1]["score"], status_order.get(item[0].status, 99),
        item[0].category.lower(), (item[0].source_path or "").lower(),
        item[0].title.lower(),
    ))
    return ranked[:limit]


def upsert_document(db: Session, mongo, *, space: KnowledgeSpaceModel, payload, actor_id: str) -> KnowledgeDocumentModel:
    content = sanitize_content(payload.content)
    checksum = hashlib.sha256(content.encode("utf-8")).hexdigest()
    row = db.scalar(select(KnowledgeDocumentModel).where(KnowledgeDocumentModel.document_key == payload.document_key))
    if row and row.space_id != space.id:
        raise HTTPException(status_code=409, detail="Document key belongs to a different knowledge space.")
    if row is None:
        row = KnowledgeDocumentModel(space_id=space.id, document_key=payload.document_key, title=payload.title, category=payload.category)
    for name in ("source_id", "title", "summary", "category", "status", "visibility", "owner", "version", "source_path", "source_revision", "keywords", "verticals", "audience", "relationships", "findings", "source_of_truth", "reviewed_at"):
        setattr(row, name, getattr(payload, name))
    row.checksum = checksum
    row.content_ref = f"knowledge_document_bodies:{payload.document_key}"
    db.add(row)
    db.flush()
    mongo["knowledge_document_bodies"].update_one(
        {"documentKey": payload.document_key},
        {"$set": {"documentKey": payload.document_key, "spaceId": space.id, "content": content, "checksum": checksum, "updatedAt": _now(), "updatedBy": actor_id}},
        upsert=True,
    )
    return row


def document_content(mongo, row: KnowledgeDocumentModel) -> str:
    body = mongo["knowledge_document_bodies"].find_one({"documentKey": row.document_key}) or {}
    return str(body.get("content") or "")


def bootstrap_onboarding_profile(
    db: Session,
    mongo,
    *,
    tenant,
    actor_id: str,
    profile: dict[str, Any],
) -> KnowledgeDocumentModel:
    """Persist the AI-safe business brief selected during onboarding."""
    space_key = f"business.{tenant.slug}"
    space = db.scalar(select(KnowledgeSpaceModel).where(KnowledgeSpaceModel.key == space_key))
    if space is None:
        raise HTTPException(status_code=409, detail="Business Knowledge space was not initialized.")
    document_key = f"{space_key}.onboarding-profile"
    existing = db.scalar(select(KnowledgeDocumentModel).where(
        KnowledgeDocumentModel.document_key == document_key
    ))
    merged_profile: dict[str, Any] = {}
    if existing is not None:
        try:
            prior = json.loads(document_content(mongo, existing))
            if isinstance(prior, dict):
                merged_profile = prior
        except (TypeError, ValueError, json.JSONDecodeError):
            merged_profile = {}

    def merge(target: dict[str, Any], changes: dict[str, Any]) -> dict[str, Any]:
        for key, value in changes.items():
            if isinstance(value, dict) and isinstance(target.get(key), dict):
                target[key] = merge(dict(target[key]), value)
            else:
                target[key] = value
        return target

    merged_profile = merge(merged_profile, profile)
    payload = KnowledgeDocumentUpsert(
        document_key=document_key,
        title="Onboarding Business and Website Profile",
        summary="Canonical onboarding selections used by the Blueprint, website initializer, KalpStudio and governed AI.",
        content=json.dumps(merged_profile, indent=2, sort_keys=True, default=str),
        category="businesses",
        status="canonical",
        visibility="business",
        owner="business",
        version="1.0.0",
        source_path="onboarding/create-tenant",
        keywords=["onboarding", "blueprint", "website", "capabilities", "modules"],
        verticals=[str(merged_profile.get("vertical"))] if merged_profile.get("vertical") else [],
        audience=["business_admin", "agency_admin", "platform_admin"],
        relationships=[{"type": "configures", "target": "business-blueprint-v2"}],
        source_of_truth=True,
    )
    document = upsert_document(db, mongo, space=space, payload=payload, actor_id=actor_id)
    db.flush()
    return document


def _frontmatter(text: str) -> dict[str, Any]:
    match = FRONTMATTER_RE.match(text)
    if not match:
        return {}
    values: dict[str, Any] = {}
    for line in match.group(1).splitlines():
        if ":" not in line or line.lstrip().startswith("#"):
            continue
        key, raw_value = line.split(":", 1)
        raw = raw_value.strip()
        values[key.strip()] = (
            [item.strip().strip("'\"") for item in raw[1:-1].split(",") if item.strip()]
            if raw.startswith("[") and raw.endswith("]") else raw.strip("'\"")
        )
    return values


def _documentation_findings(text: str, meta: dict[str, Any]) -> list[dict[str, Any]]:
    """Return deterministic documentation-quality findings, never inferred product truth."""
    body = FRONTMATTER_RE.sub("", text, count=1)
    headings = re.findall(r"(?m)^(#{1,6})\s+(.+?)\s*$", body)
    links = re.findall(r"\[[^\]]+\]\(([^)]+)\)", body)
    findings: list[dict[str, Any]] = []
    for field in sorted(REQUIRED_DOCUMENT_METADATA - set(meta)):
        findings.append({
            "severity": "medium" if field in {"id", "owner", "status", "visibility"} else "low",
            "code": "DOCUMENT_METADATA_MISSING",
            "field": field,
            "message": f"Canonical documentation metadata '{field}' is not present.",
            "recommendation": "Add the field to YAML front matter using the central documentation contract.",
            "evidence": {"detector": "frontmatter", "present": False},
        })
    if not headings:
        findings.append({
            "severity": "medium", "code": "DOCUMENT_HEADING_MISSING",
            "message": "The document has no Markdown heading.",
            "recommendation": "Add one H1 title and use H2/H3 sections for readable navigation.",
            "evidence": {"headingCount": 0},
        })
    elif len(body.splitlines()) > 80 and len(headings) < 3:
        findings.append({
            "severity": "low", "code": "DOCUMENT_STRUCTURE_SHALLOW",
            "message": "A long document has fewer than three headings.",
            "recommendation": "Split the content into named sections so Admin can generate an on-page index.",
            "evidence": {"lineCount": len(body.splitlines()), "headingCount": len(headings)},
        })
    if re.search(r"(?mi)^\s*(todo|tbd|missing|not present|not implemented)\b", body):
        findings.append({
            "severity": "medium", "code": "DOCUMENT_DECLARED_GAP",
            "message": "The source explicitly declares unfinished or missing material.",
            "recommendation": "Keep the gap explicit and attach implementation evidence before marking it verified.",
            "evidence": {"detector": "declared-gap-language"},
        })
    if links:
        findings.append({
            "severity": "info", "code": "DOCUMENT_LINKS_PRESENT",
            "message": "The document contains links that should be checked during reconciliation.",
            "recommendation": "Resolve repository-relative links through the Knowledge document registry.",
            "evidence": {"linkCount": len(links)},
        })
    return findings


def sync_filesystem_source(db: Session, mongo, *, source: KnowledgeSourceModel, actor_id: str) -> dict[str, int]:
    """Synchronize an approved local source immediately; no phantom queue state."""
    root = Path(source.source_uri).resolve()
    if source.source_type != "filesystem" or not root.is_dir():
        raise ValueError("Only an available registered filesystem source can be synchronized here.")
    rows = []
    for path in root.rglob("*"):
        if not path.is_file() or path.suffix.lower() not in KNOWLEDGE_SUFFIXES:
            continue
        relative = path.relative_to(root)
        if any(part in SOURCE_EXCLUDES for part in relative.parts) or path.stat().st_size > 2_000_000:
            continue
        rows.append((relative.as_posix(), path))
    space = db.get(KnowledgeSpaceModel, source.space_id)
    if not space:
        raise ValueError("Knowledge source space no longer exists.")
    existing = {
        row.document_key: row for row in db.scalars(
            select(KnowledgeDocumentModel).where(KnowledgeDocumentModel.source_id == source.id)
        )
    }
    current_keys: set[str] = set()
    combined = hashlib.sha256()
    allowed_statuses = DOCUMENT_STATUSES
    upserted = 0
    skipped = 0
    for relative, path in sorted(rows):
        content = path.read_text(encoding="utf-8", errors="replace")
        meta = _frontmatter(content)
        title = next((line.lstrip("# ").strip() for line in content.splitlines() if line.startswith("#")), path.stem.replace("-", " ").replace("_", " ").title())
        document_key = f"{source.source_key}.{hashlib.sha1(relative.encode()).hexdigest()[:16]}"
        current_keys.add(document_key)
        combined.update(path.read_bytes())
        content_checksum = hashlib.sha256(sanitize_content(content).encode("utf-8")).hexdigest()
        current = existing.get(document_key)
        if current and current.checksum == content_checksum and current.status != "archived":
            skipped += 1
            continue
        status = str(meta.get("status") or "draft")
        payload = KnowledgeDocumentUpsert(
            document_key=document_key, source_id=source.id, title=str(meta.get("title") or title),
            summary=f"Governed source from {source.source_key}/{relative}", content=content,
            category=space.category, status=status if status in allowed_statuses else "draft",
            visibility=space.visibility, owner=str((source.config_json or {}).get("repository") or source.source_key),
            version=str(meta.get("version") or "1.0.0"), source_path=relative,
            source_revision=hashlib.sha256(content.encode()).hexdigest(),
            keywords=list(meta.get("keywords") or []), verticals=space.verticals or [],
            audience=list(meta.get("audience") or []),
            relationships=[{"type": "source", "target": relative}],
            findings=_documentation_findings(content, meta),
            source_of_truth=str(meta.get("sourceOfTruth") or "").lower() == "true",
            reviewed_at=meta.get("reviewedAt") or None,
        )
        row = upsert_document(db, mongo, space=space, payload=payload, actor_id=actor_id)
        row.archived_at = None
        upserted += 1
    archived = 0
    for key, document in existing.items():
        if key not in current_keys and document.status != "archived":
            document.status = "archived"; document.archived_at = _now(); db.add(document); archived += 1
    source.status = "synced"
    source.last_revision = combined.hexdigest()
    source.last_synced_at = _now()
    source.last_error = None
    db.add(source)
    return {"documentsUpserted": upserted, "documentsSkipped": skipped, "documentsArchived": archived}


def home_snapshot(db: Session, session: SessionContext) -> dict[str, Any]:
    spaces = list_spaces(db, session)
    scope = _scope_record(db, session)
    # Governance totals must describe the whole authorized corpus. Limiting this
    # query to 200 made entire categories disappear once the catalog grew.
    docs = search_documents(db, session, limit=10_000)
    category_counts: dict[str, int] = {}
    keyword_counts: dict[str, int] = {}
    status_counts: dict[str, int] = {}
    for doc in docs:
        category_counts[doc.category] = category_counts.get(doc.category, 0) + 1
        status_counts[doc.status] = status_counts.get(doc.status, 0) + 1
        for keyword in (doc.keywords or []):
            keyword_counts[keyword] = keyword_counts.get(keyword, 0) + 1
    findings = [item for doc in docs for item in (doc.findings or [])]
    space_ids = [space.id for space in spaces]
    sources = list(db.scalars(select(KnowledgeSourceModel).where(KnowledgeSourceModel.space_id.in_(space_ids)))) if space_ids else []
    source_status_counts: dict[str, int] = {}
    for source in sources:
        source_status_counts[source.status] = source_status_counts.get(source.status, 0) + 1
    selected_tenant = scope["selectedTenant"]
    last_edited = max((doc.updated_at for doc in docs), default=None)
    return {
        "scope": {
            "mode": scope["mode"],
            "label": selected_tenant.display_name if selected_tenant else "Kalp OS",
            "tenantId": selected_tenant.id if selected_tenant else None,
            "tenantSlug": selected_tenant.slug if selected_tenant else None,
            "verticals": sorted(scope["verticals"]),
            "includes": ["platform", "shared", "business"] if selected_tenant else ["platform", "shared"],
        },
        "spaces": [serialize_space(row) for row in spaces],
        "documentCount": len(docs),
        "sourceCount": len(sources),
        "sourceStatusCounts": source_status_counts,
        "lastEditedAt": last_edited,
        "categoryCounts": category_counts,
        "statusCounts": status_counts,
        "topKeywords": [{"keyword": key, "count": count} for key, count in sorted(keyword_counts.items(), key=lambda item: (-item[1], item[0]))[:30]],
        "recent": [serialize_document(row) for row in docs[:12]],
        "attention": findings[:30],
    }


def validate_manifest(manifest: dict[str, Any], *, tenant_id: str) -> dict[str, Any]:
    required = {"tenantId", "vertical", "template", "framework", "kalpRuntime", "blueprintContract"}
    missing = sorted(required - set(manifest))
    if "businessApi" not in manifest and "enterpriseApi" not in manifest:
        missing.append("businessApi")
    if missing:
        raise HTTPException(status_code=422, detail={"message": "Website manifest is incomplete.", "missing": missing})
    if str(manifest.get("tenantId")) != str(tenant_id):
        raise HTTPException(status_code=403, detail="Website manifest tenant does not match the authenticated business.")
    normalized = dict(manifest)
    normalized.setdefault("capabilities", [])
    normalized.setdefault("protectedPaths", [])
    normalized.setdefault("generatedOwnership", {})
    normalized.setdefault("lastVerifiedRelease", None)
    return normalized


def classify_upgrade(release: WebsiteReleaseModel, installation: WebsiteInstallationModel) -> dict[str, Any]:
    manifest = release.manifest_json or {}
    installed = installation.manifest_json or {}
    supported = manifest.get("supportedTemplates") or []
    family = ((installed.get("template") or {}).get("family"))
    compatible = not supported or family in supported
    return {
        "compatible": compatible,
        "classification": release.risk_class,
        "approvalRequired": release.risk_class != "runtime_data",
        "steps": manifest.get("steps") or ["scan", "preview", "test", "approve", "deploy", "verify", "reconcile"],
        "rollback": manifest.get("rollback") or {"strategy": "restore_previous_release"},
        "installedVersion": ((installed.get("template") or {}).get("version")),
        "targetVersion": release.version,
    }


UPGRADE_TRANSITIONS = {
    "planned": {"approved", "cancelled"}, "approved": {"queued", "cancelled"},
    "queued": {"running", "failed"}, "running": {"preview_ready", "failed", "uncertain"},
    "preview_ready": {"deploying", "failed"}, "deploying": {"verifying", "failed", "uncertain"},
    "verifying": {"completed", "failed", "rolled_back", "uncertain"},
    "uncertain": {"verifying", "completed", "failed", "rolled_back"}, "failed": {"rolled_back"},
}


def transition_upgrade(run: WebsiteUpgradeRunModel, target: str, *, expected: str, result: dict[str, Any]) -> None:
    if run.status != expected:
        raise HTTPException(status_code=409, detail="Upgrade run status changed; refresh before retrying.")
    if target not in UPGRADE_TRANSITIONS.get(run.status, set()):
        raise HTTPException(status_code=409, detail=f"Invalid upgrade transition: {run.status} -> {target}.")
    run.status = target
    run.result_json = {**(run.result_json or {}), **result, "lastTransitionAt": _now().isoformat()}
    if target == "running" and run.started_at is None:
        run.started_at = _now()
    if target in {"completed", "failed", "rolled_back", "cancelled"}:
        run.completed_at = _now()
