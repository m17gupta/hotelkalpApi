from __future__ import annotations

import hashlib
import hmac
import json
from dataclasses import dataclass
from typing import Any, Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import EmailDispatchAttemptModel, EmailDispatchModel
from app.services.email_connections import (
    _fernet,
    active_smtp_configuration,
    platform_default_smtp_configuration,
)
from app.services.email_event_catalog import EMAIL_EVENT_CATALOG
from app.services.email_rendering import RenderedEmail, render_approved_email_payload
from app.services.smtp_verification import validate_smtp_target
from app.services.template_library import resolve_approved_email_revision


@dataclass(frozen=True)
class PreparedEmailDelivery:
    dispatch_id: str
    attempt_id: str
    connection_source: str
    connection_id: str | None
    smtp: dict[str, Any]
    recipients: tuple[str, ...]
    message: RenderedEmail


def _token_hash(token: str) -> str:
    return "sha256:" + hashlib.sha256(token.encode()).hexdigest()


def prepare_leased_delivery(
    db: Session, *, settings: Settings, template_database, tenant_id: str,
    dispatch_id: str, attempt_id: str, lease_token: str,
    resolver: Callable | None = None,
) -> PreparedEmailDelivery:
    """Resolve sensitive delivery material internally; this function never sends."""
    if not settings.email_delivery_worker_enabled:
        raise ValueError("Governed email delivery worker rollout gate is disabled")
    row = db.scalar(select(EmailDispatchModel).where(
        EmailDispatchModel.id == dispatch_id, EmailDispatchModel.tenant_id == tenant_id,
    ))
    attempt = db.scalar(select(EmailDispatchAttemptModel).where(
        EmailDispatchAttemptModel.id == attempt_id,
        EmailDispatchAttemptModel.dispatch_id == dispatch_id,
        EmailDispatchAttemptModel.tenant_id == tenant_id,
    ))
    if row is None or attempt is None or row.status != "leased" or attempt.state != "leased":
        raise LookupError("Active email attempt was not found")
    if not hmac.compare_digest(attempt.lease_token_hash, _token_hash(lease_token)):
        raise ValueError("Email attempt lease token is invalid")
    template = resolve_approved_email_revision(
        template_database, tenant_id=tenant_id, template_id=row.template_id,
        revision_id=row.template_revision_id,
    )
    if template["checksum"] != row.template_checksum:
        raise ValueError("Approved email template checksum changed after staging")
    cipher = _fernet(settings)
    recipients = json.loads(cipher.decrypt(row.recipient_ciphertext.encode()).decode())
    context = json.loads(cipher.decrypt(row.context_ciphertext.encode()).decode())
    if not isinstance(recipients, list) or not recipients or not isinstance(context, dict):
        raise ValueError("Encrypted email delivery material is invalid")
    message = render_approved_email_payload(template["payload"], context)

    smtp = active_smtp_configuration(db, settings, tenant_id)
    source = "business"
    if smtp is None:
        definition = EMAIL_EVENT_CATALOG.get(row.event_name) or {}
        exact_fallback = definition.get("platformFallbackTemplate")
        allowed_keys = settings.default_email_template_keys
        if (row.connection_policy != "business_then_fixed_default"
                or exact_fallback != template["key"] or template["key"] not in allowed_keys
                or row.template_id != f"fixed:{exact_fallback}"
                or row.template_revision_id != f"fixed:{exact_fallback}:v1"):
            raise ValueError("No active Business email connection and fixed default fallback is not authorized")
        smtp = platform_default_smtp_configuration(settings)
        source = "platform_default"
    if smtp is None:
        raise ValueError("No governed email connection is available")
    validate_kwargs = {"private_allowlist": settings.email_smtp_private_hosts}
    if resolver is not None:
        validate_kwargs["resolver"] = resolver
    validate_smtp_target(str(smtp["host"]), int(smtp["port"]), **validate_kwargs)
    return PreparedEmailDelivery(
        dispatch_id=row.id, attempt_id=attempt.id, connection_source=source,
        connection_id=smtp.get("connectionId"), smtp=smtp,
        recipients=tuple(recipients), message=message,
    )
