from dataclasses import dataclass
from typing import Any
from sqlalchemy import select
from sqlalchemy.orm import Session
from app.db.models import CommercialAccountModel, CommercialPlanModel

BULK_IMPORT_ENTITLEMENT = "crm.bulk_import"
CONTACT_QUOTA = "crm_contacts"


def require_workspace(db: Session, tenant_id: str) -> None:
    """CRM requires explicit allocation; a legacy missing row is not activation."""
    from app.services.business_allocations import require_module
    if require_module(db, tenant_id, "crm.workspace") is not True:
        raise PermissionError("CRM allocation is not configured for this business. A platform administrator must review its module allocation.")

@dataclass(frozen=True)
class CrmCommercialPolicy:
    bulk_import: bool
    limit: int | None
    limit_state: str
    source: str

def effective_policy(db: Session, tenant_id: str) -> CrmCommercialPolicy:
    account = db.scalar(select(CommercialAccountModel).where(CommercialAccountModel.owner_type == "business", CommercialAccountModel.owner_id == tenant_id))
    if account is None:
        return CrmCommercialPolicy(False, None, "unset", "no-commercial-account")
    plan = db.get(CommercialPlanModel, account.plan_id) if account.plan_id else None
    entitlements: dict[str, Any] = {**(plan.entitlements_json if plan else {}), **(account.entitlement_overrides_json or {})}
    quotas: dict[str, Any] = {**(plan.quotas_json if plan else {}), **(account.quota_overrides_json or {})}
    raw = quotas.get(CONTACT_QUOTA)
    if isinstance(raw, int) and not isinstance(raw, bool) and raw >= 0:
        limit, state = raw, "limited"
    elif isinstance(raw, str) and raw.lower() == "unlimited":
        limit, state = None, "unlimited"
    else:
        limit, state = None, "unset"
    return CrmCommercialPolicy(entitlements.get(BULK_IMPORT_ENTITLEMENT) is True, limit, state, "commercial-account-effective-plan")

def usage_view(policy: CrmCommercialPolicy, used: int) -> dict[str, Any]:
    remaining = max(0, policy.limit - used) if policy.limit is not None else None
    return {"used": used, "limit": policy.limit, "remaining": remaining, "limitState": policy.limit_state,
            "bulkImportEntitled": policy.bulk_import, "source": policy.source, "unit": "contacts", "scope": "selected business"}
