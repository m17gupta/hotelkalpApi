from collections.abc import Iterable
from typing import Callable

import hmac
from fastapi import Depends, HTTPException, Request, status

from app.core.security import SessionContext, get_current_session




PERMISSION_REGISTRY: dict[str, str] = {
    "appointments.read": "Read appointments in an allocated business workspace.",
    "appointments.manage": "Create and transition appointments in the authorized business.",
    "appointments.settings.manage": "Configure appointment services, intake, hours and email preferences.",
    "discounts.read": "Read allocated business coupon policies.",
    "discounts.manage": "Manage business coupon policies without rewriting past orders.",
    "discounts.manual.apply": "Apply an audited manual discount to an authorized new order.",
    "restaurant.read": "Read an allocated Restaurant menu, orders and tables.",
    "restaurant.billing.read": "Read Restaurant order billing and invoice documents.",
    "restaurant.billing.manage": "Record confirmed Restaurant receipts and issue invoices.",
    "restaurant.orders.manage": "Create and transition Restaurant orders and table status.",
    "restaurant.setup.manage": "Business administrators manage Restaurant menu and seating setup.",
    "ai.connections.read": "Inspect AI connections explicitly authorized to the current actor.",
    "ai.connections.manage": "Manage own AI credentials and explicit business sharing.",
    "ai.defaults.manage": "Manage business AI capability defaults; never exposes personal credentials.",
    "ai.jobs.generate": "Create and execute governed AI generation jobs in the current business.",
    "ai.usage.read": "Read own AI job usage and preserved outputs.",
    "growth.posts.read": "Read this Business's Growth overview, content and publishing calendar.",
    "growth.posts.manage": "Create and edit this Business's social post drafts.",
    "growth.posts.publish": "Publish or schedule reviewed social posts for this Business.",
    "growth.connections.manage": "Connect and verify this Business's social publishing accounts.",
    "growth.keywords.manage": "Manage this Business's keyword and off-page activity plans.",
    "finance.workspace.access": "Access configured Kalp Ledger workspaces; explicit financial profile grants remain required.",
    "finance.import.manage": "Import supported statements and supporting evidence in the assigned Ledger scope.",
    "finance.review.manage": "Review Ledger categories, evidence, tags and proposals in the assigned scope.",
    "finance.export.read": "Download Ledger source documents and accountant exports in the assigned scope.",
    "finance.accounts.manage": "Create/edit bank accounts, access private account details and manage patterns within the assigned Ledger scope.",
    "finance.setup.manage": "Initialize/configure the assigned Business financial profile, country and tax registrations; inspect Ledger diagnostics.",
    "finance.module.manage": "Inspect Ledger installation and service readiness without granting private financial access.",
    "finance.register.read": "Read the tenant-scoped Finance register and connected source projections.",
    "finance.register.manage": "Create tenant-scoped manual Finance records and manage source connections.",
    "companion.policy.manage": "Manage inherited Agent restrictions within an authorized scope.",
    "developer_kits.read": "List and download governed Developer Kit releases for an authorized Business.",
    "platform.agencies.manage": "Create and inspect agencies in the control plane.",
    "platform.tenants.lifecycle.manage": "Disable or reactivate an authorized business.",
    "platform.tenants.manage": "Create and inspect tenants in the control plane.",
    "platform.tenants.deletion.read": "Assess deletion impact for an authorized Business.",
    "platform.tenants.deletion.request": "Request governed Business deletion after impact confirmation.",
    "platform.onboarding.manage": "Create, resume, validate, and govern onboarding drafts.",
    "platform.verticals.read": "Read versioned platform Vertical Definitions and Adapt readiness.",
    "platform.verticals.manage": "Create, revise, and promote governed platform Vertical Definitions.",
    "platform.registry.read": "Read registry snapshots and feature entitlements.",
    "platform.database.inspect": "Inspect allowlisted, redacted control-plane tables.",
    "data.business_database.inspect": "Inspect allowlisted, redacted Business document collections.",
    "platform.audit.read": "Read audit trails for the current tenant scope.",
    "platform.outbox.read": "Read outbox events for the current tenant scope.",
    "users.read": "Read Business users and scoped role assignments.",
    "auth.business_otp.read": "Read Business Workspace OTP recipient configuration.",
    "auth.business_otp.manage": "Manage Business Workspace OTP recipients.",
    "settings.read": "Read Business configuration visible to the current scope.",
    "email.connections.read": "Read redacted Business email connection and verification state.",
    "email.connections.manage": "Create and update Business email connection metadata and credentials.",
    "email.connections.verify": "Record governed SMTP and sender verification evidence.",
    "email.connections.activate": "Activate or suspend a verified Business email connection.",
    "email.dispatches.read": "Read redacted Business email dispatch and delivery state.",
    "email.audiences.read": "Read governed Business email audience membership.",
    "email.audiences.manage": "Assign Business users to governed email audience groups.",
    "email.suppressions.read": "Read redacted Business email suppression state.",
    "email.suppressions.manage": "Add or deactivate governed Business email suppressions.",
    "email.automations.read": "Read Business email automation rules and observe-only evidence.",
    "email.automations.manage": "Create immutable Business email automation rule revisions.",
    "email.automations.approve": "Approve an email automation revision for observe-only evaluation.",
    "email.automations.activate": "Promote an approved email automation revision to allowlisted canary staging.",
    "email.replay.read": "Read governed Business email replay request evidence.",
    "email.replay.request": "Request replay of a failed or provider-rejected Business email dispatch.",
    "email.replay.approve": "Approve or reject another user's Business email replay request.",
    "system.cache.flush": "Flush Redis cache for the current runtime.",
    "knowledge.read": "Read knowledge visible to the authenticated platform, agency, or business scope.",
    "knowledge.manage": "Create, review, supersede, and archive governed knowledge.",
    "knowledge.sources.manage": "Register and synchronize governed knowledge sources.",
    "website.upgrades.read": "Read managed website compatibility, drift, and upgrade state.",
    "website.upgrades.manage": "Plan, approve, execute, reconcile, and roll back managed website upgrades.",
    "ops.overview.read": "Read the authorized Operations Center overview.",
    "ops.ecosystem.read": "Read the versioned, redacted platform ecosystem registry projection.",
    "ops.health.read": "Read operational resources and fresh health observations.",
    "ops.fleet.read": "Read authorized tenant and business fleet operational status.",
    "ops.jobs.read": "Read governed operational job history.",
    "ops.jobs.execute": "Claim and report governed operational jobs from an authorized Kalp Operations worker.",
    "ops.release.approve": "Approve high-risk website release jobs after reviewing scope and rollback readiness.",
    "ops.canvas.approve": "Resume a paused Canvas run after reviewing its tenant scope, draft revision, and advisory-only execution boundary.",
    "ops.incidents.read": "Read operational incidents and redacted evidence references.",
    "ops.releases.read": "Read release, installation, deployment, and drift status.",
    "ops.health.report": "Report sanitized health observations from an authorized KalpOps collector.",
    "ops.services.manage": "Register and update allowlisted operational service targets.",
    "ops.services.restart": "Request governed service restart jobs.",
    "ops.services.approve": "Approve governed service restart jobs requested by another operator.",
    "kcp.registry.read": "Read immutable KCP definitions, release sets, bindings, and runtime manifests.",
    "kcp.registry.manage": "Create immutable platform or vertical KCP registry records.",
    "kcp.records.read": "Read tenant-scoped KCP tokens, presets, revisions, and inactive releases.",
    "kcp.records.manage": "Create tenant-scoped immutable KCP records and inactive release candidates.",
    "kcp.runtime_availability.report": "Record append-only KCP runtime availability evidence.",
    "templates.read": "Search and inspect templates visible to the current platform or tenant scope.",
    "templates.manage": "Create governed template metadata and immutable revisions in the current authority scope.",
    "templates.use": "Record a tenant-scoped use intent for an approved template revision.",
    "imports.sources.manage": "Register import sources for the current tenant.",
    "imports.sources.read": "Inspect import sources for the current tenant.",
    "imports.jobs.manage": "Create import jobs for the current tenant.",
    "imports.jobs.read": "Inspect import jobs and reports.",
    "sync.connections.read": "Read synchronization connections and readiness for the authorized scope.",
    "sync.connections.manage": "Configure synchronization connections and mappings for the authorized scope.",
    "sync.runs.read": "Read synchronization run history and evidence for the authorized scope.",
    "sync.runs.execute": "Request tenant-scoped dry runs and governed synchronization runs.",
    "sync.fleet.read": "Read sanitized synchronization fleet evidence for the authorized platform or agency scope.",
    "adaptations.projects.read": "Read Existing Business Adaptation projects in the authorized scope.",
    "adaptations.projects.manage": "Create and update Existing Business Adaptation projects.",
    "adaptations.calibrations.execute": "Request read-only compatibility calibration for an adaptation project.",
    "adaptations.local_projects.manage": "Register, refresh, and revoke governed logical local-project bindings.",
    "companion.projects.read": "Read Kalp Companion projects in the authorized Business.",
    "companion.projects.manage": "Create and update Kalp Companion projects in the authorized Business.",
    "companion.threads.read": "Read project-bound Kalp Companion threads and timelines.",
    "companion.threads.manage": "Create Kalp Companion threads and add user turns.",
    "companion.previews.generate": "Generate non-publishing structured Companion preview proposals.",
    "companion.artifacts.approve": "Approve a checksum-bound Companion preview artifact for reuse.",
    "companion.assets.manage": "Save approved Companion artifacts as draft reusable design assets.",
    "commerce.catalog.read": "Read commerce catalog and order summary.",
    "commerce.catalog.manage": "Create and update categories, products, and variants.",
    "commerce.inventory.read": "Read commerce warehouses, stock levels, and stock ledger state.",
    "commerce.inventory.manage": "Create warehouses and adjust stock levels.",
    "commerce.pricing.read": "Read commerce pricing masters, tax profiles, and coupons.",
    "commerce.pricing.manage": "Create and update commerce pricing masters, tax profiles, and coupons.",
    "commerce.finance.read": "Read commerce payments, refunds, invoices, and finance state.",
    "commerce.finance.manage": "Create and transition commerce payments, refunds, and invoices.",
    "commerce.orders.read": "Read commerce orders and operational order state.",
    "commerce.orders.manage": "Create and transition commerce orders.",
    "commerce.customers.read": "Read customer profiles for the selected commerce tenant.",
    "commerce.customers.manage": "Create, update, and remove customers for the selected commerce tenant.",
    "commerce.fulfillment.read": "Read commerce fulfillment and shipment operations.",
    "commerce.fulfillment.manage": "Create and transition commerce fulfillments and shipments.",
    "commerce.evidence.read": "Read correlated tenant-scoped Commerce lifecycle evidence.",
    "commerce.compatibility.read": "Run read-only tenant-scoped Commerce compatibility diagnostics.",
    "commerce.reconciliation.request": "Request governed Operations review of an exact tenant-scoped Commerce reconciliation plan.",
    "commerce.settings.manage": "Manage tenant storefront capability activation and release intent.",
    "business.events.read": "Read business events.",
    "business.crm.read": "Read tenant-scoped Business CRM contacts and pipeline state.",
    "business.events.manage": "Manage business events.",
    "business.crm.manage": "Create and update tenant-scoped Business CRM contacts.",
    "business.crm.import": "Bulk import tenant-scoped CRM contacts when the business plan includes it.",
    "travel.packages.read": "Read travel packages and departures.",
    "travel.packages.manage": "Create and update travel packages and departures.",
    "travel.leads.read": "Read travel lead and quote pipeline state.",
    "travel.leads.manage": "Create and update travel leads and qualification state.",
    "travel.customers.read": "Read tenant-scoped Travel customers.",
    "travel.customers.manage": "Manage tenant-scoped Travel customers.",
    "travel.bookings.read": "Read tenant-scoped Travel bookings.",
    "travel.bookings.manage": "Manage tenant-scoped Travel bookings.",
    "travel.finance.read": "Read tenant-scoped Travel finance.",
    "travel.finance.manage": "Manage tenant-scoped Travel finance.",
    "real_estate.resources.read": "Read tenant-scoped developers and properties.",
    "real_estate.resources.manage": "Manage tenant-scoped developers and properties.",
    "real_estate.crm.read": "Read Real Estate enquiries and lead pipeline.",
    "real_estate.crm.manage": "Manage Real Estate enquiries and lead pipeline.",
    "real_estate.visits.read": "Read Real Estate site visits.",
    "real_estate.visits.manage": "Schedule and update Real Estate site visits.",
    "real_estate.analytics.read": "Read Real Estate operational summaries.",
    "rental.fleet.read": "Read tenant-scoped Rental vehicles and categories.",
    "rental.fleet.manage": "Create and update tenant-scoped Rental vehicles.",
    "rental.availability.read": "Read Rental availability, rates and policies.",
    "rental.availability.manage": "Manage Rental availability, rates and policies.",
    "rental.bookings.read": "Read tenant-scoped Rental quotes and bookings.",
    "rental.bookings.manage": "Create and transition tenant-scoped Rental bookings.",
    "rental.operations.read": "Read Rental handover, return and inspection evidence.",
    "rental.operations.manage": "Record Rental handover, return and inspection evidence.",
    "rental.finance.read": "Read Rental deposits, assessed charges and settlement state.",
    "rental.finance.manage": "Manage Rental deposits, assessed charges and settlements.",
    "rental.analytics.read": "Read tenant-scoped Rental operational summaries.",
    "laundry.catalog.read": "Read Laundry service items and rates.",
    "laundry.catalog.manage": "Manage Laundry service items and rates.",
    "laundry.orders.read": "Read Laundry orders and receipts.",
    "laundry.orders.manage": "Create and transition Laundry orders.",
    "laundry.processing.read": "Read Laundry batches and quality checks.",
    "laundry.processing.manage": "Manage Laundry batches, quality checks and rewash.",
    "laundry.delivery.read": "Read Laundry pickup and delivery jobs.",
    "laundry.delivery.manage": "Manage Laundry pickup and delivery jobs.",
    "laundry.contracts.read": "Read Laundry bulk contracts and monthly bills.",
    "laundry.contracts.manage": "Manage Laundry bulk contracts and monthly bills.",
    "laundry.settings.manage": "Configure Laundry business features and defaults.",
    "clinic.appointments.read": "Read Clinic/Hospital appointments and OPD queue.",
    "clinic.appointments.manage": "Create and transition Clinic/Hospital appointments and queue tokens.",
    "clinic.patients.read": "Read patient profiles, vitals and longitudinal clinical history.",
    "clinic.patients.manage": "Create and update patients and clinical encounter notes.",
    "clinic.tests.read": "Read diagnostic test catalog, lab orders and results.",
    "clinic.tests.manage": "Manage diagnostic tests, place orders and record lab results.",
    "clinic.medicines.read": "Read pharmacy medicine inventory and patient prescriptions.",
    "clinic.medicines.manage": "Manage medicine stock, prescriptions and atomic dispensing.",
    "clinic.management.read": "Read Clinic/Hospital doctors, departments, beds and facility settings.",
    "clinic.management.manage": "Manage Clinic/Hospital doctors, departments, beds and settings.",
    "hotel.properties.read": "Read hotel properties and room-type structure.",
    "hotel.properties.manage": "Create and modify hotel property structure.",
    "hotel.rooms.read": "Read hotel rooms and inventory summaries.",
    "hotel.rooms.manage": "Create and modify hotel rooms and room types.",
    "hotel.reservations.read": "Read hotel properties, rooms, and reservations.",
    "hotel.reservations.manage": "Create and transition hotel reservations.",
    "hotel.finance.read": "Read hotel folios, charges, payments, and invoice state.",
    "hotel.finance.manage": "Create and transition hotel folios, charges, and payments.",
    "hotel.staff.read": "Read hotel staff members and shift schedules.",
    "hotel.staff.manage": "Create and manage hotel staff members and shift schedules.",
    "hotel.operations.read": "Read housekeeping and maintenance operational state.",
    "hotel.operations.manage": "Create and transition housekeeping and maintenance tasks.",
    "media.assets.read": "Read tenant-scoped Media Assets and provider readiness metadata.",
    "media.assets.manage": "Upload, update, and remove tenant-scoped Media Assets.",
    "publishing.blueprints.read": "Read business blueprints and theme rules.",
    "publishing.blueprints.manage": "Update business blueprints and theme rules.",
    "publishing.pages.read": "Read publishing and SEO state.",
    "publishing.pages.manage": "Create and publish runtime pages.",
    "publishing.pages.draft": "Create immutable Page drafts and named snapshots.",
    "publishing.pages.review": "Submit and return tenant-scoped Page revisions for review.",
    "publishing.pages.approve": "Approve reviewed Page revisions.",
    "publishing.pages.publish": "Publish approved Page revisions to the public runtime.",
    "publishing.pages.restore": "Restore a historical Page revision as a new draft.",
    "publishing.pages.delete": "Delete Page identities under the separate destructive-data policy.",
    "publishing.reviews.read": "Read tenant-scoped frontend Page review comments.",
    "publishing.reviews.manage": "Create, update, resolve, and remove tenant-scoped frontend Page review comments.",
    "publishing.drafts.read": "Read tenant-scoped frontend Page field drafts.",
    "publishing.drafts.manage": "Create and revise tenant-scoped frontend Page field drafts without publishing them.",
    "publishing.discovery.read": "Read discovery and public site materializations.",
    "publishing.discovery.manage": "Update discovery and public site materializations.",
    "forms.read": "Read tenant form definitions and submissions.",
    "forms.manage": "Create, update, delete and moderate tenant forms and submissions.",
    "messaging.whatsapp.compose": "Generate manual-send WhatsApp message payloads and links.",
    "ai.runtime.read": "Read AI runtime policies and usage.",
    "source.repositories.read": "Read Source repositories through a user-scoped, read-only capability.",
    "commercial.catalog.read": "Read governed platform plans, entitlements, quotas, and rate-card metadata.",
    "commercial.catalog.manage": "Create and revise governed platform commercial plans.",
    "commercial.accounts.read": "Read authorized Agency or Business commercial accounts, services, wallets, and ledger evidence.",
    "commercial.accounts.manage": "Create and update authorized Agency or Business commercial accounts and service profiles.",
    "commercial.wallets.manage": "Grant credits through append-only governed ledger operations.",
    "commercial.usage.execute": "Reserve, settle, or release credits for an authorized metered execution.",
    "governance.registry.read": "Read platform seed, fixture, static-asset, drift, and lifecycle evidence.",
    "governance.registry.manage": "Apply or retire governed platform seed and static-asset definitions.",
    "ai.prompt_templates.read": "Read governed platform prompt templates.",
    "ai.prompt_templates.manage": "Create and update governed platform prompt templates.",
    "ai.prompts.read": "Read tenant-scoped prompt workspaces.",
    "ai.prompts.manage": "Create and update tenant-scoped prompt workspaces.",
    "seo.analyze": "Run SEO audits and manage SEO analysis projects.",

    # BizCred
    "bizcred.businesses.read": "Read BizCred businesses and credentials.",
    "bizcred.businesses.manage": "Create, update, and delete BizCred businesses and credentials.",

    # Platform operational permissions (replaces raw role-string guards in routes)
    "platform.users.manage": "Create, update, and remove platform and agency user accounts.",
    "platform.users.reset_password": "Reset staff passwords only within explicitly assigned account scopes.",
    "platform.settings.manage": "Update platform-level configuration and environment settings.",
    "platform.module_manager.read": "Read module manager configuration for any tenant.",
    "platform.module_manager.manage": "Write module manager configuration for any tenant.",
    "platform.system.manage": "Perform system-level operations such as theme deployment and cache flush.",
    "platform.provisioning.read": "Read provisioning drafts and their status.",
    "platform.provisioning.manage": "Create and update governed provisioning intents.",
    "platform.blueprint.manage": "Update platform business blueprints and governed theme rules.",
    "platform.readiness.read": "Read platform readiness, ecosystem registry, and release status.",
}

