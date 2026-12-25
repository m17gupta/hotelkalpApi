from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.exc import OperationalError, ProgrammingError
from sqlalchemy.orm import Session

from app.db.models import EmailAudienceMemberModel, UserModel
from app.repositories.platform import create_audit_event


AUDIENCE_GROUPS = {
    "business_notifications": "General Business notifications",
    "approvers": "Approval requests and decisions",
    "work_updates": "Work assignments and updates",
    "website_operations": "Website deployments, failures and rollbacks",
}


def _mask(email: str) -> str:
    local, _, domain = email.partition("@")
    return f"{local[:1]}***@{domain}" if domain else "***"


def list_audiences(db: Session, *, tenant_id: str) -> dict:
    try:
        users = db.scalars(select(UserModel).where(UserModel.tenant_id == tenant_id).order_by(UserModel.name, UserModel.email)).all()
        rows = db.scalars(select(EmailAudienceMemberModel).where(
            EmailAudienceMemberModel.tenant_id == tenant_id,
            EmailAudienceMemberModel.active.is_(True),
        )).all()
    except (OperationalError, ProgrammingError):
        db.rollback()
        return {"groups": [], "eligibleUsers": []}
    user_map = {row.id: row for row in users}
    groups = []
    for key, label in AUDIENCE_GROUPS.items():
        members = []
        for row in rows:
            if row.audience_key != key or row.user_id not in user_map:
                continue
            user = user_map[row.user_id]
            members.append({"userId": user.id, "name": user.name or user.email.split("@", 1)[0],
                            "maskedEmail": _mask(user.email)})
        groups.append({"key": key, "label": label, "members": members, "memberCount": len(members)})
    return {
        "groups": groups,
        "eligibleUsers": [{"userId": row.id, "name": row.name or row.email.split("@", 1)[0],
                           "maskedEmail": _mask(row.email)} for row in users],
    }


def set_membership(
    db: Session, *, tenant_id: str, audience_key: str, user_id: str, active: bool,
    actor_id: str, actor_email: str | None, reason: str,
) -> dict:
    if audience_key not in AUDIENCE_GROUPS:
        raise ValueError("Email audience group is not governed")
    user = db.scalar(select(UserModel).where(UserModel.id == user_id, UserModel.tenant_id == tenant_id))
    if user is None:
        raise LookupError("Business user was not found")
    row = db.scalar(select(EmailAudienceMemberModel).where(
        EmailAudienceMemberModel.tenant_id == tenant_id,
        EmailAudienceMemberModel.audience_key == audience_key,
        EmailAudienceMemberModel.user_id == user_id,
    ))
    if row is None:
        row = EmailAudienceMemberModel(
            tenant_id=tenant_id, audience_key=audience_key, user_id=user_id,
            active=active, created_by=actor_id,
        )
        db.add(row)
    else:
        row.active = active
    db.flush()
    create_audit_event(
        db, tenant_id=tenant_id, actor_user_id=actor_id, actor_email=actor_email,
        action="email.audience.membership_changed", subject_type="email_audience", subject_id=row.id,
        metadata_json={"audienceKey": audience_key, "userId": user_id, "active": active, "reason": reason},
    )
    db.commit()
    return {"audienceKey": audience_key, "userId": user_id, "active": active}


def resolve_group(db: Session, *, tenant_id: str, audience_key: str) -> list[str]:
    if audience_key not in AUDIENCE_GROUPS:
        raise ValueError("Email audience group is not governed")
    return list(db.scalars(select(UserModel.email).join(
        EmailAudienceMemberModel, EmailAudienceMemberModel.user_id == UserModel.id,
    ).where(
        UserModel.tenant_id == tenant_id,
        EmailAudienceMemberModel.tenant_id == tenant_id,
        EmailAudienceMemberModel.audience_key == audience_key,
        EmailAudienceMemberModel.active.is_(True),
    )).all())
