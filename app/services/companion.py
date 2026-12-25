from __future__ import annotations

from datetime import UTC, datetime
from hashlib import sha256
import json
import uuid
from typing import Any

from sqlalchemy.orm import Session

from app.core.security import SessionContext
from app.db.models import AdaptationProjectModel
from app.db.mongo import RuntimeDocumentStore
from app.schemas.companion import (
    CompanionArtifactSave,
    CompanionCaseStudyCreate,
    CompanionPreviewCreate,
    CompanionProjectCreate,
    CompanionThreadCreate,
    CompanionThreadUpdate,
    CompanionTurnCreate,
    CompanionRespondRequest,
)
from app.core.config import Settings
from app.services import companion_intelligence
from app.services.errors import ConflictError, NotFoundError, ValidationError


PROJECTS = "companion_projects"
THREADS = "companion_threads"
TURNS = "companion_turns"
TASKS = "companion_tasks"
ARTIFACTS = "companion_artifacts"
ASSETS = "companion_design_assets"


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex}"


def _scope(session: SessionContext) -> tuple[str, str]:
    if not session.tenant_slug or not session.tenant_db_name:
        raise ValidationError("Select a Business before using Kalp Companion.")
    return session.tenant_slug, session.tenant_db_name


def _actor(session: SessionContext) -> str:
    return str(session.user_id or session.email or "unknown")


def _checksum(value: object) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode()
    return "sha256:" + sha256(encoded).hexdigest()


def _payload(record: dict[str, object] | None, label: str) -> dict[str, Any]:
    if not record:
        raise NotFoundError(f"Companion {label} not found.")
    return dict(record.get("payload") or {})


def _get(store: RuntimeDocumentStore, session: SessionContext, collection: str, key: str, label: str) -> dict[str, Any]:
    tenant_slug, database = _scope(session)
    return _payload(store.get_document(collection=collection, tenant_slug=tenant_slug, document_key=key, database_name=database), label)


def _put(store: RuntimeDocumentStore, session: SessionContext, collection: str, key: str, payload: dict[str, Any]) -> dict[str, Any]:
    tenant_slug, database = _scope(session)
    record = store.upsert_document(collection=collection, tenant_slug=tenant_slug, document_key=key, database_name=database, payload=payload)
    return _payload(record, collection)


def _list(store: RuntimeDocumentStore, session: SessionContext, collection: str) -> list[dict[str, Any]]:
    tenant_slug, database = _scope(session)
    rows = store.list_documents(collection=collection, tenant_slug=tenant_slug, database_name=database)
    return [dict(row.get("payload") or {}) for row in rows]


def create_project(store: RuntimeDocumentStore, db: Session, session: SessionContext, payload: CompanionProjectCreate) -> dict[str, Any]:
    tenant_slug, _ = _scope(session)
    adaptation = None
    if payload.adaptationProjectId:
        adaptation = db.get(AdaptationProjectModel, payload.adaptationProjectId)
        if not adaptation or adaptation.tenant_id != session.tenant_id:
            raise NotFoundError("Adaptation project is not available in the selected Business.")
    project_id = _id("cproj")
    now = _now()
    project = {
        "contract": "kalp-companion-project/v1",
        "projectId": project_id,
        "tenantId": session.tenant_id,
        "tenantSlug": tenant_slug,
        "title": payload.title,
        "status": "active",
        "adaptationProjectId": payload.adaptationProjectId,
        "repository": {
            "url": payload.repositoryUrl or (adaptation.source_repository_url if adaptation else None),
            "branch": payload.branch or (adaptation.source_branch if adaptation else "main"),
            "sourceRevision": None,
        },
        "websiteUrl": payload.websiteUrl or (adaptation.source_website_url if adaptation else None),
        "constitution": payload.constitution,
        "capabilityBindings": ["kalp-intelligence", "business-core", "kalp-adapt", "kalp-operations"],
        "createdBy": _actor(session), "createdAt": now, "updatedAt": now,
    }
    return _put(store, session, PROJECTS, project_id, project)


def list_projects(store: RuntimeDocumentStore, session: SessionContext) -> list[dict[str, Any]]:
    return sorted(_list(store, session, PROJECTS), key=lambda item: str(item.get("updatedAt") or ""), reverse=True)


