from datetime import date, datetime
from typing import Any, Literal

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, field_validator

class RegisterRequest(BaseModel):
    email: str
    name: str | None = Field(default=None, min_length=3, max_length=255)
    password: str = Field(min_length=6)
    tenant_slug:str | None = None
    role: str | None = None
    istenantowner: bool = False
    name: str | None = None
    first_name:str | None = None
    last_name:str | None = None
    agency_slug:str | None = None
    agency_id:str | None = None


class UpdateProfileRequest(BaseModel):
    id: str | None = None
    email: str | None = None
    password: str | None = None
    name: str | None = None
    first_name:str | None = None
    last_name:str | None = None
    addresses: list[Any] | None = None
    wishlist: list[Any] | None = None


class LoginRequest(BaseModel):
    email: str
    password: str
    tenant_slug: str | None = None
    login_surface: str | None = None


class MagicLoginRequest(BaseModel):
    user_id: str


class SendWhatsAppCodeRequest(BaseModel):
    code: str = Field(min_length=6, max_length=6, pattern=r"^\d{6}$")
    sender_mobile_number: str = Field(min_length=8, max_length=32)
    receiver_mobile_number: str = Field(min_length=8, max_length=32)


class CreateAgencyRequest(BaseModel):
    slug: str = Field(min_length=3, max_length=120)
    name: str = Field(min_length=2, max_length=255)
    region: str = Field(default="in", min_length=2, max_length=32)
    owner_user_id: str = Field(min_length=3, max_length=255)
    password: str = Field(min_length=10, max_length=255)

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "slug": "demo-agency",
                "name": "Demo Agency",
                "region": "in",
                "owner_user_id": "owner@company.com",
                "password": "agency-password-123",
            }
        }
    )


class LanguageAndCurrencyModel(BaseModel):
    available: list[dict[str, Any]] = Field(default_factory=list)
    default: str | None = None

class LocalizationModel(BaseModel):
    languages: LanguageAndCurrencyModel | None = None
    currency: LanguageAndCurrencyModel | None = None


class CreateTenantRequest(BaseModel):
    agency_slug: str = Field(default="kalpzero-agency", min_length=3, max_length=120)

    @field_validator("agency_slug", mode="before")
    @classmethod
    def default_creation_agency(cls, value):
        if value is None or isinstance(value, str) and not value.strip():
            return "kalpzero-agency"
        return value

    slug: str = Field(min_length=3, max_length=120)
    display_name: str = Field(min_length=2, max_length=255)
    infra_mode: str = Field(pattern="^(shared|dedicated)$")
    vertical_pack: str = Field(min_length=2, max_length=32)
    business_type: str | None = None
    admin_email: str | None = None
    adminPassword: str | None = Field(default=None, min_length=6)
    templates: list[dict[str, Any]] = Field(default_factory=list)
    toneTags: list[dict[str, Any]] = Field(default_factory=list)
    primaryGoal: dict[str, Any] | None = None
    masterPrompt: str | None = None
    primary_domains: list[str] = Field(
        default_factory=list,
        validation_alias=AliasChoices("primary_domains", "primaryDomain"),
    )
    languages: list[str] = Field(default_factory=list)
    primary_language: str | None = None
    feature_flags: list[str] = Field(default_factory=list)
    dedicated_profile_id: str | None = None
    businessProfile: dict[str, Any] = None
    brandAssets: dict[str, Any] = None
    brandValue: dict[str, Any] = None
    localization: LocalizationModel | None = None
    commerce : dict[str, Any] = None
    mediaConfiguration: dict[str, Any] | None = None
    enabledModules: list[str] = Field(default_factory=list)
    business_blueprint: dict[str, Any] | None = None
    jobs: dict[str, Any] | None = None
    website_seed: dict[str, Any] | None = None


class ProvisionWebsiteRequest(BaseModel):
    repository_url: str = Field(
        ...,
        description="The complete GitHub repository URL to deploy from",
        validation_alias=AliasChoices("repository_url", "repositoryUrl")
    )
    primary_domains: list[str] = Field(
        default_factory=list,
        validation_alias=AliasChoices("primary_domains", "primaryDomain"),
    )


class UpdateTenantDeploymentRequest(BaseModel):
    repo_name: str | None = Field(
        default=None,
        validation_alias=AliasChoices("repo_name", "repoName", "projectName", "project_name"),
    )
    repo_url: str | None = Field(
        default=None,
        validation_alias=AliasChoices("repo_url", "repoUrl", "repositoryUrl", "repository_url"),
    )
    production_url: str | None = Field(
        default=None,
        validation_alias=AliasChoices("production_url", "productionUrl"),
    )
    deployment_url: str | None = Field(
        default=None,
        validation_alias=AliasChoices("deployment_url", "deploymentUrl"),
    )
    vercel_project_id: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "vercel_project_id",
            "vercelProjectId",
            "projectId",
            "project_id",
        ),
    )
    vercel_project_name: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "vercel_project_name",
            "vercelProjectName",
        ),
    )
    provider: str | None = None
    status: str | None = None
    last_error: str | None = None
    metadata: dict[str, Any] | None = None



class ConnectTenantVercelRequest(BaseModel):
    token: str = Field(
        min_length=20,
        max_length=400,
        validation_alias=AliasChoices("token", "vercelToken", "vercel_token"),
    )


class ConnectTenantGithubRequest(BaseModel):
    token: str = Field(
        min_length=20,
        max_length=400,
        validation_alias=AliasChoices("token", "githubToken", "github_token"),
    )


class CreateTenantVercelProjectRequest(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=120)
    repository_url: str = Field(
        ...,
        min_length=8,
        max_length=2048,
        validation_alias=AliasChoices(
            "repository_url",
            "repositoryUrl",
            "repo_url",
            "repoUrl",
        ),
    )
    root_directory: str | None = Field(
        default=None,
        max_length=255,
        validation_alias=AliasChoices("root_directory", "rootDirectory"),
    )
    team_id: str | None = Field(
        default=None,
        max_length=255,
        validation_alias=AliasChoices("team_id", "teamId"),
    )
    environment_variables: dict[str, str] | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "environment_variables",
            "environmentVariables",
            "envVars",
            "env_vars",
            "env",
        ),
    )


class UpdateTenantRequest(BaseModel):
    vertical_packs: str | None = Field(default=None, max_length=120, pattern=r'^(portfolio|cms|hotel|travel|commerce|ecommerce|rental)(,(portfolio|cms|hotel|travel|commerce|ecommerce|rental))*$')
    agency_id: str | None = None
    slug: str | None = Field(default=None, min_length=2, max_length=255)
    display_name: str | None = Field(default=None, min_length=2, max_length=255)
    feature_flags: list[str] | None = Field(default_factory=list)
    dedicated_profile_id: str | None = None
    mongo_db_name: str | None = None
    business_type: str | None = None
    admin_email: str | None = None


class CreateImportSourceRequest(BaseModel):
    name: str = Field(min_length=2, max_length=255)
    source_type: str = Field(min_length=2, max_length=32)
    connection_profile_key: str = Field(min_length=3, max_length=255)
    vertical_pack: str = Field(min_length=2, max_length=32)
    config: dict[str, object] = Field(default_factory=dict)


class CreateImportJobRequest(BaseModel):
    source_id: str = Field(min_length=3, max_length=36)
    mode: str = Field(pattern="^(dry_run|execute)$")


class AnalyzeBusinessDnaRequest(BaseModel):
    url: str = Field(min_length=3, max_length=2048)


class PhotoshootBootstrapRequest(BaseModel):
    source_url: str | None = Field(
        default=None,
        max_length=2048,
        validation_alias=AliasChoices("sourceUrl", "source_url"),
    )


class PhotoshootGenerateRequest(BaseModel):
    prompt: str = Field(min_length=4, max_length=4000)
    reference_image: str | None = Field(
        default=None,
        validation_alias=AliasChoices("referenceImage", "reference_image"),
    )
    reference_images: list[str] = Field(
        default_factory=list,
        validation_alias=AliasChoices("referenceImages", "reference_images"),
    )
    size: str = Field(default="1536x1024", pattern="^(1024x1024|1024x1536|1536x1024|auto)$")
    quality: str = Field(default="high", pattern="^(low|medium|high|auto)$")
    shot_mode: str = Field(
        default="single",
        pattern="^(single|angle_pack)$",
        validation_alias=AliasChoices("shotMode", "shot_mode"),
    )
    angle_guidance: str | None = Field(
        default=None,
        max_length=1200,
        validation_alias=AliasChoices("angleGuidance", "angle_guidance"),
    )
    view_angles: list[str] = Field(
        default_factory=list,
        validation_alias=AliasChoices("viewAngles", "view_angles"),
    )


class CreateHotelPropertyRequest(BaseModel):
    name: str = Field(min_length=2, max_length=255)
    code: str = Field(min_length=2, max_length=64)
    city: str = Field(min_length=2, max_length=120)
    country: str = Field(min_length=2, max_length=120)
    timezone: str = Field(min_length=2, max_length=64)


class CreateHotelRoomTypeRequest(BaseModel):
    property_id: str = Field(min_length=3, max_length=36)
    name: str = Field(min_length=2, max_length=255)
    code: str = Field(min_length=2, max_length=64)
    category: str | None = Field(default=None, max_length=120)
    bed_type: str | None = Field(default=None, max_length=120)
    occupancy: int = Field(ge=1, le=10)
    room_size_sqm: int | None = Field(default=None, ge=1, le=1000)
    base_rate_minor: int = Field(ge=0)
    extra_bed_price_minor: int = Field(default=0, ge=0)
    refundable: bool = True
    currency: str = Field(default="INR", min_length=3, max_length=8)
    amenity_ids: list[str] = Field(default_factory=list)


