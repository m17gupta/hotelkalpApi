"""Ledger capabilities are explicit assignments in Kalp's existing SaaS RBAC."""
from fastapi import HTTPException
from sqlalchemy.orm import Session
from app.core.security import SessionContext
from app.db.models import (UserModel, TenantModel, RolesList, PermissionsList,
                           RolePermissionsList, UserRoleAssignmentModel)

ACTION_PERMISSIONS = {
    "snapshot": "finance.workspace.access", "results": "finance.workspace.access",
    "ai/status": "finance.workspace.access", "setup": "finance.setup.manage",
    "accounts": "finance.accounts.manage", "health": "finance.setup.manage",
    "account-details": "finance.accounts.manage", "account-update": "finance.accounts.manage",
    "profile-settings": "finance.setup.manage", "tax-source": "finance.setup.manage",
    "uploads": "finance.import.manage", "retry": "finance.import.manage",
    "source": "finance.export.read", "export": "finance.export.read", "workbook": "finance.export.read",
    **{name: "finance.review.manage" for name in (
        "review", "resolve", "tax-records", "labels", "tags", "request-support", "review-support",
        "link-funding", "link-document", "compliance", "preset", "suggest", "ai-consent",
        "ai/preferences", "ai/analyze", "ai/cancel", "ai/retry", "ai/request-access", "ai/apply")},
    "rule-status": "finance.accounts.manage", "ai/template": "finance.accounts.manage",
}


def host_access(db: Session, session: SessionContext) -> dict:
    user = db.get(UserModel, session.user_id) if session.user_id else None
    tenant = db.get(TenantModel, session.tenant_id) if session.tenant_id else None
    # Start with the existing primary Business assignment. Agency/platform authority
    # alone is intentionally insufficient to provision or read financial records.
    if not user or not tenant or str(user.tenant_id) != str(tenant.id):
        raise HTTPException(403, "Ledger requires an explicitly assigned Business user")
    names = db.query(PermissionsList.permission_name).join(
        RolePermissionsList, PermissionsList.id == RolePermissionsList.permission_id
    ).join(RolesList, RolesList.id == RolePermissionsList.role_id).join(
        UserRoleAssignmentModel, UserRoleAssignmentModel.role_id == RolesList.id
    ).filter(UserRoleAssignmentModel.user_id == user.id,
             RolesList.tenant_id == tenant.id, RolePermissionsList.status == "active").all()
    permissions = sorted({row[0] for row in names if row[0].startswith("finance.") and row[0] != "finance.module.manage"})
    if session.role_context_role:
        permissions = sorted(set(permissions).intersection(session.permissions or ()))
    if "finance.workspace.access" not in permissions:
        raise HTTPException(403, "Assign Ledger access through a role scoped to this Business")
    return {"permissions": permissions, "businessId": str(tenant.id),
            "businessName": tenant.display_name, "actorName": user.name or "Business member"}


def require_action(access: dict, action: str):
    required = ACTION_PERMISSIONS.get(action)
    if not required or required not in access["permissions"]:
        raise HTTPException(403, "Ledger action is not assigned to your Business role")


def job_session(db: Session, principal: dict) -> SessionContext:
    user = db.get(UserModel, principal.get("actorId"))
    if not user or str(user.tenant_id) != principal.get("businessId"):
        raise HTTPException(403, "Import submitter is no longer assigned to this Business")
    return SessionContext(user_id=user.id, email=user.email, tenant_id=user.tenant_id,
                          tenant_slug=None, tenant_db_name=None, agency_id=user.agency_id,
                          role=user.role, permissions=["finance.workspace.access"])
