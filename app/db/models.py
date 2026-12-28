from typing import Any

from datetime import date, datetime

from sqlalchemy import Boolean, Date, DateTime, ForeignKey, Integer, JSON, String, Text, UniqueConstraint, event
from sqlalchemy.dialects.postgresql import UUID, ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship, synonym
from sqlalchemy.types import JSON
import uuid

from app.core.platform_fixture_guard import assert_allowed_agency_seed, assert_allowed_tenant_seed
from app.db.base import Base, TimestampMixin, generate_uuid, utc_now
from app.db.ai_connection_models import AIConnectionModel, AIDefaultModel, AIJobModel, AIOutputModel  # noqa: F401


STRING_LIST_TYPE = JSON().with_variant(ARRAY(String()), "postgresql")


class UserModel(TimestampMixin, Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    hashed_password: Mapped[str] = mapped_column(String(255))
    tenant_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("tenants.id"), nullable=True)
    role: Mapped[str] = mapped_column(String(32), default="tenant_admin")
    name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    istenantowner: Mapped[bool] = mapped_column(Boolean, default=False)
    first_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    last_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    addresses: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON, default=list)
    wishlist: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON, default=list)
    agency_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("agencies.id"), nullable=True)


class AccountPreferenceModel(TimestampMixin, Base):
    __tablename__ = "account_preferences"
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"), primary_key=True)
    favourite_business_ids: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)


class AccountCredentialStateModel(TimestampMixin, Base):
    __tablename__ = "account_credential_states"
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"), primary_key=True)
    legacy_tokens_revoked: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)


class AccountPasswordChangeModel(TimestampMixin, Base):
    """A pending mandatory password change; never contains a plaintext credential."""
    __tablename__ = "account_password_changes"
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"), primary_key=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class AccountSessionModel(TimestampMixin, Base):
    __tablename__ = "account_sessions"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    token_digest: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"), index=True)
    credential_revision: Mapped[str] = mapped_column(String(64))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    ip_address: Mapped[str | None] = mapped_column(String(45), nullable=True)
    user_agent: Mapped[str | None] = mapped_column(String(500), nullable=True)
    access_surface: Mapped[str | None] = mapped_column(String(80), nullable=True)
    last_tenant_id: Mapped[str | None] = mapped_column(String(36), nullable=True)


class AccountSessionScopeModel(Base):
    __tablename__ = "account_session_scopes"
    session_id: Mapped[str] = mapped_column(String(36), ForeignKey("account_sessions.id"), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(36), ForeignKey("tenants.id"), primary_key=True, index=True)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class BusinessOtpRecipientModel(TimestampMixin, Base):
    __tablename__ = "business_otp_recipients"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    tenant_id: Mapped[str] = mapped_column(String(36), ForeignKey("tenants.id"), index=True, nullable=False)
    email: Mapped[str] = mapped_column(String(255), nullable=False)
    label: Mapped[str | None] = mapped_column(String(120), nullable=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True, index=True, nullable=False)
    created_by: Mapped[str] = mapped_column(String(36), nullable=False)
    updated_by: Mapped[str] = mapped_column(String(36), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False)

    __table_args__ = (UniqueConstraint("tenant_id", "email", name="uq_business_otp_recipient_tenant_email"),)


class BusinessOtpChallengeModel(TimestampMixin, Base):
    __tablename__ = "business_otp_challenges"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    tenant_id: Mapped[str] = mapped_column(String(36), ForeignKey("tenants.id"), index=True, nullable=False)
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"), index=True, nullable=False)
    requested_email: Mapped[str] = mapped_column(String(255), nullable=False)
    code_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="pending", index=True, nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    recipient_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True, nullable=False)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False)


class AgentPolicyModel(TimestampMixin, Base):
    __tablename__ = "agent_policies"

    id: Mapped[str] = mapped_column(String(160), primary_key=True)
    scope_type: Mapped[str] = mapped_column(String(20), index=True)
    scope_id: Mapped[str] = mapped_column(String(36), index=True)
    policy_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    version: Mapped[int] = mapped_column(Integer, default=1)
    updated_by: Mapped[str] = mapped_column(String(255))


class AgencyModel(TimestampMixin, Base):
    __tablename__ = "agencies"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    slug: Mapped[str] = mapped_column(String(120), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(255))
    region: Mapped[str] = mapped_column(String(32))
    owner_user_id: Mapped[str] = mapped_column(String(255))
    hashed_password: Mapped[str] = mapped_column(String(255))
    status: Mapped[str] = mapped_column(String(32), default="active")
    languages: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    currencies: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    whitelabel_domain: Mapped[str | None] = mapped_column(String(255), nullable=True)
    whitelabel_domains: Mapped[list[str] | None] = mapped_column(JSON, nullable=True, default=list)
    whitelabel_nginx_config_filename: Mapped[str | None] = mapped_column(String(160), nullable=True)


class TenantModel(TimestampMixin, Base):
    __tablename__ = "tenants"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    agency_id: Mapped[str] = mapped_column(String(36), ForeignKey("agencies.id"), index=True)
    slug: Mapped[str] = mapped_column(String(120), unique=True, index=True)
    display_name: Mapped[str] = mapped_column(String(255))
    infra_mode: Mapped[str] = mapped_column(String(32))
    vertical_packs: Mapped[str] = mapped_column(String(120))
    business_type: Mapped[str | None] = mapped_column(String(120), nullable=True)
    feature_flags: Mapped[list[str]] = mapped_column(JSON, default=list)
    dedicated_profile_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    mongo_db_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    admin_email: Mapped[str | None] = mapped_column(Text, nullable=True)
    mongo_uri: Mapped[str | None] = mapped_column(Text, nullable=True)

class BusinessLifecycleModel(TimestampMixin, Base):
    """Reversible business suspension, separate from user and billing status."""
    __tablename__ = "business_lifecycle"
    tenant_id: Mapped[str] = mapped_column(String(36), ForeignKey("tenants.id"), primary_key=True)
    status: Mapped[str] = mapped_column(String(16), default="active")
    revision: Mapped[int] = mapped_column(Integer, default=1)
    changed_by: Mapped[str] = mapped_column(String(36))
    reason: Mapped[str] = mapped_column(String(500), default="")


class LedgerModuleControlModel(TimestampMixin, Base):
    __tablename__ = "ledger_module_control"
    id: Mapped[str] = mapped_column(String(40), primary_key=True, default="ledger")
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    revision: Mapped[int] = mapped_column(Integer, default=0)
    updated_by: Mapped[str] = mapped_column(String(255))


class LedgerInstallationModel(TimestampMixin, Base):
    __tablename__ = "ledger_installations"
    tenant_id: Mapped[str] = mapped_column(String(36), ForeignKey("tenants.id"), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(String(100), unique=True)
    database_name: Mapped[str] = mapped_column(String(120))
    state: Mapped[str] = mapped_column(String(32), default="uninstalled")
    schema_version: Mapped[int] = mapped_column(Integer, default=0)
    revision: Mapped[int] = mapped_column(Integer, default=0)
    operation_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    progress_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    updated_by: Mapped[str] = mapped_column(String(255))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class LedgerRuleVersionModel(TimestampMixin, Base):
    __tablename__ = "ledger_rule_versions"
    id: Mapped[str] = mapped_column(String(100), primary_key=True)
    family: Mapped[str] = mapped_column(String(100), index=True)
    version: Mapped[int] = mapped_column(Integer)
    body: Mapped[dict[str, Any]] = mapped_column(JSON)
    __table_args__ = (UniqueConstraint("family", "version", name="uq_ledger_rule_family_version"),)


class LedgerRuleAvailabilityModel(TimestampMixin, Base):
    __tablename__ = "ledger_rule_availability"
    id: Mapped[str] = mapped_column(String(100), primary_key=True)
    status: Mapped[str] = mapped_column(String(24))
    revision: Mapped[int] = mapped_column(Integer, default=0)
    reason: Mapped[str] = mapped_column(Text)
    updated_by: Mapped[str] = mapped_column(String(255))


class BusinessAllocationModel(TimestampMixin, Base):
    """Revisioned platform allocation; never a user permission assignment."""
    __tablename__ = "business_allocations"
    tenant_id: Mapped[str] = mapped_column(String(36), ForeignKey("tenants.id"), primary_key=True)
    revision: Mapped[int] = mapped_column(Integer, default=1)
    primary_vertical: Mapped[str] = mapped_column(String(64))
    assigned_packs_json: Mapped[list[str]] = mapped_column(JSON, default=list)
    modules_json: Mapped[dict[str, bool]] = mapped_column(JSON, default=dict)
    features_json: Mapped[dict[str, bool]] = mapped_column(JSON, default=dict)
    usage_preset: Mapped[str] = mapped_column(String(16), default="normal")
    quotas_json: Mapped[dict[str, int]] = mapped_column(JSON, default=dict)
    tags_json: Mapped[list[str]] = mapped_column(JSON, default=list)
    updated_by: Mapped[str] = mapped_column(String(255))


class AgencyBusinessAccessModel(TimestampMixin, Base):
    """Delegated business access, independent of the primary agency ownership."""
    __tablename__ = 'agency_business_access'
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    agency_id: Mapped[str] = mapped_column(String(36), ForeignKey('agencies.id'), index=True)
    tenant_id: Mapped[str] = mapped_column(String(36), ForeignKey('tenants.id'), index=True)
    role_name: Mapped[str] = mapped_column(String(120), default='tenant_staff')
    status: Mapped[str] = mapped_column(String(32), default='active')
    assigned_by: Mapped[str] = mapped_column(String(36))
    __table_args__ = (UniqueConstraint('agency_id', 'tenant_id', name='uq_agency_business_access'),)


class CommercialPlanModel(TimestampMixin, Base):
    __tablename__ = "commercial_plans"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    code: Mapped[str] = mapped_column(String(120), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(255))
    audience: Mapped[str] = mapped_column(String(32), index=True)
    billing_interval: Mapped[str] = mapped_column(String(32), default="month")
    price_minor: Mapped[int] = mapped_column(Integer, default=0)
    currency: Mapped[str] = mapped_column(String(3), default="INR")
    included_credits: Mapped[int] = mapped_column(Integer, default=0)
    entitlements_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    quotas_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(32), default="draft", index=True)
    version: Mapped[int] = mapped_column(Integer, default=1)


class CommercialAccountModel(TimestampMixin, Base):
    __tablename__ = "commercial_accounts"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    owner_type: Mapped[str] = mapped_column(String(32), index=True)
    owner_id: Mapped[str] = mapped_column(String(36), index=True)
    plan_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("commercial_plans.id"), nullable=True)
    status: Mapped[str] = mapped_column(String(32), default="active", index=True)
    billing_mode: Mapped[str] = mapped_column(String(32), default="subscription")
    currency: Mapped[str] = mapped_column(String(3), default="INR")
    current_period_start: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    current_period_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    next_billing_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    entitlement_overrides_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    quota_overrides_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)

    __table_args__ = (UniqueConstraint("owner_type", "owner_id", name="uq_commercial_account_owner"),)