class CreateHotelRoomRequest(BaseModel):
    property_id: str = Field(min_length=3, max_length=36)
    room_type_id: str = Field(min_length=3, max_length=36)
    room_number: str = Field(min_length=1, max_length=32)
    status: str = Field(default="available", pattern="^(available|dirty|blocked|occupied|maintenance)$")
    occupancy_status: str | None = Field(default=None, pattern="^(vacant|occupied)$")
    housekeeping_status: str | None = Field(default=None, pattern="^(clean|dirty|inspected|dnd)$")
    sell_status: str | None = Field(default=None, pattern="^(sellable|blocked|maintenance|out_of_order)$")
    is_active: bool = True
    feature_tags: list[str] = Field(default_factory=list)
    notes: str | None = None
    last_cleaned_at: str | None = Field(default=None, max_length=64)
    floor_label: str | None = Field(default=None, max_length=64)


class CreateHotelMealPlanRequest(BaseModel):
    property_id: str = Field(min_length=3, max_length=36)
    code: str = Field(min_length=2, max_length=32)
    name: str = Field(min_length=2, max_length=255)
    description: str | None = None
    price_per_person_per_night_minor: int = Field(default=0, ge=0)
    currency: str = Field(default="INR", min_length=3, max_length=8)
    included_meals: list[str] = Field(default_factory=list)
    is_active: bool = True


class CreateHotelGuestProfileRequest(BaseModel):
    first_name: str = Field(min_length=1, max_length=120)
    last_name: str = Field(min_length=1, max_length=120)
    email: str = Field(min_length=3, max_length=255)
    phone: str = Field(min_length=5, max_length=32)
    nationality: str | None = Field(default=None, max_length=120)
    loyalty_tier: str | None = Field(default=None, max_length=64)
    vip: bool = False
    preferred_room_type_id: str | None = Field(default=None, min_length=3, max_length=36)
    dietary_preference: str | None = Field(default=None, max_length=120)
    company_name: str | None = Field(default=None, max_length=255)
    identity_document_number: str | None = Field(default=None, max_length=120)
    notes: str | None = None


class HotelSeasonalRateOverrideRequest(BaseModel):
    season_name: str = Field(min_length=2, max_length=120)
    start_date: date
    end_date: date
    price_minor: int = Field(ge=0)


class CreateHotelRatePlanRequest(BaseModel):
    property_id: str = Field(min_length=3, max_length=36)
    room_type_id: str = Field(min_length=3, max_length=36)
    label: str = Field(min_length=2, max_length=255)
    currency: str = Field(default="INR", min_length=3, max_length=8)
    weekend_enabled: bool = False
    weekend_rate_minor: int | None = Field(default=None, ge=0)
    seasonal_overrides: list[HotelSeasonalRateOverrideRequest] = Field(default_factory=list)
    is_active: bool = True


class CreateHotelAvailabilityRuleRequest(BaseModel):
    property_id: str = Field(min_length=3, max_length=36)
    room_type_id: str = Field(min_length=3, max_length=36)
    total_units: int = Field(ge=1, le=10000)
    available_units_snapshot: int | None = Field(default=None, ge=0, le=10000)
    minimum_stay_nights: int = Field(default=1, ge=1, le=365)
    maximum_stay_nights: int = Field(default=30, ge=1, le=365)
    blackout_dates: list[str] = Field(default_factory=list)
    is_active: bool = True


class CreateHotelReservationRequest(BaseModel):
    property_id: str = Field(min_length=3, max_length=36)
    room_type_id: str = Field(min_length=3, max_length=36)
    room_id: str | None = Field(default=None, min_length=3, max_length=36)
    meal_plan_id: str | None = Field(default=None, min_length=3, max_length=36)
    booking_reference: str | None = Field(default=None, max_length=64)
    booking_source: str | None = Field(default=None, max_length=64)
    guest_customer_id: str = Field(min_length=2, max_length=120)
    guest_name: str | None = Field(default=None, max_length=255)
    check_in_date: date
    check_out_date: date
    status: str = Field(default="reserved", pattern="^(pending|reserved)$")
    special_requests: str | None = None
    early_check_in: bool = False
    late_check_out: bool = False
    total_amount_minor: int = Field(default=0, ge=0)
    currency: str = Field(default="INR", min_length=3, max_length=8)
    adults: int = Field(default=1, ge=1, le=10)
    children: int = Field(default=0, ge=0, le=10)


class CreateHotelFolioChargeRequest(BaseModel):
    category: str = Field(
        pattern="^(reservation_base|room_revenue|meal_plan|tax|fee|add_on|incidental|discount)$"
    )
    label: str = Field(min_length=2, max_length=255)
    service_date: date
    quantity: int = Field(default=1, ge=1, le=1000)
    unit_amount_minor: int = Field(ge=0)
    tax_amount_minor: int = Field(default=0, ge=0)
    notes: str | None = None


class CreateHotelPaymentRequest(BaseModel):
    amount_minor: int = Field(ge=1)
    payment_method: str = Field(pattern="^(cash|card|upi|bank_transfer|wallet|other)$")
    reference: str | None = Field(default=None, max_length=120)
    notes: str | None = None


class CreateHotelRefundRequest(BaseModel):
    payment_id: str = Field(min_length=3, max_length=36)
    amount_minor: int = Field(ge=1)
    reason: str = Field(min_length=2, max_length=255)
    reference: str | None = Field(default=None, max_length=120)


class CreateHotelGuestDocumentRequest(BaseModel):
    document_kind: str = Field(pattern="^(passport|national_id|drivers_license|visa|other)$")
    document_number: str = Field(min_length=2, max_length=120)
    issuing_country: str | None = Field(default=None, max_length=120)
    expires_on: date | None = None
    verification_status: str = Field(default="pending", pattern="^(pending|verified|rejected)$")
    storage_key: str | None = Field(default=None, max_length=255)
    notes: str | None = None


class CreateHotelStaffMemberRequest(BaseModel):
    property_id: str = Field(min_length=3, max_length=36)
    staff_code: str = Field(min_length=2, max_length=64)
    first_name: str = Field(min_length=1, max_length=120)
    last_name: str = Field(min_length=1, max_length=120)
    role: str = Field(min_length=2, max_length=120)
    department: str = Field(min_length=2, max_length=120)
    phone: str | None = Field(default=None, max_length=32)
    email: str | None = Field(default=None, max_length=255)
    employment_status: str = Field(default="active", pattern="^(active|inactive|notice)$")
    is_active: bool = True


class CreateHotelShiftRequest(BaseModel):
    property_id: str = Field(min_length=3, max_length=36)
    staff_member_id: str = Field(min_length=3, max_length=36)
    shift_date: date
    shift_kind: str = Field(pattern="^(morning|evening|night|general)$")
    start_time: str = Field(pattern="^([01]\\d|2[0-3]):[0-5]\\d$")
    end_time: str = Field(pattern="^([01]\\d|2[0-3]):[0-5]\\d$")
    status: str = Field(default="scheduled", pattern="^(scheduled|checked_in|completed|missed)$")
    notes: str | None = None


class CreateHotelNightAuditRequest(BaseModel):
    property_id: str = Field(min_length=3, max_length=36)
    audit_date: date


class CreateHotelRoomMoveRequest(BaseModel):
    to_room_id: str = Field(min_length=3, max_length=36)
    reason: str = Field(min_length=2, max_length=255)


class HotelAmenityEntryRequest(BaseModel):
    id: str = Field(min_length=1, max_length=120)
    label: str = Field(min_length=1, max_length=255)
    icon: str | None = Field(default=None, max_length=120)
    description: str | None = None


class HotelAmenityCategoryRequest(BaseModel):
    key: str = Field(min_length=1, max_length=120)
    label: str = Field(min_length=1, max_length=255)
    amenities: list[HotelAmenityEntryRequest] = Field(default_factory=list)


class UpsertHotelPropertyProfileRequest(BaseModel):
    property_id: str = Field(min_length=3, max_length=36)
    brand_name: str = Field(min_length=2, max_length=255)
    hero_title: str = Field(min_length=2, max_length=255)
    hero_summary: str | None = None
    description: str | None = None
    address_line_1: str | None = None
    address_line_2: str | None = None
    city: str | None = Field(default=None, max_length=120)
    state: str | None = Field(default=None, max_length=120)
    country: str | None = Field(default=None, max_length=120)
    postal_code: str | None = Field(default=None, max_length=32)
    contact_phone: str | None = Field(default=None, max_length=32)
    contact_email: str | None = Field(default=None, max_length=255)
    website: str | None = Field(default=None, max_length=255)
    check_in_time: str | None = Field(default=None, max_length=32)
    check_out_time: str | None = Field(default=None, max_length=32)
    star_rating: int | None = Field(default=None, ge=1, le=7)
    highlights: list[str] = Field(default_factory=list)
    gallery_urls: list[str] = Field(default_factory=list)
    policies: list[str] = Field(default_factory=list)


class UpsertHotelAmenityCatalogRequest(BaseModel):
    property_id: str = Field(min_length=3, max_length=36)
    categories: list[HotelAmenityCategoryRequest] = Field(default_factory=list)


class HotelNearbyPlaceRequest(BaseModel):
    name: str = Field(min_length=2, max_length=255)
    kind: str = Field(min_length=2, max_length=120)
    distance_km: float = Field(ge=0)
    travel_minutes: int = Field(ge=0, le=10000)
    summary: str | None = None


