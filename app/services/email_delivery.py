from __future__ import annotations

import hashlib
import hmac
import re
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError, OperationalError, ProgrammingError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import (
    EmailDeliveryReceiptModel, EmailDispatchAttemptModel, EmailDispatchModel,
    EmailSuppressionModel,
)
from app.repositories.platform import create_audit_event
from app.services.email_dispatches import recipient_hash


SAFE_CODE = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,79}$")
CONNECTION_SOURCES = {"business", "platform_default", "unresolved"}
RECEIPT_TYPES = {"delivered", "deferred", "bounced", "complained", "rejected"}
SUPPRESSION_REASONS = {"manual", "hard_bounce", "complaint", "unsubscribe", "policy"}


def delivery_evidence(db: Session, *, tenant_id: str, limit: int = 100) -> dict:
    bounded = min(max(limit, 1), 200)
    try:
        attempts = db.scalars(select(EmailDispatchAttemptModel).where(
            EmailDispatchAttemptModel.tenant_id == tenant_id,
        ).order_by(EmailDispatchAttemptModel.created_at.desc()).limit(bounded)).all()
        receipts = db.scalars(select(EmailDeliveryReceiptModel).where(
            EmailDeliveryReceiptModel.tenant_id == tenant_id,
        ).order_by(EmailDeliveryReceiptModel.created_at.desc()).limit(bounded)).all()
        suppressions = db.scalars(select(EmailSuppressionModel).where(
            EmailSuppressionModel.tenant_id == tenant_id,
            EmailSuppressionModel.active.is_(True),
        ).order_by(EmailSuppressionModel.created_at.desc()).limit(bounded)).all()
    except (OperationalError, ProgrammingError):
        db.rollback()
        return {"attempts": [], "receipts": [], "suppressions": [],
                "counts": {"attempts": 0, "receipts": 0, "activeSuppressions": 0}}
    return {
        "attempts": [{
            "id": row.id, "dispatchId": row.dispatch_id, "attemptNumber": row.attempt_number,
            "state": row.state, "connectionSource": row.connection_source,
            "errorCode": row.error_code, "retryable": row.retryable,
            "completedAt": row.completed_at, "createdAt": row.created_at,
        } for row in attempts],
        "receipts": [{
            "id": row.id, "dispatchId": row.dispatch_id, "attemptId": row.attempt_id,
            "providerKey": row.provider_key, "receiptType": row.receipt_type,
            "occurredAt": row.occurred_at, "evidence": row.evidence_json,
        } for row in receipts],
        "suppressions": [{
            "id": row.id, "recipientHash": row.recipient_hash, "reasonCode": row.reason_code,
            "source": row.source, "expiresAt": row.expires_at, "createdAt": row.created_at,
        } for row in suppressions],
        "counts": {"attempts": len(attempts), "receipts": len(receipts),
                   "activeSuppressions": len(suppressions)},
    }


def _token_hash(token: str) -> str:
    return "sha256:" + hashlib.sha256(token.encode()).hexdigest()


def _provider_hash(settings: Settings, tenant_id: str, value: str) -> str:
    key = hashlib.sha256(f"email-provider:{settings.encryption_key}:{tenant_id}".encode()).digest()
    return "sha256:" + hmac.new(key, value.encode(), hashlib.sha256).hexdigest()