def create_thread(store: RuntimeDocumentStore, session: SessionContext, project_id: str, payload: CompanionThreadCreate) -> dict[str, Any]:
    _get(store, session, PROJECTS, project_id, "project")
    thread_id = _id("cthr")
    now = _now()
    thread = {
        "contract": "kalp-companion-thread/v1", "threadId": thread_id, "projectId": project_id,
        "title": payload.title, "goal": payload.goal, "status": "active",
        "context": {
            "pageRef": payload.pageRef, "sectionRef": payload.sectionRef,
            "audience": payload.audience, "desiredOutcome": payload.desiredOutcome,
            "constraints": payload.constraints,
        },
        "plan": {"status": "not_started", "steps": []},
        "memory": {"summary": "", "keyFacts": [], "decisions": [], "openQuestions": [], "suggestedNextSteps": []},
        "createdBy": _actor(session), "createdAt": now, "updatedAt": now,
    }
    return _put(store, session, THREADS, thread_id, thread)


def update_thread(store: RuntimeDocumentStore, session: SessionContext, thread_id: str, payload: CompanionThreadUpdate) -> dict[str, Any]:
    thread = _get(store, session, THREADS, thread_id, "thread")
    changes = payload.model_dump(exclude_unset=True)
    for field in ("title", "goal", "status"):
        if field in changes:
            thread[field] = changes[field]
    context = dict(thread.get("context") or {})
    for field in ("pageRef", "sectionRef", "audience", "desiredOutcome", "constraints"):
        if field in changes:
            context[field] = changes[field]
    thread["context"] = context
    thread["updatedAt"] = _now()
    return _put(store, session, THREADS, thread_id, thread)


def list_threads(store: RuntimeDocumentStore, session: SessionContext, project_id: str) -> list[dict[str, Any]]:
    _get(store, session, PROJECTS, project_id, "project")
    return sorted([item for item in _list(store, session, THREADS) if item.get("projectId") == project_id], key=lambda item: str(item.get("updatedAt") or ""), reverse=True)


def add_turn(store: RuntimeDocumentStore, session: SessionContext, thread_id: str, payload: CompanionTurnCreate) -> dict[str, Any]:
    thread = _get(store, session, THREADS, thread_id, "thread")
    turn_id = _id("cturn")
    turn = {
        "contract": "kalp-companion-turn/v1", "turnId": turn_id, "threadId": thread_id,
        "projectId": thread["projectId"], "role": "user", "content": payload.content,
        "inputMode": payload.inputMode, "language": payload.language,
        **({"briefId": payload.briefId} if getattr(payload, "briefId", None) else {}),
        "attachmentRefs": payload.attachmentRefs, "createdBy": _actor(session), "createdAt": _now(),
    }
    return _put(store, session, TURNS, turn_id, turn)


def respond(store: RuntimeDocumentStore, session: SessionContext, settings: Settings, thread_id: str, payload: CompanionRespondRequest) -> dict[str, Any]:
    thread = _get(store, session, THREADS, thread_id, "thread")
    project = _get(store, session, PROJECTS, str(thread["projectId"]), "project")
    agent_context = None
    if payload.briefId:
        from app.services.agent import response_context
        agent_context = response_context(store, session, thread_id, payload.briefId)
    user_turn = add_turn(store, session, thread_id, payload)
    recent = [item for item in _list(store, session, TURNS) if item.get("threadId") == thread_id]
    recent.sort(key=lambda item: str(item.get("createdAt") or ""))
    request = {
        "tenantId": session.tenant_id, "projectId": project["projectId"], "threadId": thread_id,
        "actorId": _actor(session), "message": payload.content, "vertical": payload.vertical,
        "projectContext": {
            "title": project.get("title"), "websiteUrl": project.get("websiteUrl"),
            "repository": project.get("repository"), "constitution": project.get("constitution"),
            "threadGoal": thread.get("goal"), "selectedContext": thread.get("context"),
            "durableMemory": thread.get("memory"),
            "agentBrief": agent_context,
        },
        "recentTurns": [{"role": item.get("role"), "content": item.get("content")} for item in recent[-12:]],
    }
    try:
        generated = companion_intelligence.respond(settings, request)
        source, status = "kalp-intelligence", "completed"
        content = generated["content"]
    except companion_intelligence.CompanionIntelligenceUnavailable as exc:
        generated = {"provider": "unavailable", "model": None, "usage": {}, "error": str(exc)}
        source, status = "unavailable", "blocked"
        content = "Kalp Intelligence is unavailable. Your instruction was saved, but no AI response or action was produced."
    assistant_id, now = _id("cturn"), _now()
    assistant = {
        "contract": "kalp-companion-turn/v1", "turnId": assistant_id, "threadId": thread_id,
        "projectId": project["projectId"], "role": "assistant", "content": content,
        "inputMode": "system", "language": payload.language, "attachmentRefs": [],
        "status": status, "source": source,
        "provenance": {"provider": generated.get("provider"), "model": generated.get("model"), "usage": generated.get("usage") or {}, **({"briefId": payload.briefId} if payload.briefId else {})},
        "createdBy": "kalp-intelligence" if source == "kalp-intelligence" else "kalp-companion",
        "createdAt": now,
    }
    _put(store, session, TURNS, assistant_id, assistant)
    memory = generated.get("memory")
    if isinstance(memory, dict):
        thread["memory"] = {
            "summary": str(memory.get("summary") or "")[:4000],
            "keyFacts": [str(item)[:500] for item in (memory.get("keyFacts") or [])[:20]],
            "decisions": [str(item)[:500] for item in (memory.get("decisions") or [])[:20]],
            "openQuestions": [str(item)[:500] for item in (memory.get("openQuestions") or [])[:20]],
            "suggestedNextSteps": [str(item)[:500] for item in (memory.get("suggestedNextSteps") or [])[:12]],
        }
        thread["updatedAt"] = now
        _put(store, session, THREADS, thread_id, thread)
    return {"userTurn": user_turn, "assistantTurn": assistant, "memory": thread.get("memory")}