class UpsertHotelNearbyPlacesRequest(BaseModel):
    property_id: str = Field(min_length=3, max_length=36)
    places: list[HotelNearbyPlaceRequest] = Field(default_factory=list)


class HotelReservationStatusRequest(BaseModel):
    status: str = Field(pattern="^(reserved|checked_in|checked_out|cancelled|no_show)$")


class HotelReservationAssignmentRequest(BaseModel):
    room_id: str = Field(min_length=3, max_length=36)


class CreateHotelHousekeepingTaskRequest(BaseModel):
    property_id: str = Field(min_length=3, max_length=36)
    room_id: str = Field(min_length=3, max_length=36)
    priority: str = Field(default="medium", pattern="^(low|medium|high)$")
    notes: str | None = None
    assigned_staff_id: str | None = Field(default=None, min_length=3, max_length=36)
    assigned_to: str | None = Field(default=None, max_length=255)


class HotelHousekeepingStatusRequest(BaseModel):
    status: str = Field(pattern="^(pending|in_progress|completed)$")


class CreateHotelMaintenanceTicketRequest(BaseModel):
    property_id: str = Field(min_length=3, max_length=36)
    room_id: str | None = Field(default=None, min_length=3, max_length=36)
    title: str = Field(min_length=2, max_length=255)
    description: str | None = None
    priority: str = Field(default="medium", pattern="^(low|medium|high|critical)$")
    assigned_staff_id: str | None = Field(default=None, min_length=3, max_length=36)
    assigned_to: str | None = Field(default=None, max_length=255)


class HotelMaintenanceStatusRequest(BaseModel):
    status: str = Field(pattern="^(open|in_progress|resolved|cancelled)$")


class CreateCommerceCategoryRequest(BaseModel):
    name: str = Field(min_length=2, max_length=255)
    slug: str = Field(min_length=2, max_length=120)
    type: str = "standard"
    parentId: str | None = Field(default=None, min_length=3, max_length=36)
    description: str = ""
    pageStatus: str = "published"
    bannerImageUrl: str | None = ""
    metaTitle: str | None = ""
    metaDescription: str | None = ""


class UpdateCommerceCategoryRequest(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=255)
    slug: str | None = Field(default=None, min_length=2, max_length=120)
    type: str | None = None
    parentId: str | None = Field(default=None, min_length=3, max_length=36)
    description: str | None = None
    pageStatus: str | None = None
    bannerImageUrl: str | None = None
    metaTitle: str | None = None
    metaDescription: str | None = None


class CreateCommerceManufacturerRequest(BaseModel):
    name: str = Field(min_length=2, max_length=255)
    slug: str = Field(min_length=2, max_length=120)
    code: str = Field(min_length=2, max_length=120)
    description: str | None = None
    status: str = Field(default="active", pattern="^(active|archived)$")


class UpdateCommerceManufacturerRequest(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=255)
    slug: str | None = Field(default=None, min_length=2, max_length=120)
    code: str | None = Field(default=None, min_length=2, max_length=120)
    description: str | None = None
    status: str | None = Field(default=None, pattern="^(active|archived)$")


class CreateCommerceVendorRequest(BaseModel):
    name: str = Field(min_length=2, max_length=255)
    slug: str = Field(min_length=2, max_length=120)
    code: str = Field(min_length=2, max_length=120)
    description: str | None = None
    contact_name: str | None = Field(default=None, max_length=255)
    contact_email: str | None = Field(default=None, max_length=255)
    contact_phone: str | None = Field(default=None, max_length=64)
    status: str = Field(default="active", pattern="^(active|archived)$")


class CreateCommerceCollectionRequest(BaseModel):
    name: str = Field(min_length=2, max_length=255)
    slug: str = Field(min_length=2, max_length=120)
    description: str | None = None
    status: str = Field(default="active", pattern="^(active|archived)$")
    sort_order: int = Field(default=0, ge=0, le=100000)


class CreateCommerceWarehouseRequest(BaseModel):
    name: str = Field(min_length=2, max_length=255)
    slug: str = Field(min_length=2, max_length=120)
    code: str = Field(min_length=2, max_length=120)
    city: str | None = Field(default=None, max_length=120)
    country: str | None = Field(default=None, max_length=120)
    status: str = Field(default="active", pattern="^(active|inactive)$")
    is_default: bool = False


class CreateCommerceStockAdjustmentRequest(BaseModel):
    variant_id: str = Field(min_length=3, max_length=36)
    quantity_delta: int
    notes: str | None = None
    low_stock_threshold: int | None = Field(default=None, ge=0)


class CommerceTaxRuleRequest(BaseModel):
    label: str = Field(min_length=1, max_length=120)
    rate_basis_points: int = Field(ge=0, le=100000)


class CreateCommerceTaxProfileRequest(BaseModel):
    name: str = Field(min_length=2, max_length=255)
    code: str = Field(min_length=2, max_length=120)
    description: str | None = None
    prices_include_tax: bool = False
    rules: list[CommerceTaxRuleRequest] = Field(min_length=1)
    status: str = Field(default="active", pattern="^(active|archived)$")


class CommercePriceListItemRequest(BaseModel):
    variant_id: str = Field(min_length=3, max_length=36)
    price_minor: int = Field(ge=0)


class CreateCommercePriceListRequest(BaseModel):
    name: str = Field(min_length=2, max_length=255)
    slug: str = Field(min_length=2, max_length=120)
    currency: str = Field(default="INR", min_length=3, max_length=8)
    customer_segment: str | None = Field(default=None, max_length=120)
    description: str | None = None
    status: str = Field(default="active", pattern="^(active|archived)$")
    items: list[CommercePriceListItemRequest] = Field(min_length=1)


class CreateCommerceCouponRequest(BaseModel):
    code: str = Field(min_length=2, max_length=120)
    description: str | None = None
    discount_type: str = Field(pattern="^(fixed|percent)$")
    discount_value: int = Field(ge=0)
    minimum_subtotal_minor: int = Field(default=0, ge=0)
    maximum_discount_minor: int | None = Field(default=None, ge=0)
    applicable_category_ids: list[str] = Field(default_factory=list)
    applicable_variant_ids: list[str] = Field(default_factory=list)
    status: str = Field(default="active", pattern="^(active|archived)$")


class CreateCommercePaymentRequest(BaseModel):
    amount_minor: int = Field(ge=1)
    provider: str | None = Field(default=None, max_length=120)
    payment_method: str = Field(pattern="^(cash|card|upi|bank_transfer|wallet|other)$")
    status: str = Field(default="captured", pattern="^(authorized|captured|failed)$")
    reference: str | None = Field(default=None, max_length=120)
    notes: str | None = None


class CreateCommerceRefundRequest(BaseModel):
    payment_id: str = Field(min_length=3, max_length=36)
    amount_minor: int = Field(ge=1)
    reason: str = Field(min_length=2, max_length=255)
    reference: str | None = Field(default=None, max_length=120)


class CreateCommerceReturnLineRequest(BaseModel):
    order_line_id: str = Field(min_length=3, max_length=36)
    quantity: int = Field(ge=1)
    resolution_type: str = Field(pattern="^(refund|exchange)$")
    replacement_variant_id: str | None = Field(default=None, min_length=3, max_length=36)
    restock_on_receive: bool = True
    notes: str | None = None


class CreateCommerceReturnRequest(BaseModel):
    reason_summary: str = Field(min_length=2, max_length=255)
    notes: str | None = None
    lines: list[CreateCommerceReturnLineRequest] = Field(min_length=1)


class CommerceReturnStatusRequest(BaseModel):
    status: str = Field(pattern="^(requested|approved|rejected|received|completed|cancelled)$")


class CreateCommerceSettlementRequest(BaseModel):
    provider: str = Field(min_length=2, max_length=120)
    settlement_reference: str | None = Field(default=None, max_length=120)
    currency: str = Field(default="INR", min_length=3, max_length=8)
    status: str = Field(default="reported", pattern="^(draft|reported|reconciled)$")
    payment_ids: list[str] = Field(default_factory=list)
    refund_ids: list[str] = Field(default_factory=list)
    fees_minor: int = Field(default=0, ge=0)
    adjustments_minor: int = 0
    notes: str | None = None


class CommerceSettlementStatusRequest(BaseModel):
    status: str = Field(pattern="^(draft|reported|reconciled|closed|disputed)$")



class CommerceAttributeDeclarationRequest(BaseModel):
    key: str = Field(min_length=1, max_length=120)
    label: str = Field(min_length=1, max_length=255)
    type: str = Field(pattern="^(select|text|number|boolean|multiselect)$")
    options: list[str] = Field(default_factory=list)
    enabled: bool = Field(default=True)


class CreateCommerceAttributeSetRequest(BaseModel):
    name: str = Field(min_length=2)
    key: str = Field(min_length=2)
    appliesTo: str | None = Field(default="product", max_length=64)
    description: str | None = None
    attributes: list[CommerceAttributeDeclarationRequest] = Field(default_factory=list)
    vertical_bindings: list[str] = Field(default_factory=lambda: ["commerce"])


class UpdateCommerceAttributeSetRequest(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=255)
    key: str | None = Field(default=None, min_length=2, max_length=120)
    appliesTo: str | None = Field(default="product", max_length=64)
    description: str | None = None
    attributes: list[CommerceAttributeDeclarationRequest] | None = None
    vertical_bindings: list[str] | None = None



class CommerceAttributeValueRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    attributeId: str = Field(
        min_length=3,
        max_length=36,
        validation_alias=AliasChoices("attributeId", "attribute_id"),
    )
    value: Any | None = None


class CreateCommerceVariantRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    sku: str = Field(min_length=2, max_length=120)
    title: str = Field(
        min_length=2,
        max_length=255,
        validation_alias=AliasChoices("title", "label"),
    )
    price: float = Field(ge=0, validation_alias=AliasChoices("price", "price_minor"))
    currency: str = Field(default="INR", min_length=3, max_length=8)
    stock: int = Field(default=0, ge=0, validation_alias=AliasChoices("stock", "inventory_quantity"))
    attributeValues: list[CommerceAttributeValueRequest] = Field(
        default_factory=list,
        validation_alias=AliasChoices("attributeValues", "attribute_values"),
    )
    compareAtPrice: float | None = Field(
        default=None,
        ge=0,
        validation_alias=AliasChoices("compareAtPrice", "compare_at_price"),
    )
    imageId: str | None = Field(
        default=None,
        max_length=255,
        validation_alias=AliasChoices("imageId", "image_id"),
    )


# class CreateCommerceProductRequest(BaseModel):
#     model_config = ConfigDict(populate_by_name=True)

#     name: str = Field(min_length=2, max_length=255)
#     slug: str = Field(min_length=2, max_length=120)
#     sku: str | None = Field(default=None, max_length=120)
#     description: str | None = None
#     vendorId: str | None = Field(
#         default=None,
#         min_length=3,
#         max_length=36,
#         validation_alias=AliasChoices("vendorId", "vendor_id"),
#     )
#     collectionIds: list[str] = Field(
#         default_factory=list,
#         validation_alias=AliasChoices("collectionIds", "collection_ids"),
#     )
#     attributeSetIds: list[str] = Field(
#         default_factory=list,
#         validation_alias=AliasChoices("attributeSetIds", "attribute_set_ids"),
#     )
#     categoryIds: list[str] = Field(
#         min_length=1,
#         validation_alias=AliasChoices("categoryIds", "category_ids"),
#     )
#     seoTitle: str | None = Field(
#         default=None,
#         max_length=255,
#         validation_alias=AliasChoices("seoTitle", "seo_title"),
#     )
#     seoDescription: str | None = Field(
#         default=None,
#         validation_alias=AliasChoices("seoDescription", "seo_description"),
#     )
#     status: str = Field(default="active", pattern="^(draft|active|archived)$")
#     type: str = Field(default="physical", max_length=64)
#     price: float = Field(default=0.0, ge=0)
#     productAttributes: list[CommerceAttributeValueRequest] = Field(
#         default_factory=list,
#         validation_alias=AliasChoices("productAttributes", "product_attributes"),
#     )
#     variants: list[CreateCommerceVariantRequest] = Field(min_length=1)


from typing import Any
from pydantic import BaseModel, Field, ConfigDict, AliasChoices, field_validator


class PricingRequest(BaseModel):
    price: float = Field(default=0, ge=0)

    compareAtPrice: float | None = Field(
        default=None,
        ge=0,
        validation_alias=AliasChoices("compareAtPrice", "compare_at_price"),
    )

    costPerItem: float | None = Field(
        default=None,
        ge=0,
        validation_alias=AliasChoices("costPerItem", "cost_per_item"),
    )

    chargeTax: bool = Field(
        default=True,
        validation_alias=AliasChoices("chargeTax", "charge_tax"),
    )

    trackQuantity: bool = Field(
        default=True,
        validation_alias=AliasChoices("trackQuantity", "track_quantity"),
    )

    @field_validator("compareAtPrice", "costPerItem", mode="before")
    @classmethod
    def clean_requests_pricing_optional_floats(cls, v: Any) -> Any:
        if v == "" or v is None:
            return None
        return v

    @field_validator("price", mode="before")
    @classmethod
    def clean_requests_pricing_price(cls, v: Any) -> Any:
        if v == "" or v is None:
            return 0.0
        return v


class ProductOptionRequest(BaseModel):
    key: str
    label: str

    values: list[str] = Field(default_factory=list)

    selectedValues: list[str] = Field(
        default_factory=list,
        validation_alias=AliasChoices("selectedValues", "selected_values"),
    )

    useForVariants: bool = Field(
        default=True,
        validation_alias=AliasChoices("useForVariants", "use_for_variants"),
    )

    draftValue: str | None = Field(
        default=None,
        validation_alias=AliasChoices("draftValue", "draft_value"),
    )

    attributeSetId: str | None = Field(
        default=None,
        validation_alias=AliasChoices("attributeSetId", "attribute_set_id"),
    )


class VariantAttributeValueRequest(BaseModel):
    attributeId: str = Field(
        validation_alias=AliasChoices("attributeId", "attribute_id"),
    )

    value: Any


class CreateCommerceVariantRequest(BaseModel):
    id: str | None = None

    title: str | None = None

    optionValues: dict[str, Any] = Field(
        default_factory=dict,
        validation_alias=AliasChoices("optionValues", "option_values"),
    )

    attributeValues: list[VariantAttributeValueRequest] = Field(
        default_factory=list,
        validation_alias=AliasChoices("attributeValues", "attribute_values"),
    )

    sku: str | None = None

    price: float = Field(default=0, ge=0)

    stock: int = Field(default=0, ge=0)

    currency: str = Field(default="INR", max_length=10)

    compareAtPrice: float | None = Field(
        default=None,
        ge=0,
        validation_alias=AliasChoices("compareAtPrice", "compare_at_price"),
    )

    imageId: str | None = Field(
        default=None,
        validation_alias=AliasChoices("imageId", "image_id"),
    )

    status: str = Field(
        default="active",
        pattern="^(draft|active|archived)$",
    )


class ProductGalleryItemRequest(BaseModel):
    id: str

    url: str

    alt: str | None = None

    order: int = Field(default=0, ge=0)


class CreateCommerceProductRequest(BaseModel):
    model_config = ConfigDict(
        populate_by_name=True,
        extra="ignore",
    )
    name: str = Field(min_length=1, max_length=255)
    sku: str | None = Field(
        default=None,
        max_length=120,
    )
    slug: str = Field(
        min_length=1,
        max_length=120,
    )
    description: str | None = None
    status: str = Field(
        default="active",
        pattern="^(draft|active|archived)$",
    )
    type: str = Field(
        default="physical",
        max_length=64,
    )
    categoryIds: list[str] = Field(
        min_length=1,
        validation_alias=AliasChoices("categoryIds", "category_ids"),
    )
    primaryCategoryId: str | None = Field(
        default=None,
        validation_alias=AliasChoices("primaryCategoryId", "primary_category_id"),
    )
    attributeSetIds: list[str] = Field(
        default_factory=list,
        validation_alias=AliasChoices("attributeSetIds", "attribute_set_ids"),
    )
    collectionIds: list[str] = Field(
        default_factory=list,
        validation_alias=AliasChoices("collectionIds", "collection_ids"),
    )
    relatedProductIds: list[str] = Field(
        default_factory=list,
        validation_alias=AliasChoices("relatedProductIds", "related_product_ids"),
    )
    manufacturer: dict[str,str] | None = Field(
        default=None,
        validation_alias=AliasChoices("manufacturer"),
    )
    vendorId: str | None = Field(
        default=None,
        validation_alias=AliasChoices("vendorId", "vendor_id"),
    )
    seoTitle: str | None = Field(
        default=None,
        max_length=255,
        validation_alias=AliasChoices("seoTitle", "seo_title"),
    )
    seoDescription: str | None = Field(
        default=None,
        validation_alias=AliasChoices("seoDescription", "seo_description"),
    )
    price: float | None = Field(
        default=None,
        ge=0,
    )
    pricing: PricingRequest = Field(default_factory=PricingRequest)
    options: list[ProductOptionRequest] = Field(default_factory=list)
    variants: list[CreateCommerceVariantRequest] = Field(default_factory=list)
    gallery: list[ProductGalleryItemRequest] = Field(default_factory=list)
    images: list[Any] | None = None
    primaryImageId: str | None = Field(
        default=None,
        validation_alias=AliasChoices("primaryImageId", "primary_image_id"),
    )
    templateKey: str | None = Field(
        default=None,
        validation_alias=AliasChoices("templateKey", "template_key"),
    )
    formId: str | None = Field(
        default=None,
        validation_alias=AliasChoices("formId", "form_id"),
    )
    tags: list[str] = Field(default_factory=list)


class UpdateCommerceProductRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)
    name: str | None = Field(default=None, min_length=2, max_length=255)
    slug: str | None = Field(default=None, min_length=2, max_length=120)
    sku: str | None = Field(default=None, max_length=120)
    description: str | None = None
    manufacturer: dict[str, str] | None = Field(
        default=None,
        validation_alias=AliasChoices("manufacturer"),
    )
    tags: list[str] | None = Field(
        default=None,
    )
    vendorId: str | None = Field(
        default=None,
        min_length=3,
        max_length=36,
        validation_alias=AliasChoices("vendorId", "vendor_id"),
    )
    collectionIds: list[str] | None = Field(
        default=None,
        validation_alias=AliasChoices("collectionIds", "collection_ids"),
    )
    attributeSetIds: list[str] | None = Field(
        default=None,
        validation_alias=AliasChoices("attributeSetIds", "attribute_set_ids"),
    )
    categoryIds: list[str] | None = Field(
        default=None,
        validation_alias=AliasChoices("categoryIds", "category_ids"),
    )
    seoTitle: str | None = Field(
        default=None,
        max_length=255,
        validation_alias=AliasChoices("seoTitle", "seo_title"),
    )
    seoDescription: str | None = Field(
        default=None,
        validation_alias=AliasChoices("seoDescription", "seo_description"),
    )
    status: str | None = Field(default=None, pattern="^(draft|active|archived)$")
    type: str | None = Field(default=None, max_length=64)
    price: float | None = Field(default=None, ge=0)
    productAttributes: list[CommerceAttributeValueRequest] | None = Field(
        default=None,
        validation_alias=AliasChoices("productAttributes", "product_attributes"),
    )
    options: list[ProductOptionRequest] | None = None
    variants: list[CreateCommerceVariantRequest] | None = None
    gallery: list[ProductGalleryItemRequest] | None = None
    images: list[Any] | None = None
    primaryImageId: str | None = Field(
        default=None,
        validation_alias=AliasChoices("primaryImageId", "primary_image_id"),
    )
    pricing:PricingRequest | None = None