def queue_dispatch(db: Session, *, settings: Settings, tenant_id: str, dispatch_id: str, actor_id: str, actor_email: str | None, reason: str) -> dict:
    if not settings.email_dispatch_queue_enabled:
        raise ValueError("Governed email dispatch queue rollout gate is disabled")
    row = db.scalar(select(EmailDispatchModel).where(
        EmailDispatchModel.id == dispatch_id, EmailDispatchModel.tenant_id == tenant_id,
    ))
    if row is None:
        raise LookupError("Email dispatch was not found")
    if row.status != "staged":
        raise ValueError(f"Only a staged dispatch can be queued; current state is {row.status}")
    now = datetime.now(UTC)
    tenant_count = int(db.scalar(select(func.count(EmailDispatchModel.id)).where(
        EmailDispatchModel.tenant_id == tenant_id,
        EmailDispatchModel.created_at >= now - timedelta(days=1),
        EmailDispatchModel.status.notin_(["staged", "suppressed"]),
    )) or 0)
    recent = db.scalars(select(EmailDispatchModel).where(
        EmailDispatchModel.tenant_id == tenant_id,
        EmailDispatchModel.created_at >= now - timedelta(hours=1),
        EmailDispatchModel.status.notin_(["staged", "suppressed"]),
    )).all()
    recipient_hashes = set(row.recipient_hashes_json or [])
    recipient_count = sum(bool(recipient_hashes.intersection(item.recipient_hashes_json or [])) for item in recent)
    if tenant_count >= settings.email_daily_tenant_limit or recipient_count >= settings.email_hourly_recipient_limit:
        create_audit_event(
            db, tenant_id=tenant_id, actor_user_id=actor_id, actor_email=actor_email,
            action="email.dispatch.queue_denied", subject_type="email_dispatch", subject_id=row.id,
            metadata_json={"reason": "volume_policy", "tenantDailyCount": tenant_count,
                           "recipientHourlyCount": recipient_count, "messageSent": False},
        )
        db.commit()
        raise ValueError("Governed email volume policy denied queue entry")
    row.status = "queued"
    row.next_attempt_at = now
    create_audit_event(
        db, tenant_id=tenant_id, actor_user_id=actor_id, actor_email=actor_email,
        action="email.dispatch.queued", subject_type="email_dispatch", subject_id=row.id,
        metadata_json={"reason": reason, "messageSent": False},
    )
    db.commit()
    return {"id": row.id, "status": row.status, "nextAttemptAt": row.next_attempt_at}


def lease_attempt(db: Session, *, settings: Settings, tenant_id: str, dispatch_id: str, lease_token: str) -> dict:
    if not settings.email_delivery_worker_enabled:
        raise ValueError("Governed email delivery worker rollout gate is disabled")
    if len(lease_token) < 32:
        raise ValueError("Lease token must contain at least 32 characters")
    now = datetime.now(UTC)
    row = db.scalar(select(EmailDispatchModel).where(
        EmailDispatchModel.id == dispatch_id, EmailDispatchModel.tenant_id == tenant_id,
    ).with_for_update())
    if row is None:
        raise LookupError("Email dispatch was not found")
    due = row.next_attempt_at
    if due and due.tzinfo is None:
        due = due.replace(tzinfo=UTC)
    if row.status not in {"queued", "retry_wait"} or (due and due > now):
        raise ValueError("Email dispatch is not ready for an attempt")
    if row.attempt_count >= row.max_attempts:
        row.status = "failed"
        db.commit()
        raise ValueError("Email dispatch exhausted its bounded attempts")
    row.attempt_count += 1
    row.status = "leased"
    attempt = EmailDispatchAttemptModel(
        tenant_id=tenant_id, dispatch_id=row.id, attempt_number=row.attempt_count,
        state="leased", lease_token_hash=_token_hash(lease_token),
    )
    db.add(attempt)
    db.commit()
    db.refresh(attempt)
    return {"attemptId": attempt.id, "dispatchId": row.id, "attemptNumber": attempt.attempt_number,
            "status": row.status, "leaseToken": lease_token}


