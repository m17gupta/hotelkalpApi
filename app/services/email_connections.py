from __future__ import annotations

import base64
import hashlib
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from cryptography.fernet import Fernet
from sqlalchemy import select
from sqlalchemy.exc import OperationalError, ProgrammingError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import (
    EmailConnectionCredentialModel,
    EmailConnectionModel,
    EmailConnectionVerificationModel,
)
from app.repositories.platform import create_audit_event
from app.services.smtp_verification import verify_smtp_connectivity


ALLOWED_ENCRYPTION = {"STARTTLS", "SSL"}
ALLOWED_PORTS = {465, 587, 2525}
LIFECYCLE_ACTIONS = {
    "activate": ({"verified", "suspended"}, "active"),
    "suspend": ({"draft", "testing", "verified", "active", "degraded"}, "suspended"),
    "revoke": ({"draft", "testing", "verified", "active", "degraded", "suspended"}, "revoked"),
}
CONNECTION_STATE_PRIORITY = {
    "active": 0,
    "verified": 1,
    "testing": 2,
    "draft": 3,
    "degraded": 4,
    "suspended": 5,
}


def _fernet(settings: Settings) -> Fernet:
    from app.core.credential_crypto import credential_cipher
    return credential_cipher(settings)


def _serialize(connection: EmailConnectionModel) -> dict:
    return {
        "id": connection.id,
        "tenantId": connection.tenant_id,
        "purpose": connection.purpose,
        "providerKey": connection.provider_key,
        "displayName": connection.display_name,
        "state": connection.state,
        "host": connection.host,
        "port": connection.port,
        "encryption": connection.encryption,
        "username": connection.username,
        "fromEmail": connection.from_email,
        "fromName": connection.from_name,
        "credentialConfigured": bool(connection.credential_ref),
        "credentialRef": connection.credential_ref,
        "verifiedAt": connection.verified_at,
        "activatedAt": connection.activated_at,
        "createdAt": connection.created_at,
    }


def list_connections(db: Session, tenant_id: str) -> list[dict]:
    try:
        rows = db.scalars(
            select(EmailConnectionModel)
            .where(EmailConnectionModel.tenant_id == tenant_id)
            .order_by(EmailConnectionModel.created_at.desc())
        ).all()
    except (OperationalError, ProgrammingError):
        db.rollback()
        return []
    return [_serialize(row) for row in rows]


def select_primary_connection(connections: list[dict]) -> dict | None:
    """Choose the usable tenant SMTP record consistently across API clients."""
    candidates = [
        connection
        for connection in connections
        if connection.get("state") != "revoked"
        and connection.get("providerKey") == "smtp"
        and connection.get("purpose") == "transactional"
        and connection.get("host")
        and connection.get("port")
        and connection.get("fromEmail")
    ]
    return min(
        candidates,
        key=lambda connection: CONNECTION_STATE_PRIORITY.get(
            str(connection.get("state")), 99
        ),
        default=None,
    )


def active_smtp_configuration(db: Session, settings: Settings, tenant_id: str) -> dict | None:
    """Resolve a verified active tenant connection for the delivery worker."""
    try:
        row = db.scalar(
            select(EmailConnectionModel).where(
                EmailConnectionModel.tenant_id == tenant_id,
                EmailConnectionModel.purpose == "transactional",
                EmailConnectionModel.provider_key == "smtp",
                EmailConnectionModel.state == "active",
            )
        )
    except (OperationalError, ProgrammingError):
        # Compatibility during additive schema rollout; legacy Blueprint SMTP
        # remains available until the reviewed migration has been applied.
        db.rollback()
        return None
    if row is None or row.verified_at is None:
        return None
    secret = None
    if row.credential_ref:
        credential = db.get(EmailConnectionCredentialModel, row.credential_ref)
        if credential is None or credential.tenant_id != tenant_id or credential.connection_id != row.id:
            return None
        secret = _fernet(settings).decrypt(credential.ciphertext.encode()).decode()
    return {
        "host": row.host,
        "port": row.port,
        "username": row.username,
        "password": secret,
        "fromEmail": row.from_email,
        "fromName": row.from_name,
        "encryption": row.encryption,
        "connectionId": row.id,
        "credentialRef": row.credential_ref,
    }