class OrderAddressRequest(BaseModel):
    firstName: str
    lastName: str
    email: str
    phone: str
    addressLine1: str
    addressLine2: str | None = None
    city: str
    state: str
    zipCode: str
    country: str

class OrderPricingRequest(BaseModel):
    subtotal: float
    shipping: float
    discount: float
    tax: float
    total: float

class OrderPaymentRequest(BaseModel):
    method: str
    transactionId: str | None = None
    paymentGatewayResponse: Any | None = None
    paidAt: str | None = None
    paymentStatus: str = "pending"

class OrderShippingRequest(BaseModel):
    method: str | None = None
    carrier: str | None = None
    trackingNumber: str | None = None
    shippedAt: str | None = None
    deliveredAt: str | None = None

class CoupounRequest(BaseModel):
    code: str
    discount: float | None = None
    discountType: str | None = None

class CreateCommerceOrderLineRequest(BaseModel):
    productId: str | None = None
    name: str | None = None
    slug: str | None = None
    sku: str | None = None
    quantity: int | None = None
    price: float | None = None
    compareAtPrice: float | None = None
    variantId: str | None = None
    variantTitle: str | None = None
    selectedOptions: dict[str, str] | None = None
    image: str | None = None
    customization: dict[str, Any] | None = None

class StatusHistory(BaseModel):
    status: str = "pending",
    timestamp: str | None = None,
    

class CreateCommerceOrderRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)
    items: list[CreateCommerceOrderLineRequest] | None = None
    pricing: OrderPricingRequest | None = None
    shippingAddress: OrderAddressRequest | None = None
    billingAddress: OrderAddressRequest | None = None
    payment: OrderPaymentRequest | None = None
    shipping: OrderShippingRequest | None = None
    email: str | None = None
    sessionId: str | None = None
    userId: str | None = None
    statusHistory: list[StatusHistory] | None = None
    currency: str = "INR"
    fulfillmentStatus: str = "unfulfilled"
    notes: str | None = None
    coupon: CoupounRequest | None = None
    orderNumber: str | None = None
    
class OrderVerify(BaseModel):
    transactionId: str | None = None
    method: str | None = None
    paymentGatewayResponse: dict[str, Any] | None = None
    paidAt: str | None = None
    extra: dict[str,Any] | None = None
    gateway_order_id: str | None = None


class VerticalCreate(BaseModel):
    label: str | None = Field(None, examples=["Education Vertical"])
    desc: str | None = Field(None, examples=["Vertical for schools and universities"])
    status: str | None = Field(None, examples=["active"])
    modules: list[str] = Field(default_factory=list, examples=[["lms", "exams"]])


class VerticalUpdate(BaseModel):
    label: str | None = Field(None, examples=["Updated Label"])
    desc: str | None = Field(None, examples=["Updated description"])
    status: str | None = Field(None, examples=["inactive"])
    modules: list[str] | None = Field(None, examples=[["lms", "exams", "certifications"]])


class CommerceOrderStatusRequest(BaseModel):
    statusHistory: list[StatusHistory] | None = None
    fulfillmentStatus: str | None = None
    payment: dict[str, Any] | None = None
    # status: str = Field(pattern="^(draft|placed|paid|fulfilled|cancelled)$")


class CartItemSchema(BaseModel):
    cartItemId: str
    quantity: int = Field(ge=1)
    # The rest of the fields can be dynamic as per the example
    # We use Extra.allow or just dynamic fields
    item_data: dict[str, Any] = Field(default_factory=dict)
    model_config = ConfigDict(extra="allow")


class AddToCartRequest(BaseModel):
    quantity: int = Field(ge=1)
    productId: str | None = None
    variantId: str | None = None
    cartItemId: str | None = None
    expectedRevision: int | None = Field(default=None, ge=0)
    model_config = ConfigDict(extra="allow")


class UpdateCartItemRequest(BaseModel):
    cartItemId: str = Field(min_length=1)
    quantity: int = Field(ge=0)
    expectedRevision: int | None = Field(default=None, ge=1)


