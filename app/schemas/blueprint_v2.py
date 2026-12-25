from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator, model_validator


# ── Phase 1 — Top-Level Section Types ──────────────────────────────

# ── Base Blueprint Models (shared across phases) ──────────────────


class BlueprintMetadata(BaseModel):
    schemaVersion: Literal["2.0.0"] = "2.0.0"
    blueprintVersion: int = Field(default=1, ge=1)
    status: Literal["draft", "active", "archived", "incomplete"] = "active"
    migratedFrom: str | None = None


class TenantConfig(BaseModel):
    id: str
    slug: str
    agencySlug: str | None = None
    deploymentMode: str = "shared"
    primaryAdminEmail: str | None = None


class BusinessProfile(BaseModel):
    name: str
    legalName: str | None = None
    businessType: str | None = None
    industry: str | None = None
    contact: dict[str, Any] = Field(default_factory=dict)
    locations: list[dict[str, Any]] = Field(default_factory=list)
    legal: dict[str, Any] = Field(default_factory=dict)
    brand: dict[str, Any] = Field(default_factory=dict)
    operatingDecisions: dict[str, Any] = Field(default_factory=dict)
    model_config = ConfigDict(extra="allow")


class PlatformConfig(BaseModel):
    packs: list[str] = Field(default_factory=lambda: ["cms"])
    modules: dict[str, Any] = Field(default_factory=dict)
    features: dict[str, bool] = Field(default_factory=dict)
    operatingDecisions: dict[str, Any] = Field(default_factory=dict)
    model_config = ConfigDict(extra="allow")


class CurrencyFormattingConfig(BaseModel):
    symbolPosition: str = "before"
    thousandsSeparator: str = ","
    decimalSeparator: str = "."
    decimalPlaces: int = 2
    model_config = ConfigDict(extra="allow")


class LocalizationConfig(BaseModel):
    defaultLanguage: str = "en"
    languages: list[dict[str, Any]] = Field(default_factory=list)
    defaultCurrency: str = "INR"
    currencies: list[dict[str, Any]] = Field(default_factory=list)
    formatting: CurrencyFormattingConfig = Field(default_factory=CurrencyFormattingConfig)
    timezone: str = "Asia/Kolkata"
    country: str = "IN"
    model_config = ConfigDict(extra="allow")


# ── 1.1 SEO ────────────────────────────────────────────────────────


class SeoRobots(BaseModel):
    index: bool = True
    follow: bool = True


class SeoSitemap(BaseModel):
    enabled: bool = True
    includeProducts: bool = False
    includeCollections: bool = False
    includeRooms: bool = False
    includeOffers: bool = False
    includeServices: bool = False
    includePractitioners: bool = False


class SeoConfig(BaseModel):
    siteName: str | None = None
    titleTemplate: str = "%s | KalpTree"
    defaultDescription: str = ""
    canonicalHost: str | None = None
    robots: SeoRobots = Field(default_factory=SeoRobots)
    sitemap: SeoSitemap = Field(default_factory=SeoSitemap)
    structuredData: list[str] = Field(default_factory=list)
    permalinks: dict[str, str] = Field(default_factory=dict)
    model_config = ConfigDict(extra="allow")


# ── 1.2 AI Context ─────────────────────────────────────────────────


class AiKnowledgeConfig(BaseModel):
    commonSpaceRef: str | None = None
    businessSpaceRef: str | None = None
    citationsRequired: bool = True
    clinicalReviewerRequired: bool = False


class AiActionsConfig(BaseModel):
    draftAllowed: bool = True
    applyAllowed: bool = False
    approvalRequired: list[str] = Field(
        default_factory=lambda: ["page.publish", "release.production"]
    )


class AiMemoryPolicy(BaseModel):
    enabled: bool = True
    scope: str = "tenant"
    retention: str = "tenant-policy"
    piiTrainingAllowed: bool = False


class AiContextConfig(BaseModel):
    businessSummary: str = ""
    objectives: list[str] = Field(default_factory=list)
    constraints: list[str] = Field(default_factory=list)
    enabledVerticals: list[str] = Field(default_factory=list)
    allowedDataScopes: list[str] = Field(default_factory=list)
    preferredTerminology: dict[str, str] = Field(default_factory=dict)
    knowledge: AiKnowledgeConfig = Field(default_factory=AiKnowledgeConfig)
    actions: AiActionsConfig = Field(default_factory=AiActionsConfig)
    memoryPolicy: AiMemoryPolicy = Field(default_factory=AiMemoryPolicy)
    model_config = ConfigDict(extra="allow")