class CommercialServiceProfileModel(TimestampMixin, Base):
    __tablename__ = "commercial_service_profiles"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    account_id: Mapped[str] = mapped_column(String(36), ForeignKey("commercial_accounts.id"), index=True)
    service_type: Mapped[str] = mapped_column(String(32), index=True)
    profile_code: Mapped[str] = mapped_column(String(120))
    status: Mapped[str] = mapped_column(String(32), default="draft", index=True)
    recurring_price_minor: Mapped[int] = mapped_column(Integer, default=0)
    currency: Mapped[str] = mapped_column(String(3), default="INR")
    included_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    overage_rates_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    approval_required: Mapped[bool] = mapped_column(Boolean, default=True)

    __table_args__ = (UniqueConstraint("account_id", "service_type", name="uq_commercial_service_account_type"),)


class CommercialInvoiceModel(TimestampMixin, Base):
    __tablename__ = "commercial_invoices"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    account_id: Mapped[str] = mapped_column(String(36), ForeignKey("commercial_accounts.id"), index=True)
    invoice_number: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    status: Mapped[str] = mapped_column(String(32), default="issued", index=True)
    currency: Mapped[str] = mapped_column(String(3), default="INR")
    subtotal_minor: Mapped[int] = mapped_column(Integer, default=0)
    tax_minor: Mapped[int] = mapped_column(Integer, default=0)
    total_minor: Mapped[int] = mapped_column(Integer, default=0)
    amount_paid_minor: Mapped[int] = mapped_column(Integer, default=0)
    period_start: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    period_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    issued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    bill_to_type: Mapped[str] = mapped_column(String(32))
    bill_to_id: Mapped[str] = mapped_column(String(36), index=True)
    recipient_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    delivery_policy: Mapped[str] = mapped_column(String(32), default="direct")
    line_items_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    payment_events_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


class CreditWalletModel(TimestampMixin, Base):
    __tablename__ = "credit_wallets"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    account_id: Mapped[str] = mapped_column(String(36), ForeignKey("commercial_accounts.id"), unique=True, index=True)
    unit: Mapped[str] = mapped_column(String(32), default="kalp_credit")
    available_balance: Mapped[int] = mapped_column(Integer, default=0)
    reserved_balance: Mapped[int] = mapped_column(Integer, default=0)
    lifetime_granted: Mapped[int] = mapped_column(Integer, default=0)
    lifetime_consumed: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(32), default="active", index=True)


class CreditReservationModel(TimestampMixin, Base):
    __tablename__ = "credit_reservations"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    wallet_id: Mapped[str] = mapped_column(String(36), ForeignKey("credit_wallets.id"), index=True)
    idempotency_key: Mapped[str] = mapped_column(String(160))
    capability_code: Mapped[str] = mapped_column(String(160), index=True)
    reference_type: Mapped[str] = mapped_column(String(64))
    reference_id: Mapped[str] = mapped_column(String(160), index=True)
    reserved_amount: Mapped[int] = mapped_column(Integer)
    consumed_amount: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(32), default="reserved", index=True)
    requested_by: Mapped[str] = mapped_column(String(36), index=True)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)

    __table_args__ = (UniqueConstraint("wallet_id", "idempotency_key", name="uq_credit_reservation_wallet_key"),)


class CreditLedgerEntryModel(TimestampMixin, Base):
    __tablename__ = "credit_ledger_entries"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    wallet_id: Mapped[str] = mapped_column(String(36), ForeignKey("credit_wallets.id"), index=True)
    sequence: Mapped[int] = mapped_column(Integer)
    entry_type: Mapped[str] = mapped_column(String(32), index=True)
    amount: Mapped[int] = mapped_column(Integer)
    available_after: Mapped[int] = mapped_column(Integer)
    reserved_after: Mapped[int] = mapped_column(Integer)
    idempotency_key: Mapped[str] = mapped_column(String(160))
    reservation_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("credit_reservations.id"), nullable=True)
    capability_code: Mapped[str | None] = mapped_column(String(160), nullable=True)
    reference_type: Mapped[str] = mapped_column(String(64))
    reference_id: Mapped[str] = mapped_column(String(160))
    actor_user_id: Mapped[str] = mapped_column(String(36))
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)

    __table_args__ = (
        UniqueConstraint("wallet_id", "sequence", name="uq_credit_ledger_wallet_sequence"),
        UniqueConstraint("wallet_id", "idempotency_key", name="uq_credit_ledger_wallet_key"),
    )



@event.listens_for(AgencyModel, "before_insert")
def _guard_synthetic_agency_insert(mapper, connection, target: AgencyModel) -> None:
    del mapper, connection
    assert_allowed_agency_seed(
        slug=target.slug,
        name=target.name,
        owner_user_id=target.owner_user_id,
    )


@event.listens_for(TenantModel, "before_insert")
def _guard_synthetic_tenant_insert(mapper, connection, target: TenantModel) -> None:
    del mapper, connection
    assert_allowed_tenant_seed(
        slug=target.slug,
        display_name=target.display_name,
        business_type=target.business_type,
        feature_flags=list(target.feature_flags or []),
        admin_email=target.admin_email,
    )


class TenantWebsiteDeploymentModel(Base):
    __tablename__ = "tenant_website_deployments"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    tenant_id: Mapped[str] = mapped_column(String(36), ForeignKey("tenants.id"), index=True)
    provider: Mapped[str] = mapped_column(String(32), default="github_self_hosted")
    status: Mapped[str] = mapped_column(String(32), default="queued", index=True)
    repo_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    repo_url: Mapped[str | None] = mapped_column(String(255), nullable=True)
    repo_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    deployment_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    deployment_url: Mapped[str | None] = mapped_column(String(255), nullable=True)
    production_url: Mapped[str | None] = mapped_column(String(255), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utc_now,
        onupdate=utc_now,
        nullable=False,
    )

    __table_args__ = (
        UniqueConstraint("tenant_id", name="uq_tenant_website_deployments_tenant"),
    )


class TenantWebsiteModel(TimestampMixin, Base):
    """
    Represents the Site (stable config).
    One tenant has one primary website configuration.
    """
    __tablename__ = "tenant_websites"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    tenant_id: Mapped[str] = mapped_column(String(36), ForeignKey("tenants.id"), unique=True, index=True)
    
    # Git Repository configuration
    repo_owner: Mapped[str] = mapped_column(String(255), nullable=False)
    repo_name: Mapped[str] = mapped_column(String(255), nullable=False)
    repo_url: Mapped[str] = mapped_column(String(255), nullable=False)
    default_branch: Mapped[str] = mapped_column(String(100), default="main")
    # Runtime infrastructure resources (explicitly structured)
    local_app_port: Mapped[int] = mapped_column(Integer, unique=True, nullable=True) # Lock ports at the DB level!
    local_app_process_name: Mapped[str] = mapped_column(String(120), unique=True, nullable=True)
    local_repo_path: Mapped[str] = mapped_column(String(512), nullable=True)
    local_runtime_path: Mapped[str] = mapped_column(String(512), nullable=True)
    # General configuration & active target info
    status: Mapped[str] = mapped_column(String(32), default="inactive") # e.g. inactive, provisioning, active, suspended
    active_deployment_id: Mapped[str | None] = mapped_column(String(36), nullable=True) # Points to the currently live deployment
    metadata_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    # Relationships
    deployments: Mapped[list["TenantWebsiteDeploymentHistoryModel"]] = relationship(
        "TenantWebsiteDeploymentHistoryModel", back_populates="website", cascade="all, delete-orphan"
    )
    domains: Mapped[list["TenantWebsiteDomainHistoryModel"]] = relationship(
        "TenantWebsiteDomainHistoryModel", back_populates="website", cascade="all, delete-orphan"
    )


class TenantWebsiteDeploymentHistoryModel(Base):
    """
    Represents an individual Deployment Attempt.
    A website can have many deployments (history).
    """
    __tablename__ = "tenant_website_deployments_history"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    website_id: Mapped[str] = mapped_column(String(36), ForeignKey("tenant_websites.id", ondelete="CASCADE"), index=True)
    tenant_id: Mapped[str] = mapped_column(String(36), ForeignKey("tenants.id"), index=True)
    
    # Deployment metadata
    commit_sha: Mapped[str | None] = mapped_column(String(40), nullable=True)
    commit_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(32), default="queued", index=True) # e.g. queued, building, deploying, succeeded, failed
    
    # Deployment execution logs & errors
    last_completed_stage: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    
    # Store build duration
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Immutable snapshot of metadata generated *during* this specific run
    runtime_metadata: Mapped[dict[str, Any]] = mapped_column(JSON().with_variant(JSONB(), "postgresql"), default=dict)
    metadata_json = synonym("runtime_metadata")
    # Relationships
    website: Mapped[TenantWebsiteModel] = relationship("TenantWebsiteModel", back_populates="deployments")


class TenantWebsiteDomainHistoryModel(Base):
    __tablename__ = "tenant_website_domains_history"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    website_id: Mapped[str] = mapped_column(String(36), ForeignKey("tenant_websites.id", ondelete="CASCADE"), index=True)
    tenant_id: Mapped[str] = mapped_column(String(36), ForeignKey("tenants.id"), index=True)
    host: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    domain_kind: Mapped[str] = mapped_column(String(32), default="custom", index=True)
    ssl_status: Mapped[str] = mapped_column(String(32), default="pending")
    is_primary: Mapped[bool] = mapped_column(Boolean, default=False)
    active: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSON().with_variant(JSONB(), "postgresql"), default=dict)
    website: Mapped[TenantWebsiteModel] = relationship("TenantWebsiteModel", back_populates="domains")

class OnboardingDraftModel(TimestampMixin, Base):
    """Control-plane draft. Secrets are removed before payload_json is written."""

    __tablename__ = "onboarding_drafts"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    actor_user_id: Mapped[str] = mapped_column(String(255), index=True)
    actor_email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    draft_key: Mapped[str] = mapped_column(String(160))
    status: Mapped[str] = mapped_column(String(32), default="draft", index=True)
    stage: Mapped[int] = mapped_column(Integer, default=0)
    revision: Mapped[int] = mapped_column(Integer, default=1)
    schema_version: Mapped[str] = mapped_column(String(32), default="1.0.0")
    payload_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    proposal_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    validation_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    payload_checksum: Mapped[str] = mapped_column(String(64))
    last_idempotency_key: Mapped[str | None] = mapped_column(String(160), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False
    )

    __table_args__ = (
        UniqueConstraint("actor_user_id", "draft_key", name="uq_onboarding_draft_actor_key"),
    )


class ScopeInvitationModel(TimestampMixin, Base):
    __tablename__ = "scope_invitations"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    email: Mapped[str] = mapped_column(String(255), index=True)
    scope_type: Mapped[str] = mapped_column(String(32), index=True)
    scope_id: Mapped[str] = mapped_column(String(36), index=True)
    role_name: Mapped[str] = mapped_column(String(120))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    status: Mapped[str] = mapped_column(String(32), default="pending", index=True)
    delivery_status: Mapped[str] = mapped_column(String(32), default="pending", index=True)
    delivery_attempted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    invited_by: Mapped[str] = mapped_column(String(36), index=True)
    provisioning_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    accepted_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ScopeMembershipModel(TimestampMixin, Base):
    __tablename__ = "scope_memberships"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"), index=True)
    scope_type: Mapped[str] = mapped_column(String(32), index=True)
    scope_id: Mapped[str] = mapped_column(String(36), index=True)
    status: Mapped[str] = mapped_column(String(32), default="active", index=True)
    activated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    __table_args__ = (
        UniqueConstraint("user_id", "scope_type", "scope_id", name="uq_scope_membership_identity_scope"),
    )