class CartContactRequest(BaseModel):
    email: str = Field(min_length=5, max_length=320, pattern=r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
    phone: str | None = Field(default=None, max_length=40)
    marketingConsent: bool = False


class RecoverCartRequest(BaseModel):
    token: str = Field(min_length=20, max_length=4096)


class AbandonedCartSweepRequest(BaseModel):
    inactivity_minutes: int | None = Field(default=None, ge=15, le=60 * 24 * 30)
    limit: int = Field(default=25, ge=1, le=100)
    storefront_url: str | None = Field(default=None, max_length=512)
    coupon_code: str | None = Field(default=None, max_length=64)


class SendCartRecoveryEmailRequest(BaseModel):
    recipient_email: str | None = Field(
        default=None, max_length=320, pattern=r"^[^\s@]+@[^\s@]+\.[^\s@]+$"
    )
    storefront_url: str | None = Field(default=None, max_length=512)
    coupon_code: str | None = Field(default=None, max_length=64)
    custom_message: str | None = Field(default=None, max_length=1000)


class CreateFormRequest(BaseModel):
    model_config = ConfigDict(extra="allow")


class UpdateFormRequest(BaseModel):
    model_config = ConfigDict(extra="allow")


class CreateFormDataRequest(BaseModel):
    model_config = ConfigDict(extra="allow")


class UpdateFormDataRequest(BaseModel):
    model_config = ConfigDict(extra="allow")


class LeadWorkflowUpdateRequest(BaseModel):
    lead_stage: str = Field(pattern="^(new|contacted|qualified|converted|closed_lost)$")
    priority: str = Field(pattern="^(high|medium|low)$")
    interest: str = Field(pattern="^(hot|warm|cold)$")
    owner: str | None = Field(default=None, max_length=160)
    next_follow_up: str | None = Field(default=None, max_length=80)
    remark: str | None = Field(default=None, max_length=2000)


class PublicFormSubmissionRequest(BaseModel):
    data: dict[str, Any]
    honeypot: str | None = Field(default=None, max_length=200)
    metadata: dict[str, Any] = Field(default_factory=dict)
    context: dict[str, Any] = Field(default_factory=dict)
    consent: dict[str, bool] = Field(default_factory=dict)
    idempotencyKey: str | None = Field(default=None, min_length=8, max_length=160)
    model_config = ConfigDict(extra="forbid")


class CreateCommerceFulfillmentLineRequest(BaseModel):
    order_line_id: str = Field(min_length=3, max_length=36)
    quantity: int = Field(ge=1)


class CreateCommerceFulfillmentRequest(BaseModel):
    warehouse_id: str | None = Field(default=None, min_length=3, max_length=36)
    lines: list[CreateCommerceFulfillmentLineRequest] = Field(default_factory=list)


class CommerceFulfillmentStatusRequest(BaseModel):
    status: str = Field(pattern="^(pending_pick|packed|shipped|delivered|cancelled)$")


class CreateCommerceShipmentRequest(BaseModel):
    carrier: str = Field(min_length=2, max_length=120)
    service_level: str | None = Field(default=None, max_length=120)
    tracking_number: str = Field(min_length=3, max_length=120)
    metadata: dict[str, object] = Field(default_factory=dict)


class CommerceShipmentStatusRequest(BaseModel):
    status: str = Field(pattern="^(shipped|delivered|cancelled)$")


class CreateTravelItineraryDayRequest(BaseModel):
    location_id: str | None = Field(default=None, max_length=120)
    images: list[str] = Field(default_factory=list, max_length=100)
    id: str | None = Field(default=None, max_length=120)
    city: str = Field(default="", max_length=180)
    day_type: str = Field(default="", max_length=80)
    notes: str = Field(default="", max_length=10000)
    meals_included: list[str] = Field(default_factory=list)
    hotel_stays: list[dict[str, Any]] = Field(default_factory=list, max_length=50)
    activities: list[dict[str, Any]] = Field(default_factory=list, max_length=100)
    transfers: list[dict[str, Any]] = Field(default_factory=list, max_length=100)
    tickets: list[dict[str, Any]] = Field(default_factory=list, max_length=100)
    cost_minor: int | None = Field(default=None, ge=0)
    day_number: int = Field(ge=1, le=90)
    title: str = Field(min_length=2, max_length=255)
    summary: str = Field(default="", max_length=20000)
    hotel_ref_id: str | None = Field(default=None, max_length=120)
    activity_ref_ids: list[str] = Field(default_factory=list)
    transfer_ref_ids: list[str] = Field(default_factory=list)
    ticket_ref_ids: list[str] = Field(default_factory=list)


class CreateTravelPackageRequest(BaseModel):
    source_details: dict[str, Any] | None = None
    code: str = Field(min_length=2, max_length=64)
    slug: str = Field(min_length=2, max_length=120)
    title: str = Field(min_length=2, max_length=255)
    summary: str | None = None
    origin_city: str = Field(default="", max_length=120)
    destination_city: str = Field(min_length=2, max_length=120)
    destination_country: str = Field(default="", max_length=120)
    duration_days: int = Field(ge=1, le=90)
    base_price_minor: int = Field(ge=0)
    currency: str = Field(default="INR", min_length=3, max_length=8)
    status: str = Field(default="active", pattern="^(draft|active|archived)$")
    category: str = Field(default="holiday", max_length=60)
    markup_percent: float = Field(default=0.0, ge=0, le=500)
    pricing_breakdown: dict[str, Any] | None = None
    tiered_options: list[dict[str, Any]] = Field(default_factory=list, max_length=10)
    inclusions: list[str] = Field(default_factory=list, max_length=50)
    exclusions: list[str] = Field(default_factory=list, max_length=50)
    featured: bool = False
    min_pax: int = Field(default=1, ge=1, le=200)
    max_pax: int | None = Field(default=None, ge=1, le=500)
    itinerary_days: list[CreateTravelItineraryDayRequest] = Field(min_length=1)


class CreateTravelDepartureRequest(BaseModel):
    package_id: str = Field(min_length=3, max_length=36)
    departure_date: date
    return_date: date
    seats_total: int = Field(ge=1, le=500)
    seats_available: int = Field(ge=0, le=500)
    price_override_minor: int | None = Field(default=None, ge=0)
    status: str = Field(default="scheduled", pattern="^(scheduled|sold_out|closed)$")


class TravelDepartureStatusRequest(BaseModel):
    status: str = Field(pattern="^(scheduled|sold_out|closed)$")


class CreateTravelLeadRequest(BaseModel):
    source: str = Field(min_length=2, max_length=64)
    interested_package_id: str | None = Field(default=None, min_length=3, max_length=36)
    departure_id: str | None = Field(default=None, min_length=3, max_length=36)
    customer_id: str | None = Field(default=None, min_length=2, max_length=120)
    contact_name: str = Field(min_length=2, max_length=255)
    contact_phone: str = Field(min_length=5, max_length=32)
    travelers_count: int = Field(default=1, ge=1, le=50)
    desired_departure_date: date | None = None
    budget_minor: int | None = Field(default=None, ge=0)
    currency: str = Field(default="INR", min_length=3, max_length=8)
    status: str = Field(default="new", pattern="^(new|qualified|proposal_sent|won|lost)$")
    notes: str | None = None


class TravelLeadStatusRequest(BaseModel):
    status: str = Field(pattern="^(new|qualified|proposal_sent|won|lost)$")


CrmRelationshipType = Literal["customer", "prospect", "partner", "supplier", "staff"]

class CrmStaffAccessLinkRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["user", "invitation", "none"]
    target_id: str | None = Field(default=None, max_length=160)
    expected_updated_at: str = Field(min_length=10, max_length=64)

class CrmStaffAccessInviteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: str = Field(min_length=1, max_length=120)
    email: str = Field(min_length=3, max_length=255)
    expected_updated_at: str = Field(min_length=10, max_length=64)


class BusinessCrmContactRequest(BaseModel):
    relationship_types: list[CrmRelationshipType] = Field(default_factory=list, max_length=5)
    entity_type: str = Field(default="person", pattern="^(person|company)$")
    company_id: str | None = Field(default=None, min_length=1, max_length=160)
    acquisition_source: str | None = Field(default=None, min_length=2, max_length=64)
    name: str = Field(min_length=2, max_length=255)
    email: str | None = Field(default=None, max_length=255)
    phone: str | None = Field(default=None, max_length=32)
    organization: str | None = Field(default=None, max_length=255)
    job_title: str | None = Field(default=None, max_length=160)
    source: str = Field(default="manual", min_length=2, max_length=64)
    stage: str = Field(default="new", pattern="^(new|contacted|qualified|proposal_sent|won|lost)$")
    owner_user_id: str | None = Field(default=None, max_length=120)
    estimated_value_minor: int | None = Field(default=None, ge=0)
    currency: str = Field(default="INR", min_length=3, max_length=8)
    next_follow_up_at: datetime | None = None
    notes: str | None = Field(default=None, max_length=5000)
    tags: list[str] = Field(default_factory=list, max_length=50)
    category_id: str = Field(default="uncategorized", min_length=2, max_length=120)


class UpdateBusinessCrmContactRequest(BaseModel):
    relationship_types: list[CrmRelationshipType] | None = Field(default=None, max_length=5)
    expected_updated_at: str | None = Field(default=None, max_length=64)
    company_id: str | None = Field(default=None, min_length=1, max_length=160)
    acquisition_source: str | None = Field(default=None, min_length=2, max_length=64)
    name: str | None = Field(default=None, min_length=2, max_length=255)
    email: str | None = Field(default=None, max_length=255)
    phone: str | None = Field(default=None, max_length=32)
    organization: str | None = Field(default=None, max_length=255)
    job_title: str | None = Field(default=None, max_length=160)
    source: str | None = Field(default=None, min_length=2, max_length=64)
    stage: str | None = Field(default=None, pattern="^(new|contacted|qualified|proposal_sent|won|lost)$")
    owner_user_id: str | None = Field(default=None, max_length=120)
    estimated_value_minor: int | None = Field(default=None, ge=0)
    currency: str | None = Field(default=None, min_length=3, max_length=8)
    next_follow_up_at: datetime | None = None
    notes: str | None = Field(default=None, max_length=5000)
    tags: list[str] | None = Field(default=None, max_length=50)
    category_id: str | None = Field(default=None, min_length=2, max_length=120)


class BusinessCrmContactStageRequest(BaseModel):
    stage: str = Field(pattern="^(new|contacted|qualified|proposal_sent|won|lost)$")

class BusinessCrmCategoryRequest(BaseModel):
    name: str = Field(min_length=2, max_length=80)

class BusinessCrmImportRowRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=2, max_length=255)
    entity_type: Literal["person", "company"] = "person"
    email: str | None = Field(default=None, max_length=255)
    phone: str | None = Field(default=None, max_length=32)
    organization: str | None = Field(default=None, max_length=255)
    job_title: str | None = Field(default=None, max_length=255)
    category_id: str = Field(default="uncategorized", min_length=2, max_length=120)
    acquisition_source: str | None = Field(default=None, min_length=2, max_length=64)
    relationship_types: list[CrmRelationshipType] = Field(default_factory=list, max_length=5)
    company_id: str | None = Field(default=None, max_length=120)
    record_key: str | None = Field(default=None, max_length=128)
    company_ref: str | None = Field(default=None, max_length=128)
    business_id: str | None = Field(default=None, max_length=120)
    stage: Literal["new", "contacted", "qualified", "proposal_sent", "won", "lost"] = "new"
    tags: list[str] = Field(default_factory=list, max_length=20)
    notes: str | None = Field(default=None, max_length=5000)
    next_follow_up_at: datetime | None = None

class BusinessCrmImportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    rows: list[BusinessCrmImportRowRequest] = Field(min_length=1, max_length=500)
    duplicate_mode: Literal["skip", "stop"] = "skip"


class BusinessCrmExportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ids: list[str] = Field(min_length=1, max_length=500)


class ThemeTokensRequest(BaseModel):
    brand_name: str = Field(min_length=2, max_length=255)
    primary_color: str = Field(min_length=4, max_length=32)
    accent_color: str = Field(min_length=4, max_length=32)
    surface_color: str = Field(min_length=4, max_length=32)
    ink_color: str = Field(min_length=4, max_length=32)
    muted_color: str = Field(min_length=4, max_length=32)
    heading_font: str = Field(min_length=2, max_length=120)
    body_font: str = Field(min_length=2, max_length=120)
    radius_scale: str = Field(pattern="^(sharp|soft|rounded)$")
    density: str = Field(pattern="^(compact|comfortable|spacious)$")
    motion_profile: str = Field(pattern="^(minimal|calm|lively)$")


class NavigationItemRequest(BaseModel):
    label: str = Field(min_length=1, max_length=120)
    href: str = Field(min_length=1, max_length=255)
    kind: str = Field(pattern="^(link|cta|module)$")
    icon: str | None = Field(default=None, max_length=120)


class BlueprintRouteRequest(BaseModel):
    key: str = Field(min_length=1, max_length=120)
    path: str = Field(min_length=1, max_length=255)
    page_slug: str = Field(min_length=1, max_length=120)
    visibility: str = Field(pattern="^(public|private)$")


class DashboardWidgetRequest(BaseModel):
    key: str = Field(min_length=1, max_length=120)
    title: str = Field(min_length=1, max_length=120)
    metric: str = Field(min_length=1, max_length=120)
    description: str = Field(min_length=1, max_length=255)


class UpdateBusinessBlueprintRequest(BaseModel):
    business_label: str = Field(min_length=2, max_length=255)
    public_theme: ThemeTokensRequest
    admin_theme: ThemeTokensRequest
    public_navigation: list[NavigationItemRequest]
    admin_navigation: list[NavigationItemRequest]
    routes: list[BlueprintRouteRequest]
    dashboard_widgets: list[DashboardWidgetRequest]
    vocabulary: dict[str, str]
    enabled_modules: list[str]
    mobile_capabilities: list[str]


class PageBlockItemRequest(BaseModel):
    title: str = Field(min_length=1, max_length=255)
    description: str | None = None
    value: str | None = Field(default=None, max_length=120)


class PageBlockRequest(BaseModel):
    id: str = Field(min_length=1, max_length=120)
    kind: str = Field(pattern="^(hero|feature_grid|stat_strip|cta|rich_text)$")
    eyebrow: str | None = Field(default=None, max_length=255)
    headline: str | None = None
    body: str | None = None
    cta_label: str | None = Field(default=None, max_length=120)
    cta_href: str | None = Field(default=None, max_length=255)
    items: list[PageBlockItemRequest] = Field(default_factory=list)