# ── 1.3 Experience — Theme ─────────────────────────────────────────


class ThemeColorTokens(BaseModel):
    primary: str = "#173F35"
    secondary: str = "#D96B3B"
    accent: str = "#5EDCF2"
    background: str = "#F7F1E7"
    surface: str = "#FFFDF8"
    text: str = "#10251E"
    muted: str = "#66756F"
    success: str = "#137A5B"
    warning: str = "#B86B00"
    danger: str = "#B42318"


class ThemeFontConfig(BaseModel):
    heading: str = "Inter"
    body: str = "Inter"
    scale: float = 1.0


class ThemeRadius(BaseModel):
    small: int = 8
    medium: int = 16
    large: int = 28


class ThemeSpacing(BaseModel):
    base: int = 8
    section: int = 96


class ThemeMotion(BaseModel):
    enabled: bool = True
    reducedMotionSafe: bool = True


class ThemeTokens(BaseModel):
    color: ThemeColorTokens = Field(default_factory=ThemeColorTokens)
    font: ThemeFontConfig = Field(default_factory=ThemeFontConfig)
    radius: ThemeRadius = Field(default_factory=ThemeRadius)
    spacing: ThemeSpacing = Field(default_factory=ThemeSpacing)
    motion: ThemeMotion = Field(default_factory=ThemeMotion)


class ThemeConfig(BaseModel):
    mode: str = "light"
    tokens: ThemeTokens = Field(default_factory=ThemeTokens)
    accent: str | None = None
    density: str | None = None
    model_config = ConfigDict(extra="allow")


class MobileExperienceConfig(BaseModel):
    enabled: bool = False
    navigation: str = "drawer"
    stickyCart: bool = False
    stickyBookingAction: bool = False
    stickyAppointmentAction: bool = False
    emergencyActionVisible: bool = False
    quickActions: list[str] = Field(default_factory=list)


class AccessibilityConfig(BaseModel):
    minimumContrast: str = "WCAG-AA"
    textScale: list[float] = Field(default_factory=lambda: [1, 1.15, 1.35])
    plainLanguage: bool = False


class DeliveryPolicy(BaseModel):
    previewRequired: bool = True
    productionApprovalRisk: str = "R3"


class PublicExperienceConfig(BaseModel):
    templateRef: str | None = None
    theme: ThemeConfig = Field(default_factory=ThemeConfig)
    navigationProfile: str = "default"
    mobile: MobileExperienceConfig = Field(default_factory=MobileExperienceConfig)
    accessibility: AccessibilityConfig = Field(default_factory=AccessibilityConfig)
    delivery: DeliveryPolicy = Field(default_factory=DeliveryPolicy)


class AdminExperienceConfig(BaseModel):
    theme: ThemeConfig = Field(default_factory=lambda: ThemeConfig(mode="system"))
    navigationProfile: str = "default"
    dashboardWidgets: list[str] = Field(default_factory=list)
    mobile: MobileExperienceConfig = Field(default_factory=MobileExperienceConfig)


# ── 1.4 Audit (datetime handling) ──────────────────────────────────


class BlueprintAudit(BaseModel):
    createdAt: datetime = Field(default_factory=lambda: datetime.now(UTC))
    updatedAt: datetime = Field(default_factory=lambda: datetime.now(UTC))
    updatedBy: str | None = None


# ── 1.5 / 3.1 Integrations ─────────────────────────────────────────


class IntegrationProvider(BaseModel):
    provider: str
    enabled: bool = True
    mode: str = "test"
    credentialRef: str | None = None
    model_config = ConfigDict(extra="allow")


