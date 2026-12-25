from __future__ import annotations

import hashlib
import json
from typing import Any
from uuid import uuid4

from fastapi import HTTPException

from app.core.security import SessionContext
from app.services.document_templates import default_library_items
from app.repositories.kcp import CONTROL_COLLECTIONS
from app.repositories.template_library import REVISIONS, TEMPLATES, USE_INTENTS, utc_now
from app.schemas.template_library import (
    TemplateCreate,
    TemplateRevisionCreate,
    TemplateUseRequest,
)


PLATFORM_ROLES = {"super_admin", "platform_admin", "platform_owner"}
RENDERABLE_WEBSITE_TYPES = {
    "website_theme", "full_page", "section", "header", "footer", "menu", "form"
}


def resolve_approved_email_revision(
    database: Any, *, tenant_id: str, template_id: str, revision_id: str
) -> dict[str, Any]:
    """Resolve only an approved email revision visible to the target Business."""
    from app.services.email_fixed_templates import fixed_email_revision

    fixed = fixed_email_revision(template_id, revision_id)
    if fixed is not None:
        return fixed
    template = database[TEMPLATES].find_one({
        "templateId": template_id,
        "artifactType": "email",
        "$or": [
            {"authorityScope": "platform", "visibility": "shared"},
            {"authorityScope": "tenant", "visibility": "tenant", "tenantId": tenant_id},
        ],
    })
    if not template:
        raise ValueError("Approved email template is not visible to this Business")
    revision = database[REVISIONS].find_one({
        "templateId": template_id,
        "revisionId": revision_id,
        "status": "approved",
    })
    if not revision:
        raise ValueError("Approved email template revision was not found")
    payload = revision.get("payload") or {}
    if not isinstance(payload.get("subject"), str) or not payload["subject"].strip():
        raise ValueError("Approved email revision has no subject")
    if not any(isinstance(payload.get(key), str) and payload[key].strip() for key in ("html", "text")):
        raise ValueError("Approved email revision requires HTML or text content")
    return {
        "templateId": template_id,
        "revisionId": revision_id,
        "checksum": revision["checksum"],
        "key": template["key"],
        "payload": payload,
    }


def _is_platform(session: SessionContext) -> bool:
    return session.role in PLATFORM_ROLES


def _tenant_id(session: SessionContext) -> str | None:
    return None if session.tenant_id == "platform_control" else str(session.tenant_id)


def _serialize(document: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in document.items() if key != "_id"}


def _visible_query(session: SessionContext) -> dict[str, Any]:
    if _is_platform(session):
        return {}
    return {
        "$or": [
            {"visibility": "shared", "authorityScope": "platform"},
            {"visibility": "tenant", "tenantId": _tenant_id(session)},
        ]
    }


def _require_visible(database: Any, template_id: str, session: SessionContext):
    default = next((item for item in default_library_items() if item["templateId"] == template_id), None)
    if default:
        return default
    template = database[TEMPLATES].find_one(
        {"templateId": template_id, **_visible_query(session)}
    )
    if not template:
        raise HTTPException(status_code=404, detail="Template not found.")
    return template


def _require_manageable(template: dict[str, Any], session: SessionContext) -> None:
    if template.get("consumer") == "document-builder":
        raise HTTPException(status_code=409, detail="Versioned document defaults are read-only. Clone to a business to customize.")
    if template["authorityScope"] == "platform":
        if not _is_platform(session):
            raise HTTPException(
                status_code=403, detail="Platform templates are managed by platform roles."
            )
        return
    if _tenant_id(session) != template.get("tenantId"):
        raise HTTPException(
            status_code=403, detail="Cannot manage another tenant's template."
        )


def list_templates(
    database: Any,
    session: SessionContext,
    *,
    q: str | None,
    category: str | None,
    tag: str | None,
    vertical: str | None,
    artifact_type: str | None,
    status: str | None,
    limit: int,
) -> list[dict[str, Any]]:
    query = _visible_query(session)
    if category:
        query["category"] = category
    if tag:
        query["tags"] = tag
    if vertical:
        query["verticals"] = vertical
    if artifact_type:
        query["artifactType"] = artifact_type
    if status:
        query["latestStatus"] = status
    if q:
        import re

        terms = [re.escape(term) for term in q.strip().split() if term][:8]
        if terms:
            query["$and"] = [
                {
                    "$or": [
                        {"name": {"$regex": term, "$options": "i"}},
                        {"summary": {"$regex": term, "$options": "i"}},
                        {"keywords": {"$regex": term, "$options": "i"}},
                        {"tags": {"$regex": term, "$options": "i"}},
                    ]
                }
                for term in terms
            ]
    stored = [
        _serialize(row)
        for row in database[TEMPLATES].find(query).sort("updatedAt", -1).limit(limit)
    ]
    defaults = [item for item in default_library_items()
                if (not category or item["category"] == category)
                and (not tag or tag in item["tags"])
                and (not vertical or vertical in item["verticals"])
                and (not artifact_type or item["artifactType"] == artifact_type)
                and (not status or item["latestStatus"] == status)
                and (not q or all(term.lower() in " ".join([item["name"], item["summary"], *item["tags"]]).lower() for term in q.split()))]
    return (defaults + stored)[:limit]