class UpsertPublishingPageRequest(BaseModel):
    title: str = Field(min_length=2, max_length=255)
    status: str = Field(pattern="^(draft|preview|live)$")
    seo_title: str | None = Field(default=None, max_length=255)
    seo_description: str | None = None
    route_path: str = Field(min_length=1, max_length=255)
    layout: str = Field(pattern="^(landing|content|catalog)$")
    blocks: list[PageBlockRequest]


class DiscoveryCardRequest(BaseModel):
    title: str = Field(min_length=2, max_length=255)
    summary: str = Field(min_length=2, max_length=500)
    href: str = Field(min_length=1, max_length=255)
    tags: list[str] = Field(default_factory=list)


class UpsertDiscoveryDocumentRequest(BaseModel):
    headline: str = Field(min_length=2, max_length=255)
    summary: str = Field(min_length=2, max_length=500)
    tags: list[str] = Field(default_factory=list)
    cards: list[DiscoveryCardRequest] = Field(default_factory=list)



class ThemeTypographyTextRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)
    xs: str = "12px"
    sm: str = "14px"
    base: str = "16px"
    md: str = "18px"
    lg: str = "20px"
    xl: str = "24px"
    two_xl: str = Field(default="32px", alias="2xl")
    three_xl: str = Field(default="40px", alias="3xl")
    four_xl: str = Field(default="48px", alias="4xl")
    five_xl: str = Field(default="64px", alias="5xl")

class ThemeTypographyFwRequest(BaseModel):
    light: int = 300
    normal: int = 400
    medium: int = 500
    semibold: int = 600
    bold: int = 700
    extrabold: int = 800

class ThemeTypographyLineHeightRequest(BaseModel):
    tight: float = 1.2
    normal: float = 1.5
    relaxed: float = 1.8

class ThemeTypographyRequest(BaseModel):
    bodyFont: str = Field(min_length=2, max_length=120)
    headingFont: str = Field(min_length=2, max_length=120)
    monoFont: str = Field(min_length=2, max_length=120)
    text: ThemeTypographyTextRequest = Field(default_factory=ThemeTypographyTextRequest)
    fw: ThemeTypographyFwRequest = Field(default_factory=ThemeTypographyFwRequest)
    lineHeight: ThemeTypographyLineHeightRequest = Field(default_factory=ThemeTypographyLineHeightRequest)

class ThemeColorsRequest(BaseModel):
    primary: str = Field(min_length=4, max_length=32)
    primaryLight: str = Field(min_length=4, max_length=32)
    primaryDark: str = Field(min_length=4, max_length=32)
    primaryHover: str = Field(min_length=4, max_length=32)
    secondary: str = Field(min_length=4, max_length=32)
    accent: str = Field(min_length=4, max_length=32)
    violet: str = Field(min_length=4, max_length=32)
    background: str = Field(min_length=4, max_length=32)
    surface: str = Field(min_length=4, max_length=32)
    card: str = Field(min_length=4, max_length=32)
    text: str = Field(min_length=4, max_length=32)
    textSecondary: str = Field(min_length=4, max_length=32)
    textMuted: str = Field(min_length=4, max_length=32)
    border: str = Field(min_length=4, max_length=32)
    borderHover: str = Field(min_length=4, max_length=32)
    success: str = Field(min_length=4, max_length=32)
    warning: str = Field(min_length=4, max_length=32)
    danger: str = Field(min_length=4, max_length=32)
    info: str = Field(min_length=4, max_length=32)

class ThemeSpacingRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)
    sp_1: str = Field(default="4px", alias="1")
    sp_2: str = Field(default="8px", alias="2")
    sp_3: str = Field(default="12px", alias="3")
    sp_4: str = Field(default="16px", alias="4")
    sp_5: str = Field(default="20px", alias="5")
    sp_6: str = Field(default="24px", alias="6")
    sp_8: str = Field(default="32px", alias="8")
    sp_10: str = Field(default="40px", alias="10")
    sp_12: str = Field(default="48px", alias="12")
    sp_16: str = Field(default="64px", alias="16")
    sp_20: str = Field(default="80px", alias="20")
    sp_24: str = Field(default="96px", alias="24")

class ThemeRadiusRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)
    sm: str = "4px"
    md: str = "8px"
    lg: str = "12px"
    xl: str = "16px"
    two_xl: str = Field(default="24px", alias="2xl")
    full: str = "9999px"

class ThemeShadowRequest(BaseModel):
    sm: str = "0 2px 8px rgba(29, 195, 243, 0.08)"
    md: str = "0 4px 16px rgba(29, 195, 243, 0.12)"
    lg: str = "0 10px 30px rgba(29, 195, 243, 0.15)"
    hover: str = "0 12px 40px rgba(29, 195, 243, 0.15)"

class ThemeLayoutRequest(BaseModel):
    container: str = "1320px"
    navbarHeight: str = "80px"
    sectionPadding: str = "100px"

class ThemeButtonsRequest(BaseModel):
    height: str = "48px"
    paddingX: str = "24px"
    radius: str = "8px"
    primaryBackground: str = Field(min_length=4, max_length=32)
    primaryText: str = Field(min_length=4, max_length=32)
    primaryHover: str = Field(min_length=4, max_length=32)
    secondaryBackground: str = Field(min_length=4, max_length=32)
    secondaryText: str = Field(min_length=4, max_length=32)
    secondaryHover: str = Field(min_length=4, max_length=32)

class ThemeFormsRequest(BaseModel):
    inputHeight: str = "48px"
    inputPaddingX: str = "16px"
    inputPaddingY: str = "12px"
    inputRadius: str = "8px"
    inputBackground: str = "#0a1224"
    inputText: str = "#e9eefb"
    inputBorder: str = "rgba(120, 160, 220, 0.10)"
    inputBorderHover: str = "#1DC3F3"
    inputPlaceholder: str = "#6e7c9a"
    inputFocusBorder: str = "#1DC3F3"
    inputFocusShadow: str = "0 0 0 4px rgba(29, 195, 243, 0.15)"
    inputDisabledBackground: str = "#070b18"
    inputDisabledText: str = "#6e7c9a"
    textareaMinHeight: str = "140px"

class ThemeModalRequest(BaseModel):
    sm: str = "360px"
    md: str = "500px"
    lg: str = "700px"

class ThemeDarkModeRequest(BaseModel):
    background: str = Field(min_length=4, max_length=32)
    surface: str = Field(min_length=4, max_length=32)
    card: str = Field(min_length=4, max_length=32)
    text: str = Field(min_length=4, max_length=32)
    textSecondary: str = Field(min_length=4, max_length=32)
    textMuted: str = Field(min_length=4, max_length=32)
    border: str = Field(min_length=4, max_length=32)
    inputBackground: str = Field(min_length=4, max_length=32)
    inputText: str = Field(min_length=4, max_length=32)
    inputBorder: str = Field(min_length=4, max_length=32)
    inputPlaceholder: str = Field(min_length=4, max_length=32)
    inputDisabledBackground: str = Field(min_length=4, max_length=32)

class ThemeConfig(BaseModel):
    colors: ThemeColorsRequest
    typography: ThemeTypographyRequest
    spacing: ThemeSpacingRequest = Field(default_factory=ThemeSpacingRequest)
    radius: ThemeRadiusRequest = Field(default_factory=ThemeRadiusRequest)
    shadow: ThemeShadowRequest = Field(default_factory=ThemeShadowRequest)
    layout: ThemeLayoutRequest = Field(default_factory=ThemeLayoutRequest)
    buttons: ThemeButtonsRequest
    forms: ThemeFormsRequest = Field(default_factory=ThemeFormsRequest)
    modal: ThemeModalRequest = Field(default_factory=ThemeModalRequest)
    darkMode: ThemeDarkModeRequest

class BusinessBlueprintPayloadRequest(BaseModel):
    tenant_id: str | None = None
    tenant_slug: str | None = None
    version: int | None = None
    business_label: str | None = None
    vertical_packs: str | None = None
    enabled_modules: list[str] | None = None
    enabled_features: list[str] | None = None
    admin_navigation_order: list[str] | None = None
    public_theme: ThemeConfig | None = None
    admin_theme: ThemeConfig | None = None
    public_navigation: list[NavigationItemRequest] | None = None
    admin_navigation: list[NavigationItemRequest] | None = None
    routes: list[BlueprintRouteRequest] | None = None
    dashboard_widgets: list[DashboardWidgetRequest] | None = None
    vocabulary: dict[str, str] | None = None
    mobile_capabilities: list[str] | None = None
    admin_email: str | None = None
    adminPassword: str | None = None
    agency_slug: str | None = None
    business_type: str | None = None
    infra_mode: str | None = None
    branding: dict[str, Any] | None = None
    commerce: dict[str, Any] | None = None
    businessProfile: Any | None = None
    brandAssets: Any | None = None
    brandValue: Any | None = None
    localization: Any | None = None
    storeConfiguration: Any | None = None
    currenciesAndTaxes: Any | None = None
    paymentProviders: Any | None = None
    shippingRegions: Any | None = None
    checkoutPolicies: Any | None = None
    mediaConfiguration: Any | None = None
    templates: list[Any] | None = None
    toneTags: list[Any] | None = None
    primaryGoal: Any | None = None
    masterPrompt: str | None = None
    tags: list[str] | None = None


class BusinessBlueprintDocumentRequest(BaseModel):
    id: str | None = None
    document_key: str | None = None
    tenant_slug: str | None = None
    payload: BusinessBlueprintPayloadRequest | None = None
    updatedAt: str | None = None