class IntegrationConfig(BaseModel):
    """Canonical integrations store individual provider entries; credentialRefs derived."""
    media: IntegrationProvider | None = None
    email: IntegrationProvider | None = None
    payments: IntegrationProvider | None = None
    shipping: IntegrationProvider | None = None
    analytics: IntegrationProvider | None = None
    sms: IntegrationProvider | None = None
    maps: IntegrationProvider | None = None
    appointments: IntegrationProvider | None = None
    channelManager: IntegrationProvider | None = None
    # Allow extra provider keys for future integrations
    model_config = ConfigDict(extra="allow")

    @property
    def credentialRefs(self) -> dict[str, str]:
        """Derive credentialRefs map from individual provider entries."""
        refs: dict[str, str] = {}
        for field_name in self.model_fields_set:
            provider = getattr(self, field_name, None)
            if isinstance(provider, IntegrationProvider) and provider.credentialRef:
                refs[field_name] = provider.credentialRef
        return refs

    @field_validator("*", mode="before")
    @classmethod
    def reject_inline_credentials(cls, value: Any, info: ValidationInfo) -> Any:
        if info.field_name == "media":
            return value
        if isinstance(value, dict):
            provider = value.get("provider")
            if provider not in {"cloudinary", "local", "s3", "smtp", "razorpay", "shiprocket"}:
                forbidden = {"password", "secret", "apiKey", "api_key", "privateKey", "token"}
                if forbidden.intersection(value):
                    raise ValueError("Integration credentials must use credentialRef.")
        return value


# ── Phase 2 — Vertical Config Types ────────────────────────────────

# ── 2.1 CMS Configuration ─────────────────────────────────────────


class PagePlanItem(BaseModel):
    key: str
    route: str
    required: bool = False
    template: bool = False


class SectionPolicyConfig(BaseModel):
    registryRef: str = "collection://studio_section_registry"
    allowed: list[str] = Field(default_factory=list)
    unknownSectionBehavior: str = "render-safe-placeholder"


class CmsNavigationConfig(BaseModel):
    primaryMenuRef: str = "menu://primary"
    footerMenuRef: str = "menu://footer"


class CmsFormsConfig(BaseModel):
    contactRef: str = "form://contact"
    newsletterRef: str | None = None
    appointmentRef: str | None = None
    consentRef: str | None = None
    inquiryRef: str | None = None
    spamProtection: bool = True
    sensitiveDataAllowed: bool = True


class CmsMediaConfig(BaseModel):
    libraryEnabled: bool = True
    altTextRequired: bool = True
    focalPointEnabled: bool = True
    patientMediaProhibited: bool = False


class CmsComplianceConfig(BaseModel):
    cookieConsent: bool = True
    consentMode: str = "explicit"
    policyApprovalRequired: bool = True
    healthDisclaimerRequired: bool = False


class CmsSearchConfig(BaseModel):
    enabled: bool = True
    scopes: list[str] = Field(default_factory=lambda: ["pages"])


class CmsPublishingConfig(BaseModel):
    workflow: str = "draft-review-publish"
    previewEnabled: bool = True
    versioningEnabled: bool = True
    rollbackEnabled: bool = True
    clinicalReviewRequired: list[str] = Field(default_factory=list)


class CmsSiteConfig(BaseModel):
    headerRef: str = "component://header/default"
    footerRef: str = "component://footer/default"


class CmsFeatureChoices(BaseModel):
    # Legacy behavior remains enabled until the business explicitly changes it.
    blogs: bool = True
    testimonials: bool = True
    forms: bool = True


class CMSConfiguration(BaseModel):
    features: CmsFeatureChoices = Field(default_factory=CmsFeatureChoices)
    site: CmsSiteConfig = Field(default_factory=CmsSiteConfig)
    publishing: CmsPublishingConfig = Field(default_factory=CmsPublishingConfig)
    pagePlan: list[PagePlanItem] = Field(default_factory=list)
    sectionPolicy: SectionPolicyConfig = Field(default_factory=SectionPolicyConfig)
    navigation: CmsNavigationConfig = Field(default_factory=CmsNavigationConfig)
    forms: CmsFormsConfig = Field(default_factory=CmsFormsConfig)
    media: CmsMediaConfig = Field(default_factory=CmsMediaConfig)
    compliance: CmsComplianceConfig = Field(default_factory=CmsComplianceConfig)
    search: CmsSearchConfig = Field(default_factory=CmsSearchConfig)


# ── 2.2 Commerce Configuration ─────────────────────────────────────


class CommerceCatalogConfig(BaseModel):
    enquiryFormId: str | None = None
    products: bool = True
    variants: bool = True
    collections: bool = True
    categories: bool = True
    attributes: bool = True
    reviews: bool = False


class CommerceInventoryConfig(BaseModel):
    trackingEnabled: bool = True
    allowBackorder: bool = False
    lowStockThreshold: int = 5
    reservationMinutes: int = 15


class CommercePricingConfig(BaseModel):
    baseCurrency: str = "INR"
    pricesIncludeTax: bool = False
    compareAtPrice: bool = True
    discountApprovalRequired: bool = True
    model_config = ConfigDict(extra="allow")