ROLE_GRANTS: dict[str, set[str]] = {
    "super_admin": set(PERMISSION_REGISTRY.keys()),
    "platform_admin": set(PERMISSION_REGISTRY.keys()),
    "platform_owner": set(PERMISSION_REGISTRY.keys()),
    "tenant_admin": {
        "users.read",
        "settings.read",
        "email.connections.read",
        "email.connections.manage",
        "email.connections.verify",
        "email.connections.activate",
        "email.dispatches.read",
        "email.audiences.read",
        "email.audiences.manage",
        "email.suppressions.read",
        "email.suppressions.manage",
        "email.automations.read",
        "email.automations.manage",
        "email.automations.approve",
        "email.automations.activate",
        "email.replay.read",
        "email.replay.request",
        "email.replay.approve",
        "platform.registry.read",
        "platform.audit.read",
        "platform.outbox.read",
        "imports.sources.manage",
        "imports.sources.read",
        "imports.jobs.manage",
        "imports.jobs.read",
        "sync.connections.read",
        "sync.connections.manage",
        "sync.runs.read",
        "sync.runs.execute",
        "commerce.catalog.read",
        "commerce.catalog.manage",
        "commerce.inventory.read",
        "commerce.inventory.manage",
        "commerce.pricing.read",
        "commerce.pricing.manage",
        "commerce.finance.read",
        "commerce.finance.manage",
        "commerce.orders.read",
        "commerce.orders.manage",
        "commerce.customers.read",
        "commerce.customers.manage",
        "commerce.fulfillment.read",
        "commerce.fulfillment.manage",
        "commerce.evidence.read",
        "commerce.compatibility.read",
        "commerce.reconciliation.request",
        "commerce.settings.manage",
        "business.events.read",
        "business.crm.read",
        "business.events.manage",
        "business.crm.manage",
        "business.crm.import",
        "travel.packages.read",
        "travel.packages.manage",
        "travel.leads.read",
        "travel.leads.manage",
        "travel.customers.read",
        "travel.customers.manage",
        "travel.bookings.read",
        "travel.bookings.manage",
        "travel.finance.read",
        "travel.finance.manage",
        "hotel.properties.read",
        "hotel.properties.manage",
        "hotel.rooms.read",
        "hotel.rooms.manage",
        "hotel.reservations.read",
        "hotel.reservations.manage",
        "hotel.finance.read",
        "hotel.finance.manage",
        "hotel.staff.read",
        "hotel.staff.manage",
        "hotel.operations.read",
        "hotel.operations.manage",
        "media.assets.read",
        "media.assets.manage",
        "publishing.blueprints.read",
        "publishing.blueprints.manage",
        "publishing.pages.read",
        "publishing.pages.manage",
        "publishing.pages.draft",
        "publishing.pages.review",
        "publishing.pages.approve",
        "publishing.pages.publish",
        "publishing.pages.restore",
        "publishing.pages.delete",
        "publishing.reviews.read",
        "publishing.reviews.manage",
        "publishing.drafts.read",
        "publishing.drafts.manage",
        "publishing.discovery.read",
        "publishing.discovery.manage",
        "forms.read",
        "forms.manage",
        "messaging.whatsapp.compose",
        "ai.runtime.read",
        "ai.prompt_templates.read",
        "ai.prompts.read",
        "ai.prompts.manage",
        "kcp.registry.read",
        "kcp.records.read",
        "kcp.records.manage",
        "seo.analyze",
        "bizcred.businesses.read",
        "bizcred.businesses.manage",
    },
    "staff": {
        "hotel.properties.read",
        "hotel.rooms.read",
        "commerce.catalog.read",
        "commerce.inventory.read",
        "commerce.inventory.manage",
        "commerce.pricing.read",
        "commerce.pricing.manage",
        "commerce.finance.read",
        "commerce.finance.manage",
        "commerce.orders.read",
        "commerce.orders.manage",
        "commerce.fulfillment.read",
        "commerce.fulfillment.manage",
        "commerce.evidence.read",
        "business.events.read",
        "business.crm.read",
        "business.events.manage",
        "business.crm.manage",
        "business.crm.import",
        "travel.packages.read",
        "travel.packages.manage",
        "travel.leads.read",
        "travel.leads.manage",
        "travel.customers.read",
        "travel.customers.manage",
        "travel.bookings.read",
        "travel.bookings.manage",
        "travel.finance.read",
        "travel.finance.manage",
        "hotel.reservations.read",
        "hotel.reservations.manage",
        "hotel.finance.read",
        "hotel.finance.manage",
        "hotel.staff.read",
        "hotel.staff.manage",
        "hotel.operations.read",
        "hotel.operations.manage",
        "media.assets.read",
        "publishing.blueprints.read",
        "publishing.pages.read",
        "publishing.pages.draft",
        "publishing.pages.review",
        "publishing.reviews.read",
        "publishing.reviews.manage",
        "publishing.drafts.read",
        "publishing.drafts.manage",
        "publishing.discovery.read",
        "forms.read",
        "forms.manage",
        "messaging.whatsapp.compose",
        "ai.prompt_templates.read",
        "ai.prompts.read",
        "ai.prompts.manage",
        "seo.analyze",
    },
    "guest": {
        "commerce.catalog.read",
        "commerce.pricing.read",
        "commerce.orders.read",
        "commerce.fulfillment.read",
        "travel.packages.read",
        "travel.leads.read",
        "hotel.properties.read",
        "hotel.rooms.read",
        "hotel.reservations.read",
        "hotel.finance.read",
        "hotel.staff.read",
        "hotel.operations.read",
        "publishing.blueprints.read",
        "publishing.pages.read",
        "publishing.discovery.read",
        "ai.runtime.read",
    }, 
    "customer": {
        "commerce.catalog.read",
        "commerce.pricing.read",
        "commerce.orders.read",
        "commerce.fulfillment.read",
        "travel.packages.read",
        "travel.leads.read",
        "hotel.properties.read",
        "hotel.rooms.read",
        "hotel.reservations.read",
        "hotel.finance.read",
        "hotel.staff.read",
        "hotel.operations.read",
        "publishing.blueprints.read",
        "publishing.pages.read",
        "publishing.discovery.read",
        "ai.runtime.read",
    },
    "agency": {
        "auth.business_otp.read",
        "auth.business_otp.manage",
        "developer_kits.read",
        "users.read",
        "settings.read",
        "platform.registry.read",
        "platform.agencies.manage",
        "platform.tenants.manage",
        "platform.tenants.deletion.read",
        "platform.tenants.deletion.request",
        "publishing.blueprints.read",
        "publishing.blueprints.manage",
        "media.assets.read",
        "media.assets.manage",
        "publishing.pages.read",
        "publishing.pages.manage",
        "publishing.pages.draft",
        "publishing.pages.review",
        "publishing.pages.approve",
        "publishing.pages.publish",
        "publishing.pages.restore",
        "publishing.pages.delete",
        "publishing.discovery.read",
        "publishing.discovery.manage",
        "forms.read",
        "forms.manage",
        "commerce.catalog.read",
        "commerce.inventory.read",
        "commerce.pricing.read",
        "commerce.orders.read",
        "commerce.compatibility.read",
        "commerce.customers.read",
        "commerce.customers.manage",
        "commerce.settings.manage",
        "business.events.read",
        "business.crm.read",
        "ai.prompt_templates.read",
        "ai.prompts.read",
        "ai.runtime.read",
        "sync.connections.read",
        "sync.connections.manage",
        "sync.runs.read",
        "sync.runs.execute",
        "sync.fleet.read",
    },
}

