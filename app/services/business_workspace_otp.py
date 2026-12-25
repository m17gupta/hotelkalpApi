from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import BusinessOtpChallengeModel, BusinessOtpRecipientModel, TenantModel, UserModel
from app.services.email_connections import active_smtp_configuration, platform_default_smtp_configuration
from app.services.email_smtp_transport import handoff_direct_message
from app.repositories.platform import create_audit_event

OTP_TTL_MINUTES = 10
OTP_MAX_ATTEMPTS = 5
OTP_REQUEST_LIMIT = 5


def _email(value: str) -> str:
    normalized = value.strip().lower()
    if normalized.count("@") != 1 or "." not in normalized.rsplit("@", 1)[1]:
        raise ValueError("Use a valid email address")
    return normalized


def _hash(settings: Settings, challenge_id: str, code: str) -> str:
    return hmac.new(settings.jwt_secret.encode(), f"{challenge_id}:{code}".encode(), hashlib.sha256).hexdigest()


def ensure_default_recipient(db: Session, tenant_id: str) -> None:
    exists = db.scalar(select(BusinessOtpRecipientModel.id).where(BusinessOtpRecipientModel.tenant_id == tenant_id).limit(1))
    if exists:
        return
    admins = db.scalars(
        select(UserModel).where(
            UserModel.tenant_id == tenant_id,
            func.lower(UserModel.role).in_(("tenant_admin",)),
        )
    ).all()
    for admin in admins:
        db.add(BusinessOtpRecipientModel(
            tenant_id=tenant_id,
            email=_email(admin.email),
            label="Business administrator",
            active=True,
            created_by="system",
            updated_by="system",
        ))
    db.commit()


def list_recipients(db: Session, tenant_id: str) -> list[dict]:
    ensure_default_recipient(db, tenant_id)
    rows = db.scalars(select(BusinessOtpRecipientModel).where(BusinessOtpRecipientModel.tenant_id == tenant_id).order_by(BusinessOtpRecipientModel.created_at)).all()
    return [{"id": row.id, "email": row.email, "label": row.label, "active": row.active, "createdAt": row.created_at, "updatedAt": row.updated_at} for row in rows]


def upsert_recipient(db: Session, *, tenant_id: str, actor_id: str, recipient_id: str | None, email: str, label: str | None, active: bool) -> dict:
    normalized = _email(email)
    row = db.get(BusinessOtpRecipientModel, recipient_id) if recipient_id else None
    if row is not None and row.tenant_id != tenant_id:
        raise LookupError("OTP recipient was not found")
    duplicate = db.scalar(select(BusinessOtpRecipientModel).where(BusinessOtpRecipientModel.tenant_id == tenant_id, BusinessOtpRecipientModel.email == normalized))
    if duplicate is not None and duplicate.id != recipient_id:
        raise ValueError("This recipient already exists for the Business")
    if row is None:
        row = BusinessOtpRecipientModel(tenant_id=tenant_id, email=normalized, label=(label or "").strip() or None, active=active, created_by=actor_id, updated_by=actor_id)
        db.add(row)
    else:
        row.email, row.label, row.active, row.updated_by = normalized, (label or "").strip() or None, active, actor_id
    db.flush()
    create_audit_event(
        db,
        tenant_id=tenant_id,
        actor_user_id=actor_id,
        action="auth.business_otp.recipient_saved",
        subject_type="business_otp_recipient",
        subject_id=row.id,
        description="Business Workspace OTP recipient configuration saved.",
        metadata_json={"active": active},
    )
    db.commit(); db.refresh(row)
    return {"id": row.id, "email": row.email, "label": row.label, "active": row.active, "createdAt": row.created_at, "updatedAt": row.updated_at}