def platform_default_smtp_configuration(settings: Settings) -> dict | None:
    """Resolve the explicitly enabled platform sender without exposing secrets."""
    if not settings.default_email_enabled:
        return None
    configuration = {
        "host": settings.smtp_host,
        "port": settings.smtp_port,
        "username": settings.smtp_username,
        "password": settings.smtp_password,
        "fromEmail": settings.smtp_from_email,
        "fromName": settings.smtp_from_name or "Kalp OS",
        "encryption": "STARTTLS"
        if (settings.smtp_encryption or "TLS").upper() == "TLS"
        else (settings.smtp_encryption or "").upper(),
        "connectionId": None,
        "credentialRef": None,
    }
    if not configuration["host"] or not configuration["port"] or not configuration["fromEmail"]:
        return None
    return configuration


def create_connection(db: Session, *, tenant_id: str, actor_id: str, actor_email: str | None, payload) -> dict:
    encryption = payload.encryption.strip().upper()
    if encryption not in ALLOWED_ENCRYPTION:
        raise ValueError("Encryption must be STARTTLS or SSL")
    if payload.port not in ALLOWED_PORTS:
        raise ValueError("SMTP port must be 465, 587, or 2525")
    row = EmailConnectionModel(
        tenant_id=tenant_id,
        purpose="transactional",
        provider_key="smtp",
        display_name=payload.display_name.strip(),
        state="draft",
        host=payload.host.strip().lower(),
        port=payload.port,
        encryption=encryption,
        username=payload.username.strip() if payload.username else None,
        from_email=payload.from_email.strip().lower(),
        from_name=payload.from_name.strip() if payload.from_name else None,
        created_by=actor_id,
    )
    db.add(row)
    db.flush()
    create_audit_event(
        db, tenant_id=tenant_id, actor_user_id=actor_id, actor_email=actor_email,
        action="email.connection.created", subject_type="email_connection", subject_id=row.id,
        metadata_json={"provider": "smtp", "purpose": "transactional", "state": "draft", "host": row.host, "fromEmail": row.from_email},
    )
    db.commit()
    db.refresh(row)
    return _serialize(row)


def update_connection(db: Session, *, tenant_id: str, connection_id: str, actor_id: str, actor_email: str | None, payload) -> dict:
    row = db.scalar(select(EmailConnectionModel).where(EmailConnectionModel.id == connection_id, EmailConnectionModel.tenant_id == tenant_id))
    if row is None or row.state == "revoked":
        raise LookupError("Email connection was not found or is revoked")
    encryption = payload.encryption.strip().upper()
    if encryption not in ALLOWED_ENCRYPTION or payload.port not in ALLOWED_PORTS:
        raise ValueError("Use an approved SMTP port and encryption mode")
    previous = {"host": row.host, "port": row.port, "encryption": row.encryption, "fromEmail": row.from_email}
    row.display_name = payload.display_name.strip()
    row.host = payload.host.strip().lower()
    row.port = payload.port
    row.encryption = encryption
    row.username = payload.username.strip() if payload.username else None
    row.from_email = payload.from_email.strip().lower()
    row.from_name = payload.from_name.strip() if payload.from_name else None
    row.state = "testing"
    row.verified_at = None
    row.activated_at = None
    create_audit_event(
        db, tenant_id=tenant_id, actor_user_id=actor_id, actor_email=actor_email,
        action="email.connection.updated", subject_type="email_connection", subject_id=row.id,
        metadata_json={"previous": previous, "current": {"host": row.host, "port": row.port, "encryption": row.encryption, "fromEmail": row.from_email}, "verificationInvalidated": True},
    )
    db.commit()
    return _serialize(row)