# Public role aliases used by newer Admin surfaces. Keep the legacy role keys
for _restaurant_role in ('tenant_admin', 'agency'):
    ROLE_GRANTS[_restaurant_role].update({'appointments.read', 'appointments.manage', 'appointments.settings.manage'})
    ROLE_GRANTS[_restaurant_role].update({'discounts.read', 'discounts.manage', 'discounts.manual.apply'})
    ROLE_GRANTS[_restaurant_role].update({'restaurant.read', 'restaurant.orders.manage', 'restaurant.setup.manage', 'restaurant.billing.read', 'restaurant.billing.manage'})

# operational while preserving one permission definition per hierarchy level.
ROLE_GRANTS["agency_admin"] = set(ROLE_GRANTS["agency"])
ROLE_GRANTS["agency_owner"] = set(ROLE_GRANTS["agency"])  # DB role used by agency owners
ROLE_GRANTS["agency_staff"] = set(ROLE_GRANTS.get("staff", set()))
ROLE_GRANTS["tenant_staff"] = set(ROLE_GRANTS.get("staff", set()))
ROLE_GRANTS["hotel_frontdesk"] = {
    "hotel.properties.read", "hotel.rooms.read",
    "hotel.reservations.read", "hotel.reservations.manage",
    "hotel.operations.read", "hotel.operations.manage",
}
ROLE_GRANTS['hotel_housekeeping'] = {'hotel.properties.read','hotel.rooms.read','hotel.operations.read','hotel.operations.manage'}
ROLE_GRANTS["platform_staff"] = set(ROLE_GRANTS.get("staff", set())).union({
    "platform.registry.read",
    "platform.audit.read",
    "platform.readiness.read",
    "platform.module_manager.read",
    "platform.provisioning.read",
    "platform.tenants.manage",
    "platform.agencies.manage",
    "platform.onboarding.manage",
    "platform.verticals.read",
    "ops.overview.read",
    "ops.health.read",
    "ops.fleet.read",
    "ops.jobs.read",
    "ops.incidents.read",
    "ops.releases.read",
    "users.read",
    "settings.read",
    "developer_kits.read",
})
ROLE_GRANTS["business_admin"] = set(ROLE_GRANTS["tenant_admin"])
ROLE_GRANTS["commerce_admin"] = set(ROLE_GRANTS["tenant_admin"])
ROLE_GRANTS["hotel_admin"] = set(ROLE_GRANTS["tenant_admin"])
ROLE_GRANTS["travel_admin"] = set(ROLE_GRANTS["tenant_admin"])
ROLE_GRANTS["real_estate_admin"] = set(ROLE_GRANTS["tenant_admin"])
ROLE_GRANTS["rental_admin"] = set(ROLE_GRANTS["tenant_admin"])
ROLE_GRANTS["clinic_admin"] = set(ROLE_GRANTS["tenant_admin"])
ROLE_GRANTS["cms_admin"] = set(ROLE_GRANTS["tenant_admin"])