def request_code(db: Session, *, settings: Settings, tenant_slug: str | None = None, requested_email: str) -> dict:
    email = _email(requested_email)
    users = db.scalars(select(UserModel).where(func.lower(UserModel.email) == email)).all()
    if len(users) != 1:
        raise LookupError("Business sign-in is unavailable for this email")
    user = users[0]
    user_role = str(user.role or "").lower()
    if user_role in {"platform_admin", "platform_owner", "platform_staff", "super_admin", "superadmin"}:
        raise LookupError("System administrators must sign in from the System Admin login.")

    from app.db.models import ScopeMembershipModel
    from app.services.agency_business_access import shared_role
    from app.services.invitations import get_user_accessible_workspaces

    tenant = (
        db.scalar(select(TenantModel).where(TenantModel.slug == tenant_slug.strip().lower()))
        if tenant_slug else db.get(TenantModel, user.tenant_id) if user.tenant_id else None
    )
    if tenant is None and not tenant_slug:
        workspaces = get_user_accessible_workspaces(db, user)
        if workspaces:
            tenant = db.get(TenantModel, workspaces[0]["id"])
    if tenant is None:
        raise LookupError("Business sign-in is unavailable for this email")

    has_membership = db.scalar(
        select(ScopeMembershipModel.id).where(
            ScopeMembershipModel.user_id == user.id,
            ScopeMembershipModel.scope_type == "tenant",
            ScopeMembershipModel.scope_id == str(tenant.id),
            ScopeMembershipModel.status == "active",
        ).limit(1)
    ) is not None
    has_agency_access = bool(
        user.agency_id
        and user_role in {"agency", "agency_admin", "agency_owner", "agency_staff"}
        and (user.agency_id == tenant.agency_id or shared_role(db, user.agency_id, str(tenant.id)))
    )
    is_valid_user = (
        (user.tenant_id == tenant.id and user_role not in {"customer", "guest"})
        or has_membership
        or has_agency_access
    )
    if not is_valid_user:
        raise LookupError(f"User '{email}' not authorized for business '{tenant.slug}'")
    recent = db.scalar(select(func.count(BusinessOtpChallengeModel.id)).where(BusinessOtpChallengeModel.user_id == user.id, BusinessOtpChallengeModel.created_at >= datetime.now(tz=UTC) - timedelta(minutes=15))) or 0
    if recent >= OTP_REQUEST_LIMIT:
        raise RuntimeError("Too many codes requested. Try again later.")
    ensure_default_recipient(db, tenant.id)
    recipients = db.scalars(select(BusinessOtpRecipientModel).where(BusinessOtpRecipientModel.tenant_id == tenant.id, BusinessOtpRecipientModel.active.is_(True))).all()
    smtp = active_smtp_configuration(db, settings, tenant.id) or platform_default_smtp_configuration(settings)
    if not recipients or smtp is None:
        raise RuntimeError("Business sign-in email is not configured")
    code = f"{secrets.randbelow(1_000_000):06d}"
    challenge = BusinessOtpChallengeModel(tenant_id=tenant.id, user_id=user.id, requested_email=email, code_hash="pending", expires_at=datetime.now(tz=UTC) + timedelta(minutes=OTP_TTL_MINUTES), recipient_count=len(recipients))
    db.add(challenge); db.flush(); challenge.code_hash = _hash(settings, challenge.id, code); db.commit()
    subject = f"{tenant.display_name} Business Workspace sign-in code"
    message = f"Your Kalp Business Workspace verification code is {code}. It expires in {OTP_TTL_MINUTES} minutes. If you did not request this code, ignore this email."
    outcomes = [handoff_direct_message(smtp, recipients=[item.email], subject=subject, text=message) for item in recipients]
    if not all(item.outcome == "accepted" for item in outcomes):
        challenge.status = "delivery_failed"; db.commit()
        raise RuntimeError("The verification code could not be delivered")
    return {"challengeId": challenge.id, "expiresIn": OTP_TTL_MINUTES * 60, "recipientCount": len(recipients)}


def verify_code(db: Session, *, settings: Settings, challenge_id: str, code: str) -> tuple[UserModel, TenantModel]:
    challenge = db.get(BusinessOtpChallengeModel, challenge_id)
    now = datetime.now(tz=UTC)
    expires_at = challenge.expires_at if challenge is not None else None
    if expires_at is not None and expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=UTC)
    if challenge is None or challenge.status != "pending" or expires_at is None or expires_at < now:
        raise LookupError("The verification code is invalid or expired")
    challenge.attempts += 1
    if challenge.attempts > OTP_MAX_ATTEMPTS or not hmac.compare_digest(challenge.code_hash, _hash(settings, challenge.id, code)):
        if challenge.attempts >= OTP_MAX_ATTEMPTS: challenge.status = "locked"
        db.commit()
        raise LookupError("The verification code is invalid or expired")
    challenge.status, challenge.consumed_at = "consumed", now
    user, tenant = db.get(UserModel, challenge.user_id), db.get(TenantModel, challenge.tenant_id)
    if user is None or tenant is None: raise LookupError("Business sign-in is unavailable")
    db.commit()
    return user, tenant
