"""Versioned Agent contracts on the existing tenant-scoped Companion store.

Briefs are content-addressed immutable snapshots, not executable instructions.
Reads use the stored revision directly; no tenant-wide collection scan is needed.
"""
from copy import deepcopy
from datetime import date
import json
from pathlib import Path
from urllib.parse import urlsplit

from app.schemas.agent import AgentBriefCreate
from app.services import companion
from app.services.errors import ValidationError

BRIEFS = "companion_agent_briefs"
_CATALOG = json.loads(Path(__file__).with_name("agent_catalog.json").read_text(encoding="utf-8"))
_SKILLS = {skill["id"]: (specialist, skill) for specialist in _CATALOG["specialists"] for skill in specialist["skills"]}


def catalog(session):
    companion._scope(session)
    return deepcopy(_CATALOG)


def validate_brief(payload: AgentBriefCreate):
    if payload.skillId not in _SKILLS:
        raise ValidationError("Unknown Agent skill.")
    specialist, skill = _SKILLS[payload.skillId]
    questions = specialist["questions"]
    if sum(len(value) for value in payload.answers.values()) > 16000:
        raise ValidationError("Brief exceeds the 16000 character context budget.")
    by_id = {q["id"]: q for q in questions}
    if set(payload.answers) - by_id.keys():
        raise ValidationError("Brief contains unknown questions.")
    answers = {key: value.strip() for key, value in payload.answers.items()}
    active = [q for q in questions if not q.get("when") or answers.get(q["when"]) == "Yes"]
    normalized = {}
    for q in active:
        value = answers.get(q["id"], "")
        if not value:
            if payload.status == "ready" and not q.get("optional"):
                raise ValidationError(f"Answer required: {q['id']}.")
            continue
        if q.get("options") and value not in q["options"]:
            raise ValidationError(f"Invalid option: {q['id']}.")
        if q["type"] == "date":
            try:
                parsed = date.fromisoformat(value)
                if parsed.isoformat() != value:
                    raise ValueError()
            except ValueError:
                raise ValidationError(f"Invalid date: {q['id']}.")
        if q["id"] == "url":
            try:
                url = urlsplit(value)
                if url.scheme not in ("https", "http") or not url.hostname or "." not in url.hostname or url.username or url.password or any(c.isspace() for c in value):
                    raise ValueError()
            except ValueError:
                raise ValidationError("Enter a valid HTTP(S) website URL without credentials.")
        normalized[q["id"]] = value
    return specialist, skill, active, normalized


def save_brief(store, session, thread_id: str, payload: AgentBriefCreate):
    thread = companion._get(store, session, companion.THREADS, thread_id, "thread")
    specialist, skill, active, answers = validate_brief(payload)
    tenant, database = companion._scope(session)
    snapshot = {
        "contract": "kalp-agent-brief/v1", "threadId": thread_id,
        "projectId": thread["projectId"], "schemaVersion": payload.schemaVersion,
        "specialistId": specialist["id"], "skillId": skill["id"],
        "answers": answers, "status": payload.status, "createdBy": companion._actor(session),
        "questionSnapshot": active, "mode": "advisory",
    }
    revision_id = "abr_" + companion._checksum(snapshot).split(":", 1)[1]
    snapshot.update(briefId=revision_id, createdAt=companion._now())
    record = store.create_document_once(collection=BRIEFS, tenant_slug=tenant, database_name=database, document_key=revision_id, payload=snapshot)
    return companion._payload(record, "brief")


def get_brief(store, session, thread_id: str, brief_id: str):
    companion._get(store, session, companion.THREADS, thread_id, "thread")
    tenant, database = companion._scope(session)
    brief = companion._payload(store.get_immutable_document(collection=BRIEFS, tenant_slug=tenant, database_name=database, document_key=brief_id), "brief")
    if brief["threadId"] != thread_id:
        from app.services.errors import NotFoundError
        raise NotFoundError("Companion brief not found.")
    return brief


def response_context(store, session, thread_id: str, brief_id: str):
    brief = get_brief(store, session, thread_id, brief_id)
    if brief["status"] != "ready":
        raise ValidationError("Complete the brief before requesting a response.")
    return {key: brief[key] for key in ("briefId", "schemaVersion", "specialistId", "skillId", "answers", "questionSnapshot", "mode")}