class ScopeMembershipRoleModel(TimestampMixin, Base):
    __tablename__ = "scope_membership_roles"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    membership_id: Mapped[str] = mapped_column(String(36), ForeignKey("scope_memberships.id"), index=True)
    role_name: Mapped[str] = mapped_column(String(120), index=True)
    status: Mapped[str] = mapped_column(String(32), default="active", index=True)
    assigned_by: Mapped[str] = mapped_column(String(36))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    __table_args__ = (
        UniqueConstraint("membership_id", "role_name", name="uq_scope_membership_role"),
    )


class ProvisioningWorkflowModel(TimestampMixin, Base):
    __tablename__ = "provisioning_workflows"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    actor_user_id: Mapped[str] = mapped_column(String(36), index=True)
    actor_email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    scope_key: Mapped[str] = mapped_column(String(255), index=True)
    idempotency_key: Mapped[str] = mapped_column(String(160))
    payload_checksum: Mapped[str] = mapped_column(String(64))
    contract_version: Mapped[str] = mapped_column(String(32), default="1.0.0")
    catalogue_version: Mapped[str] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(40), default="accepted", index=True)
    stage: Mapped[str] = mapped_column(String(64), default="accepted", index=True)
    intent_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    evidence_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    resources_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    error_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    correlation_id: Mapped[str] = mapped_column(String(120), index=True)
    tenant_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("tenants.id"), nullable=True, index=True)
    agency_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("agencies.id"), nullable=True, index=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False
    )
    __table_args__ = (
        UniqueConstraint("actor_user_id", "scope_key", "idempotency_key", name="uq_provisioning_actor_scope_key"),
    )


class TenantWebsiteDomainModel(Base):
    __tablename__ = "tenant_website_domains"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    tenant_id: Mapped[str] = mapped_column(String(36), ForeignKey("tenants.id"), index=True)
    host: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    domain_kind: Mapped[str] = mapped_column(String(32), default="custom", index=True)
    ssl_status: Mapped[str] = mapped_column(String(32), default="pending")
    is_primary: Mapped[bool] = mapped_column(Boolean, default=False)
    active: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utc_now,
        onupdate=utc_now,
        nullable=False,
    )

    __table_args__ = (
        UniqueConstraint("host", name="uq_tenant_website_domains_host"),
    )


class KnowledgeSpaceModel(TimestampMixin, Base):
    __tablename__ = "knowledge_spaces"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    key: Mapped[str] = mapped_column(String(160), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(255))
    category: Mapped[str] = mapped_column(String(64), index=True)
    visibility: Mapped[str] = mapped_column(String(32), default="internal", index=True)
    tenant_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("tenants.id"), nullable=True, index=True)
    agency_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("agencies.id"), nullable=True, index=True)
    verticals: Mapped[list[str]] = mapped_column(JSON, default=list)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False)


class KnowledgeSourceModel(TimestampMixin, Base):
    __tablename__ = "knowledge_sources"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    space_id: Mapped[str] = mapped_column(String(36), ForeignKey("knowledge_spaces.id"), index=True)
    source_key: Mapped[str] = mapped_column(String(200), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(255))
    source_type: Mapped[str] = mapped_column(String(40), index=True)
    source_uri: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(32), default="idle", index=True)
    sync_mode: Mapped[str] = mapped_column(String(32), default="webhook_reconcile")
    last_revision: Mapped[str | None] = mapped_column(String(255), nullable=True)
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    config_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False)


class KnowledgeDocumentModel(TimestampMixin, Base):
    __tablename__ = "knowledge_documents"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    space_id: Mapped[str] = mapped_column(String(36), ForeignKey("knowledge_spaces.id"), index=True)
    source_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("knowledge_sources.id"), nullable=True, index=True)
    document_key: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    title: Mapped[str] = mapped_column(String(500))
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    category: Mapped[str] = mapped_column(String(64), index=True)
    status: Mapped[str] = mapped_column(String(32), default="draft", index=True)
    visibility: Mapped[str] = mapped_column(String(32), default="internal", index=True)
    owner: Mapped[str] = mapped_column(String(160), default="platform")
    version: Mapped[str] = mapped_column(String(40), default="1.0.0")
    source_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    source_revision: Mapped[str | None] = mapped_column(String(255), nullable=True)
    content_ref: Mapped[str | None] = mapped_column(String(255), nullable=True)
    checksum: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    keywords: Mapped[list[str]] = mapped_column(JSON, default=list)
    verticals: Mapped[list[str]] = mapped_column(JSON, default=list)
    audience: Mapped[list[str]] = mapped_column(JSON, default=list)
    relationships: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    findings: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    source_of_truth: Mapped[bool] = mapped_column(Boolean, default=False)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False)


class KnowledgeWorkItemModel(TimestampMixin, Base):
    __tablename__ = "knowledge_work_items"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    document_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("knowledge_documents.id"), nullable=True, index=True)
    tenant_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("tenants.id"), nullable=True, index=True)
    kind: Mapped[str] = mapped_column(String(32), index=True)
    title: Mapped[str] = mapped_column(String(500))
    status: Mapped[str] = mapped_column(String(40), default="documented", index=True)
    evidence: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False)


class WebsiteReleaseModel(TimestampMixin, Base):
    __tablename__ = "website_releases"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    release_key: Mapped[str] = mapped_column(String(160), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(255))
    version: Mapped[str] = mapped_column(String(40), index=True)
    risk_class: Mapped[str] = mapped_column(String(32), default="package_update")
    status: Mapped[str] = mapped_column(String(32), default="draft", index=True)
    manifest_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False)


class WebsiteInstallationModel(TimestampMixin, Base):
    __tablename__ = "website_installations"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    tenant_id: Mapped[str] = mapped_column(String(36), ForeignKey("tenants.id"), unique=True, index=True)
    manifest_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    manifest_checksum: Mapped[str | None] = mapped_column(String(64), nullable=True)
    drift_status: Mapped[str] = mapped_column(String(32), default="unknown", index=True)
    last_scanned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_verified_release_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("website_releases.id"), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False)


class WebsiteUpgradeRunModel(TimestampMixin, Base):
    __tablename__ = "website_upgrade_runs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    tenant_id: Mapped[str] = mapped_column(String(36), ForeignKey("tenants.id"), index=True)
    release_id: Mapped[str] = mapped_column(String(36), ForeignKey("website_releases.id"), index=True)
    requested_by: Mapped[str] = mapped_column(String(255))
    status: Mapped[str] = mapped_column(String(40), default="planned", index=True)
    approval_status: Mapped[str] = mapped_column(String(32), default="required")
    plan_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    result_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    correlation_id: Mapped[str | None] = mapped_column(String(120), nullable=True, index=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False)


class OperationalResourceModel(TimestampMixin, Base):
    __tablename__ = "operational_resources"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    resource_key: Mapped[str] = mapped_column(String(180), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(255))
    resource_type: Mapped[str] = mapped_column(String(48), index=True)
    service: Mapped[str] = mapped_column(String(80), index=True)
    environment: Mapped[str] = mapped_column(String(48), default="development", index=True)
    region: Mapped[str] = mapped_column(String(48), default="local", index=True)
    scope_type: Mapped[str] = mapped_column(String(32), default="platform", index=True)
    tenant_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("tenants.id"), nullable=True, index=True)
    agency_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("agencies.id"), nullable=True, index=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False)


class HealthObservationModel(TimestampMixin, Base):
    __tablename__ = "health_observations"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    observation_key: Mapped[str] = mapped_column(String(200), unique=True, index=True)
    resource_id: Mapped[str] = mapped_column(String(36), ForeignKey("operational_resources.id"), index=True)
    status: Mapped[str] = mapped_column(String(32), index=True)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    valid_until: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    checks_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    evidence_refs: Mapped[list[str]] = mapped_column(JSON, default=list)
    producer: Mapped[str] = mapped_column(String(120), default="kalp-operations")
    correlation_id: Mapped[str | None] = mapped_column(String(120), nullable=True, index=True)
    payload_checksum: Mapped[str] = mapped_column(String(64))


class OperationalIncidentModel(TimestampMixin, Base):
    __tablename__ = "operational_incidents"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    incident_key: Mapped[str] = mapped_column(String(160), unique=True, index=True)
    title: Mapped[str] = mapped_column(String(500))
    severity: Mapped[str] = mapped_column(String(16), index=True)
    status: Mapped[str] = mapped_column(String(32), default="detected", index=True)
    scope_type: Mapped[str] = mapped_column(String(32), default="platform", index=True)
    tenant_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("tenants.id"), nullable=True, index=True)
    resource_ids: Mapped[list[str]] = mapped_column(JSON, default=list)
    evidence_refs: Mapped[list[str]] = mapped_column(JSON, default=list)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False)


class OperationalJobModel(TimestampMixin, Base):
    __tablename__ = "operational_jobs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    job_key: Mapped[str] = mapped_column(String(180), unique=True, index=True)
    category: Mapped[str] = mapped_column(String(48), index=True)
    capability: Mapped[str] = mapped_column(String(160), index=True)
    risk_class: Mapped[str] = mapped_column(String(8), default="R0", index=True)
    status: Mapped[str] = mapped_column(String(40), default="requested", index=True)
    scope_type: Mapped[str] = mapped_column(String(32), default="platform", index=True)
    tenant_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("tenants.id"), nullable=True, index=True)
    requested_by: Mapped[str] = mapped_column(String(255))
    result_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    evidence_refs: Mapped[list[str]] = mapped_column(JSON, default=list)
    correlation_id: Mapped[str | None] = mapped_column(String(120), nullable=True, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False)


class CustomerModel(TimestampMixin, Base):
    __tablename__ = "customers"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    tenant_id: Mapped[str] = mapped_column(String(36), ForeignKey("tenants.id"), index=True)
    first_name: Mapped[str] = mapped_column(String(120))
    last_name: Mapped[str] = mapped_column(String(120))
    email: Mapped[str] = mapped_column(String(255), index=True)
    hashed_password: Mapped[str] = mapped_column(String(255))
    role: Mapped[str] = mapped_column(String(32), default="customer")
    addresses: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)

    __table_args__ = (
        UniqueConstraint("tenant_id", "email", name="uq_customer_tenant_email"),
    )


class AuditEventModel(TimestampMixin, Base):
    __tablename__ = "audit_events"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    tenant_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("tenants.id"), nullable=True)
    tenant_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    
    actor_user_id: Mapped[str] = mapped_column(String(255))
    actor_email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    
    action: Mapped[str] = mapped_column(String(120), index=True)
    description: Mapped[str | None] = mapped_column(String(255), nullable=True)
    
    subject_type: Mapped[str] = mapped_column(String(120))
    subject_id: Mapped[str] = mapped_column(String(120))
    
    request_path: Mapped[str | None] = mapped_column(String(255), nullable=True)
    request_method: Mapped[str | None] = mapped_column(String(10), nullable=True)
    status_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    ip_address: Mapped[str | None] = mapped_column(String(45), nullable=True)
    user_agent: Mapped[str | None] = mapped_column(String(500), nullable=True)
    
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


class PlatformConfigurationModel(TimestampMixin, Base):
    """Encrypted, staged platform configuration.

    These rows never override process environment variables directly. Operations
    must explicitly activate them during a controlled service deployment.
    """

    __tablename__ = "platform_configuration"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    key: Mapped[str] = mapped_column(String(160), unique=True, index=True)
    encrypted_value: Mapped[str] = mapped_column(Text)
    value_digest: Mapped[str] = mapped_column(String(64))
    sensitive: Mapped[bool] = mapped_column(Boolean, default=True)
    status: Mapped[str] = mapped_column(String(32), default="staged", index=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    updated_by: Mapped[str] = mapped_column(String(255))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utc_now,
        onupdate=utc_now,
        nullable=False,
    )