def timeline(store: RuntimeDocumentStore, session: SessionContext, thread_id: str) -> dict[str, Any]:
    thread = _get(store, session, THREADS, thread_id, "thread")
    def related(collection: str) -> list[dict[str, Any]]:
        return [item for item in _list(store, session, collection) if item.get("threadId") == thread_id]
    items = related(TURNS) + related(TASKS) + related(ARTIFACTS)
    items.sort(key=lambda item: str(item.get("createdAt") or ""))
    return {"thread": thread, "items": items}


def create_preview(store: RuntimeDocumentStore, session: SessionContext, thread_id: str, payload: CompanionPreviewCreate) -> dict[str, Any]:
    thread = _get(store, session, THREADS, thread_id, "thread")
    project = _get(store, session, PROJECTS, str(thread["projectId"]), "project")
    task_id, artifact_id, now = _id("ctask"), _id("cart"), _now()
    specification = {
        "kind": "section", "pageRef": payload.pageRef, "sectionRef": payload.sectionRef,
        "component": "hero", "slots": {"title": payload.title, "subtitle": payload.subtitle,
        "cta": {"label": payload.ctaLabel, "href": payload.ctaHref}},
        "designTokens": payload.designTokens,
        "responsive": {"small": "stacked", "large": "split"},
        "dataBindings": [],
    }
    provenance = {
        "projectId": project["projectId"], "threadId": thread_id,
        "tenantId": session.tenant_id, "sourceRevision": payload.sourceRevision,
        "generator": "kalp-companion-structured-preview/v1", "inputChecksum": _checksum(payload.model_dump()),
    }
    task = {
        "contract": "kalp-companion-task/v1", "taskId": task_id, "threadId": thread_id,
        "projectId": project["projectId"], "kind": "page_section_proposal", "riskClass": "R0",
        "objective": payload.objective, "status": "completed", "approvalStatus": "not_required_for_generation",
        "plan": {"status": "completed", "steps": [
            {"key": "bind_context", "status": "completed"},
            {"key": "generate_structured_preview", "status": "completed"},
            {"key": "await_owner_review", "status": "completed"},
        ]},
        "publicationAllowed": False, "sourceMutationAllowed": False,
        "createdBy": _actor(session), "createdAt": now, "updatedAt": now,
    }
    artifact = {
        "contract": "kalp-companion-artifact/v1", "artifactId": artifact_id, "taskId": task_id,
        "threadId": thread_id, "projectId": project["projectId"], "artifactType": "section_preview",
        "status": "candidate", "approval": {"status": "pending"}, "specification": specification,
        "provenance": provenance, "artifactChecksum": _checksum({"specification": specification, "provenance": provenance}),
        "publicationAllowed": False, "sourceMutationAllowed": False,
        "createdBy": _actor(session), "createdAt": now, "updatedAt": now,
    }
    _put(store, session, TASKS, task_id, task)
    _put(store, session, ARTIFACTS, artifact_id, artifact)
    return {"task": task, "artifact": artifact}