def replace_credential(db: Session, *, settings: Settings, tenant_id: str, connection_id: str, actor_id: str, actor_email: str | None, secret: str) -> dict:
    row = db.scalar(select(EmailConnectionModel).where(EmailConnectionModel.id == connection_id, EmailConnectionModel.tenant_id == tenant_id))
    if row is None or row.state == "revoked":
        raise LookupError("Email connection was not found or is revoked")
    reference = row.credential_ref or f"emailcred:{tenant_id}:{uuid4()}"
    credential = db.get(EmailConnectionCredentialModel, reference)
    ciphertext = _fernet(settings).encrypt(secret.encode()).decode()
    if credential is None:
        credential = EmailConnectionCredentialModel(
            credential_ref=reference, tenant_id=tenant_id, connection_id=row.id,
            ciphertext=ciphertext, key_version=1, rotated_by=actor_id,
        )
        db.add(credential)
    else:
        credential.ciphertext = ciphertext
        credential.key_version += 1
        credential.rotated_by = actor_id
    row.credential_ref = reference
    row.state = "testing"
    row.verified_at = None
    row.activated_at = None
    create_audit_event(
        db, tenant_id=tenant_id, actor_user_id=actor_id, actor_email=actor_email,
        action="email.connection.credential_rotated", subject_type="email_connection", subject_id=row.id,
        metadata_json={"credentialRef": reference, "keyVersion": credential.key_version, "verificationInvalidated": True},
    )
    db.commit()
    return _serialize(row)


def record_configuration_check(db: Session, *, tenant_id: str, connection_id: str, actor_id: str, actor_email: str | None) -> dict:
    row = db.scalar(select(EmailConnectionModel).where(EmailConnectionModel.id == connection_id, EmailConnectionModel.tenant_id == tenant_id))
    if row is None or row.state == "revoked":
        raise LookupError("Email connection was not found or is revoked")
    missing = []
    if not row.host: missing.append("host")
    if not row.from_email: missing.append("fromEmail")
    if row.username and not row.credential_ref: missing.append("credential")
    outcome = "passed" if not missing else "failed"
    evidence = {"mode": "configuration_only", "missing": missing, "networkContacted": False, "configRevision": _configuration_revision(db, row)}
    verification = EmailConnectionVerificationModel(
        tenant_id=tenant_id, connection_id=row.id, check_type="configuration",
        outcome=outcome, evidence_json=evidence, checked_by=actor_id,
    )
    db.add(verification)
    if outcome == "passed" and row.state == "draft":
        row.state = "testing"
    create_audit_event(
        db, tenant_id=tenant_id, actor_user_id=actor_id, actor_email=actor_email,
        action="email.connection.configuration_checked", subject_type="email_connection", subject_id=row.id,
        metadata_json={"outcome": outcome, **evidence},
    )
    db.commit()
    return {"outcome": outcome, "evidence": evidence, "connection": _serialize(row)}


def record_sender_verification(db: Session, *, tenant_id: str, connection_id: str, actor_id: str, actor_email: str | None, evidence: dict, reason: str) -> dict:
    row = db.scalar(select(EmailConnectionModel).where(EmailConnectionModel.id == connection_id, EmailConnectionModel.tenant_id == tenant_id))
    if row is None or row.state not in {"testing", "verified", "suspended"}:
        raise ValueError("Connection must be in testing, verified, or suspended state")
    required = {"spf", "dkim", "dmarc", "providerSender"}
    if any(evidence.get(key) != "passed" for key in required):
        raise ValueError("SPF, DKIM, DMARC, and provider sender evidence must all pass")
    row.state = "verified"
    row.verified_at = datetime.now(UTC)
    verification = EmailConnectionVerificationModel(
        tenant_id=tenant_id, connection_id=row.id, check_type="sender_domain",
        outcome="passed", evidence_json={**evidence, "reason": reason, "configRevision": _configuration_revision(db, row)}, checked_by=actor_id,
    )
    db.add(verification)
    create_audit_event(
        db, tenant_id=tenant_id, actor_user_id=actor_id, actor_email=actor_email,
        action="email.connection.sender_verified", subject_type="email_connection", subject_id=row.id,
        metadata_json={"reason": reason, "controls": sorted(required)},
    )
    db.commit()
    return _serialize(row)