class CommerceTaxRule(BaseModel):
    id: str = ""
    label: str = ""
    rate: float = 0.0
    region: str = ""
    inclusive: bool = True
    enabled: bool = True
    model_config = ConfigDict(extra="allow")

    @model_validator(mode="before")
    @classmethod
    def normalize_tax_rule(cls, data: Any) -> Any:
        if isinstance(data, dict) and not data.get("label"):
            fallback = data.get("name") or data.get("id") or ""
            return {**data, "label": str(fallback)}
        return data


class CommerceTaxConfig(BaseModel):
    engine: str = "configured-rules"
    defaultRule: str = "gst-18"
    taxInvoiceRequired: bool = True
    pricesIncludeTax: bool = False
    taxRules: list[CommerceTaxRule] = Field(default_factory=list)
    rules: list[CommerceTaxRule] = Field(default_factory=list)
    model_config = ConfigDict(extra="allow")


class CommerceCheckoutConfig(BaseModel):
    enabled: bool = True
    guestCheckout: bool = True
    requireAccount: bool = False
    requiredFields: list[str] = Field(
        default_factory=lambda: ["name", "email", "phone", "shippingAddress"]
    )
    consentRefs: list[str] = Field(default_factory=list)
    model_config = ConfigDict(extra="allow")


class PaymentProviderConfig(BaseModel):
    provider: str
    enabled: bool = True
    mode: str = "test"
    credentialRef: str | None = None
    model_config = ConfigDict(extra="allow")


class CommercePaymentsConfig(BaseModel):
    captureMode: str = "automatic"
    providers: list[PaymentProviderConfig] = Field(default_factory=list)
    model_config = ConfigDict(extra="allow")


class ShippingProviderConfig(BaseModel):
    provider: str
    enabled: bool = True
    mode: str = "test"
    credentialRef: str | None = None
    model_config = ConfigDict(extra="allow")


class CommerceShippingZone(BaseModel):
    id: str
    name: str
    regions: list[str] = Field(default_factory=list)
    rateType: str = "flat"
    flatRate: float = 0.0
    weightRate: float = 0.0
    enabled: bool = True
    model_config = ConfigDict(extra="allow")


class LocalFulfillmentConfig(BaseModel):
    localPickup: bool = True
    localDelivery: bool = False
    model_config = ConfigDict(extra="allow")


class CommerceShippingConfig(BaseModel):
    freeShippingThresholdMinor: int | None = None
    freeShippingThreshold: float | None = None
    originLocationRef: str | None = None
    localFulfillment: LocalFulfillmentConfig = Field(default_factory=LocalFulfillmentConfig)
    zones: list[CommerceShippingZone] = Field(default_factory=list)
    providers: list[ShippingProviderConfig] = Field(default_factory=list)
    origin: dict[str, Any] | None = None
    destinations: Literal['all', 'specific'] = 'all'
    destinationCountries: list[str] = Field(default_factory=list)
    zones: list[dict[str, Any]] = Field(default_factory=list)


class CommerceStoreConfig(BaseModel):
    channel: Literal['online', 'physical', 'both'] | None = None
    sellingDestinations: Literal['all', 'specific'] = 'all'
    sellingCountries: list[str] = Field(default_factory=list)
    model_config = ConfigDict(extra="allow")


class CommerceOrdersConfig(BaseModel):
    numberPrefix: str = "ORD-"
    cancellationWindowMinutes: int = 30
    statusWorkflow: list[str] = Field(
        default_factory=lambda: [
            "pending", "confirmed", "processing", "shipped",
            "delivered", "cancelled", "refunded",
        ]
    )


class CommerceFulfillmentConfig(BaseModel):
    enabled: bool = False
    partialFulfillment: bool = False
    returnWindowDays: int = 14


class CommerceNotificationsConfig(BaseModel):
    orderConfirmation: bool = True
    shippingUpdates: bool = True
    abandonedCart: bool = False


class CommerceAnalyticsConfig(BaseModel):
    metrics: list[str] = Field(
        default_factory=lambda: [
            "gross-sales", "net-sales", "conversion", "average-order-value",
        ]
    )


class CommerceGovernanceConfig(BaseModel):
    requiredCapabilities: list[str] = Field(default_factory=list)
    refundApprovalRisk: str = "R2"


