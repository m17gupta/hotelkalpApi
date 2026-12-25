from __future__ import annotations

from collections.abc import Callable
from typing import Any
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.security import SessionContext
from app.db.models import KcpApiExecutionModel
from app.repositories.platform import create_audit_event
from app.services.errors import ConflictError
from app.services.kcp_canonical import canonical_checksum


WriteHandler = Callable[[], tuple[dict[str, Any], bool]]


def _validate_replay(
    row: KcpApiExecutionModel,
    *,
    operation: str,
    request_hash: str,
) -> None:
    if row.operation != operation or row.request_hash != request_hash:
        raise ConflictError(
            "Idempotency-Key is already associated with a different KCP request."
        )


def _existing_execution(
    db: Session,
    *,
    scope_key: str,
    idempotency_key: str,
) -> KcpApiExecutionModel | None:
    return db.scalar(
        select(KcpApiExecutionModel).where(
            KcpApiExecutionModel.scope_key == scope_key,
            KcpApiExecutionModel.idempotency_key == idempotency_key,
        )
    )


def execute_kcp_write(
    db: Session,
    *,
    session: SessionContext,
    operation: str,
    idempotency_key: str,
    request_payload: dict[str, Any],
    subject_type: str,
    subject_id: str,
    request_path: str,
    tenant_scoped: bool,
    handler: WriteHandler,
    inactive: bool = False,
) -> tuple[dict[str, Any], bool]:
    """Execute one governed KCP operation with durable idempotency evidence."""

    tenant_id = str(session.tenant_id) if tenant_scoped else None
    scope_key = f"tenant:{tenant_id}" if tenant_id else "platform"
    request_hash = canonical_checksum(
        {"operation": operation, "payload": request_payload}
    )
    row = _existing_execution(
        db,
        scope_key=scope_key,
        idempotency_key=idempotency_key,
    )
    if row:
        _validate_replay(row, operation=operation, request_hash=request_hash)
        if row.status == "succeeded":
            return dict(row.response_json or {}), True
        if row.status == "executing":
            raise ConflictError(
                "A KCP operation with this Idempotency-Key is still processing."
            )
        row.status = "executing"
        row.error_json = {}
        db.add(row)
        db.commit()
    else:
        row = KcpApiExecutionModel(
            execution_id=f"kcp_exec_{uuid4().hex}",
            scope_key=scope_key,
            tenant_id=tenant_id,
            actor_user_id=str(session.user_id),
            operation=operation,
            idempotency_key=idempotency_key,
            request_hash=request_hash,
            status="executing",
        )
        db.add(row)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            concurrent = _existing_execution(
                db,
                scope_key=scope_key,
                idempotency_key=idempotency_key,
            )
            if not concurrent:
                raise
            _validate_replay(
                concurrent,
                operation=operation,
                request_hash=request_hash,
            )
            if concurrent.status == "succeeded":
                return dict(concurrent.response_json or {}), True
            raise ConflictError(
                "A KCP operation with this Idempotency-Key is still processing."
            )

    try:
        record, deduplicated = handler()
        response = {
            "record": record,
            "deduplicated": deduplicated,
            "inactive": inactive,
        }
        audit = create_audit_event(
            db,
            tenant_id=tenant_id,
            actor_user_id=str(session.user_id),
            actor_email=session.email,
            action=operation,
            subject_type=subject_type,
            subject_id=subject_id,
            description="Authenticated governed KCP operation.",
            request_path=request_path,
            request_method="POST",
            status_code=201,
            metadata_json={
                "idempotencyKey": idempotency_key,
                "requestHash": request_hash,
                "recordChecksum": record.get("checksum")
                or record.get("siteChecksum"),
                "deduplicated": deduplicated,
                "inactive": inactive,
            },
            force=True,
        )
        response["auditId"] = str(audit.id)
        row.status = "succeeded"
        row.response_json = response
        row.audit_event_id = str(audit.id)
        db.add(row)
        db.commit()
        return response, False
    except Exception as exc:
        db.rollback()
        row = db.get(KcpApiExecutionModel, row.id)
        if row:
            row.status = "failed"
            row.error_json = {
                "type": exc.__class__.__name__,
                "message": str(exc),
            }
            db.add(row)
            failure_audit = create_audit_event(
                db,
                tenant_id=tenant_id,
                actor_user_id=str(session.user_id),
                actor_email=session.email,
                action=f"{operation}.failed",
                subject_type=subject_type,
                subject_id=subject_id,
                description="Governed KCP operation failed.",
                request_path=request_path,
                request_method="POST",
                status_code=422,
                metadata_json={
                    "idempotencyKey": idempotency_key,
                    "requestHash": request_hash,
                    "errorType": exc.__class__.__name__,
                },
                force=True,
            )
            row.audit_event_id = str(failure_audit.id)
            db.commit()
        raise
