from __future__ import annotations

import json
import re
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.exc import OperationalError, ProgrammingError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import EmailDispatchModel, EmailReplayRequestModel
from app.repositories.platform import create_audit_event
from app.services.email_connections import _fernet
from app.services.email_dispatches import stage_event_dispatch


REPLAY_KEY = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._:-]{7,159}$")
REPLAYABLE_STATES = {"failed", "rejected"}


def _serialize(row: EmailReplayRequestModel) -> dict:
    return {"id": row.id, "tenantId": row.tenant_id,
            "originalDispatchId": row.original_dispatch_id, "replayKey": row.replay_key,
            "state": row.state, "reason": row.reason, "requestedBy": row.requested_by,
            "approvedBy": row.approved_by, "approvedAt": row.approved_at,
            "newDispatchId": row.new_dispatch_id, "createdAt": row.created_at}


def list_replay_requests(db: Session, *, tenant_id: str, limit: int = 100) -> list[dict]:
    try:
        rows = db.scalars(select(EmailReplayRequestModel).where(
            EmailReplayRequestModel.tenant_id == tenant_id,
        ).order_by(EmailReplayRequestModel.created_at.desc()).limit(min(max(limit, 1), 200))).all()
    except (OperationalError, ProgrammingError):
        db.rollback()
        return []
    return [_serialize(row) for row in rows]


def request_replay(
    db: Session, *, tenant_id: str, dispatch_id: str, replay_key: str,
    reason: str, actor_id: str, actor_email: str | None,
) -> dict:
    if not REPLAY_KEY.fullmatch(replay_key) or len(reason.strip()) < 12:
        raise ValueError("Replay key or reason is invalid")
    original = db.scalar(select(EmailDispatchModel).where(
        EmailDispatchModel.id == dispatch_id, EmailDispatchModel.tenant_id == tenant_id,
    ))
    if original is None:
        raise LookupError("Email dispatch was not found")
    if original.status not in REPLAYABLE_STATES:
        raise ValueError("Only failed or provider-rejected dispatches can be replayed")
    existing = db.scalar(select(EmailReplayRequestModel).where(
        EmailReplayRequestModel.tenant_id == tenant_id,
        EmailReplayRequestModel.replay_key == replay_key,
    ))
    if existing:
        if existing.original_dispatch_id != dispatch_id or existing.reason != reason.strip():
            raise ValueError("Replay key was already used with a different request")
        return _serialize(existing)
    row = EmailReplayRequestModel(
        tenant_id=tenant_id, original_dispatch_id=dispatch_id, replay_key=replay_key,
        state="requested", reason=reason.strip(), requested_by=actor_id,
    )
    db.add(row)
    db.flush()
    create_audit_event(
        db, tenant_id=tenant_id, actor_user_id=actor_id, actor_email=actor_email,
        action="email.replay.requested", subject_type="email_replay_request", subject_id=row.id,
        metadata_json={"originalDispatchId": dispatch_id, "replayKey": replay_key,
                       "reason": row.reason, "originalState": original.status,
                       "dispatchCreated": False, "messageSent": False},
    )
    db.commit()
    return _serialize(row)


def approve_replay(
    db: Session, *, settings: Settings, template_database, tenant_id: str,
    request_id: str, actor_id: str, actor_email: str | None, reason: str,
) -> dict:
    request = db.scalar(select(EmailReplayRequestModel).where(
        EmailReplayRequestModel.id == request_id,
        EmailReplayRequestModel.tenant_id == tenant_id,
    ))
    if request is None:
        raise LookupError("Email replay request was not found")
    if request.state == "completed":
        return _serialize(request)
    if request.state != "requested":
        raise ValueError("Email replay request is not awaiting approval")
    if request.requested_by == actor_id:
        raise ValueError("Replay approval requires a different authorized user")
    if len(reason.strip()) < 12:
        raise ValueError("Replay approval reason is required")
    original = db.scalar(select(EmailDispatchModel).where(
        EmailDispatchModel.id == request.original_dispatch_id,
        EmailDispatchModel.tenant_id == tenant_id,
    ))
    if original is None or original.status not in REPLAYABLE_STATES:
        raise ValueError("Original dispatch is no longer replayable")
    cipher = _fernet(settings)
    recipients = json.loads(cipher.decrypt(original.recipient_ciphertext.encode()).decode())
    context = json.loads(cipher.decrypt(original.context_ciphertext.encode()).decode())
    staged = stage_event_dispatch(
        db, settings=settings, template_database=template_database, tenant_id=tenant_id,
        source_event_id=original.source_event_id, event_name=original.event_name,
        idempotency_key=f"replay:{request.id}", template_id=original.template_id,
        template_revision_id=original.template_revision_id,
        connection_policy=original.connection_policy,
        audience_policy=original.audience_policy_json or {}, recipients=recipients,
        context=context, actor_id=actor_id, actor_email=actor_email,
        max_attempts=original.max_attempts,
    )
    request = db.scalar(select(EmailReplayRequestModel).where(
        EmailReplayRequestModel.id == request_id,
        EmailReplayRequestModel.tenant_id == tenant_id,
    ))
    request.state = "completed"
    request.approved_by = actor_id
    request.approved_at = datetime.now(UTC)
    request.new_dispatch_id = staged.dispatch["id"]
    create_audit_event(
        db, tenant_id=tenant_id, actor_user_id=actor_id, actor_email=actor_email,
        action="email.replay.approved", subject_type="email_replay_request", subject_id=request.id,
        metadata_json={"originalDispatchId": original.id, "newDispatchId": request.new_dispatch_id,
                       "approvalReason": reason.strip(), "newState": staged.dispatch["status"],
                       "queued": False, "messageSent": False},
    )
    db.commit()
    return _serialize(request)


def reject_replay(db: Session, *, tenant_id: str, request_id: str, actor_id: str,
                  actor_email: str | None, reason: str) -> dict:
    request = db.scalar(select(EmailReplayRequestModel).where(
        EmailReplayRequestModel.id == request_id,
        EmailReplayRequestModel.tenant_id == tenant_id,
    ))
    if request is None:
        raise LookupError("Email replay request was not found")
    if request.state != "requested" or len(reason.strip()) < 12:
        raise ValueError("Pending replay request and rejection reason are required")
    request.state = "rejected"
    request.approved_by = actor_id
    request.approved_at = datetime.now(UTC)
    create_audit_event(
        db, tenant_id=tenant_id, actor_user_id=actor_id, actor_email=actor_email,
        action="email.replay.rejected", subject_type="email_replay_request", subject_id=request.id,
        metadata_json={"reason": reason.strip(), "messageSent": False},
    )
    db.commit()
    return _serialize(request)