class CommerceConfiguration(BaseModel):
    store: CommerceStoreConfig = Field(default_factory=CommerceStoreConfig)
    catalog: CommerceCatalogConfig = Field(default_factory=CommerceCatalogConfig)
    inventory: CommerceInventoryConfig = Field(default_factory=CommerceInventoryConfig)
    pricing: CommercePricingConfig = Field(default_factory=CommercePricingConfig)
    tax: CommerceTaxConfig = Field(default_factory=CommerceTaxConfig)
    checkout: CommerceCheckoutConfig = Field(default_factory=CommerceCheckoutConfig)
    payments: CommercePaymentsConfig = Field(default_factory=CommercePaymentsConfig)
    shipping: CommerceShippingConfig = Field(default_factory=CommerceShippingConfig)
    orders: CommerceOrdersConfig = Field(default_factory=CommerceOrdersConfig)
    fulfillment: CommerceFulfillmentConfig = Field(default_factory=CommerceFulfillmentConfig)
    notifications: CommerceNotificationsConfig = Field(default_factory=CommerceNotificationsConfig)
    analytics: CommerceAnalyticsConfig = Field(default_factory=CommerceAnalyticsConfig)
    governance: CommerceGovernanceConfig = Field(default_factory=CommerceGovernanceConfig)


# ── 2.3 Hotel Configuration ────────────────────────────────────────


class HotelPropertyConfig(BaseModel):
    propertyRef: str = ""
    type: str = "boutique-hotel"
    starRating: int = 3
    checkInTime: str = "14:00"
    checkOutTime: str = "11:00"


class HotelInventoryConfig(BaseModel):
    unit: str = "room-night"
    trackingEnabled: bool = True
    overbookingAllowed: bool = False
    holdMinutes: int = 15
    minimumStayNights: int = 1
    maximumStayNights: int = 30


class HotelRatesConfig(BaseModel):
    baseCurrency: str = "INR"
    taxInclusive: bool = False
    ratePlans: list[str] = Field(default_factory=lambda: ["room-only"])
    dynamicPricing: bool = False
    manualOverrideApproval: bool = True


class HotelBookingConfig(BaseModel):
    onlineEnabled: bool = True
    instantConfirmation: bool = True
    guestAccountRequired: bool = False
    requiredGuestFields: list[str] = Field(
        default_factory=lambda: ["name", "email", "phone", "nationality"]
    )
    specialRequestsEnabled: bool = True


class HotelPaymentsConfig(BaseModel):
    depositType: str = "first-night"
    captureMode: str = "automatic"
    refundApprovalRisk: str = "R2"


class HotelCancellationConfig(BaseModel):
    defaultPolicyRef: str = "page://cancellation-policy"
    freeCancellationHours: int = 72
    noShowCharge: str = "first-night"


class HotelOperationsConfig(BaseModel):
    housekeeping: bool = True
    maintenance: bool = True
    lostAndFound: bool = True
    guestRequests: bool = True
    roomStatusWorkflow: list[str] = Field(
        default_factory=lambda: [
            "vacant-clean", "vacant-dirty", "occupied",
            "inspection", "out-of-order",
        ]
    )


class HotelNotificationsConfig(BaseModel):
    bookingConfirmation: bool = True
    preArrival: bool = True
    checkInReminder: bool = True
    postStayFeedback: bool = True


class HotelAnalyticsConfig(BaseModel):
    metrics: list[str] = Field(
        default_factory=lambda: ["occupancy", "adr", "revpar"]
    )


class HotelGovernanceConfig(BaseModel):
    requiredCapabilities: list[str] = Field(default_factory=list)
    rateOverrideRisk: str = "R2"
    productionContentRisk: str = "R3"


class HotelConfiguration(BaseModel):
    property: HotelPropertyConfig = Field(default_factory=HotelPropertyConfig)
    inventory: HotelInventoryConfig = Field(default_factory=HotelInventoryConfig)
    rates: HotelRatesConfig = Field(default_factory=HotelRatesConfig)
    booking: HotelBookingConfig = Field(default_factory=HotelBookingConfig)
    payments: HotelPaymentsConfig = Field(default_factory=HotelPaymentsConfig)
    cancellation: HotelCancellationConfig = Field(default_factory=HotelCancellationConfig)
    operations: HotelOperationsConfig = Field(default_factory=HotelOperationsConfig)
    notifications: HotelNotificationsConfig = Field(default_factory=HotelNotificationsConfig)
    analytics: HotelAnalyticsConfig = Field(default_factory=HotelAnalyticsConfig)
    governance: HotelGovernanceConfig = Field(default_factory=HotelGovernanceConfig)