def check_smtp_connectivity(
    db: Session, *, settings: Settings, tenant_id: str, connection_id: str,
    actor_id: str, actor_email: str | None, reason: str,
) -> dict:
    row = db.scalar(select(EmailConnectionModel).where(
        EmailConnectionModel.id == connection_id,
        EmailConnectionModel.tenant_id == tenant_id,
    ))
    if row is None or row.state == "revoked":
        raise LookupError("Email connection was not found or is revoked")
    password = None
    if row.credential_ref:
        credential = db.get(EmailConnectionCredentialModel, row.credential_ref)
        if credential is None or credential.tenant_id != tenant_id or credential.connection_id != row.id:
            raise ValueError("Credential reference is invalid")
        password = _fernet(settings).decrypt(credential.ciphertext.encode()).decode()
    result = verify_smtp_connectivity(
        {"host": row.host, "port": row.port, "encryption": row.encryption,
         "username": row.username, "password": password},
        private_allowlist=settings.email_smtp_private_hosts,
    )
    config_revision = _configuration_revision(db, row)
    evidence = {**result.evidence, "configRevision": config_revision, "reason": reason}
    db.add(EmailConnectionVerificationModel(
        tenant_id=tenant_id, connection_id=row.id, check_type="connectivity",
        outcome=result.outcome, evidence_json=evidence, checked_by=actor_id,
    ))
    if row.state == "draft":
        row.state = "testing"
    create_audit_event(
        db, tenant_id=tenant_id, actor_user_id=actor_id, actor_email=actor_email,
        action="email.connection.connectivity_checked", subject_type="email_connection", subject_id=row.id,
        metadata_json={"outcome": result.outcome, "errorCode": evidence.get("errorCode"),
                       "networkContacted": evidence.get("networkContacted", False),
                       "messageSent": False, "configRevision": config_revision, "reason": reason},
    )
    db.commit()
    return {"outcome": result.outcome, "evidence": evidence, "connection": _serialize(row)}


def _configuration_revision(db: Session, row: EmailConnectionModel) -> str:
    key_version = 0
    if row.credential_ref:
        credential = db.get(EmailConnectionCredentialModel, row.credential_ref)
        if credential and credential.tenant_id == row.tenant_id and credential.connection_id == row.id:
            key_version = credential.key_version
    material = "|".join([
        row.host, str(row.port), row.encryption, row.username or "",
        row.from_email, row.from_name or "", row.credential_ref or "", str(key_version),
    ])
    return hashlib.sha256(material.encode()).hexdigest()[:24]


def _has_current_verification(db: Session, row: EmailConnectionModel, check_type: str, *, max_age_hours: int | None = None) -> bool:
    verification = db.scalar(select(EmailConnectionVerificationModel).where(
        EmailConnectionVerificationModel.tenant_id == row.tenant_id,
        EmailConnectionVerificationModel.connection_id == row.id,
        EmailConnectionVerificationModel.check_type == check_type,
        EmailConnectionVerificationModel.outcome == "passed",
    ).order_by(EmailConnectionVerificationModel.created_at.desc()))
    if verification is None or (verification.evidence_json or {}).get("configRevision") != _configuration_revision(db, row):
        return False
    if max_age_hours is not None:
        created = verification.created_at
        if created.tzinfo is None:
            created = created.replace(tzinfo=UTC)
        if created < datetime.now(UTC) - timedelta(hours=max(1, max_age_hours)):
            return False
    return True