_real_estate_permissions = {name for name in PERMISSION_REGISTRY if name.startswith("real_estate.")}
for _role in ("tenant_admin", "business_admin", "real_estate_admin", "platform_admin", "platform_owner", "super_admin"):
    ROLE_GRANTS.setdefault(_role, set()).update(_real_estate_permissions)
_real_estate_staff_permissions = {
    "real_estate.resources.read", "real_estate.crm.read", "real_estate.crm.manage",
    "real_estate.visits.read", "real_estate.visits.manage", "real_estate.analytics.read",
}
for _role in ("staff", "tenant_staff", "agency_staff"):
    ROLE_GRANTS.setdefault(_role, set()).update(_real_estate_staff_permissions)

_rental_permissions = {name for name in PERMISSION_REGISTRY if name.startswith("rental.")}
for _role in ("tenant_admin", "business_admin", "rental_admin", "platform_admin", "platform_owner", "super_admin"):
    ROLE_GRANTS.setdefault(_role, set()).update(_rental_permissions)
_rental_staff_permissions = {
    "rental.fleet.read", "rental.availability.read", "rental.bookings.read",
    "rental.bookings.manage", "rental.operations.read", "rental.operations.manage",
    "rental.finance.read", "rental.analytics.read",
}
for _role in ("staff", "tenant_staff", "agency_staff"):
    ROLE_GRANTS.setdefault(_role, set()).update(_rental_staff_permissions)

