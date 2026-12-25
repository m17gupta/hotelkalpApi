from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


OwnerType = Literal["agency", "business"]


class CommercialPlanCreate(BaseModel):
    code: str = Field(pattern=r"^[a-z0-9][a-z0-9._-]{2,119}$")
    name: str = Field(min_length=2, max_length=255)
    audience: OwnerType
    billing_interval: Literal["month", "year", "custom"] = "month"
    price_minor: int = Field(default=0, ge=0)
    currency: str = Field(default="INR", min_length=3, max_length=3)
    included_credits: int = Field(default=0, ge=0)
    entitlements: dict[str, Any] = Field(default_factory=dict)
    quotas: dict[str, Any] = Field(default_factory=dict)
    status: Literal["draft", "active", "deprecated"] = "draft"


class CommercialAccountCreate(BaseModel):
    owner_type: OwnerType
    owner_id: str = Field(min_length=1, max_length=36)
    plan_id: str | None = Field(default=None, max_length=36)
    currency: str = Field(default="INR", min_length=3, max_length=3)
    billing_mode: Literal["subscription", "contract", "sponsored"] = "subscription"


class ServiceProfileWrite(BaseModel):
    service_type: Literal["hosting", "maintenance", "support"]
    profile_code: str = Field(min_length=2, max_length=120)
    recurring_price_minor: int = Field(default=0, ge=0)
    currency: str = Field(default="INR", min_length=3, max_length=3)
    included: dict[str, Any] = Field(default_factory=dict)
    overage_rates: dict[str, Any] = Field(default_factory=dict)
    approval_required: bool = True


class CreditGrantRequest(BaseModel):
    amount: int = Field(gt=0)
    idempotency_key: str = Field(min_length=8, max_length=160)
    reference_type: str = Field(min_length=2, max_length=64)
    reference_id: str = Field(min_length=1, max_length=160)
    metadata: dict[str, Any] = Field(default_factory=dict)


class CreditReserveRequest(BaseModel):
    amount: int = Field(gt=0)
    capability_code: str = Field(min_length=3, max_length=160)
    reference_type: str = Field(min_length=2, max_length=64)
    reference_id: str = Field(min_length=1, max_length=160)
    idempotency_key: str = Field(min_length=8, max_length=160)
    metadata: dict[str, Any] = Field(default_factory=dict)


class CreditSettleRequest(BaseModel):
    actual_amount: int = Field(ge=0)
    idempotency_key: str = Field(min_length=8, max_length=160)
    metadata: dict[str, Any] = Field(default_factory=dict)


class CreditReleaseRequest(BaseModel):
    idempotency_key: str = Field(min_length=8, max_length=160)
    reason: str = Field(min_length=3, max_length=500)


class CommercialInvoiceLineItem(BaseModel):
    description: str = Field(min_length=1, max_length=500)
    quantity: int = Field(default=1, ge=1)
    unit_price_minor: int = Field(ge=0)
    kind: Literal["plan", "service", "usage", "adjustment", "tax"] = "service"
    reference_id: str | None = Field(default=None, max_length=160)


class CommercialInvoiceIssueRequest(BaseModel):
    line_items: list[CommercialInvoiceLineItem] = Field(min_length=1)
    tax_minor: int = Field(default=0, ge=0)
    period_start: str | None = None
    period_end: str | None = None
    due_at: str | None = None
    bill_to_type: OwnerType | None = None
    bill_to_id: str | None = Field(default=None, max_length=36)
    recipient: dict[str, Any] = Field(default_factory=dict)
    delivery_policy: Literal["direct", "agency_consolidated", "business_statement"] = "direct"
    notes: str | None = Field(default=None, max_length=2000)
    metadata: dict[str, Any] = Field(default_factory=dict)


class CommercialInvoicePaymentRequest(BaseModel):
    amount_minor: int = Field(gt=0)
    provider: str = Field(min_length=2, max_length=80)
    reference: str = Field(min_length=2, max_length=160)
    paid_at: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class CommercialInvoiceReminderRequest(BaseModel):
    channel: Literal["email", "in_app", "email_and_in_app"] = "email_and_in_app"
    message: str | None = Field(default=None, max_length=1000)