def complete_attempt(
    db: Session, *, settings: Settings, tenant_id: str, dispatch_id: str,
    attempt_id: str, lease_token: str, outcome: str, connection_source: str,
    connection_id: str | None = None, provider_message_id: str | None = None,
    error_code: str | None = None,
) -> dict:
    row = db.scalar(select(EmailDispatchModel).where(
        EmailDispatchModel.id == dispatch_id, EmailDispatchModel.tenant_id == tenant_id,
    ).with_for_update())
    attempt = db.scalar(select(EmailDispatchAttemptModel).where(
        EmailDispatchAttemptModel.id == attempt_id,
        EmailDispatchAttemptModel.dispatch_id == dispatch_id,
        EmailDispatchAttemptModel.tenant_id == tenant_id,
    ))
    if row is None or attempt is None or attempt.state != "leased":
        raise LookupError("Active email attempt was not found")
    if not hmac.compare_digest(attempt.lease_token_hash, _token_hash(lease_token)):
        raise ValueError("Email attempt lease token is invalid")
    if connection_source not in CONNECTION_SOURCES:
        raise ValueError("Connection source is invalid")
    if outcome == "accepted":
        if connection_source == "unresolved":
            raise ValueError("Accepted handoff requires a resolved connection")
        if not provider_message_id:
            raise ValueError("Provider message identifier is required for accepted handoff")
    elif outcome in {"retryable_failure", "terminal_failure"}:
        if not error_code or not SAFE_CODE.fullmatch(error_code):
            raise ValueError("A sanitized error code is required")
    else:
        raise ValueError("Attempt outcome is invalid")
    attempt.connection_source = connection_source
    attempt.connection_id = connection_id
    attempt.completed_at = datetime.now(UTC)
    if outcome == "accepted":
        attempt.state = "accepted"
        attempt.retryable = False
        attempt.provider_message_id_hash = _provider_hash(settings, tenant_id, provider_message_id)
        row.status = "accepted"
        row.next_attempt_at = None
    elif outcome in {"retryable_failure", "terminal_failure"}:
        retryable = outcome == "retryable_failure" and row.attempt_count < row.max_attempts
        attempt.state = "retryable_failure" if retryable else "terminal_failure"
        attempt.retryable = retryable
        attempt.error_code = error_code
        row.last_error_code = error_code
        if retryable:
            delay = min(21600, 60 * (2 ** max(0, row.attempt_count - 1)))
            row.status = "retry_wait"
            row.next_attempt_at = datetime.now(UTC) + timedelta(seconds=delay)
        else:
            row.status = "failed"
            row.next_attempt_at = None
    create_audit_event(
        db, tenant_id=tenant_id, actor_user_id="email-delivery-worker", actor_email=None,
        action="email.dispatch.attempt_completed", subject_type="email_dispatch", subject_id=row.id,
        metadata_json={"attemptNumber": attempt.attempt_number, "outcome": attempt.state,
                       "connectionSource": connection_source, "errorCode": attempt.error_code,
                       "nextState": row.status},
    )
    db.commit()
    return {"dispatchId": row.id, "attemptId": attempt.id, "status": row.status,
            "attemptCount": row.attempt_count, "maxAttempts": row.max_attempts,
            "nextAttemptAt": row.next_attempt_at, "errorCode": row.last_error_code}


def add_suppression(
    db: Session, *, settings: Settings, tenant_id: str, email: str,
    reason_code: str, source: str, actor_id: str, expires_at: datetime | None = None,
) -> dict:
    if reason_code not in SUPPRESSION_REASONS or not SAFE_CODE.fullmatch(source) or len(source) > 32:
        raise ValueError("Suppression reason or source is invalid")
    value_hash = recipient_hash(settings, tenant_id, email)
    row = db.scalar(select(EmailSuppressionModel).where(
        EmailSuppressionModel.tenant_id == tenant_id,
        EmailSuppressionModel.recipient_hash == value_hash,
    ))
    if row is None:
        row = EmailSuppressionModel(
            tenant_id=tenant_id, recipient_hash=value_hash, reason_code=reason_code,
            source=source, active=True, expires_at=expires_at, created_by=actor_id,
        )
        db.add(row)
    else:
        row.reason_code = reason_code
        row.source = source
        row.active = True
        row.expires_at = expires_at
    db.flush()
    create_audit_event(
        db, tenant_id=tenant_id, actor_user_id=actor_id, actor_email=None,
        action="email.suppression.upserted", subject_type="email_suppression", subject_id=row.id,
        metadata_json={"recipientHash": value_hash, "reasonCode": reason_code,
                       "source": source, "active": True, "expiresAt": expires_at},
    )
    db.commit()
    return {"id": row.id, "recipientHash": row.recipient_hash, "reasonCode": row.reason_code,
            "source": row.source, "active": row.active, "expiresAt": row.expires_at}