class VerticalDefinitionModel(TimestampMixin, Base):
    """Current pointer for one platform-owned, versioned vertical definition."""

    __tablename__ = "vertical_definitions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    vertical_key: Mapped[str] = mapped_column(String(120), unique=True, index=True)
    label: Mapped[str] = mapped_column(String(255))
    lifecycle_status: Mapped[str] = mapped_column(String(32), default="draft", index=True)
    current_version: Mapped[int] = mapped_column(Integer, default=1)
    current_checksum: Mapped[str] = mapped_column(String(80), index=True)
    approved_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    approved_checksum: Mapped[str | None] = mapped_column(String(80), nullable=True)
    built_in: Mapped[bool] = mapped_column(Boolean, default=False)
    created_by: Mapped[str] = mapped_column(String(255))
    updated_by: Mapped[str] = mapped_column(String(255))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False
    )


class VerticalDefinitionRevisionModel(TimestampMixin, Base):
    """Immutable definition, Business Core Adapt context and lifecycle evidence."""

    __tablename__ = "vertical_definition_revisions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    vertical_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("vertical_definitions.id"), index=True
    )
    version: Mapped[int] = mapped_column(Integer)
    schema_version: Mapped[str] = mapped_column(String(32), default="1.0.0")
    lifecycle_status: Mapped[str] = mapped_column(String(32), default="draft", index=True)
    definition_checksum: Mapped[str] = mapped_column(String(80), index=True)
    definition_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    adapt_context_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    readiness_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    evidence_bindings_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    change_summary: Mapped[str] = mapped_column(String(500), default="")
    created_by: Mapped[str] = mapped_column(String(255))

    __table_args__ = (
        UniqueConstraint(
            "vertical_id", "version", name="uq_vertical_definition_revision_version"
        ),
    )


class VerticalDefinitionIdentityModel(TimestampMixin, Base):
    """Durable canonical key or alias; identities cannot be reassigned."""

    __tablename__ = "vertical_definition_identities"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    vertical_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("vertical_definitions.id"), index=True
    )
    identity: Mapped[str] = mapped_column(String(120), unique=True, index=True)
    identity_type: Mapped[str] = mapped_column(String(16))
    introduced_version: Mapped[int] = mapped_column(Integer)

    __table_args__ = (
        UniqueConstraint(
            "vertical_id", "identity", name="uq_vertical_definition_identity"
        ),
    )


class AdminExperienceProfileModel(TimestampMixin, Base):
    """Immutable-version Admin shell and capability contract."""

    __tablename__ = "admin_experience_profiles"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    profile_key: Mapped[str] = mapped_column(String(120), index=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    name: Mapped[str] = mapped_column(String(255))
    archetype: Mapped[str] = mapped_column(String(64), index=True)
    vertical: Mapped[str] = mapped_column(String(64), default="custom", index=True)
    studio_mode: Mapped[str] = mapped_column(String(16), default="disabled")
    shell_template: Mapped[str] = mapped_column(String(64), default="command")
    capability_flags_json: Mapped[list[str]] = mapped_column(JSON, default=list)
    theme_tokens_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    sidebar_registry_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    role_policy_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    layout_contract_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(24), default="draft", index=True)
    created_by: Mapped[str] = mapped_column(String(255))
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        UniqueConstraint("profile_key", "version", name="uq_admin_experience_profile_version"),
    )


class TenantAdminExperienceAssignmentModel(TimestampMixin, Base):
    """Current validated Admin experience assigned to one tenant."""

    __tablename__ = "tenant_admin_experience_assignments"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    tenant_id: Mapped[str] = mapped_column(String(36), ForeignKey("tenants.id"), unique=True, index=True)
    profile_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("admin_experience_profiles.id"),
        index=True,
    )
    status: Mapped[str] = mapped_column(String(24), default="active")
    assigned_by: Mapped[str] = mapped_column(String(255))


class ImportSourceModel(TimestampMixin, Base):
    __tablename__ = "import_sources"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    tenant_id: Mapped[str] = mapped_column(String(36), ForeignKey("tenants.id"), index=True)
    name: Mapped[str] = mapped_column(String(255))
    source_type: Mapped[str] = mapped_column(String(32))
    connection_profile_key: Mapped[str] = mapped_column(String(255))
    vertical_pack: Mapped[str] = mapped_column(String(32))
    config_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


class ImportJobModel(TimestampMixin, Base):
    __tablename__ = "import_jobs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    tenant_id: Mapped[str] = mapped_column(String(36), ForeignKey("tenants.id"), index=True)
    source_id: Mapped[str] = mapped_column(String(36), ForeignKey("import_sources.id"), index=True)
    requested_by_user_id: Mapped[str] = mapped_column(String(255))
    mode: Mapped[str] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(32), default="queued")
    report_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    finished_at: Mapped[str | None] = mapped_column(String(64), nullable=True)


class SyncConnectionModel(TimestampMixin, Base):
    __tablename__ = "sync_connections"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    tenant_id: Mapped[str] = mapped_column(String(36), ForeignKey("tenants.id"), index=True)
    connector_key: Mapped[str] = mapped_column(String(80), index=True)
    connector_version: Mapped[str] = mapped_column(String(32))
    direction: Mapped[str] = mapped_column(String(24))
    domains_json: Mapped[list[str]] = mapped_column(JSON, default=list)
    credential_ref: Mapped[str] = mapped_column(String(500))
    external_account_ref: Mapped[str | None] = mapped_column(String(255), nullable=True)
    configuration_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    enabled: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    created_by: Mapped[str] = mapped_column(String(255))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False
    )


class SyncRunModel(TimestampMixin, Base):
    __tablename__ = "sync_runs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    tenant_id: Mapped[str] = mapped_column(String(36), ForeignKey("tenants.id"), index=True)
    connection_id: Mapped[str] = mapped_column(String(36), ForeignKey("sync_connections.id"), index=True)
    operations_job_id: Mapped[str] = mapped_column(String(36), ForeignKey("operational_jobs.id"), unique=True, index=True)
    mode: Mapped[str] = mapped_column(String(24), index=True)
    direction: Mapped[str] = mapped_column(String(24))
    domains_json: Mapped[list[str]] = mapped_column(JSON, default=list)
    status: Mapped[str] = mapped_column(String(40), default="queued", index=True)
    trigger_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    idempotency_key: Mapped[str] = mapped_column(String(160))
    request_fingerprint: Mapped[str] = mapped_column(String(64))
    counts_json: Mapped[dict[str, int]] = mapped_column(JSON, default=dict)
    evidence_refs: Mapped[list[str]] = mapped_column(JSON, default=list)
    correlation_id: Mapped[str] = mapped_column(String(120), index=True)
    cancel_requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False
    )

    __table_args__ = (
        UniqueConstraint("tenant_id", "idempotency_key", name="uq_sync_run_tenant_idempotency"),
    )


class SyncRunAttemptModel(TimestampMixin, Base):
    __tablename__ = "sync_run_attempts"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    run_id: Mapped[str] = mapped_column(String(36), ForeignKey("sync_runs.id"), index=True)
    attempt_number: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(40), default="claimed", index=True)
    worker_id: Mapped[str] = mapped_column(String(120), index=True)
    lease_token_hash: Mapped[str] = mapped_column(String(64))
    lease_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    heartbeat_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    error_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    evidence_refs: Mapped[list[str]] = mapped_column(JSON, default=list)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False
    )

    __table_args__ = (
        UniqueConstraint("run_id", "attempt_number", name="uq_sync_attempt_number"),
    )


class SyncCheckpointModel(TimestampMixin, Base):
    __tablename__ = "sync_checkpoints"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    tenant_id: Mapped[str] = mapped_column(String(36), ForeignKey("tenants.id"), index=True)
    connection_id: Mapped[str] = mapped_column(String(36), ForeignKey("sync_connections.id"), index=True)
    domain: Mapped[str] = mapped_column(String(32))
    direction: Mapped[str] = mapped_column(String(24))
    cursor_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    source_revision: Mapped[str | None] = mapped_column(String(255), nullable=True)
    advanced_by_run_id: Mapped[str] = mapped_column(String(36), ForeignKey("sync_runs.id"))

    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "connection_id",
            "domain",
            "direction",
            name="uq_sync_checkpoint_scope",
        ),
    )


class AdaptationProjectModel(TimestampMixin, Base):
    __tablename__ = "adaptation_projects"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    tenant_id: Mapped[str] = mapped_column(String(36), ForeignKey("tenants.id"), index=True)
    business_name: Mapped[str] = mapped_column(String(255))
    source_repository_url: Mapped[str] = mapped_column(String(500))
    source_branch: Mapped[str] = mapped_column(String(255), default="main")
    source_website_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    repository_connection_ref: Mapped[str | None] = mapped_column(String(500), nullable=True)
    data_source_mode: Mapped[str] = mapped_column(String(32), default="decide_after_discovery")
    status: Mapped[str] = mapped_column(String(40), default="adaptation_pending", index=True)
    current_stage: Mapped[str] = mapped_column(String(40), default="intake", index=True)
    progress_percentage: Mapped[int] = mapped_column(Integer, default=5)
    consent_read_only: Mapped[bool] = mapped_column(Boolean, default=True)
    created_by: Mapped[str] = mapped_column(String(255))
    owner_email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    calibration_policy_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    stage_state_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    summary_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    version: Mapped[int] = mapped_column(Integer, default=1)
    last_calibrated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    next_calibration_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False
    )

    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "source_repository_url",
            name="uq_adaptation_project_tenant_repository",
        ),
    )


class LocalProjectRegistrationModel(TimestampMixin, Base):
    """Logical registration authority. Local paths and secrets are prohibited."""
    __tablename__ = "local_project_registrations"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    tenant_id: Mapped[str] = mapped_column(String(36), ForeignKey("tenants.id"), index=True)
    adaptation_project_id: Mapped[str] = mapped_column(String(36), ForeignKey("adaptation_projects.id"), index=True)
    repository_identity: Mapped[str] = mapped_column(String(255), index=True)
    runner_instance_id: Mapped[str] = mapped_column(String(120), index=True)
    profile_id: Mapped[str] = mapped_column(String(120))
    profile_version: Mapped[str] = mapped_column(String(40))
    expected_branch: Mapped[str] = mapped_column(String(255), default="main")
    expected_revision: Mapped[str] = mapped_column(String(80))
    capabilities_json: Mapped[list[str]] = mapped_column(JSON, default=list)
    lifecycle_state: Mapped[str] = mapped_column(String(32), default="registered", index=True)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_evidence_ref: Mapped[str | None] = mapped_column(String(500), nullable=True)
    version: Mapped[int] = mapped_column(Integer, default=1)

    __table_args__ = (UniqueConstraint("tenant_id", "adaptation_project_id", "runner_instance_id", name="uq_local_project_registration_binding"),)