class TagUpdateRequest(BaseModel):
    tags: list[str]


class AdminThemeAxesRequest(BaseModel):
    style: str | None = None
    baseColor: str | None = None
    theme: str | None = None
    chartColor: str | None = None
    iconLibrary: str | None = None
    font: str | None = None
    fontHeading: str | None = None
    radius: str | None = None
    menuAccent: str | None = None
    menuColor: str | None = None


class AdminThemeColorsRequest(BaseModel):
    primary: str = Field(min_length=4, max_length=32)
    secondary: str = Field(min_length=4, max_length=32)
    accent: str = Field(min_length=4, max_length=32)
    background: str = Field(min_length=4, max_length=32)
    foreground: str = Field(min_length=4, max_length=32)
    muted: str = Field(min_length=4, max_length=32)
    border: str = Field(min_length=4, max_length=32)
    card: str = Field(min_length=4, max_length=32)
    ring: str | None = Field(default=None, min_length=4, max_length=32)
    sidebarBackground: str | None = Field(default=None, min_length=4, max_length=32)
    sidebarForeground: str | None = Field(default=None, min_length=4, max_length=32)
    sidebarBorder: str | None = Field(default=None, min_length=4, max_length=32)
    sidebarAccent: str | None = Field(default=None, min_length=4, max_length=32)


class AdminThemeButtonsRequest(BaseModel):
    radius: str = Field(min_length=1, max_length=8)


class AdminThemeTypographyRequest(BaseModel):
    headingFont: str = Field(min_length=2, max_length=120)
    bodyFont: str = Field(min_length=2, max_length=120)
    monoFont: str = Field(min_length=2, max_length=120)


class AdminThemeAppearanceRequest(BaseModel):
    mode: str = Field(pattern="^(light|dark|system)$")
    chrome: str = Field(pattern="^(glass|flat|solid)$")


class AdminThemeLayoutRequest(BaseModel):
    sidebar: str = Field(pattern="^(inset|floating|sidebar)$")
    layout: str = Field(pattern="^(default|compact|full)$")
    density: str = Field(pattern="^(default|compact)$")
    direction: str = Field(pattern="^(ltr|rtl)$")


class AdminThemeConfigRequest(BaseModel):
    schemaVersion: int | None = 1
    presetId: str | None = None
    presetKey: str | None = None
    presetSource: str | None = None
    shadcnPresetCode: str | None = None
    presetUrl: str | None = None
    axes: AdminThemeAxesRequest | None = None
    colors: AdminThemeColorsRequest
    buttons: AdminThemeButtonsRequest
    typography: AdminThemeTypographyRequest
    appearance: AdminThemeAppearanceRequest
    layout: AdminThemeLayoutRequest
    overrides: dict[str, Any] | None = None


class SystemThemePresetRequest(BaseModel):
    _id: str | None = None
    key: str = Field(min_length=2, max_length=120)
    name: str = Field(min_length=2, max_length=255)
    description: str | None = None
    industry: str | None = None
    mode: str | None = None
    source: str | None = None
    status: str | None = None
    shadcnPresetCode: str | None = None
    presetUrl: str | None = None
    brandKitTemplate: AdminThemeConfigRequest
    createdAt: str | None = None
    updatedAt: str | None = None


class ThemeApplyFilterRequest(BaseModel):
    businessType: str | None = None
    industry: str | None = None
    agencyId: str | None = None
    limit: int | None = 50


class ThemeApplyRequest(BaseModel):
    themeId: str | None = None
    themeKey: str | None = None
    mode: str = Field(pattern="^(active_tenant|selected_tenant|bulk_filter)$")
    dryRun: bool = False
    tenantKey: str | None = None
    filter: ThemeApplyFilterRequest | None = None



class MediaUploadResponse(BaseModel):
    id: str | None = None
    url: str
    alt: str | None = None
    foldername: str = "Default"
    filename: str | None = None
    size: int | None = None
    type: str | None = None
    isWatermark: bool | None = None
    createdAt: str | None = None
    updatedAt: str | None = None

class MediaUploadRequest(BaseModel):
    files: Any
    name: Any
    altText: Any
    foldername: Any

class Response(BaseModel):
    success: bool
    data: list[MediaUploadResponse] | str

class CreatePermissionRequest(BaseModel):
    permission_name: str = Field(min_length=1, max_length=255)
    description: str | None = None

class UpdatePermissionRequest(BaseModel):
    permission_name: str = Field(min_length=1, max_length=255)
    description: str | None = None

class CreateRoleRequest(BaseModel):
    role_name: str = Field(min_length=1, max_length=255)
    description: str | None = None
    tenant_id: str | None = None
    agency_id: str | None = None

class UpdateRoleRequest(BaseModel):
    role_name: str = Field(min_length=1, max_length=255)
    description: str | None = None
    tenant_id: str | None = None
    agency_id: str | None = None

class CreateRolePermissionRequest(BaseModel):
    role_id: str
    permission_id: str

class UpdateRolePermissionRequest(BaseModel):
    role_id: str
    permission_id: str


class PreviewPermissionAutofillRequest(BaseModel):
    role_id: str = Field(min_length=3, max_length=36)
    template_key: str = Field(
        default="owner",
        pattern="^(owner|operator|viewer|ai_agent)$",
    )


class ApplyPermissionAutofillRequest(PreviewPermissionAutofillRequest):
    preview_checksum: str = Field(min_length=64, max_length=64)
    idempotency_key: str = Field(min_length=8, max_length=120)
    confirm: bool





class AnalyticsParam(BaseModel):
    key: str
    value: str


class GoogleAnalyticsConfig(BaseModel):
    measurementId: str = ""
    enabled: bool = False
    enhancedEcommerce: bool = False
    debugMode: bool = False


class MetaPixelConfig(BaseModel):
    pixelId: str = ""
    enabled: bool = False
    conversionsApiToken: str = ""
    testEventCode: str = ""


class AnalyticsTrackingRequest(BaseModel):
    googleAnalytics: GoogleAnalyticsConfig | None = None
    metaPixel: MetaPixelConfig | None = None
    jsonConfig: str | None = None
    parameters: list[AnalyticsParam] | None = None


class PermanentDeleteRequest(BaseModel):
    id: str
    permanentDelete: bool = False
    transferAgencyId: str | None = None
    
class AgencyDelete(BaseModel):
    tenants:list[PermanentDeleteRequest]

class SSOCreateRequest(BaseModel):
    redirectUri: str
    codeChallenge: str
    codeVerifier: str

class SSOExchangeRequest(BaseModel):
    code: str


# ---------------------------------------------------------------------------
# Email Theme (notification email style) – persisted in business_blueprints
# ---------------------------------------------------------------------------

class EmailThemeLogoConfig(BaseModel):
    show: bool = True
    url: str | None = None
    alt: str | None = None
    height: str | None = None
    align: str | None = None
    bgColor: str | None = None
    paddingY: str | None = None
    borderColor: str | None = None


class EmailThemeHeaderConfig(BaseModel):
    logo: EmailThemeLogoConfig | None = None
    bgColor: str | None = None
    bgGradientEnd: str | None = None
    iconBg: str | None = None
    fontColor: str | None = None
    titleFontSize: str | None = None
    titleFontWeight: str | None = None
    subFontColor: str | None = None
    subFontSize: str | None = None
    subFontWeight: str | None = None


class EmailThemeLinkConfig(BaseModel):
    color: str | None = None
    textDecoration: str | None = None
    fontWeight: str | None = None


class EmailThemeHeadingConfig(BaseModel):
    fontColor: str | None = None
    fontSize: str | None = None
    fontWeight: str | None = None


class EmailThemeDividerConfig(BaseModel):
    color: str | None = None


class EmailThemeCardConfig(BaseModel):
    bgColor: str | None = None
    borderColor: str | None = None


class EmailThemeBadgeConfig(BaseModel):
    bgColor: str | None = None
    fontColor: str | None = None


class EmailThemeBodyConfig(BaseModel):
    bgColor: str | None = None
    fontColor: str | None = None
    fontSize: str | None = None
    fontWeight: str | None = None
    fontFamily: str | None = None
    link: EmailThemeLinkConfig | None = None
    heading: EmailThemeHeadingConfig | None = None
    divider: EmailThemeDividerConfig | None = None
    pageBgColor: str | None = None
    card: EmailThemeCardConfig | None = None
    badge: EmailThemeBadgeConfig | None = None


class EmailThemeFooterLegalConfig(BaseModel):
    fontColor: str | None = None
    fontSize: str | None = None


class EmailThemeFooterSocialIconsConfig(BaseModel):
    show: bool = True
    iconColor: str | None = None
    iconBg: str | None = None


class EmailThemeFooterConfig(BaseModel):
    bgColor: str | None = None
    fontColor: str | None = None
    fontSize: str | None = None
    fontWeight: str | None = None
    link: EmailThemeLinkConfig | None = None
    legal: EmailThemeFooterLegalConfig | None = None
    socialIcons: EmailThemeFooterSocialIconsConfig | None = None


class EmailThemeConfigRequest(BaseModel):
    """Full email notification theme config saved under payload.email_theme."""
    header: EmailThemeHeaderConfig | None = None
    body: EmailThemeBodyConfig | None = None
    footer: EmailThemeFooterConfig | None = None


class RetryTenantVercelProjectDeploymentRequest(BaseModel):
    environment_variables: dict[str, str] | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "environment_variables",
            "environmentVariables",
            "envVars",
            "env_vars",
            "env",
        ),
    )
