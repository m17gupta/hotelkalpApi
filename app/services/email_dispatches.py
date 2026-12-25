from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.exc import OperationalError, ProgrammingError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import EmailDispatchModel, EmailSuppressionModel, OutboxEventModel
from app.repositories.platform import create_audit_event
from app.services.email_connections import _fernet
from app.services.template_library import resolve_approved_email_revision


EMAIL_PATTERN = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
ALLOWED_CONNECTION_POLICIES = {"business_only", "business_then_fixed_default"}
ALLOWED_AUDIENCE_KINDS = {"event_actor", "business_member", "customer", "explicit_internal"}


@dataclass(frozen=True)
class StageDispatchResult:
    dispatch: dict
    deduplicated: bool


def _normalize_recipients(recipients: list[str]) -> list[str]:
    normalized = sorted({value.strip().lower() for value in recipients if value.strip()})
    if len(normalized) != 1:
        raise ValueError("A governed dispatch requires exactly one recipient")
    if any(not EMAIL_PATTERN.fullmatch(value) for value in normalized):
        raise ValueError("A dispatch contains an invalid recipient")
    return normalized


def recipient_hash(settings: Settings, tenant_id: str, value: str) -> str:
    hash_key = hashlib.sha256(f"{settings.encryption_key}:{tenant_id}".encode()).digest()
    return "sha256:" + hashlib.sha256(hash_key + value.strip().lower().encode()).hexdigest()


def _serialize(row: EmailDispatchModel) -> dict:
    return {
        "id": row.id,
        "tenantId": row.tenant_id,
        "sourceEventId": row.source_event_id,
        "eventName": row.event_name,
        "idempotencyKey": row.idempotency_key,
        "templateId": row.template_id,
        "templateRevisionId": row.template_revision_id,
        "templateChecksum": row.template_checksum,
        "connectionPolicy": row.connection_policy,
        "audiencePolicy": row.audience_policy_json,
        "recipientHashes": row.recipient_hashes_json,
        "recipientCount": len(row.recipient_hashes_json or []),
        "status": row.status,
        "attemptCount": row.attempt_count,
        "maxAttempts": row.max_attempts,
        "nextAttemptAt": row.next_attempt_at,
        "lastErrorCode": row.last_error_code,
        "createdAt": row.created_at,
    }


def list_dispatches(db: Session, *, tenant_id: str, limit: int = 100) -> list[dict]:
    try:
        rows = db.scalars(select(EmailDispatchModel).where(
            EmailDispatchModel.tenant_id == tenant_id,
        ).order_by(EmailDispatchModel.created_at.desc()).limit(min(max(limit, 1), 200))).all()
    except (OperationalError, ProgrammingError):
        db.rollback()
        return []
    return [_serialize(row) for row in rows]