PERMISSION_REGISTRY.update({"qr.read":"View business QR codes.", "qr.manage":"Create and publish business QR pages.", "qr.analytics.read":"View QR request counts."})
for _role in ("tenant_admin", "business_admin"):
    ROLE_GRANTS.setdefault(_role, set()).update({"qr.read", "qr.manage", "qr.analytics.read"})

_laundry_permissions = {name for name in PERMISSION_REGISTRY if name.startswith("laundry.")}
for _role in ("tenant_admin", "business_admin", "platform_admin", "platform_owner", "super_admin"):
    ROLE_GRANTS.setdefault(_role, set()).update(_laundry_permissions)
_laundry_staff_permissions = {name for name in _laundry_permissions if name.endswith(".read") or name in {"laundry.orders.manage", "laundry.processing.manage", "laundry.delivery.manage"}}
for _role in ("staff", "tenant_staff", "agency_staff"):
    ROLE_GRANTS.setdefault(_role, set()).update(_laundry_staff_permissions)

_clinic_permissions = {name for name in PERMISSION_REGISTRY if name.startswith("clinic.")}
for _role in ("tenant_admin", "business_admin", "clinic_admin", "platform_admin", "platform_owner", "super_admin"):
    ROLE_GRANTS.setdefault(_role, set()).update(_clinic_permissions)