# ── 2.4 Clinic Configuration (proposed — not yet production) ───────


class ClinicServicesConfig(BaseModel):
    catalogEnabled: bool = True
    publicPricing: bool = True
    durationRequired: bool = True
    clinicalClaimsReviewRequired: bool = True


class ClinicPractitionersConfig(BaseModel):
    profilesEnabled: bool = True
    registrationRefRequired: bool = True
    specialtiesRequired: bool = True
    publicScheduleVisible: bool = False


class ClinicAppointmentsConfig(BaseModel):
    onlineRequestEnabled: bool = True
    instantConfirmation: bool = False
    slotHoldMinutes: int = 10
    minimumLeadMinutes: int = 120
    maximumAdvanceDays: int = 60
    cancellationHours: int = 12
    statuses: list[str] = Field(
        default_factory=lambda: [
            "requested", "confirmed", "checked-in", "in-progress",
            "completed", "cancelled", "no-show",
        ]
    )


class ClinicPatientIntakeConfig(BaseModel):
    enabled: bool = True
    minimumNecessaryData: bool = True
    medicalHistoryInBlueprint: bool = False
    consentRequired: bool = True


class ClinicCommunicationsConfig(BaseModel):
    appointmentConfirmation: bool = True
    reminderHours: list[int] = Field(default_factory=lambda: [24, 2])
    clinicalAdviceByAutomation: bool = False
    marketingOptInDefault: bool = False


class ClinicPrivacyConfig(BaseModel):
    sensitiveDataClassification: str = "restricted-health"
    retentionPolicyRef: str = "policy://clinic/patient-data"
    auditAllReads: bool = True
    exportApprovalRequired: bool = True


class ClinicEmergencyConfig(BaseModel):
    noticeRequired: bool = True
    emergencyNumber: str = "112"
    onlineDiagnosisAllowed: bool = False


class ClinicAnalyticsConfig(BaseModel):
    metrics: list[str] = Field(
        default_factory=lambda: [
            "appointment-requests", "confirmation-rate", "no-show-rate",
        ]
    )
    excludePatientIdentity: bool = True


class ClinicGovernanceConfig(BaseModel):
    requiredCapabilities: list[str] = Field(default_factory=list)
    appointmentChangeRisk: str = "R1"
    clinicalContentRisk: str = "R3"
    patientExportRisk: str = "R3"


class ClinicConfiguration(BaseModel):
    services: ClinicServicesConfig = Field(default_factory=ClinicServicesConfig)
    practitioners: ClinicPractitionersConfig = Field(default_factory=ClinicPractitionersConfig)
    appointments: ClinicAppointmentsConfig = Field(default_factory=ClinicAppointmentsConfig)
    patientIntake: ClinicPatientIntakeConfig = Field(default_factory=ClinicPatientIntakeConfig)
    communications: ClinicCommunicationsConfig = Field(default_factory=ClinicCommunicationsConfig)
    privacy: ClinicPrivacyConfig = Field(default_factory=ClinicPrivacyConfig)
    emergency: ClinicEmergencyConfig = Field(default_factory=ClinicEmergencyConfig)
    analytics: ClinicAnalyticsConfig = Field(default_factory=ClinicAnalyticsConfig)
    governance: ClinicGovernanceConfig = Field(default_factory=ClinicGovernanceConfig)


# ── Vertical Blueprint Config Wrappers ─────────────────────────────


class CMSBlueprintConfig(BaseModel):
    schemaVersion: str = "1.0.0"
    configuration: CMSConfiguration = Field(default_factory=CMSConfiguration)
    stateRefs: dict[str, str] = Field(default_factory=lambda: {
        "pages": "site_pages",
        "pageRevisions": "site_page_revisions",
        "changeSets": "studio_change_sets",
        "menus": "cms_menus",
        "forms": "forms",
        "media": "media",
        "sectionRegistry": "studio_section_registry",
    })


class CommerceBlueprintConfig(BaseModel):
    schemaVersion: str = "1.0.0"
    configuration: CommerceConfiguration = Field(default_factory=CommerceConfiguration)
    stateRefs: dict[str, str] = Field(default_factory=lambda: {
        "products": "commerce_products",
        "categories": "commerce_categories",
        "attributes": "commerce_attribute_definitions",
        "inventory": "commerce_inventory",
        "orders": "commerce_orders",
        "fulfillments": "commerce_fulfillments",
        "payments": "commerce_payments",
    })