def stage_event_dispatch(
    db: Session, *, settings: Settings, template_database, tenant_id: str,
    source_event_id: str, event_name: str, idempotency_key: str,
    template_id: str, template_revision_id: str, connection_policy: str,
    audience_policy: dict, recipients: list[str], context: dict,
    actor_id: str, actor_email: str | None = None, max_attempts: int = 5,
) -> StageDispatchResult:
    """Create an encrypted, non-sending dispatch intent from authoritative evidence."""
    if connection_policy not in ALLOWED_CONNECTION_POLICIES:
        raise ValueError("Unsupported email connection policy")
    if audience_policy.get("kind") not in ALLOWED_AUDIENCE_KINDS:
        raise ValueError("Unsupported email audience policy")
    if not 1 <= max_attempts <= 10:
        raise ValueError("max_attempts must be between 1 and 10")
    if not 8 <= len(idempotency_key) <= 200:
        raise ValueError("Idempotency key must contain between 8 and 200 characters")
    event = db.scalar(select(OutboxEventModel).where(
        OutboxEventModel.id == source_event_id,
        OutboxEventModel.tenant_id == tenant_id,
        OutboxEventModel.event_name == event_name,
    ))
    if event is None:
        raise ValueError("Tenant-scoped source event was not found")
    template = resolve_approved_email_revision(
        template_database, tenant_id=tenant_id, template_id=template_id,
        revision_id=template_revision_id,
    )
    normalized = _normalize_recipients(recipients)
    context_json = json.dumps(context, sort_keys=True, separators=(",", ":"), default=str)
    if len(context_json.encode()) > 65536:
        raise ValueError("Email render context exceeds 64 KiB")
    intended_hashes = [recipient_hash(settings, tenant_id, value) for value in normalized]
    suppressed = set(db.scalars(select(EmailSuppressionModel.recipient_hash).where(
        EmailSuppressionModel.tenant_id == tenant_id,
        EmailSuppressionModel.recipient_hash.in_(intended_hashes),
        EmailSuppressionModel.active.is_(True),
        or_(EmailSuppressionModel.expires_at.is_(None), EmailSuppressionModel.expires_at > datetime.now(UTC)),
    )).all())
    permitted = [(value, value_hash) for value, value_hash in zip(normalized, intended_hashes) if value_hash not in suppressed]
    normalized = [value for value, _ in permitted]
    recipient_hashes = [value_hash for _, value_hash in permitted]
    recipient_json = json.dumps(normalized, separators=(",", ":"))
    canonical = {
        "sourceEventId": source_event_id, "eventName": event_name,
        "templateRevisionId": template_revision_id, "templateChecksum": template["checksum"],
        "connectionPolicy": connection_policy, "audiencePolicy": audience_policy,
        "recipientHashes": intended_hashes, "context": context,
    }
    intent_hash = "sha256:" + hashlib.sha256(
        json.dumps(canonical, sort_keys=True, separators=(",", ":"), default=str).encode()
    ).hexdigest()
    existing = db.scalar(select(EmailDispatchModel).where(
        EmailDispatchModel.tenant_id == tenant_id,
        EmailDispatchModel.idempotency_key == idempotency_key,
    ))
    if existing:
        if existing.intent_hash != intent_hash:
            raise ValueError("Idempotency key was already used with different email intent")
        return StageDispatchResult(_serialize(existing), True)
    cipher = _fernet(settings)
    row = EmailDispatchModel(
        tenant_id=tenant_id, source_event_id=source_event_id, event_name=event_name,
        idempotency_key=idempotency_key, intent_hash=intent_hash,
        template_id=template_id, template_revision_id=template_revision_id,
        template_checksum=template["checksum"], connection_policy=connection_policy,
        audience_policy_json=audience_policy, recipient_hashes_json=recipient_hashes,
        recipient_ciphertext=cipher.encrypt(recipient_json.encode()).decode(),
        context_ciphertext=cipher.encrypt(context_json.encode()).decode(),
        status="staged" if normalized else "suppressed", max_attempts=max_attempts, created_by=actor_id,
    )
    db.add(row)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        existing = db.scalar(select(EmailDispatchModel).where(
            EmailDispatchModel.tenant_id == tenant_id,
            EmailDispatchModel.idempotency_key == idempotency_key,
        ))
        if existing and existing.intent_hash == intent_hash:
            return StageDispatchResult(_serialize(existing), True)
        raise ValueError("Conflicting email dispatch intent")
    create_audit_event(
        db, tenant_id=tenant_id, actor_user_id=actor_id, actor_email=actor_email,
        action="email.dispatch.staged", subject_type="email_dispatch", subject_id=row.id,
        metadata_json={
            "sourceEventId": source_event_id, "eventName": event_name,
            "templateRevisionId": template_revision_id, "templateChecksum": template["checksum"],
            "connectionPolicy": connection_policy, "audienceKind": audience_policy["kind"],
            "recipientCount": len(normalized), "suppressedCount": len(suppressed),
            "status": row.status, "messageSent": False,
        },
    )
    db.commit()
    db.refresh(row)
    return StageDispatchResult(_serialize(row), False)
