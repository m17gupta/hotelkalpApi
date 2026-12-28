"""Governed PostgreSQL control-plane schema registry.

The shared PostgreSQL database stores platform identity, authorization,
provisioning, configuration and operational evidence. Tenant website content
and vertical runtime records belong in the tenant MongoDB unless a separately
approved relational vertical contract is activated.

This registry deliberately separates:

* tables that may be created by the application bootstrap;
* tables that require stable seed/reference rows;
* feature tables that may legitimately be empty;
* legacy vertical tables that must not be auto-created.

Existing legacy tables are never dropped by this module. They are reported for
review so removal can use a backup-backed, reversible migration.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Literal

from app.db.base import Base
from app.db import models as _models  # noqa: F401 - registers SQLAlchemy tables
from app.db import hookup_models as _hookup_models  # noqa: F401
from app.modules.appointments.infrastructure import models as _appointment_models  # noqa: F401


Lifecycle = Literal[
    "platform_required",
    "feature_required",
    "vertical_optional",
    "legacy_candidate",
]
DataClass = Literal[
    "dynamic",
    "static_seed",
    "operational_evidence",
    "configuration",
    "legacy",
]


@dataclass(frozen=True)
class TableGovernance:
    name: str
    domain: str
    lifecycle: Lifecycle
    data_class: DataClass
    owner: str
    purpose: str
    empty_state: str
    cleanup_impact: str
    auto_create: bool = True
    required_seed: bool = False

    def serialize(self) -> dict[str, object]:
        result = asdict(self)
        table = Base.metadata.tables.get(self.name)
        result["expectedColumns"] = [column.name for column in table.columns] if table is not None else []
        return result


def _table(
    name: str,
    domain: str,
    lifecycle: Lifecycle,
    data_class: DataClass,
    purpose: str,
    empty_state: str,
    cleanup_impact: str,
    *,
    owner: str = "kalp-business-api",
    auto_create: bool = True,
    required_seed: bool = False,
) -> TableGovernance:
    return TableGovernance(
        name=name,
        domain=domain,
        lifecycle=lifecycle,
        data_class=data_class,
        owner=owner,
        purpose=purpose,
        empty_state=empty_state,
        cleanup_impact=cleanup_impact,
        auto_create=auto_create,
        required_seed=required_seed,
    )


TABLE_GOVERNANCE: tuple[TableGovernance, ...] = (
    _table("ledger_module_control", "finance", "feature_required", "configuration", "Global Ledger availability; no financial inputs.", "Missing means unavailable.", "Disable retains Business data."),
    _table("ledger_installations", "finance", "feature_required", "operational_evidence", "Per-Business Ledger activation, Mongo binding and readiness.", "Missing means uninstalled.", "Retain installation identity and all Business Mongo records."),
    _table("ledger_rule_versions", "finance", "feature_required", "configuration", "Immutable global tax component rule versions and provenance.", "Bundled references remain available for review.", "Never overwrite versions used by saved workpapers."),
    _table("ledger_rule_availability", "finance", "feature_required", "configuration", "Audited availability of global tax rule versions.", "Bundled reference status applies.", "Disabling a rule does not alter historical results."),
    _table("ai_connections", "ai", "feature_required", "configuration", "Tenant/actor-bound encrypted provider connections and model verification.", "No provider is connected.", "Disconnect securely; retain usage history."),
    _table("ai_capability_defaults", "ai", "feature_required", "configuration", "Explicit personal and business capability selections.", "Require a job-level selection.", "Removing a default never reroutes existing jobs."),
    _table("ai_generation_jobs", "ai", "feature_required", "operational_evidence", "Pinned routing, idempotency, usage and existing credit reservation references.", "No generation has been requested.", "Retain uncertain outcomes and financial references; never retry by deleting."),
    _table("ai_generation_outputs", "ai", "feature_required", "operational_evidence", "Private durable outputs of bounded AI generation jobs.", "No generated outputs.", "Retain on disconnect; deletion requires separate content retention policy."),
    _table("account_preferences", "identity", "feature_required", "configuration", "Account-owned favourite businesses across devices; never grants access.", "No row means legacy device preferences have not been imported.", "Clearing resets personal favourites; business data and permissions remain unchanged."),
    _table("account_session_scopes", "identity", "feature_required", "operational_evidence", "Per-business last access for an observed staff session.", "Empty before an observed session opens a business.", "Clearing removes business-level device visibility."),
    _table("account_credential_states", "identity", "platform_required", "configuration", "Password-reset barrier for pre-rollout staff login tokens.", "Empty before the first reset.", "Never clear: deleting reset barriers can restore legacy tokens."),
    _table("account_password_changes", "identity", "platform_required", "configuration", "Mandatory password-change state after an administrator reset.", "Empty until a temporary password is issued.", "Delete only when the authenticated account holder completes their password change."),
    _table("account_sessions", "identity", "feature_required", "operational_evidence", "Credential-bound staff sessions observed from rollout onward.", "Sessions appear when an authenticated client connects.", "Retain revoked sessions until token expiry; deleting them can restore individually revoked tokens."),
    _table("instagram_connections", "marketing", "feature_required", "configuration", "Encrypted tenant Instagram sessions and pending verification attempts.", "Empty means no Instagram accounts connected.", "Deleting rows requires reconnecting Instagram accounts."),
    _table("agent_policies", "companion", "feature_required", "configuration", "Inherited platform, agency and Business Agent execution restrictions.", "Missing rows inherit the platform baseline.", "Removing policies can remove execution restrictions; retain audit evidence."),
    # Identity, tenancy and access are the irreducible control-plane core.
    _table("users", "identity", "platform_required", "dynamic", "Platform and scoped user identities.", "A brand-new system may be empty; an operating system requires a verified platform owner.", "Deleting rows removes login identities and can orphan audit and membership references."),
    _table("agencies", "tenancy", "platform_required", "dynamic", "Agency ownership boundaries.", "May be empty before the first agency is onboarded.", "Deleting rows can orphan tenants and agency-scoped access."),
    _table("tenants", "tenancy", "platform_required", "dynamic", "Canonical business/tenant registry and runtime database binding.", "May be empty before the first business is onboarded.", "Deleting rows breaks every tenant-scoped relationship and runtime database lookup."),
    _table("business_lifecycle", "tenancy", "feature_required", "configuration", "Reversible business suspension and concurrency revision.", "Missing business rows mean active; existing disabled rows must be retained.", "Clearing can reactivate suspended businesses."),
    _table("business_allocations", "tenancy", "feature_required", "configuration", "Revisioned business vertical, module, feature and quota allocation; independent of user permissions.", "Missing rows preserve the legacy tenant vertical and feature projection.", "Removing a row restores legacy compatibility and loses allocation audit context."),
    _table("commercial_plans", "commercial", "platform_required", "configuration", "Versioned platform plans, entitlements, quotas, prices, and included credit grants.", "May be empty before commercial launch; execution must then fail closed for paid capabilities.", "Clearing removes the plan catalogue and makes account entitlements unresolved."),
    _table("commercial_accounts", "commercial", "feature_required", "configuration", "Agency and Business commercial ownership, plan assignment, and negotiated overrides.", "Empty means no Agency or Business has a commercial contract.", "Clearing disconnects subscriptions, service profiles, and wallets from their owners."),
    _table("commercial_service_profiles", "commercial", "feature_required", "configuration", "Hosting, maintenance, and support commitments with included allowances and overage rates.", "Empty means no managed service is contracted.", "Clearing removes service commitments but does not deprovision infrastructure."),
    _table("commercial_invoices", "commercial", "feature_required", "operational_evidence", "Issued platform invoices with recipient, delivery policy, line items, tax, payment evidence, and immutable billing snapshots.", "Empty means no commercial invoices have been issued.", "Never clear after issuance; retain for financial audit and customer download."),
    _table("credit_wallets", "commercial", "feature_required", "configuration", "Cached available and reserved Kalp credit balances for one commercial account.", "Empty means the account cannot execute credit-metered capabilities.", "Never clear independently of the ledger; doing so destroys the enforceable balance projection."),
    _table("credit_reservations", "commercial", "feature_required", "operational_evidence", "Two-phase approved credit ceilings for pending or completed executions.", "Empty means no usage is currently reserved or retained.", "Clearing active reservations can cause duplicate spend or incorrect refunds."),
    _table("credit_ledger_entries", "commercial", "platform_required", "operational_evidence", "Append-only grants, reservations, settlements, releases, refunds, and adjustments.", "Empty is valid only before the first credit grant.", "Never clear in an operating system; this is the financial-usage audit trail."),
    _table("permissions_list", "access", "platform_required", "static_seed", "Canonical capability names.", "Must contain the code-owned permission catalogue before users can be authorized.", "Clearing disables capability evaluation.", required_seed=True),
    _table("roles_list", "access", "platform_required", "static_seed", "Canonical role definitions.", "Must contain platform and tenant role seeds.", "Clearing removes role resolution for all users.", required_seed=True),
    _table("role_permissions_list", "access", "platform_required", "static_seed", "Role-to-capability assignments.", "Must be populated after roles and permissions.", "Clearing leaves roles present but grants no governed capabilities.", required_seed=True),
    _table("user_role_assignment", "access", "platform_required", "dynamic", "Legacy-compatible direct user role assignment.", "May be empty when scope memberships are the only authority.", "Clearing can remove access for accounts still using direct assignments."),
    _table("scope_invitations", "access", "platform_required", "dynamic", "Auditable invitations into agency or tenant scopes.", "May be empty when no invitations are pending or retained.", "Clearing removes invitation and onboarding evidence."),
    _table("scope_memberships", "access", "platform_required", "dynamic", "Active user membership in governed scopes.", "May be empty only before scoped onboarding.", "Clearing removes agency/business access."),
    _table("agency_business_access", "access", "feature_required", "configuration", "Explicit shared-business roles for agencies; primary ownership is unchanged.", "Empty means no shared agency grants.", "Clearing revokes shared grants only."),
    _table("hotel_property_assignments", "access", "feature_required", "configuration", "Narrow existing business permissions to explicit Hotel property assignments.", "No assignment grants no scoped property access to staff.", "Revoking assignments removes property access; retain audit history."),
    _table("business_otp_recipients", "identity", "feature_required", "configuration", "Tenant-scoped recipients for Business Workspace OTP delivery.", "Existing tenant administrators are registered on first use when no recipients exist.", "Clearing disables OTP delivery until a recipient is configured."),
    _table("business_otp_challenges", "identity", "feature_required", "operational_evidence", "Hashed, expiring, single-use Business Workspace OTP challenges.", "Normally contains only recent authentication attempts.", "Clearing invalidates outstanding OTP challenges."),
    _table("scope_membership_roles", "access", "platform_required", "dynamic", "Role assignment within a scope membership.", "May be empty only when no scoped memberships exist.", "Clearing leaves memberships without usable roles."),
    # Onboarding and business lifecycle.
    _table("onboarding_drafts", "onboarding", "feature_required", "dynamic", "Resumable non-secret onboarding drafts.", "Empty means no saved onboarding work.", "Safe to clear only after confirming no operator needs to resume a draft."),
    _table("provisioning_workflows", "onboarding", "platform_required", "operational_evidence", "Idempotent provisioning state, evidence and tenant linkage.", "Empty before the first canonical onboarding.", "Clearing removes retry, audit and compensation state."),
    _table("telemetry_outbox", "telemetry", "feature_required", "operational_evidence", "Provider-neutral, privacy-bounded delivery queue; never an authorization, audit, entitlement, tenant, or operational authority.", "Empty means no approved telemetry is awaiting or recording delivery.", "Clearing loses analytics delivery and deduplication evidence only; business state is unchanged."),
    _table("telemetry_budgets", "telemetry", "feature_required", "operational_evidence", "Transactional daily/monthly telemetry volume counters.", "Empty before the first permitted telemetry event.", "Clearing resets analytics cost caps and requires operator approval."),
    _table("tenant_website_deployments", "websites", "feature_required", "operational_evidence", "Repository and deployment registry for tenant websites.", "Empty for businesses without a managed website.", "Clearing detaches deployment/repository evidence; it does not delete external resources."),
    _table("tenant_website_domains", "websites", "feature_required", "dynamic", "Requested and verified public domains.", "Empty for businesses without a public domain.", "Clearing removes domain verification and routing state."),
    _table("tenant_websites", "websites", "feature_required", "configuration", "Durable site configuration and resource allocation.", "Empty for businesses without a managed website.", "Clearing detaches site mappings and allocated ports."),
    _table("tenant_website_deployments_history", "websites", "feature_required", "operational_evidence", "Immutable deployment and build run history.", "Empty when no deployments have run.", "Safe to clear, only removes build logs history."),
    _table("tenant_website_domains_history", "websites", "feature_required", "dynamic", "Requested and verified public domains mapping history.", "Empty when no public domain mappings exist.", "Safe to clear, only removes history references."),
    _table("adaptation_projects", "adaptation", "feature_required", "configuration", "Read-only Existing Business Adaptation intake, stage and policy state.", "Empty means no existing business has entered the governed Adaptation workflow.", "Clearing removes project scope, consent and progress state."),
    _table("local_project_registrations", "adaptation", "feature_required", "configuration", "Logical, path-free local runner bindings controlled by Business API.", "Empty means no local project is registered.", "Revoking disables execution; clearing loses binding and audit context."),
    _table("adaptation_artifacts", "adaptation", "feature_required", "operational_evidence", "Immutable candidate evidence references reported by governed Adaptation workers.", "Empty before the first successful calibration.", "Clearing removes analyzer provenance and evidence links."),
    _table("adaptation_capability_gaps", "adaptation", "feature_required", "operational_evidence", "Owned blockers and their evidence-backed resolution state.", "Empty means no Adaptation capability gap is recorded.", "Clearing removes debugging ownership and resolution evidence."),
    _table("adaptation_tasks", "adaptation", "feature_required", "operational_evidence", "Business-bound developer work and activity derived from immutable Adapt findings.", "Empty before Adapt reports an actionable finding.", "Clearing removes assignment, progress and completion-reconciliation history."),
    _table("tenant_developer_documentation", "developer_kits", "feature_required", "operational_evidence", "Versioned tenant-specific Developer Documentation generated from sanitized Business Core and Kalp Adapt evidence.", "Empty means the Business has not generated tenant-specific developer documentation yet.", "Clearing removes documentation history but not tenant runtime data; latest downloads become unavailable until regeneration."),
    _table("cms_page_revisions", "publishing", "feature_required", "configuration", "Immutable tenant-scoped full Page snapshots, lifecycle and provenance.", "Empty until an existing Page is adopted or a Page is saved.", "Never clear: removal destroys business-facing Page history and restore evidence."),
    _table("cms_page_revision_operations", "publishing", "feature_required", "operational_evidence", "Idempotency and reconciliation records for Page lifecycle operations.", "Empty until a governed Page transition is requested.", "Retain with Page audit history."),
    _table("cms_audit_events", "publishing", "feature_required", "operational_evidence", "Bounded tenant-local non-snapshot CMS activity; full Page content is prohibited.", "Empty until version adoption, archival, or propagation activity occurs.", "TTL applies only when a temporary event has expiresAt; audit-class events have no expiry."),
    _table("canvas_drafts", "adaptation", "feature_required", "configuration", "Tenant-scoped canonical Canvas drafts and datasets.", "Empty before a user saves a Canvas flow.", "Clearing removes authored pipeline revisions."),
    _table("canvas_runs", "adaptation", "feature_required", "operational_evidence", "Immutable Canvas sandbox run traces for comparison.", "Empty before a saved Canvas draft is tested.", "Clearing removes run comparison history."),
    # Configuration and Admin experience.
    _table("platform_configuration", "configuration", "platform_required", "configuration", "Encrypted staged platform configuration references.", "May be empty only when every value is supplied by the deployment environment.", "Clearing removes staged configuration and activation history."),
    _table("vertical_definitions", "vertical_registry", "platform_required", "configuration", "Current pointers for versioned platform Vertical Definitions.", "May be empty before the first dynamic definition is authored; code-owned compatibility registries remain visible but are not dynamic authority.", "Clearing removes dynamic vertical identity and approved-version pointers.", required_seed=False),
    _table("vertical_definition_identities", "vertical_registry", "platform_required", "configuration", "Durable globally unique canonical keys and aliases for Vertical Definitions.", "May be empty before the first dynamic definition is authored.", "Clearing can allow a retired identity to be reassigned and break tenant references."),
    _table("vertical_definition_revisions", "vertical_registry", "platform_required", "configuration", "Immutable Vertical Definition, Business Core Adapt context, readiness and validated Evidence bindings.", "May be empty before the first dynamic definition is authored.", "Clearing removes vertical lineage, promotion evidence and rollback context."),
    _table("admin_experience_profiles", "admin_experience", "feature_required", "configuration", "Versioned Admin shell, capability and navigation profiles.", "Empty falls back to the code-owned Admin shell.", "Clearing removes published white-label/admin profile versions."),
    _table("tenant_admin_experience_assignments", "admin_experience", "feature_required", "configuration", "Tenant assignment to a validated Admin experience profile.", "Empty means tenants use the platform default.", "Clearing reverts tenants to the default Admin experience."),
    # Knowledge, releases and operations.
    _table("knowledge_spaces", "knowledge", "feature_required", "configuration", "Governed knowledge-space registry.", "Empty disables repository/document knowledge grouping.", "Clearing disconnects knowledge sources and documents."),
    _table("knowledge_sources", "knowledge", "feature_required", "configuration", "Registered filesystem/repository/document sources.", "Empty means no sources are synchronized.", "Clearing removes source registrations, not the external documents."),
    _table("knowledge_documents", "knowledge", "feature_required", "dynamic", "Knowledge document metadata and indexing authority.", "Empty means no documents are indexed.", "Clearing removes searchable document metadata."),
    _table("knowledge_work_items", "knowledge", "feature_required", "operational_evidence", "Knowledge remediation and review work.", "Empty means no open knowledge work.", "Clearing removes review history and outstanding work."),
    _table("website_releases", "release", "feature_required", "operational_evidence", "Immutable website release evidence.", "Empty means no governed website release exists.", "Clearing removes release and rollback evidence."),
    _table("website_installations", "release", "feature_required", "operational_evidence", "Installed website release state.", "Empty means no installation is registered.", "Clearing removes current installation tracking."),
    _table("website_upgrade_runs", "release", "feature_required", "operational_evidence", "Website upgrade execution and rollback evidence.", "Empty means no upgrades have run.", "Clearing removes upgrade history."),
    _table("operational_resources", "operations", "feature_required", "operational_evidence", "Sanitized resource inventory observed by Operations.", "Empty means no resources have reported evidence.", "Clearing removes the last known operational inventory."),
    _table("health_observations", "operations", "feature_required", "operational_evidence", "Time-bounded service and resource health observations.", "Empty means health is unknown, not healthy.", "Clearing removes historical health evidence."),
    _table("operational_incidents", "operations", "feature_required", "operational_evidence", "Governed incident lifecycle.", "Empty means no incident is recorded.", "Clearing removes incident and remediation history."),
    _table("operational_jobs", "operations", "feature_required", "operational_evidence", "Governed jobs including repository bootstrap and synchronization.", "Empty means no job history exists.", "Clearing removes idempotency, approval and execution evidence."),
    _table("audit_events", "audit", "platform_required", "operational_evidence", "Append-only security and business audit trail.", "Empty is acceptable only on a new system before its first governed action.", "Do not clear in an operating environment; this removes accountability evidence."),
    _table("outbox_events", "integration", "platform_required", "operational_evidence", "Reliable domain-event delivery queue.", "Empty means there are no pending or retained events.", "Clearing pending rows can permanently lose downstream synchronization."),
    _table("email_connections", "email", "feature_required", "configuration", "Tenant-scoped governed SMTP connection metadata and lifecycle.", "Empty means the Business has no governed email connection and may use only an explicitly allowed platform fallback.", "Clearing disables Business-owned email delivery and removes activation state."),
    _table("email_connection_credentials", "email", "feature_required", "configuration", "Encrypted SMTP credential material addressed through opaque references.", "Empty is valid for unauthenticated SMTP or before credential staging.", "Clearing authenticated credentials blocks delivery; rows must never be exported without encryption controls."),
    _table("email_connection_verifications", "email", "feature_required", "operational_evidence", "Append-only configuration and sender-domain verification evidence.", "Empty means the connection is unverified and cannot be activated.", "Clearing removes activation evidence and should force reverification."),
    _table("email_dispatches", "email", "feature_required", "operational_evidence", "Encrypted, idempotent email intent snapshots derived from tenant-scoped outbox events.", "Empty before an approved email automation stages its first intent.", "Clearing removes deduplication and delivery lineage and can cause duplicate email."),
    _table("email_dispatch_attempts", "email", "feature_required", "operational_evidence", "Append-only bounded worker attempt and lease evidence.", "Empty until a dispatch is queued for a worker.", "Clearing attempt evidence can cause duplicate execution or unsafe replay."),
    _table("email_delivery_receipts", "email", "feature_required", "operational_evidence", "Deduplicated provider-neutral delivery, bounce and complaint evidence.", "Empty before a provider reports an accepted message outcome.", "Clearing receipts removes deliverability and suppression evidence."),
    _table("email_suppressions", "email", "feature_required", "configuration", "Tenant-scoped hashed recipient suppression controls.", "Empty means no Business suppression is recorded; platform/global policy remains separate.", "Clearing may re-enable delivery to bounced, complained or manually blocked recipients."),
    _table("email_audience_members", "email", "feature_required", "configuration", "Business-user membership in governed internal email audience groups; addresses remain authoritative on users.", "Empty means no configurable internal group recipients and group-based rules must fail closed.", "Clearing disables group delivery and removes intended-recipient governance."),
    _table("email_automation_rules", "email", "feature_required", "configuration", "Stable tenant-scoped identities for governed event-to-email rules.", "Empty means no configurable automation exists beyond code-owned compatibility handlers.", "Clearing disables rule evaluation and removes stable rule identity."),
    _table("email_automation_revisions", "email", "feature_required", "configuration", "Immutable approved template, audience, condition and connection-policy revisions.", "Empty until a rule revision is authored.", "Clearing removes rule lineage and makes observations uninterpretable."),
    _table("email_automation_observations", "email", "feature_required", "operational_evidence", "Deduplicated observe-only rule matching evidence against outbox events.", "Empty before an approved observe-only rule sees an event.", "Clearing removes rollout evidence; it must never create or send a dispatch."),
    _table("email_replay_requests", "email", "feature_required", "operational_evidence", "Dual-control requests that create a new staged dispatch without mutating historical attempts.", "Empty until a failed or rejected dispatch needs governed replay.", "Clearing removes approval separation and replay lineage."),
    # Import and Sync Engine.
    _table("import_sources", "sync", "feature_required", "configuration", "Approved import source definitions.", "Empty when no external data source is connected.", "Clearing disconnects import configuration."),
    _table("import_jobs", "sync", "feature_required", "operational_evidence", "Import execution reports.", "Empty before the first import.", "Clearing removes import evidence and troubleshooting history."),
    _table("sync_connections", "sync", "feature_required", "configuration", "Versioned connector configuration and credential references.", "Empty means Sync Engine is not configured.", "Clearing disconnects all managed synchronization."),
    _table("sync_runs", "sync", "feature_required", "operational_evidence", "Idempotent synchronization runs.", "Empty before the first sync.", "Clearing removes run state and may make retries unsafe."),
    _table("sync_run_attempts", "sync", "feature_required", "operational_evidence", "Worker lease and attempt evidence.", "Empty before workers claim a run.", "Clearing active attempts can cause duplicate execution."),
    _table("sync_checkpoints", "sync", "feature_required", "operational_evidence", "Per-domain incremental synchronization cursors.", "Empty means the next run must perform a full or initial sync.", "Clearing forces re-synchronization and can duplicate work."),
    # Governed AI/KCP action evidence.
    _table("ai_action_executions", "ai", "feature_required", "operational_evidence", "Idempotency and result ledger for governed AI actions.", "Empty before the first approved AI action.", "Clearing can allow duplicate actions and removes accountability."),
    _table("kcp_api_executions", "kcp", "feature_required", "operational_evidence", "KCP API idempotency and audit correlation.", "Empty before the first KCP action.", "Clearing can allow duplicate KCP operations."),
    # These models are currently disconnected from active relational services.
    _table("customers", "commerce_legacy", "legacy_candidate", "legacy", "Unused relational customer model; current commerce runtime is tenant MongoDB.", "No active service reads this table.", "Review/export any historical rows, then remove through a reversible migration.", auto_create=False),
    _table("smtp_details", "configuration_legacy", "legacy_candidate", "legacy", "Legacy per-tenant SMTP record containing a raw password field.", "Current platform configuration should hold governed credential references instead.", "Migrate to encrypted platform configuration or vault references before removal.", auto_create=False),
)


for _name in (
    "travel_packages",
    "travel_itinerary_days",
    "travel_departures",
    "travel_leads",
):
    TABLE_GOVERNANCE += (
        _table(
            _name,
            "travel_legacy",
            "legacy_candidate",
            "legacy",
            "Unused shared relational Travel model; no active repository/service references it.",
            "Travel runtime currently has no active relational authority in Business Core.",
            "Export and verify any historical data before a reversible removal migration.",
            auto_create=False,
        ),
    )


for _name in (
    "hotel_properties",
    "hotel_room_types",
    "hotel_rooms",
    "hotel_meal_plans",
    "hotel_guest_profiles",
    "hotel_rate_plans",
    "hotel_availability_rules",
    "hotel_reservations",
    "hotel_stays",
    "hotel_room_moves",
    "hotel_guest_documents",
    "hotel_folios",
    "hotel_folio_charges",
    "hotel_payments",
    "hotel_refunds",
    "hotel_staff_members",
    "hotel_shifts",
    "hotel_night_audits",
    "hotel_housekeeping_tasks",
    "hotel_maintenance_tickets",
):
    TABLE_GOVERNANCE += (
        _table(
            _name,
            "hotel_legacy",
            "legacy_candidate",
            "legacy",
            "Unused shared relational Hotel model; active Hotel APIs use tenant runtime collections.",
            "No active SQLAlchemy service/repository references this table.",
            "Export and verify any historical data before a reversible removal migration.",
            auto_create=False,
        ),
    )


for _name in ('hookups', 'hookup_revisions', 'hookup_slugs', 'hookup_commands', 'hookup_events'):
    TABLE_GOVERNANCE += (_table(_name, 'publishing', 'feature_required', 'configuration' if _name != 'hookup_events' else 'operational_evidence',
        'Business-owned Hookup publication configuration, namespace, audit or minimized visitor events.',
        'No Hookup has been saved/published or no visitor events were recorded.',
        'Preserve slug/QR ownership and command history; events have a 90-day retention job.', auto_create=False),)

for _name in ('appointment_settings', 'appointments', 'appointment_commands'):
    TABLE_GOVERNANCE += (_table(_name, 'appointments', 'feature_required', 'configuration' if _name == 'appointment_settings' else 'dynamic',
        'Business-scoped scheduling configuration, atomic reservations and durable command audit.',
        'Appointments is unconfigured or no bookings exist.',
        'Retain scoped booking and command history; disable the module before rollback. Do not drop customer records.', auto_create=False),)

from app.modules.interface_catalog.infrastructure import models as _interface_catalog_models  # noqa: F401
for _name in ('interface_catalogs', 'interface_catalog_revisions'):
    TABLE_GOVERNANCE += (_table(_name, 'interface_catalog', 'feature_required', 'configuration' if _name == 'interface_catalogs' else 'operational_evidence',
        'Platform-scoped shared UI translations and atomic revision/command audit. No customer content.',
        'No platform translation draft has been saved for this catalog version.',
        'Retain published snapshots and revision history with control-plane backups. Roll back the consumer without dropping records.', auto_create=False),)

TABLE_GOVERNANCE_BY_NAME = {item.name: item for item in TABLE_GOVERNANCE}


def auto_create_tables() -> list:
    """Return only tables approved for automatic non-production bootstrap."""

    return [
        Base.metadata.tables[item.name]
        for item in TABLE_GOVERNANCE
        if item.auto_create and item.name in Base.metadata.tables
    ]


def registry_payload() -> list[dict[str, object]]:
    return [item.serialize() for item in TABLE_GOVERNANCE]

from app.db import event_models as _event_models  # noqa: F401
for _name in ('business_event_preferences', 'business_events', 'business_event_sessions', 'business_event_sections', 'business_event_passes'):
    TABLE_GOVERNANCE += (_table(_name, 'events', 'feature_required', 'dynamic',
        'Business-owned event setup, schedule, sections and pass definitions.',
        'The business has not configured events.',
        'Preserve event records when disabling Events.', auto_create=False),)