def create_case_study(store: RuntimeDocumentStore, session: SessionContext, thread_id: str, payload: CompanionCaseStudyCreate) -> dict[str, Any]:
    thread = _get(store, session, THREADS, thread_id, "thread")
    project = _get(store, session, PROJECTS, str(thread["projectId"]), "project")
    task_id, artifact_id, now = _id("ctask"), _id("cart"), _now()
    specification = {
        "kind": "case_study", "title": payload.title, "clientName": payload.clientName,
        "challenge": payload.challenge, "approach": payload.approach,
        "outcomes": payload.outcomes, "evidenceRefs": payload.evidenceRefs,
        "status": "draft", "disclosure": "Evidence must be verified before publication.",
    }
    provenance = {
        "projectId": project["projectId"], "threadId": thread_id, "tenantId": session.tenant_id,
        "sourceRevision": payload.sourceRevision, "generator": "kalp-companion-case-study/v1",
        "inputChecksum": _checksum(payload.model_dump()),
    }
    task = {
        "contract": "kalp-companion-task/v1", "taskId": task_id, "threadId": thread_id,
        "projectId": project["projectId"], "kind": "case_study_proposal", "riskClass": "R0",
        "objective": f"Prepare a reviewable case study for {payload.clientName}.", "status": "completed",
        "approvalStatus": "pending", "publicationAllowed": False, "sourceMutationAllowed": False,
        "createdBy": _actor(session), "createdAt": now, "updatedAt": now,
    }
    artifact = {
        "contract": "kalp-companion-artifact/v1", "artifactId": artifact_id, "taskId": task_id,
        "threadId": thread_id, "projectId": project["projectId"], "artifactType": "case_study",
        "status": "candidate", "approval": {"status": "pending"}, "specification": specification,
        "provenance": provenance, "artifactChecksum": _checksum({"specification": specification, "provenance": provenance}),
        "publicationAllowed": False, "sourceMutationAllowed": False,
        "createdBy": _actor(session), "createdAt": now, "updatedAt": now,
    }
    _put(store, session, TASKS, task_id, task)
    _put(store, session, ARTIFACTS, artifact_id, artifact)
    return {"task": task, "artifact": artifact}


def approve_artifact(store: RuntimeDocumentStore, session: SessionContext, artifact_id: str, reason: str) -> dict[str, Any]:
    artifact = _get(store, session, ARTIFACTS, artifact_id, "artifact")
    if artifact.get("status") != "candidate":
        raise ConflictError("Only candidate Companion artifacts can be approved.")
    artifact["status"] = "approved"
    artifact["approval"] = {"status": "approved", "approvedBy": _actor(session), "reason": reason, "approvedAt": _now()}
    artifact["updatedAt"] = _now()
    return _put(store, session, ARTIFACTS, artifact_id, artifact)


def save_artifact(store: RuntimeDocumentStore, session: SessionContext, artifact_id: str, payload: CompanionArtifactSave) -> dict[str, Any]:
    artifact = _get(store, session, ARTIFACTS, artifact_id, "artifact")
    if (artifact.get("approval") or {}).get("status") != "approved":
        raise ConflictError("Approve the Companion artifact before saving it as a reusable asset.")
    asset_id, now = _id("casset"), _now()
    asset = {
        "contract": "kalp-companion-design-asset/v1", "assetId": asset_id,
        "projectId": artifact["projectId"], "sourceArtifactId": artifact_id,
        "assetType": payload.assetType, "name": payload.name, "status": "draft",
        "specification": artifact["specification"], "provenance": artifact["provenance"],
        "sourceArtifactChecksum": artifact["artifactChecksum"],
        "publicationAllowed": False, "runtimeCompatibility": "not_verified",
        "createdBy": _actor(session), "createdAt": now, "updatedAt": now,
    }
    return _put(store, session, ASSETS, asset_id, asset)


def approved_artifact_for_action(
    store: RuntimeDocumentStore, session: SessionContext, artifact_id: str
) -> dict[str, Any]:
    artifact = _get(store, session, ARTIFACTS, artifact_id, "artifact")
    if (artifact.get("approval") or {}).get("status") != "approved":
        raise ConflictError("Approve the Companion artifact before applying a business action.")
    return artifact


def record_action_execution(
    store: RuntimeDocumentStore,
    session: SessionContext,
    artifact: dict[str, Any],
    execution: dict[str, Any],
) -> dict[str, Any]:
    task_id, now = _id("ctask"), _now()
    task = {
        "contract": "kalp-companion-task/v1",
        "taskId": task_id,
        "threadId": artifact["threadId"],
        "projectId": artifact["projectId"],
        "kind": "cms_page_draft_apply",
        "riskClass": "R1",
        "status": execution["status"],
        "approvalStatus": "approved",
        "sourceArtifactId": artifact["artifactId"],
        "executionId": execution["execution_id"],
        "auditEventId": execution.get("audit_event_id"),
        "replayed": execution.get("replayed", False),
        "publicationAllowed": False,
        "sourceMutationAllowed": False,
        "createdBy": _actor(session),
        "createdAt": now,
        "updatedAt": now,
    }
    return _put(store, session, TASKS, task_id, task)