class TenantDeveloperDocumentationModel(TimestampMixin, Base):
    __tablename__ = "tenant_developer_documentation"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    tenant_id: Mapped[str] = mapped_column(String(36), ForeignKey("tenants.id"), index=True)
    tenant_slug: Mapped[str] = mapped_column(String(120), index=True)
    version: Mapped[int] = mapped_column(Integer, default=1, index=True)
    status: Mapped[str] = mapped_column(String(32), default="succeeded", index=True)
    context_hash: Mapped[str] = mapped_column(String(80), index=True)
    source_version: Mapped[str | None] = mapped_column(String(255), nullable=True)
    ai_model: Mapped[str | None] = mapped_column(String(120), nullable=True)
    documentation_hash: Mapped[str | None] = mapped_column(String(80), nullable=True)
    files_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    generated_by: Mapped[str | None] = mapped_column(String(255), nullable=True)

    __table_args__ = (
        UniqueConstraint("tenant_id", "version", name="uq_tenant_developer_documentation_version"),
    )


class AdaptationArtifactModel(TimestampMixin, Base):
    __tablename__ = "adaptation_artifacts"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    project_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("adaptation_projects.id"), index=True
    )
    artifact_type: Mapped[str] = mapped_column(String(80), index=True)
    status: Mapped[str] = mapped_column(String(32), default="candidate", index=True)
    checksum: Mapped[str | None] = mapped_column(String(80), nullable=True)
    source_revision: Mapped[str | None] = mapped_column(String(255), nullable=True)
    evidence_ref: Mapped[str | None] = mapped_column(String(500), nullable=True)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_by: Mapped[str] = mapped_column(String(255))


class AdaptationCapabilityGapModel(TimestampMixin, Base):
    __tablename__ = "adaptation_capability_gaps"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    project_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("adaptation_projects.id"), index=True
    )
    code: Mapped[str] = mapped_column(String(160), index=True)
    category: Mapped[str] = mapped_column(String(80), index=True)
    severity: Mapped[str] = mapped_column(String(24), default="medium", index=True)
    title: Mapped[str] = mapped_column(String(255))
    detail: Mapped[str] = mapped_column(Text)
    owner_workstream: Mapped[str] = mapped_column(String(120))
    status: Mapped[str] = mapped_column(String(32), default="open", index=True)
    evidence_refs: Mapped[list[str]] = mapped_column(JSON, default=list)
    resolution_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)

    __table_args__ = (
        UniqueConstraint("project_id", "code", name="uq_adaptation_gap_project_code"),
    )


class AdaptationTaskModel(TimestampMixin, Base):
    """Business Core-owned developer work derived from Adapt evidence."""

    __tablename__ = "adaptation_tasks"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    project_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("adaptation_projects.id"), index=True
    )
    gap_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("adaptation_capability_gaps.id"), nullable=True, index=True
    )
    dedupe_key: Mapped[str] = mapped_column(String(255))
    task_type: Mapped[str] = mapped_column(String(80), default="code_remediation", index=True)
    title: Mapped[str] = mapped_column(String(255))
    business_summary: Mapped[str] = mapped_column(Text)
    developer_detail: Mapped[str] = mapped_column(Text)
    priority: Mapped[str] = mapped_column(String(24), default="medium", index=True)
    status: Mapped[str] = mapped_column(String(32), default="detected", index=True)
    page_key: Mapped[str | None] = mapped_column(String(255), nullable=True, index=True)
    route: Mapped[str | None] = mapped_column(String(500), nullable=True)
    assigned_to: Mapped[str | None] = mapped_column(String(255), nullable=True, index=True)
    source_report_checksum: Mapped[str | None] = mapped_column(String(80), nullable=True)
    source_revision: Mapped[str | None] = mapped_column(String(255), nullable=True)
    scope_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    evidence_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    activity_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    version: Mapped[int] = mapped_column(Integer, default=1)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False
    )

    __table_args__ = (
        UniqueConstraint("project_id", "dedupe_key", name="uq_adaptation_task_project_dedupe"),
    )


class CanvasDraftModel(TimestampMixin, Base):
    __tablename__ = "canvas_drafts"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    tenant_id: Mapped[str] = mapped_column(String(36), ForeignKey("tenants.id"), index=True)
    project_id: Mapped[str] = mapped_column(String(36), ForeignKey("adaptation_projects.id"), index=True)
    title: Mapped[str] = mapped_column(String(255))
    revision: Mapped[int] = mapped_column(Integer, default=1)
    status: Mapped[str] = mapped_column(String(24), default="draft", index=True)
    manifest_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    dataset_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_by: Mapped[str] = mapped_column(String(255))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False
    )


class CanvasRunModel(TimestampMixin, Base):
    __tablename__ = "canvas_runs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    tenant_id: Mapped[str] = mapped_column(String(36), ForeignKey("tenants.id"), index=True)
    project_id: Mapped[str] = mapped_column(String(36), ForeignKey("adaptation_projects.id"), index=True)
    draft_id: Mapped[str] = mapped_column(String(36), ForeignKey("canvas_drafts.id"), index=True)
    draft_revision: Mapped[int] = mapped_column(Integer)
    mode: Mapped[str] = mapped_column(String(24), default="mocked")
    status: Mapped[str] = mapped_column(String(24), default="passed", index=True)
    input_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    output_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    trace_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    created_by: Mapped[str] = mapped_column(String(255))


class OutboxEventModel(TimestampMixin, Base):
    __tablename__ = "outbox_events"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    tenant_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("tenants.id"), nullable=True)
    aggregate_id: Mapped[str] = mapped_column(String(120), index=True)
    event_name: Mapped[str] = mapped_column(String(120), index=True)
    payload_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(32), default="pending")
    published_at: Mapped[str | None] = mapped_column(Text, nullable=True)


class TelemetryOutboxModel(TimestampMixin, Base):
    """Provider-neutral, non-authoritative product telemetry delivery state."""
    __tablename__ = "telemetry_outbox"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    event_id: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    event_name: Mapped[str] = mapped_column(String(120), index=True)
    envelope_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="pending", index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error_code: Mapped[str | None] = mapped_column(String(80), nullable=True)
    lease_owner: Mapped[str | None] = mapped_column(String(80), nullable=True, index=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)


class TelemetryBudgetModel(TimestampMixin, Base):
    """Transactional provider-neutral volume counter; analytics authority only."""
    __tablename__ = "telemetry_budgets"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    period_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    period_key: Mapped[str] = mapped_column(String(16), nullable=False)
    event_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    __table_args__ = (
        UniqueConstraint("period_kind", "period_key", name="uq_telemetry_budget_period"),
    )


class AiActionExecutionModel(TimestampMixin, Base):
    __tablename__ = "ai_action_executions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    execution_id: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    proposal_id: Mapped[str] = mapped_column(String(80), index=True)
    tenant_id: Mapped[str] = mapped_column(String(36), ForeignKey("tenants.id"), index=True)
    actor_user_id: Mapped[str] = mapped_column(String(255))
    action_type: Mapped[str] = mapped_column(String(160), index=True)
    idempotency_key: Mapped[str] = mapped_column(String(200))
    status: Mapped[str] = mapped_column(String(32), default="executing", index=True)
    request_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    response_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    error_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    correlation_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)

    __table_args__ = (
        UniqueConstraint("tenant_id", "idempotency_key", name="uq_ai_action_tenant_idempotency"),
    )


class KcpApiExecutionModel(TimestampMixin, Base):
    """Internal KCP API idempotency and audit-correlation evidence.

    This is an operational request ledger, not a KCP content or release
    authority. Registry records remain in the approved immutable repositories.
    """

    __tablename__ = "kcp_api_executions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    execution_id: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    scope_key: Mapped[str] = mapped_column(String(120), index=True)
    tenant_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("tenants.id"),
        nullable=True,
        index=True,
    )
    actor_user_id: Mapped[str] = mapped_column(String(255))
    operation: Mapped[str] = mapped_column(String(160), index=True)
    idempotency_key: Mapped[str] = mapped_column(String(200))
    request_hash: Mapped[str] = mapped_column(String(80))
    status: Mapped[str] = mapped_column(String(32), default="executing", index=True)
    response_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    error_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    audit_event_id: Mapped[str | None] = mapped_column(String(36), nullable=True)

    __table_args__ = (
        UniqueConstraint(
            "scope_key",
            "idempotency_key",
            name="uq_kcp_api_scope_idempotency",
        ),
    )


class TravelPackageModel(TimestampMixin, Base):
    __tablename__ = "travel_packages"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    tenant_id: Mapped[str] = mapped_column(String(36), ForeignKey("tenants.id"), index=True)
    code: Mapped[str] = mapped_column(String(64), index=True)
    slug: Mapped[str] = mapped_column(String(120), index=True)
    title: Mapped[str] = mapped_column(String(255))
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    origin_city: Mapped[str] = mapped_column(String(120))
    destination_city: Mapped[str] = mapped_column(String(120))
    destination_country: Mapped[str] = mapped_column(String(120))
    duration_days: Mapped[int] = mapped_column(Integer)
    base_price_minor: Mapped[int] = mapped_column(Integer)
    currency: Mapped[str] = mapped_column(String(8), default="INR")
    status: Mapped[str] = mapped_column(String(32), default="active")


class TravelItineraryDayModel(TimestampMixin, Base):
    __tablename__ = "travel_itinerary_days"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    tenant_id: Mapped[str] = mapped_column(String(36), ForeignKey("tenants.id"), index=True)
    package_id: Mapped[str] = mapped_column(String(36), ForeignKey("travel_packages.id"), index=True)
    day_number: Mapped[int] = mapped_column(Integer)
    title: Mapped[str] = mapped_column(String(255))
    summary: Mapped[str] = mapped_column(Text)
    hotel_ref_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    activity_ref_ids: Mapped[list[str]] = mapped_column(JSON, default=list)
    transfer_ref_ids: Mapped[list[str]] = mapped_column(JSON, default=list)


class TravelDepartureModel(TimestampMixin, Base):
    __tablename__ = "travel_departures"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    tenant_id: Mapped[str] = mapped_column(String(36), ForeignKey("tenants.id"), index=True)
    package_id: Mapped[str] = mapped_column(String(36), ForeignKey("travel_packages.id"), index=True)
    departure_date: Mapped[date] = mapped_column(Date)
    return_date: Mapped[date] = mapped_column(Date)
    seats_total: Mapped[int] = mapped_column(Integer)
    seats_available: Mapped[int] = mapped_column(Integer)
    price_override_minor: Mapped[int | None] = mapped_column(Integer, nullable=True)
    status: Mapped[str] = mapped_column(String(32), default="scheduled")


class TravelLeadModel(TimestampMixin, Base):
    __tablename__ = "travel_leads"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    tenant_id: Mapped[str] = mapped_column(String(36), ForeignKey("tenants.id"), index=True)
    source: Mapped[str] = mapped_column(String(64))
    interested_package_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("travel_packages.id"), nullable=True)
    departure_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("travel_departures.id"), nullable=True)
    customer_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    contact_name: Mapped[str] = mapped_column(String(255))
    contact_phone: Mapped[str] = mapped_column(String(32))
    travelers_count: Mapped[int] = mapped_column(Integer, default=1)
    desired_departure_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    budget_minor: Mapped[int | None] = mapped_column(Integer, nullable=True)
    currency: Mapped[str] = mapped_column(String(8), default="INR")
    status: Mapped[str] = mapped_column(String(32), default="new")
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)


class HotelPropertyModel(TimestampMixin, Base):
    __tablename__ = "hotel_properties"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    tenant_id: Mapped[str] = mapped_column(String(36), ForeignKey("tenants.id"), index=True)
    name: Mapped[str] = mapped_column(String(255))
    code: Mapped[str] = mapped_column(String(64), index=True)
    city: Mapped[str] = mapped_column(String(120))
    country: Mapped[str] = mapped_column(String(120))
    timezone: Mapped[str] = mapped_column(String(64))