_clinic_staff_permissions = {
    "clinic.appointments.read", "clinic.appointments.manage",
    "clinic.patients.read", "clinic.patients.manage",
    "clinic.tests.read", "clinic.medicines.read", "clinic.management.read",
}
for _role in ("staff", "tenant_staff", "agency_staff"):
    ROLE_GRANTS.setdefault(_role, set()).update(_clinic_staff_permissions)

for _role in ("tenant_admin", "business_admin", "commerce_admin", "hotel_admin", "travel_admin", "cms_admin", "platform_admin", "platform_owner", "super_admin"):
    ROLE_GRANTS.setdefault(_role, set()).update(name for name in PERMISSION_REGISTRY if name.startswith("growth."))
# Publishing and account connections remain separately assignable grants.
ROLE_GRANTS.setdefault("account_manager", set()).update({"growth.posts.read", "growth.posts.manage", "growth.keywords.manage"})


for _role in ("platform_owner", "super_admin", "platform_admin"):
    ROLE_GRANTS.setdefault(_role, set()).update({
        "platform.verticals.read", "platform.verticals.manage",
        "platform.users.manage",
        "platform.settings.manage",
        "platform.module_manager.read", "platform.module_manager.manage",
        "platform.system.manage",
        "platform.provisioning.read", "platform.provisioning.manage",
        "platform.blueprint.manage",
        "platform.readiness.read",
        "knowledge.read", "knowledge.manage", "knowledge.sources.manage",
        "website.upgrades.read", "website.upgrades.manage",
        "ops.overview.read", "ops.ecosystem.read", "ops.health.read", "ops.fleet.read", "ops.jobs.read",
        "ops.jobs.execute", "ops.release.approve", "ops.canvas.approve",
        "ops.incidents.read", "ops.releases.read", "ops.health.report",
        "ops.services.manage", "ops.services.restart", "ops.services.approve",
        "kcp.registry.read", "kcp.registry.manage", "kcp.records.read",
        "kcp.records.manage", "kcp.runtime_availability.report",
        "adaptations.projects.read", "adaptations.projects.manage",
        "adaptations.calibrations.execute",
        "adaptations.local_projects.manage",
        "commercial.catalog.read", "commercial.catalog.manage",
        "commercial.accounts.read", "commercial.accounts.manage",
        "commercial.wallets.manage", "commercial.usage.execute",
        "developer_kits.read",
        "platform.database.inspect",
    })