def pilot_readiness(db: Session, *, settings: Settings, tenant_id: str) -> dict:
    """Return redacted, tenant-scoped evidence for a governed delivery pilot."""
    try:
        rows = db.scalars(select(EmailConnectionModel).where(
            EmailConnectionModel.tenant_id == tenant_id,
            EmailConnectionModel.purpose == "transactional",
            EmailConnectionModel.provider_key == "smtp",
            EmailConnectionModel.state != "revoked",
        ).order_by(EmailConnectionModel.created_at.desc())).all()
    except (OperationalError, ProgrammingError):
        db.rollback()
        rows = []
    row = next((candidate for candidate in rows if candidate.state == "active"), rows[0] if rows else None)
    checks = {
        "governedConnection": row is not None,
        "credentialConfigured": bool(row and (not row.username or row.credential_ref)),
        "senderVerified": bool(row and _has_current_verification(db, row, "sender_domain")),
        "connectivityVerified": bool(row and _has_current_verification(
            db, row, "connectivity", max_age_hours=settings.email_verification_max_age_hours,
        )),
        "connectionActive": bool(row and row.state == "active"),
        "activationGate": settings.email_connection_activation_enabled,
        "queueGate": settings.email_dispatch_queue_enabled,
        "workerGate": settings.email_delivery_worker_enabled,
        "tenantAllowlisted": tenant_id in settings.email_delivery_tenants,
        "legacyDirectDisabled": not settings.email_legacy_direct_send_enabled,
    }
    configuration_ready = all(checks[key] for key in (
        "governedConnection", "credentialConfigured", "senderVerified", "connectivityVerified",
    ))
    canary_ready = configuration_ready and all(checks[key] for key in (
        "connectionActive", "activationGate", "queueGate", "workerGate", "tenantAllowlisted",
    ))
    cutover_ready = canary_ready and checks["legacyDirectDisabled"]
    phase = (
        "cutover_ready" if cutover_ready else
        "canary_ready" if canary_ready else
        "awaiting_canary_gates" if configuration_ready and checks["connectionActive"] else
        "ready_to_activate" if configuration_ready else
        "configuring" if row else "unconfigured"
    )
    return {
        "phase": phase,
        "connectionId": row.id if row else None,
        "connectionState": row.state if row else None,
        "checks": checks,
        "configurationReady": configuration_ready,
        "canaryReady": canary_ready,
        "cutoverReady": cutover_ready,
    }


def transition_connection(db: Session, *, tenant_id: str, connection_id: str, actor_id: str, actor_email: str | None, action: str, reason: str, settings: Settings | None = None) -> dict:
    row = db.scalar(select(EmailConnectionModel).where(EmailConnectionModel.id == connection_id, EmailConnectionModel.tenant_id == tenant_id))
    if row is None:
        raise LookupError("Email connection was not found")
    transition = LIFECYCLE_ACTIONS.get(action)
    if not transition or row.state not in transition[0]:
        raise ValueError(f"Action {action} is not allowed from state {row.state}")
    if action == "activate" and row.username and not row.credential_ref:
        raise ValueError("Credential must be configured before activation")
    if action == "activate":
        if settings is None or not settings.email_connection_activation_enabled:
            raise ValueError("Business email connection activation rollout gate is disabled")
        if not _has_current_verification(db, row, "sender_domain"):
            raise ValueError("Current sender-domain verification is required before activation")
        max_age = settings.email_verification_max_age_hours if settings else 24
        if not _has_current_verification(db, row, "connectivity", max_age_hours=max_age):
            raise ValueError("A recent current-revision SMTP connectivity check is required before activation")
    previous = row.state
    row.state = transition[1]
    if action == "activate":
        row.activated_at = datetime.now(UTC)
        peers = db.scalars(select(EmailConnectionModel).where(
            EmailConnectionModel.tenant_id == tenant_id,
            EmailConnectionModel.purpose == row.purpose,
            EmailConnectionModel.id != row.id,
            EmailConnectionModel.state == "active",
        )).all()
        for peer in peers:
            peer.state = "suspended"
    create_audit_event(
        db, tenant_id=tenant_id, actor_user_id=actor_id, actor_email=actor_email,
        action=f"email.connection.{action}", subject_type="email_connection", subject_id=row.id,
        metadata_json={"reason": reason, "fromState": previous, "toState": row.state},
    )
    db.commit()
    return _serialize(row)