class HotelRoomTypeModel(TimestampMixin, Base):
    __tablename__ = "hotel_room_types"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    tenant_id: Mapped[str] = mapped_column(String(36), ForeignKey("tenants.id"), index=True)
    property_id: Mapped[str] = mapped_column(String(36), ForeignKey("hotel_properties.id"), index=True)
    name: Mapped[str] = mapped_column(String(255))
    code: Mapped[str] = mapped_column(String(64))
    category: Mapped[str | None] = mapped_column(String(120), nullable=True)
    bed_type: Mapped[str | None] = mapped_column(String(120), nullable=True)
    occupancy: Mapped[int] = mapped_column(Integer)
    room_size_sqm: Mapped[int | None] = mapped_column(Integer, nullable=True)
    base_rate_minor: Mapped[int] = mapped_column(Integer)
    extra_bed_price_minor: Mapped[int] = mapped_column(Integer, default=0)
    refundable: Mapped[bool] = mapped_column(Boolean, default=True)
    currency: Mapped[str] = mapped_column(String(8), default="INR")
    amenity_ids: Mapped[list[str]] = mapped_column(JSON, default=list)


class HotelRoomModel(TimestampMixin, Base):
    __tablename__ = "hotel_rooms"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    tenant_id: Mapped[str] = mapped_column(String(36), ForeignKey("tenants.id"), index=True)
    property_id: Mapped[str] = mapped_column(String(36), ForeignKey("hotel_properties.id"), index=True)
    room_type_id: Mapped[str] = mapped_column(String(36), ForeignKey("hotel_room_types.id"), index=True)
    room_number: Mapped[str] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(32), default="available")
    occupancy_status: Mapped[str] = mapped_column(String(32), default="vacant")
    housekeeping_status: Mapped[str] = mapped_column(String(32), default="clean")
    sell_status: Mapped[str] = mapped_column(String(32), default="sellable")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    feature_tags: Mapped[list[str]] = mapped_column(JSON, default=list)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_cleaned_at: Mapped[str | None] = mapped_column(String(64), nullable=True)
    floor_label: Mapped[str | None] = mapped_column(String(64), nullable=True)


class HotelMealPlanModel(TimestampMixin, Base):
    __tablename__ = "hotel_meal_plans"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    tenant_id: Mapped[str] = mapped_column(String(36), ForeignKey("tenants.id"), index=True)
    property_id: Mapped[str] = mapped_column(String(36), ForeignKey("hotel_properties.id"), index=True)
    code: Mapped[str] = mapped_column(String(32))
    name: Mapped[str] = mapped_column(String(255))
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    price_per_person_per_night_minor: Mapped[int] = mapped_column(Integer, default=0)
    currency: Mapped[str] = mapped_column(String(8), default="INR")
    included_meals: Mapped[list[str]] = mapped_column(JSON, default=list)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)


class HotelGuestProfileModel(TimestampMixin, Base):
    __tablename__ = "hotel_guest_profiles"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    tenant_id: Mapped[str] = mapped_column(String(36), ForeignKey("tenants.id"), index=True)
    first_name: Mapped[str] = mapped_column(String(120))
    last_name: Mapped[str] = mapped_column(String(120))
    email: Mapped[str] = mapped_column(String(255), index=True)
    phone: Mapped[str] = mapped_column(String(32))
    nationality: Mapped[str | None] = mapped_column(String(120), nullable=True)
    loyalty_tier: Mapped[str | None] = mapped_column(String(64), nullable=True)
    vip: Mapped[bool] = mapped_column(Boolean, default=False)
    preferred_room_type_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("hotel_room_types.id"), nullable=True)
    dietary_preference: Mapped[str | None] = mapped_column(String(120), nullable=True)
    company_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    identity_document_number: Mapped[str | None] = mapped_column(String(120), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)


class HotelRatePlanModel(TimestampMixin, Base):
    __tablename__ = "hotel_rate_plans"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    tenant_id: Mapped[str] = mapped_column(String(36), ForeignKey("tenants.id"), index=True)
    property_id: Mapped[str] = mapped_column(String(36), ForeignKey("hotel_properties.id"), index=True)
    room_type_id: Mapped[str] = mapped_column(String(36), ForeignKey("hotel_room_types.id"), index=True)
    label: Mapped[str] = mapped_column(String(255))
    currency: Mapped[str] = mapped_column(String(8), default="INR")
    weekend_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    weekend_rate_minor: Mapped[int | None] = mapped_column(Integer, nullable=True)
    seasonal_overrides: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)


class HotelAvailabilityRuleModel(TimestampMixin, Base):
    __tablename__ = "hotel_availability_rules"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    tenant_id: Mapped[str] = mapped_column(String(36), ForeignKey("tenants.id"), index=True)
    property_id: Mapped[str] = mapped_column(String(36), ForeignKey("hotel_properties.id"), index=True)
    room_type_id: Mapped[str] = mapped_column(String(36), ForeignKey("hotel_room_types.id"), index=True)
    total_units: Mapped[int] = mapped_column(Integer)
    available_units_snapshot: Mapped[int | None] = mapped_column(Integer, nullable=True)
    minimum_stay_nights: Mapped[int] = mapped_column(Integer, default=1)
    maximum_stay_nights: Mapped[int] = mapped_column(Integer, default=30)
    blackout_dates: Mapped[list[str]] = mapped_column(JSON, default=list)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)


class HotelReservationModel(TimestampMixin, Base):
    __tablename__ = "hotel_reservations"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    tenant_id: Mapped[str] = mapped_column(String(36), ForeignKey("tenants.id"), index=True)
    property_id: Mapped[str] = mapped_column(String(36), ForeignKey("hotel_properties.id"), index=True)
    room_type_id: Mapped[str] = mapped_column(String(36), ForeignKey("hotel_room_types.id"), index=True)
    room_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("hotel_rooms.id"), index=True, nullable=True)
    meal_plan_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("hotel_meal_plans.id"), nullable=True)
    booking_reference: Mapped[str | None] = mapped_column(String(64), index=True, nullable=True)
    booking_source: Mapped[str | None] = mapped_column(String(64), nullable=True)
    guest_customer_id: Mapped[str] = mapped_column(String(120))
    guest_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    check_in_date: Mapped[date] = mapped_column(Date)
    check_out_date: Mapped[date] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(32), default="reserved")
    special_requests: Mapped[str | None] = mapped_column(Text, nullable=True)
    early_check_in: Mapped[bool] = mapped_column(Boolean, default=False)
    late_check_out: Mapped[bool] = mapped_column(Boolean, default=False)
    actual_check_in_at: Mapped[str | None] = mapped_column(String(64), nullable=True)
    actual_check_out_at: Mapped[str | None] = mapped_column(String(64), nullable=True)
    total_amount_minor: Mapped[int] = mapped_column(Integer, default=0)
    currency: Mapped[str] = mapped_column(String(8), default="INR")
    adults: Mapped[int] = mapped_column(Integer, default=1)
    children: Mapped[int] = mapped_column(Integer, default=0)


class HotelStayModel(TimestampMixin, Base):
    __tablename__ = "hotel_stays"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    tenant_id: Mapped[str] = mapped_column(String(36), ForeignKey("tenants.id"), index=True)
    property_id: Mapped[str] = mapped_column(String(36), ForeignKey("hotel_properties.id"), index=True)
    reservation_id: Mapped[str] = mapped_column(String(36), ForeignKey("hotel_reservations.id"), index=True)
    room_type_id: Mapped[str] = mapped_column(String(36), ForeignKey("hotel_room_types.id"), index=True)
    room_id: Mapped[str] = mapped_column(String(36), ForeignKey("hotel_rooms.id"), index=True)
    guest_customer_id: Mapped[str] = mapped_column(String(120))
    guest_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    status: Mapped[str] = mapped_column(String(32), default="in_house")
    checked_in_at: Mapped[str] = mapped_column(String(64))
    checked_out_at: Mapped[str | None] = mapped_column(String(64), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)


class HotelRoomMoveModel(TimestampMixin, Base):
    __tablename__ = "hotel_room_moves"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    tenant_id: Mapped[str] = mapped_column(String(36), ForeignKey("tenants.id"), index=True)
    property_id: Mapped[str] = mapped_column(String(36), ForeignKey("hotel_properties.id"), index=True)
    stay_id: Mapped[str] = mapped_column(String(36), ForeignKey("hotel_stays.id"), index=True)
    reservation_id: Mapped[str] = mapped_column(String(36), ForeignKey("hotel_reservations.id"), index=True)
    from_room_id: Mapped[str] = mapped_column(String(36), ForeignKey("hotel_rooms.id"), index=True)
    to_room_id: Mapped[str] = mapped_column(String(36), ForeignKey("hotel_rooms.id"), index=True)
    moved_at: Mapped[str] = mapped_column(String(64))
    reason: Mapped[str] = mapped_column(String(255))
    moved_by_user_id: Mapped[str] = mapped_column(String(255))


class HotelGuestDocumentModel(TimestampMixin, Base):
    __tablename__ = "hotel_guest_documents"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    tenant_id: Mapped[str] = mapped_column(String(36), ForeignKey("tenants.id"), index=True)
    guest_profile_id: Mapped[str] = mapped_column(String(36), ForeignKey("hotel_guest_profiles.id"), index=True)
    document_kind: Mapped[str] = mapped_column(String(64))
    document_number: Mapped[str] = mapped_column(String(120))
    issuing_country: Mapped[str | None] = mapped_column(String(120), nullable=True)
    expires_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    verification_status: Mapped[str] = mapped_column(String(32), default="pending")
    storage_key: Mapped[str | None] = mapped_column(String(255), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)


class HotelFolioModel(TimestampMixin, Base):
    __tablename__ = "hotel_folios"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    tenant_id: Mapped[str] = mapped_column(String(36), ForeignKey("tenants.id"), index=True)
    property_id: Mapped[str] = mapped_column(String(36), ForeignKey("hotel_properties.id"), index=True)
    reservation_id: Mapped[str] = mapped_column(String(36), ForeignKey("hotel_reservations.id"), index=True)
    guest_customer_id: Mapped[str] = mapped_column(String(120))
    guest_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    status: Mapped[str] = mapped_column(String(32), default="open")
    currency: Mapped[str] = mapped_column(String(8), default="INR")
    subtotal_minor: Mapped[int] = mapped_column(Integer, default=0)
    tax_minor: Mapped[int] = mapped_column(Integer, default=0)
    total_minor: Mapped[int] = mapped_column(Integer, default=0)
    paid_minor: Mapped[int] = mapped_column(Integer, default=0)
    balance_minor: Mapped[int] = mapped_column(Integer, default=0)
    invoice_number: Mapped[str | None] = mapped_column(String(64), nullable=True)
    invoice_issued_at: Mapped[str | None] = mapped_column(String(64), nullable=True)
    closed_at: Mapped[str | None] = mapped_column(String(64), nullable=True)