for _role in ("agency", "agency_admin", "agency_owner"):
    ROLE_GRANTS.setdefault(_role, set()).update({
        "knowledge.read", "knowledge.manage", "website.upgrades.read",
        "kcp.registry.read", "kcp.records.read", "kcp.records.manage",
        "adaptations.projects.read", "adaptations.projects.manage",
        "adaptations.calibrations.execute",
        "adaptations.local_projects.manage",
        "commercial.catalog.read", "commercial.accounts.read",
        "commercial.usage.execute",
        "data.business_database.inspect",
    })
for _role in ("tenant_admin", "business_admin", "commerce_admin", "hotel_admin", "travel_admin", "cms_admin"):
    ROLE_GRANTS.setdefault(_role, set()).update({
        "knowledge.read", "website.upgrades.read", "kcp.registry.read",
        "kcp.records.read", "kcp.records.manage",
        "templates.read", "templates.manage", "templates.use",
        "adaptations.projects.read", "adaptations.calibrations.execute",
        "companion.projects.read", "companion.projects.manage",
        "companion.threads.read", "companion.threads.manage",
        "companion.previews.generate", "companion.artifacts.approve",
        "companion.assets.manage",
        "commercial.catalog.read", "commercial.accounts.read",
        "commercial.usage.execute",
        "data.business_database.inspect",
    })

for _role in ("platform_owner", "super_admin", "platform_admin", "agency", "agency_admin", "agency_owner"):
    ROLE_GRANTS.setdefault(_role, set()).update({
        "companion.projects.read", "companion.projects.manage",
        "companion.threads.read", "companion.threads.manage",
        "companion.previews.generate", "companion.artifacts.approve",
        "companion.assets.manage",
    })