class HotelBlueprintConfig(BaseModel):
    schemaVersion: str = "1.0.0-proposed"
    configuration: HotelConfiguration = Field(default_factory=HotelConfiguration)
    stateRefs: dict[str, str] = Field(default_factory=lambda: {
        "properties": "hotel_property_profiles",
        "roomTypes": "hotel_room_types",
        "rooms": "hotel_rooms",
        "availability": "hotel_availability",
        "bookings": "hotel_bookings",
        "housekeeping": "hotel_housekeeping",
        "maintenance": "hotel_maintenance",
        "guestRequests": "hotel_guest_requests",
    })


class ClinicBlueprintConfig(BaseModel):
    schemaVersion: str = "1.0.0-proposed"
    configuration: ClinicConfiguration = Field(default_factory=ClinicConfiguration)
    stateRefs: dict[str, str] = Field(default_factory=lambda: {
        "services": "clinic_services",
        "practitioners": "clinic_practitioners",
        "availability": "clinic_practitioner_availability",
        "appointments": "clinic_appointments",
        "consents": "clinic_patient_consents",
        "communications": "clinic_communications",
        "audit": "clinic_access_audit",
    })


# ── Top-Level Blueprint Models ─────────────────────────────────────

# Re-define ExperienceConfig with typed public/admin (replaces old dict-based one from Phase 1)


class ExperienceConfig(BaseModel):
    public: PublicExperienceConfig = Field(default_factory=PublicExperienceConfig)
    admin: AdminExperienceConfig = Field(default_factory=AdminExperienceConfig)


class TravelBlueprintConfig(BaseModel):
    schemaVersion: str = "1.0.0"
    configuration: dict[str, Any] = Field(default_factory=dict)
    stateRefs: dict[str, str] = Field(default_factory=lambda: {
        "locations": "travel_locations", "hotels": "hotels",
        "activities": "activities", "transfers": "transfers",
        "packages": "travel_packages", "itineraryDays": "travel_itinerary_days",
        "departures": "travel_departures", "leads": "travel_leads",
    })


class VerticalConfig(BaseModel):
    """Typed vertical containers, including Travel's existing configuration.
    Extra fields retain migration compatibility with real_estate/school/lms."""
    cms: CMSBlueprintConfig | None = None
    commerce: CommerceBlueprintConfig | None = None
    hotel: HotelBlueprintConfig | None = None
    travel: TravelBlueprintConfig | None = None
    clinic: ClinicBlueprintConfig | None = None
    model_config = ConfigDict(extra="allow")


class BlueprintV2(BaseModel):
    metadata: BlueprintMetadata = Field(default_factory=BlueprintMetadata)
    tenant: TenantConfig
    business: BusinessProfile
    platform: PlatformConfig = Field(default_factory=PlatformConfig)
    experience: ExperienceConfig = Field(default_factory=ExperienceConfig)
    localization: LocalizationConfig = Field(default_factory=LocalizationConfig)
    seo: SeoConfig = Field(default_factory=SeoConfig)
    integrations: IntegrationConfig = Field(default_factory=IntegrationConfig)
    verticals: VerticalConfig = Field(default_factory=VerticalConfig)
    aiContext: AiContextConfig = Field(default_factory=AiContextConfig)
    audit: BlueprintAudit = Field(default_factory=BlueprintAudit)
    enabled_modules: list[str] = Field(default_factory=list)
    enabled_features: list[str] = Field(default_factory=list)
    operatingDecisions: dict[str, Any] = Field(default_factory=dict)
    admin_navigation_order: list[str] = Field(default_factory=list)
    permalinkDetails: dict[str, Any] = Field(default_factory=dict)
    features: dict[str, Any] = Field(default_factory=dict)
    features_gated: bool = True
    feature_gating_version: int = 2
    model_config = ConfigDict(extra="allow")


class BlueprintSectionPatch(BaseModel):
    expectedVersion: int = Field(ge=1)
    value: dict[str, Any]


class BlueprintRollbackRequest(BaseModel):
    expectedVersion: int = Field(ge=1)
    targetVersion: int = Field(ge=1)


class BlueprintMigrationResult(BaseModel):
    blueprint: BlueprintV2
    warnings: list[str] = Field(default_factory=list)