class HotelFolioChargeModel(TimestampMixin, Base):
    __tablename__ = "hotel_folio_charges"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    tenant_id: Mapped[str] = mapped_column(String(36), ForeignKey("tenants.id"), index=True)
    folio_id: Mapped[str] = mapped_column(String(36), ForeignKey("hotel_folios.id"), index=True)
    reservation_id: Mapped[str] = mapped_column(String(36), ForeignKey("hotel_reservations.id"), index=True)
    category: Mapped[str] = mapped_column(String(64))
    label: Mapped[str] = mapped_column(String(255))
    service_date: Mapped[date] = mapped_column(Date)
    quantity: Mapped[int] = mapped_column(Integer, default=1)
    unit_amount_minor: Mapped[int] = mapped_column(Integer)
    line_amount_minor: Mapped[int] = mapped_column(Integer)
    tax_amount_minor: Mapped[int] = mapped_column(Integer, default=0)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by_user_id: Mapped[str] = mapped_column(String(255))


class HotelPaymentModel(TimestampMixin, Base):
    __tablename__ = "hotel_payments"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    tenant_id: Mapped[str] = mapped_column(String(36), ForeignKey("tenants.id"), index=True)
    property_id: Mapped[str] = mapped_column(String(36), ForeignKey("hotel_properties.id"), index=True)
    folio_id: Mapped[str] = mapped_column(String(36), ForeignKey("hotel_folios.id"), index=True)
    reservation_id: Mapped[str] = mapped_column(String(36), ForeignKey("hotel_reservations.id"), index=True)
    amount_minor: Mapped[int] = mapped_column(Integer)
    currency: Mapped[str] = mapped_column(String(8), default="INR")
    payment_method: Mapped[str] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(32), default="posted")
    reference: Mapped[str | None] = mapped_column(String(120), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    received_at: Mapped[str] = mapped_column(String(64))
    recorded_by_user_id: Mapped[str] = mapped_column(String(255))


class HotelRefundModel(TimestampMixin, Base):
    __tablename__ = "hotel_refunds"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    tenant_id: Mapped[str] = mapped_column(String(36), ForeignKey("tenants.id"), index=True)
    property_id: Mapped[str] = mapped_column(String(36), ForeignKey("hotel_properties.id"), index=True)
    folio_id: Mapped[str] = mapped_column(String(36), ForeignKey("hotel_folios.id"), index=True)
    payment_id: Mapped[str] = mapped_column(String(36), ForeignKey("hotel_payments.id"), index=True)
    reservation_id: Mapped[str] = mapped_column(String(36), ForeignKey("hotel_reservations.id"), index=True)
    amount_minor: Mapped[int] = mapped_column(Integer)
    currency: Mapped[str] = mapped_column(String(8), default="INR")
    reason: Mapped[str] = mapped_column(String(255))
    reference: Mapped[str | None] = mapped_column(String(120), nullable=True)
    status: Mapped[str] = mapped_column(String(32), default="processed")
    refunded_at: Mapped[str] = mapped_column(String(64))
    recorded_by_user_id: Mapped[str] = mapped_column(String(255))


class HotelStaffMemberModel(TimestampMixin, Base):
    __tablename__ = "hotel_staff_members"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    tenant_id: Mapped[str] = mapped_column(String(36), ForeignKey("tenants.id"), index=True)
    property_id: Mapped[str] = mapped_column(String(36), ForeignKey("hotel_properties.id"), index=True)
    staff_code: Mapped[str] = mapped_column(String(64), index=True)
    first_name: Mapped[str] = mapped_column(String(120))
    last_name: Mapped[str] = mapped_column(String(120))
    role: Mapped[str] = mapped_column(String(120))
    department: Mapped[str] = mapped_column(String(120))
    phone: Mapped[str | None] = mapped_column(String(32), nullable=True)
    email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    employment_status: Mapped[str] = mapped_column(String(32), default="active")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)


class HotelShiftModel(TimestampMixin, Base):
    __tablename__ = "hotel_shifts"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    tenant_id: Mapped[str] = mapped_column(String(36), ForeignKey("tenants.id"), index=True)
    property_id: Mapped[str] = mapped_column(String(36), ForeignKey("hotel_properties.id"), index=True)
    staff_member_id: Mapped[str] = mapped_column(String(36), ForeignKey("hotel_staff_members.id"), index=True)
    shift_date: Mapped[date] = mapped_column(Date)
    shift_kind: Mapped[str] = mapped_column(String(32))
    start_time: Mapped[str] = mapped_column(String(16))
    end_time: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(32), default="scheduled")
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)


class HotelNightAuditModel(TimestampMixin, Base):
    __tablename__ = "hotel_night_audits"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    tenant_id: Mapped[str] = mapped_column(String(36), ForeignKey("tenants.id"), index=True)
    property_id: Mapped[str] = mapped_column(String(36), ForeignKey("hotel_properties.id"), index=True)
    audit_date: Mapped[date] = mapped_column(Date, index=True)
    status: Mapped[str] = mapped_column(String(32), default="completed")
    report_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    completed_at: Mapped[str] = mapped_column(String(64))
    completed_by_user_id: Mapped[str] = mapped_column(String(255))


class HotelHousekeepingTaskModel(TimestampMixin, Base):
    __tablename__ = "hotel_housekeeping_tasks"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    tenant_id: Mapped[str] = mapped_column(String(36), ForeignKey("tenants.id"), index=True)
    property_id: Mapped[str] = mapped_column(String(36), ForeignKey("hotel_properties.id"), index=True)
    room_id: Mapped[str] = mapped_column(String(36), ForeignKey("hotel_rooms.id"), index=True)
    status: Mapped[str] = mapped_column(String(32), default="pending")
    priority: Mapped[str] = mapped_column(String(32), default="medium")
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    assigned_staff_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("hotel_staff_members.id"), nullable=True)
    assigned_to: Mapped[str | None] = mapped_column(String(255), nullable=True)


class HotelMaintenanceTicketModel(TimestampMixin, Base):
    __tablename__ = "hotel_maintenance_tickets"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    tenant_id: Mapped[str] = mapped_column(String(36), ForeignKey("tenants.id"), index=True)
    property_id: Mapped[str] = mapped_column(String(36), ForeignKey("hotel_properties.id"), index=True)
    room_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("hotel_rooms.id"), nullable=True)
    title: Mapped[str] = mapped_column(String(255))
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(32), default="open")
    priority: Mapped[str] = mapped_column(String(32), default="medium")
    assigned_staff_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("hotel_staff_members.id"), nullable=True)
    assigned_to: Mapped[str | None] = mapped_column(String(255), nullable=True)

class PermissionsList(TimestampMixin, Base):
    __tablename__ = "permissions_list"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    permission_name: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    visible_to: Mapped[list[str]] = mapped_column(
        STRING_LIST_TYPE,
        nullable=False,
        default=lambda: [
            "tenant",
            "agency",
            "platform_owner",
            "platform_admin",
        ],
    )
    
class RolesList(TimestampMixin, Base):
    __tablename__ = "roles_list"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    role_name: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    tenant_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("tenants.id"), index=True, nullable=True)
    agency_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("agencies.id"), index=True, nullable=True)
    __table_args__ = (UniqueConstraint("role_name", "tenant_id", "agency_id"),)

class RolePermissionsList(TimestampMixin, Base):
    __tablename__ = "role_permissions_list"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    role_id: Mapped[str] = mapped_column(String(36), ForeignKey("roles_list.id"), index=True)
    permission_id: Mapped[str] = mapped_column(String(36), ForeignKey("permissions_list.id"), index=True)
    status: Mapped[str] = mapped_column(String(32), default="active")
    __table_args__ = (UniqueConstraint("role_id", "permission_id"),)

class HotelPropertyAssignmentModel(TimestampMixin, Base):
    """Restricts existing business grants to an explicitly assigned property."""
    __tablename__ = "hotel_property_assignments"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    tenant_id: Mapped[str] = mapped_column(String(36), ForeignKey("tenants.id"), index=True)
    property_id: Mapped[str] = mapped_column(String(80), index=True)
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"), index=True)
    permissions: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    updated_by: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"))
    __table_args__ = (UniqueConstraint("tenant_id", "property_id", "user_id", name="uq_hotel_property_assignment"),)


class UserRoleAssignmentModel(TimestampMixin, Base):
    __tablename__ = "user_role_assignment"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"), index=True)
    role_id: Mapped[str] = mapped_column(String(36), ForeignKey("roles_list.id"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, nullable=False)
    __table_args__ = (UniqueConstraint("user_id", "role_id"),)


class SmtpDetailsModel(TimestampMixin, Base):
    __tablename__ = "smtp_details"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    tenant_id: Mapped[str] = mapped_column(String(36), ForeignKey("tenants.id"), unique=True, index=True, nullable=False)
    host: Mapped[str] = mapped_column(String(255), nullable=False)
    port: Mapped[int] = mapped_column(Integer, default=587, nullable=False)
    username: Mapped[str | None] = mapped_column(String(255), nullable=True)
    password: Mapped[str | None] = mapped_column(String(255), nullable=True)
    from_email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    from_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    encryption: Mapped[str] = mapped_column(String(16), default="TLS", nullable=False)


class EmailConnectionModel(TimestampMixin, Base):
    """Governed tenant email connection metadata; secrets live separately."""

    __tablename__ = "email_connections"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    tenant_id: Mapped[str] = mapped_column(String(36), ForeignKey("tenants.id"), index=True, nullable=False)
    purpose: Mapped[str] = mapped_column(String(32), default="transactional", nullable=False)
    provider_key: Mapped[str] = mapped_column(String(32), default="smtp", nullable=False)
    display_name: Mapped[str] = mapped_column(String(120), nullable=False)
    state: Mapped[str] = mapped_column(String(32), default="draft", index=True, nullable=False)
    host: Mapped[str] = mapped_column(String(255), nullable=False)
    port: Mapped[int] = mapped_column(Integer, default=587, nullable=False)
    encryption: Mapped[str] = mapped_column(String(16), default="STARTTLS", nullable=False)
    username: Mapped[str | None] = mapped_column(String(255), nullable=True)
    from_email: Mapped[str] = mapped_column(String(255), nullable=False)
    from_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    credential_ref: Mapped[str | None] = mapped_column(String(160), nullable=True)
    created_by: Mapped[str] = mapped_column(String(255), nullable=False)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    activated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        UniqueConstraint("tenant_id", "purpose", "display_name", name="uq_email_connection_tenant_purpose_name"),
    )


class EmailConnectionCredentialModel(TimestampMixin, Base):
    """Encrypted credential material addressed only by an opaque reference."""

    __tablename__ = "email_connection_credentials"

    credential_ref: Mapped[str] = mapped_column(String(160), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(36), ForeignKey("tenants.id"), index=True, nullable=False)
    connection_id: Mapped[str] = mapped_column(String(36), ForeignKey("email_connections.id"), unique=True, nullable=False)
    ciphertext: Mapped[str] = mapped_column(Text, nullable=False)
    key_version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    rotated_by: Mapped[str] = mapped_column(String(255), nullable=False)


class EmailConnectionVerificationModel(TimestampMixin, Base):
    __tablename__ = "email_connection_verifications"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    tenant_id: Mapped[str] = mapped_column(String(36), ForeignKey("tenants.id"), index=True, nullable=False)
    connection_id: Mapped[str] = mapped_column(String(36), ForeignKey("email_connections.id"), index=True, nullable=False)
    check_type: Mapped[str] = mapped_column(String(32), nullable=False)
    outcome: Mapped[str] = mapped_column(String(32), nullable=False)
    evidence_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    checked_by: Mapped[str] = mapped_column(String(255), nullable=False)