for _role in ("staff",):
    ROLE_GRANTS.setdefault(_role, set()).update({
        "companion.projects.read", "companion.threads.read",
    })


def _normalize_roles(role_key: str | Iterable[str] | None) -> list[str]:
    if role_key is None:
        return []
    if isinstance(role_key, str):
        return [role_key]
    return [role for role in role_key if isinstance(role, str)]


def assert_permission_granted(permission: str, role_key: str | Iterable[str] | None) -> None:
    if permission not in PERMISSION_REGISTRY:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Permission definition missing. Access denied by default.",
        )

    for role in _normalize_roles(role_key):
        granted_permissions = ROLE_GRANTS.get(role, set())
        if permission in granted_permissions:
            return

    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="Permission denied for requested operation.",
    )


def require_permission(permission: str) -> Callable[[SessionContext], SessionContext]:
    def dependency(session: SessionContext = Depends(get_current_session)) -> SessionContext:
        perms = session.permissions
        if perms and (permission in (perms if isinstance(perms, (set, frozenset)) else set(perms))):
            return session

        if session.user_id is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Authentication required.",
            )

        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Permission denied for requested operation.",
        )

    return dependency


def require_any_permission(*permissions: str) -> Callable[[SessionContext], SessionContext]:
    def dependency(session: SessionContext = Depends(get_current_session)) -> SessionContext:
        if any(permission in (session.permissions or []) for permission in permissions):
            return session
        if session.user_id is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Authentication required.",
            )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Permission denied for requested operation.",
        )

    return dependency

for _agent_policy_role in ("agency", "agency_admin", "agency_owner"):
    ROLE_GRANTS[_agent_policy_role].add("companion.policy.manage")


ORDER_OPERATOR_ROLES: set[str] = {
    "platform_owner",
    "platform_admin",
    "super_admin",
    "platform_staff",
    "agency",
    "agency_admin",
    "agency_owner",
    "agency_staff",
    "tenant_admin",
    "business_admin",
    "commerce_admin",
    "hotel_admin",
    "travel_admin",
    "cms_admin",
    "staff",
    "tenant_staff",
}


def is_operator(session: SessionContext) -> bool:
    """Return True if the authenticated session holds an operator/admin role."""
    return bool(session and session.role and session.role.lower() in ORDER_OPERATOR_ROLES)


def require_operator(
    session: SessionContext = Depends(get_current_session),
) -> SessionContext:
    """FastAPI dependency requiring an authenticated operator/admin role."""
    if not session.user_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required.",
        )
    if not is_operator(session):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Operator privileges required for this operation.",
        )
    return session


def ensure_order_owner_or_operator(
    session: SessionContext,
    order: dict,
    request: Request | None = None,
    order_token: str | None = None,
) -> None:
    """Ensure that the caller is an authorized operator, the registered customer
    owner of the order, or the guest session / signed-token holder that placed it.
    """
    if is_operator(session):
        return

    # 1. Registered customer ownership
    if session.user_id:
        if order.get('source') == 'operator' and str(order.get('customer_id') or '') != str(session.user_id):
            raise HTTPException(status_code=403, detail='Order is outside the authenticated customer scope.')
        owner_id = str(order.get("customer_id") or order.get("user_id") or order.get("customerId") or order.get("userId") or "")
        if not owner_id and isinstance(order.get("customer"), dict):
            owner_id = str(order["customer"].get("id") or "")
        if owner_id and owner_id == str(session.user_id):
            return
        if session.email:
            order_em = str(
                order.get("email")
                or (order.get("shippingAddress") or {}).get("email")
                or (order.get("billingAddress") or {}).get("email")
                or ""
            ).strip().lower()
            if order_em and order_em == str(session.email).strip().lower():
                return
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Order is outside the authenticated customer scope.",
        )

    # 2. Guest order verification: only valid if order was placed without a customer_id/user_id
    order_owner = str(order.get("customer_id") or order.get("user_id") or "")
    if order_owner:
        # Placed by a registered user; guests cannot view registered users' orders
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required to access this order.",
        )

    # Check signed order access token
    expected_token = order.get("orderAccessToken")
    candidate_token = order_token
    if not candidate_token and request is not None:
        candidate_token = request.headers.get("x-order-token") or request.query_params.get("token")
    if candidate_token and expected_token and hmac.compare_digest(str(candidate_token).strip(), str(expected_token).strip()):
        return

    # Check guest session cookie
    guest_session_id = order.get("guestSessionId") or order.get("sessionId")
    if request is not None and guest_session_id:
        db_name = session.tenant_db_name or "default"
        cookie_candidates = [
            request.cookies.get(f"session_{db_name}"),
            request.cookies.get("session_default"),
            request.cookies.get("session_id"),
            request.headers.get("x-guest-session-id"),
        ]
        if any(c and str(c) == str(guest_session_id) for c in cookie_candidates):
            return

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Authentication required to access this order.",
    )


def customer_order_scope(
    session: SessionContext, requested_user_id: str | None = None
) -> str | None:
    """Bind order queries to the caller's authorized scope.
    - Operators may query all orders or filter by a requested user_id.
    - Customers may only query their own orders.
    - Unauthenticated callers are rejected with 401.
    """
    if is_operator(session):
        return requested_user_id
    if not session.user_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required to view orders.",
        )
    if requested_user_id and str(requested_user_id) != str(session.user_id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Order history is outside the authenticated customer scope.",
        )
    return str(session.user_id)