def record_receipt(
    db: Session, *, settings: Settings, tenant_id: str, provider_key: str,
    provider_event_id: str, provider_message_id: str, receipt_type: str,
    occurred_at: datetime, evidence: dict,
) -> dict:
    if not SAFE_CODE.fullmatch(provider_key) or len(provider_key) > 20 or receipt_type not in RECEIPT_TYPES:
        raise ValueError("Provider or receipt type is invalid")
    event_hash = _provider_hash(settings, tenant_id, provider_event_id)
    existing = db.scalar(select(EmailDeliveryReceiptModel).where(
        EmailDeliveryReceiptModel.tenant_id == tenant_id,
        EmailDeliveryReceiptModel.provider_key == provider_key,
        EmailDeliveryReceiptModel.provider_event_id_hash == event_hash,
    ))
    if existing:
        return {"id": existing.id, "dispatchId": existing.dispatch_id,
                "receiptType": existing.receipt_type, "deduplicated": True}
    message_hash = _provider_hash(settings, tenant_id, provider_message_id)
    attempt = db.scalar(select(EmailDispatchAttemptModel).where(
        EmailDispatchAttemptModel.tenant_id == tenant_id,
        EmailDispatchAttemptModel.provider_message_id_hash == message_hash,
    ))
    if attempt is None:
        raise LookupError("Accepted email attempt was not found for receipt")
    dispatch = db.scalar(select(EmailDispatchModel).where(
        EmailDispatchModel.id == attempt.dispatch_id,
        EmailDispatchModel.tenant_id == tenant_id,
    ).with_for_update())
    if dispatch is None:
        raise LookupError("Email dispatch was not found for receipt")
    safe_evidence = {key: evidence[key] for key in ("responseCode", "category") if key in evidence}
    receipt = EmailDeliveryReceiptModel(
        tenant_id=tenant_id, dispatch_id=dispatch.id, attempt_id=attempt.id,
        provider_key=provider_key, provider_event_id_hash=event_hash,
        receipt_type=receipt_type, occurred_at=occurred_at, evidence_json=safe_evidence,
    )
    db.add(receipt)
    if receipt_type != "deferred":
        dispatch.status = receipt_type
    if receipt_type in {"bounced", "complained"}:
        reason = "hard_bounce" if receipt_type == "bounced" else "complaint"
        for value_hash in dispatch.recipient_hashes_json or []:
            suppression = db.scalar(select(EmailSuppressionModel).where(
                EmailSuppressionModel.tenant_id == tenant_id,
                EmailSuppressionModel.recipient_hash == value_hash,
            ))
            if suppression is None:
                db.add(EmailSuppressionModel(
                    tenant_id=tenant_id, recipient_hash=value_hash, reason_code=reason,
                    source=f"receipt_{provider_key}", active=True, created_by="receipt-ingest",
                ))
            else:
                suppression.reason_code = reason
                suppression.source = f"receipt_{provider_key}"
                suppression.active = True
    create_audit_event(
        db, tenant_id=tenant_id, actor_user_id="email-receipt-ingest", actor_email=None,
        action="email.delivery.receipt_recorded", subject_type="email_dispatch", subject_id=dispatch.id,
        metadata_json={"provider": provider_key, "receiptType": receipt_type,
                       "attemptId": attempt.id, "suppressionApplied": receipt_type in {"bounced", "complained"}},
    )
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        existing = db.scalar(select(EmailDeliveryReceiptModel).where(
            EmailDeliveryReceiptModel.tenant_id == tenant_id,
            EmailDeliveryReceiptModel.provider_key == provider_key,
            EmailDeliveryReceiptModel.provider_event_id_hash == event_hash,
        ))
        if existing:
            return {"id": existing.id, "dispatchId": existing.dispatch_id,
                    "receiptType": existing.receipt_type, "deduplicated": True}
        raise
    return {"id": receipt.id, "dispatchId": dispatch.id, "receiptType": receipt_type,
            "deduplicated": False}