class EmailDispatchModel(TimestampMixin, Base):
    """Non-sending immutable intent snapshot derived from a governed outbox event."""

    __tablename__ = "email_dispatches"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    tenant_id: Mapped[str] = mapped_column(String(36), ForeignKey("tenants.id"), index=True, nullable=False)
    source_event_id: Mapped[str] = mapped_column(String(36), ForeignKey("outbox_events.id"), index=True, nullable=False)
    event_name: Mapped[str] = mapped_column(String(120), index=True, nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(200), nullable=False)
    intent_hash: Mapped[str] = mapped_column(String(80), nullable=False)
    template_id: Mapped[str] = mapped_column(String(80), nullable=False)
    template_revision_id: Mapped[str] = mapped_column(String(80), nullable=False)
    template_checksum: Mapped[str] = mapped_column(String(80), nullable=False)
    connection_policy: Mapped[str] = mapped_column(String(64), nullable=False)
    audience_policy_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    recipient_hashes_json: Mapped[list[str]] = mapped_column(JSON, default=list)
    recipient_ciphertext: Mapped[str] = mapped_column(Text, nullable=False)
    context_ciphertext: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="staged", index=True, nullable=False)
    attempt_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    max_attempts: Mapped[int] = mapped_column(Integer, default=5, nullable=False)
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error_code: Mapped[str | None] = mapped_column(String(80), nullable=True)
    created_by: Mapped[str] = mapped_column(String(255), nullable=False)

    __table_args__ = (
        UniqueConstraint("tenant_id", "idempotency_key", name="uq_email_dispatch_tenant_idempotency"),
    )


class EmailDispatchAttemptModel(TimestampMixin, Base):
    __tablename__ = "email_dispatch_attempts"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    tenant_id: Mapped[str] = mapped_column(String(36), ForeignKey("tenants.id"), index=True, nullable=False)
    dispatch_id: Mapped[str] = mapped_column(String(36), ForeignKey("email_dispatches.id"), index=True, nullable=False)
    attempt_number: Mapped[int] = mapped_column(Integer, nullable=False)
    state: Mapped[str] = mapped_column(String(32), default="leased", nullable=False)
    lease_token_hash: Mapped[str] = mapped_column(String(80), nullable=False)
    connection_source: Mapped[str | None] = mapped_column(String(32), nullable=True)
    connection_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    provider_message_id_hash: Mapped[str | None] = mapped_column(String(80), index=True, nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(80), nullable=True)
    retryable: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        UniqueConstraint("dispatch_id", "attempt_number", name="uq_email_dispatch_attempt_number"),
    )


class EmailDeliveryReceiptModel(TimestampMixin, Base):
    __tablename__ = "email_delivery_receipts"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    tenant_id: Mapped[str] = mapped_column(String(36), ForeignKey("tenants.id"), index=True, nullable=False)
    dispatch_id: Mapped[str] = mapped_column(String(36), ForeignKey("email_dispatches.id"), index=True, nullable=False)
    attempt_id: Mapped[str] = mapped_column(String(36), ForeignKey("email_dispatch_attempts.id"), index=True, nullable=False)
    provider_key: Mapped[str] = mapped_column(String(32), nullable=False)
    provider_event_id_hash: Mapped[str] = mapped_column(String(80), nullable=False)
    receipt_type: Mapped[str] = mapped_column(String(32), nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    evidence_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)

    __table_args__ = (
        UniqueConstraint("tenant_id", "provider_key", "provider_event_id_hash", name="uq_email_receipt_provider_event"),
    )


class EmailSuppressionModel(TimestampMixin, Base):
    __tablename__ = "email_suppressions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    tenant_id: Mapped[str] = mapped_column(String(36), ForeignKey("tenants.id"), index=True, nullable=False)
    recipient_hash: Mapped[str] = mapped_column(String(80), nullable=False)
    reason_code: Mapped[str] = mapped_column(String(32), nullable=False)
    source: Mapped[str] = mapped_column(String(32), nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_by: Mapped[str] = mapped_column(String(255), nullable=False)

    __table_args__ = (
        UniqueConstraint("tenant_id", "recipient_hash", name="uq_email_suppression_recipient"),
    )


class EmailAudienceMemberModel(TimestampMixin, Base):
    __tablename__ = "email_audience_members"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    tenant_id: Mapped[str] = mapped_column(String(36), ForeignKey("tenants.id"), index=True, nullable=False)
    audience_key: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"), index=True, nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_by: Mapped[str] = mapped_column(String(255), nullable=False)

    __table_args__ = (
        UniqueConstraint("tenant_id", "audience_key", "user_id", name="uq_email_audience_member"),
    )


class EmailAutomationRuleModel(TimestampMixin, Base):
    __tablename__ = "email_automation_rules"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    tenant_id: Mapped[str] = mapped_column(String(36), ForeignKey("tenants.id"), index=True, nullable=False)
    rule_key: Mapped[str] = mapped_column(String(120), nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    event_name: Mapped[str] = mapped_column(String(120), index=True, nullable=False)
    state: Mapped[str] = mapped_column(String(32), default="draft", index=True, nullable=False)
    current_revision_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    created_by: Mapped[str] = mapped_column(String(255), nullable=False)

    __table_args__ = (
        UniqueConstraint("tenant_id", "rule_key", name="uq_email_automation_tenant_key"),
    )


class EmailAutomationRevisionModel(TimestampMixin, Base):
    __tablename__ = "email_automation_revisions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    tenant_id: Mapped[str] = mapped_column(String(36), ForeignKey("tenants.id"), index=True, nullable=False)
    rule_id: Mapped[str] = mapped_column(String(36), ForeignKey("email_automation_rules.id"), index=True, nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="draft", nullable=False)
    mode: Mapped[str] = mapped_column(String(32), default="observe_only", nullable=False)
    template_id: Mapped[str] = mapped_column(String(80), nullable=False)
    template_revision_id: Mapped[str] = mapped_column(String(80), nullable=False)
    template_checksum: Mapped[str] = mapped_column(String(80), nullable=False)
    connection_policy: Mapped[str] = mapped_column(String(64), nullable=False)
    audience_policy_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    conditions_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    checksum: Mapped[str] = mapped_column(String(80), nullable=False)
    change_summary: Mapped[str] = mapped_column(String(500), nullable=False)
    created_by: Mapped[str] = mapped_column(String(255), nullable=False)
    approved_by: Mapped[str | None] = mapped_column(String(255), nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        UniqueConstraint("rule_id", "version", name="uq_email_automation_revision_version"),
    )


class EmailAutomationObservationModel(TimestampMixin, Base):
    __tablename__ = "email_automation_observations"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    tenant_id: Mapped[str] = mapped_column(String(36), ForeignKey("tenants.id"), index=True, nullable=False)
    rule_id: Mapped[str] = mapped_column(String(36), ForeignKey("email_automation_rules.id"), index=True, nullable=False)
    revision_id: Mapped[str] = mapped_column(String(36), ForeignKey("email_automation_revisions.id"), nullable=False)
    source_event_id: Mapped[str] = mapped_column(String(36), ForeignKey("outbox_events.id"), index=True, nullable=False)
    outcome: Mapped[str] = mapped_column(String(32), nullable=False)
    reason_code: Mapped[str] = mapped_column(String(80), nullable=False)
    evidence_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)

    __table_args__ = (
        UniqueConstraint("revision_id", "source_event_id", name="uq_email_automation_observation_event"),
    )


class EmailReplayRequestModel(TimestampMixin, Base):
    __tablename__ = "email_replay_requests"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    tenant_id: Mapped[str] = mapped_column(String(36), ForeignKey("tenants.id"), index=True, nullable=False)
    original_dispatch_id: Mapped[str] = mapped_column(String(36), ForeignKey("email_dispatches.id"), index=True, nullable=False)
    replay_key: Mapped[str] = mapped_column(String(160), nullable=False)
    state: Mapped[str] = mapped_column(String(32), default="requested", index=True, nullable=False)
    reason: Mapped[str] = mapped_column(String(500), nullable=False)
    requested_by: Mapped[str] = mapped_column(String(255), nullable=False)
    approved_by: Mapped[str | None] = mapped_column(String(255), nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    new_dispatch_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("email_dispatches.id"), nullable=True)

    __table_args__ = (
        UniqueConstraint("tenant_id", "replay_key", name="uq_email_replay_tenant_key"),
    )


class InstagramConnectionModel(Base):
    """Tenant-owned provider authentication, never passwords or OTP values."""
    __tablename__ = "instagram_connections"
    __table_args__ = (UniqueConstraint("tenant_id", "username", name="uq_instagram_tenant_username"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(36), ForeignKey("tenants.id", ondelete="CASCADE"), index=True)
    username: Mapped[str] = mapped_column(String(30))
    session_data: Mapped[str | None] = mapped_column(Text, nullable=True)
    browser_data: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(32), default="reconnect_required")
    last_verified_at: Mapped[float | None] = mapped_column(nullable=True)
    challenge_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    challenge_user_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    challenge_expires_at: Mapped[float | None] = mapped_column(nullable=True)
    challenge_attempts: Mapped[int] = mapped_column(Integer, default=0)
    lease_owner: Mapped[str | None] = mapped_column(String(36), nullable=True)
    lease_expires_at: Mapped[float] = mapped_column(default=0.0)


class PlatformVerticalConfigModel(TimestampMixin, Base):
    """Dynamic platform vertical profile with JSONB features and questions."""

    __tablename__ = "platform_vertical_configs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    vertical_key: Mapped[str] = mapped_column(String(100), unique=True, index=True)
    label: Mapped[str] = mapped_column(String(255))
    tagline: Mapped[str] = mapped_column(String(255), default="")
    industry: Mapped[str] = mapped_column(String(255), default="")
    business_types: Mapped[list[str]] = mapped_column(JSON().with_variant(JSONB(), "postgresql"), default=list)
    features: Mapped[list[dict[str, Any]]] = mapped_column(JSON().with_variant(JSONB(), "postgresql"), default=list)
    questions: Mapped[list[dict[str, Any]]] = mapped_column(JSON().with_variant(JSONB(), "postgresql"), default=list)
    defaults: Mapped[dict[str, Any]] = mapped_column(JSON().with_variant(JSONB(), "postgresql"), default=dict)
    status: Mapped[str] = mapped_column(String(32), default="active", index=True)


class CatalogVerticalModel(TimestampMixin, Base):
    """Managed catalog vertical with slug, title, status, and insights."""

    __tablename__ = "catalog_verticals"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    slug: Mapped[str] = mapped_column(String(100), unique=True, index=True, nullable=False)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    tagline: Mapped[str] = mapped_column(String(255), default="", nullable=False)
    industry: Mapped[str] = mapped_column(String(255), default="", nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="active", index=True, nullable=False)
    insights: Mapped[dict[str, Any]] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql"), default=dict, nullable=False
    )


class CatalogModuleModel(TimestampMixin, Base):
    """Managed catalog module linked to a vertical slug, or null when shared."""

    __tablename__ = "catalog_modules"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    slug: Mapped[str] = mapped_column(String(120), unique=True, index=True, nullable=False)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="active", index=True, nullable=False)
    type: Mapped[str] = mapped_column(String(16), nullable=False, index=True)  # "shared" | "vertical"
    tier: Mapped[str] = mapped_column(String(32), default="essential", index=True, nullable=False)  # "essential" | "extra"
    vertical: Mapped[str | None] = mapped_column(
        String(100),
        ForeignKey("catalog_verticals.slug", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    features: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql"), default=list, nullable=False
    )