def create_template(database: Any, session: SessionContext, payload: TemplateCreate):
    is_platform = _is_platform(session)
    if payload.visibility in {"platform", "shared"} and not is_platform:
        raise HTTPException(
            status_code=403,
            detail="Only platform roles can create platform or shared templates.",
        )
    authority_scope = "platform" if payload.visibility in {"platform", "shared"} else "tenant"
    tenant_id = None if authority_scope == "platform" else _tenant_id(session)
    if authority_scope == "tenant" and not tenant_id:
        raise HTTPException(status_code=403, detail="A tenant scope is required.")
    now = utc_now()
    row = {
        "templateId": f"tpl_{uuid4().hex}",
        **payload.model_dump(by_alias=True),
        "authorityScope": authority_scope,
        "tenantId": tenant_id,
        "latestRevisionId": None,
        "latestVersion": None,
        "latestStatus": None,
        "createdAt": now,
        "createdBy": str(session.user_id),
        "updatedAt": now,
    }
    if database[TEMPLATES].find_one(
        {"authorityScope": authority_scope, "tenantId": tenant_id, "key": payload.key}
    ):
        raise HTTPException(status_code=409, detail="Template key already exists in this authority scope.")
    database[TEMPLATES].insert_one(row)
    return _serialize(row)


def create_revision(
    database: Any,
    template_id: str,
    session: SessionContext,
    payload: TemplateRevisionCreate,
):
    template = _require_visible(database, template_id, session)
    _require_manageable(template, session)
    if template["artifactType"] in RENDERABLE_WEBSITE_TYPES and payload.kcp_release is None:
        raise HTTPException(
            status_code=422,
            detail="Renderable website templates must pin an existing KCP release.",
        )
    if template["artifactType"] not in RENDERABLE_WEBSITE_TYPES and payload.kcp_release:
        raise HTTPException(
            status_code=422,
            detail="KCP release references are reserved for renderable website assets.",
        )
    if payload.kcp_release:
        runtime_id = payload.kcp_release.runtime_release_manifest_id
        runtime = database[CONTROL_COLLECTIONS["runtime_release_manifest"]].find_one({
            "recordType": "runtime_release_manifest",
            "recordId": runtime_id,
            "tenantId": None,
        })
        if not runtime:
            raise HTTPException(
                status_code=422,
                detail=f"KCP runtime release manifest '{runtime_id}' does not exist.",
            )
        missing_sets = [
            release_set_id
            for release_set_id in payload.kcp_release.component_release_set_ids
            if not database[CONTROL_COLLECTIONS["component_release_set"]].find_one({
                "recordType": "component_release_set",
                "recordId": release_set_id,
                "tenantId": None,
            })
        ]
        if missing_sets:
            raise HTTPException(
                status_code=422,
                detail=f"KCP component release sets do not exist: {', '.join(missing_sets)}.",
            )
    revision_id = f"tplrev_{uuid4().hex}"
    canonical = {
        "templateId": template_id,
        **payload.model_dump(by_alias=True),
    }
    checksum = "sha256:" + hashlib.sha256(
        json.dumps(canonical, sort_keys=True, separators=(",", ":"), default=str).encode()
    ).hexdigest()
    now = utc_now()
    revision = {
        "revisionId": revision_id,
        **canonical,
        "checksum": checksum,
        "createdAt": now,
        "createdBy": str(session.user_id),
    }
    if database[REVISIONS].find_one(
        {"templateId": template_id, "version": payload.version}
    ):
        raise HTTPException(status_code=409, detail="Template version already exists.")
    database[REVISIONS].insert_one(revision)
    database[TEMPLATES].update_one(
        {"templateId": template_id},
        {"$set": {
            "latestRevisionId": revision_id,
            "latestVersion": payload.version,
            "latestStatus": payload.status,
            "updatedAt": now,
        }},
    )
    return _serialize(revision)


def get_template(database: Any, template_id: str, session: SessionContext):
    template = _require_visible(database, template_id, session)
    if template.get("consumer") == "document-builder":
        return {**template, "revisions": [{"revisionId": template["latestRevisionId"], "version": template["latestVersion"], "status": "approved"}]}
    revisions = [
        _serialize(row)
        for row in database[REVISIONS].find(
            {"templateId": template_id},
            {"payload": 0},
        ).sort("createdAt", -1)
    ]
    return {**_serialize(template), "revisions": revisions}


def create_use_intent(
    database: Any,
    template_id: str,
    session: SessionContext,
    payload: TemplateUseRequest,
):
    template = _require_visible(database, template_id, session)
    if template.get("consumer") == "document-builder":
        raise HTTPException(status_code=409, detail="Open Document Builder to clone this default revision into the selected business.")
    revision = database[REVISIONS].find_one({
        "templateId": template_id,
        "revisionId": payload.revision_id,
        "status": "approved",
    })
    if not revision:
        raise HTTPException(status_code=409, detail="Only an approved visible revision can be used.")
    if template["customizationScope"] == "none" and payload.customization:
        raise HTTPException(status_code=422, detail="This template does not allow customization.")
    if not _tenant_id(session):
        raise HTTPException(status_code=422, detail="Choose a tenant before using a template.")
    row = {
        "useIntentId": f"tpluse_{uuid4().hex}",
        "templateId": template_id,
        "revisionId": payload.revision_id,
        "tenantId": _tenant_id(session),
        "target": payload.target,
        "customization": payload.customization,
        "status": "proposed",
        "createdAt": utc_now(),
        "createdBy": str(session.user_id),
    }
    database[USE_INTENTS].insert_one(row)
    return {
        **_serialize(row),
        "message": "Use intent recorded; no template content was published or copied.",
    }
