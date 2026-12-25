from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import CommercialAccountModel, CommercialPlanModel, CreditWalletModel, TenantModel
from app.services import commercial


SEED_VERSION = "commercial-sample-v1"
ALLOWED_ENVIRONMENTS = {"development", "test", "testing", "staging"}

PLAN_PROFILES: dict[str, dict[str, Any]] = {
    "cms": {
        "name": "Website Launch",
        "price_minor": 249900,
        "included_credits": 2500,
        "entitlements": {"website.cms": True, "ai.content.generate": True, "seo.analyze": True},
        "quotas": {"ai_jobs_monthly": 40, "managed_pages": 30, "team_members": 5},
    },
    "commerce": {
        "name": "Commerce Growth",
        "price_minor": 599900,
        "included_credits": 7000,
        "entitlements": {"website.cms": True, "commerce.catalog": True, "commerce.orders": True, "ai.content.generate": True, "seo.analyze": True},
        "quotas": {"ai_jobs_monthly": 120, "catalog_products": 2500, "team_members": 12},
    },
    "hotel": {
        "name": "Hospitality Operations",
        "price_minor": 749900,
        "included_credits": 8500,
        "entitlements": {"website.cms": True, "hotel.inventory": True, "hotel.reservations": True, "ai.content.generate": True, "seo.analyze": True},
        "quotas": {"ai_jobs_monthly": 140, "managed_properties": 3, "team_members": 20},
    },
    "travel": {
        "name": "Travel Operations",
        "price_minor": 649900,
        "included_credits": 7500,
        "entitlements": {"website.cms": True, "travel.packages": True, "travel.leads": True, "ai.content.generate": True, "seo.analyze": True},
        "quotas": {"ai_jobs_monthly": 130, "active_packages": 500, "team_members": 15},
    },
}


def normalize_vertical(tenant: TenantModel) -> str:
    evidence = " ".join(filter(None, [tenant.vertical_packs, tenant.business_type])).lower()
    for vertical in ("hotel", "travel", "commerce"):
        if vertical in evidence or (vertical == "commerce" and any(term in evidence for term in ("ecommerce", "store", "retail"))):
            return vertical
    return "cms"


def plan_for_tenant(tenant: TenantModel) -> dict[str, Any]:
    vertical = normalize_vertical(tenant)
    profile = PLAN_PROFILES[vertical]
    feature_flags = sorted({str(value).strip().lower() for value in (tenant.feature_flags or []) if str(value).strip()})
    entitlements = dict(profile["entitlements"])
    entitlements.update({f"feature.{flag}": True for flag in feature_flags})
    return {
        **profile,
        "vertical": vertical,
        "code": f"sample-{vertical}-v1",
        "entitlements": entitlements,
        "feature_flags": feature_flags,
    }


def preview_tenant(tenant: TenantModel) -> dict[str, Any]:
    profile = plan_for_tenant(tenant)
    return {
        "tenantId": str(tenant.id),
        "slug": tenant.slug,
        "businessName": tenant.display_name,
        "vertical": profile["vertical"],
        "planCode": profile["code"],
        "planName": profile["name"],
        "includedCredits": profile["included_credits"],
        "activeFeatures": sorted(profile["entitlements"]),
        "quotas": profile["quotas"],
    }


def _ensure_plan(db: Session, profile: dict[str, Any]) -> CommercialPlanModel:
    plan = db.scalar(select(CommercialPlanModel).where(CommercialPlanModel.code == profile["code"]))
    if plan is None:
        return commercial.create_plan(
            db,
            code=profile["code"],
            name=profile["name"],
            audience="business",
            billing_interval="month",
            price_minor=profile["price_minor"],
            currency="INR",
            included_credits=profile["included_credits"],
            entitlements=PLAN_PROFILES[profile["vertical"]]["entitlements"],
            quotas=profile["quotas"],
            status="active",
        )
    return plan


def seed_tenant(db: Session, tenant: TenantModel) -> dict[str, Any]:
    profile = plan_for_tenant(tenant)
    existing_account = db.scalar(select(CommercialAccountModel).where(
        CommercialAccountModel.owner_type == "business",
        CommercialAccountModel.owner_id == str(tenant.id),
    ))
    # Sample application must never rewrite real contracts or previously edited samples.
    if existing_account is not None:
        return {**preview_tenant(tenant), "skipped": True, "reason": "Commercial account already exists."}
    plan = _ensure_plan(db, profile)
    account = commercial.create_account(
        db,
        owner_type="business",
        owner_id=str(tenant.id),
        plan_id=plan.id,
        currency="INR",
        billing_mode="sample_subscription",
    )
    account.entitlement_overrides_json = {f"feature.{flag}": True for flag in profile["feature_flags"]}
    account.plan_id = plan.id
    account.billing_mode = "sample_subscription"
    period_start = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    account.current_period_start = period_start
    account.current_period_end = period_start + timedelta(days=30)
    account.next_billing_at = account.current_period_end
    account.metadata_json = {
        **(account.metadata_json or {}),
        "sample": True,
        "seedVersion": SEED_VERSION,
        "derivedFrom": ["tenant.vertical_packs", "tenant.business_type", "tenant.feature_flags"],
        "vertical": profile["vertical"],
    }
    db.add(account)
    db.commit()
    service_profiles = {
        "hosting": ("managed-cloud", 149900, {"environments": 2, "storageGb": 25, "backups": "daily"}),
        "maintenance": ("growth-care", 199900, {"humanHoursMonthly": 8, "responseHours": 8, "updates": "managed"}),
        "support": ("business-priority", 99900, {"channels": ["email", "workspace"], "responseHours": 12}),
    }
    for service_type, (code, price, included) in service_profiles.items():
        service = commercial.set_service_profile(
            db,
            account_id=account.id,
            service_type=service_type,
            profile_code=code,
            recurring_price_minor=price,
            currency="INR",
            included=included,
            overage_rates={"humanHourMinor": 250000} if service_type == "maintenance" else {},
            approval_required=service_type == "maintenance",
        )
        service.status = "active"
        db.add(service)
        db.commit()
    return preview_tenant(tenant)
