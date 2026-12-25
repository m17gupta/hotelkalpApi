import os
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlparse

from pydantic import AliasChoices, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

FORBIDDEN_SECRET_VALUES = {
    "default-secret",
    "changeme",
    "replace-me",
    "kalp-zero-default-secret-change-in-production",
}

ROOT_ENV_FILE = Path(__file__).resolve().parents[4] / ".env"


class Settings(BaseSettings):
    developer_kit_root: str = Field(
        default="",
        alias="KALP_DEVELOPER_KIT_ROOT",
        description="Absolute root containing governed, immutable Developer Kit releases.",
    )
    env: str = Field(
        default="development",
        validation_alias=AliasChoices("KALP_ENV", "KALPZERO_ENV"),
    )
    provisioning_profile: str = Field(
        default="disabled",
        validation_alias=AliasChoices("KALP_PROVISIONING_PROFILE", "KALPZERO_PROVISIONING_PROFILE"),
    )
    database_explorer_enabled: bool = Field(
        default=False,
        validation_alias=AliasChoices(
            "KALP_DATABASE_EXPLORER_ENABLED",
            "KALPZERO_DATABASE_EXPLORER_ENABLED",
        ),
    )
    environment_id: str = Field(
        default="",
        validation_alias=AliasChoices("KALP_ENVIRONMENT_ID", "KALPZERO_ENVIRONMENT_ID"),
    )
    allow_magic_login: bool = Field(default=False, alias="KALPZERO_ALLOW_MAGIC_LOGIN")
    enable_audit_events: bool = Field(
        default=False,
        validation_alias=AliasChoices(
            "KALPZERO_ENABLE_AUDIT_EVENTS",
            "KALP_ENABLE_AUDIT_EVENTS",
            "ENABLE_AUDIT_EVENTS",
        ),
    )
    app_name: str = Field(default="Kalp Business Core API", alias="KALPZERO_APP_NAME")
    hookups_public_origin: str = Field(default="https://kalptree.xyz", alias="KALP_HOOKUPS_PUBLIC_ORIGIN")
    hookups_schema_auto_create: bool = Field(default=False, alias="KALP_HOOKUPS_SCHEMA_AUTO_CREATE")
    public_web_url: str = Field(
        default="https://zero.kalptree.xyz",
        validation_alias=AliasChoices("KALPZERO_PUBLIC_WEB_URL", "KALP_PUBLIC_WEB_URL", "NEXT_PUBLIC_APP_URL"),
    )
    region: str = Field(default="in", alias="KALPZERO_REGION")
    jwt_secret: str = Field(
        validation_alias=AliasChoices(
            "KALP_JWT_SECRET",
            "KALPZERO_JWT_SECRET",
            "JWT_SECRET_KEY",
            "JWT_SECRET",
        )
    )
    encryption_key: str = Field(
        validation_alias=AliasChoices("KALP_ENCRYPTION_KEY", "KALPZERO_ENCRYPTION_KEY")
    )
    ai_managed_google_key: SecretStr | None = Field(default=None, alias="KALP_AI_MANAGED_GOOGLE_API_KEY", repr=False)
    ai_managed_openai_key: SecretStr | None = Field(default=None, alias="KALP_AI_MANAGED_OPENAI_API_KEY", repr=False)
    google_client_id: str | None = Field(default=None, validation_alias=AliasChoices("GOOGLE_CLIENT_ID", "KALP_GOOGLE_CLIENT_ID"))
    google_client_secret: SecretStr | None = Field(default=None, validation_alias=AliasChoices("GOOGLE_CLIENT_SECRET", "KALP_GOOGLE_CLIENT_SECRET"), repr=False)
    linkedin_client_id: str | None = Field(default=None, validation_alias=AliasChoices("LINKEDIN_CLIENT_ID", "KALP_LINKEDIN_CLIENT_ID"))
    linkedin_client_secret: SecretStr | None = Field(default=None, validation_alias=AliasChoices("LINKEDIN_CLIENT_SECRET", "KALP_LINKEDIN_CLIENT_SECRET"), repr=False)
    ai_managed_rates: dict[str, int] = Field(default_factory=dict, alias="KALP_AI_MANAGED_RATES", description="Explicit credits per standard generation request, keyed by reviewed model ID. No implicit price.")
    ai_intelligence_master_db: str = Field(default="kalp_master", alias="KALP_AI_INTELLIGENCE_MASTER_DB")
    commerce_credentials_key: SecretStr | None = Field(
        default=None, alias="KALP_COMMERCE_CREDENTIALS_KEY", repr=False,
        description="Dedicated Fernet key for encrypted commerce credential staging; no default key.",
    )
    control_database_url: str = Field(
        validation_alias=AliasChoices(
            "KALP_CONTROL_DATABASE_URL",
            "KALPZERO_CONTROL_DATABASE_URL",
            "KALPZERO_DATABASE_URL",
        )
    )
    runtime_mongo_url: str = Field(
        validation_alias=AliasChoices(
            "KALP_MONGO_URL",
            "KALPZERO_RUNTIME_MONGO_URL",
            "KALPZERO_MONGO_URL",
            "MONGODB_URI",
        )
    )
    runtime_doc_store_mode: str = Field(default="mongo", alias="KALPZERO_RUNTIME_DOC_STORE_MODE")
    runtime_mongo_db: str = Field(default="kalpzero_runtime", alias="KALPZERO_RUNTIME_MONGO_DB")
    ai_mongo_db: str = Field(default="kalpzero_ai", alias="KALPZERO_AI_MONGO_DB")
    control_schema_auto_create: bool | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "KALP_CONTROL_SCHEMA_AUTO_CREATE",
            "KALPZERO_CONTROL_SCHEMA_AUTO_CREATE",
        ),
    )
    account_session_tracking_enabled: bool = Field(default=False, alias="KALP_ACCOUNT_SESSION_TRACKING_ENABLED")
    temporary_password_reset_enabled: bool = Field(default=False, alias="KALP_TEMPORARY_PASSWORD_RESET_ENABLED")
    allow_manual_database_mutation: bool = Field(
        default=False,
        validation_alias=AliasChoices(
            "KALP_ALLOW_MANUAL_DATABASE_MUTATION",
            "KALPZERO_ALLOW_MANUAL_DATABASE_MUTATION",
        ),
    )
    allow_synthetic_platform_fixtures: bool = Field(
        default=False,
        validation_alias=AliasChoices(
            "KALP_ALLOW_SYNTHETIC_PLATFORM_FIXTURES",
            "KALPZERO_ALLOW_SYNTHETIC_PLATFORM_FIXTURES",
        ),
    )
    ops_redis_url: str = Field(
        validation_alias=AliasChoices(
            "KALP_REDIS_URL",
            "KALPZERO_OPS_REDIS_URL",
            "KALPZERO_REDIS_URL",
            "REDIS_URL",
        )
    )
    public_api_url: str = Field(
        default="https://biz.kalptree.xyz",
        alias="KALPZERO_PUBLIC_API_URL",
    )
    openai_provider: str = Field(default="openai", alias="KALPZERO_OPENAI_PROVIDER")
    openai_api_key: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "KALP_OPENAI_API_KEY",
            "KALPZERO_OPENAI_API_KEY",
            "OPENAI_API_KEY",
        ),
    )
    intelligence_api_url: str = Field(default="https://intel.kalptree.xyz", alias="KALP_INTELLIGENCE_API_URL")
    rnd_api_url: str | None = Field(default=None, alias="KALP_RND_API_URL")
    rnd_service_token: str | None = Field(default=None, alias="KALP_RND_SERVICE_TOKEN")
    canvas_internal_token: str | None = Field(default=None, alias="CANVAS_INTERNAL_TOKEN")
    enable_legacy_hotel_api: bool = Field(default=False, alias="KALPZERO_ENABLE_LEGACY_HOTEL_API")
    github_token: str | None = Field(default=None, alias="KALPZERO_GITHUB_TOKEN")
    vercel_token: str | None = Field(default=None, alias="KALPZERO_VERCEL_TOKEN")
    vercel_team_id: str | None = Field(default=None, alias="KALPZERO_VERCEL_TEAM_ID")
    github_repo_owner: str | None = Field(default=None, alias="KALPZERO_GITHUB_REPO_OWNER")
    github_template_owner: str | None = Field(default=None, alias="KALPZERO_GITHUB_TEMPLATE_OWNER")
    github_template_repo: str | None = Field(default=None, alias="KALPZERO_GITHUB_TEMPLATE_REPO")
    github_cms_template_owner: str | None = Field(default=None, alias="KALPZERO_GITHUB_CMS_TEMPLATE_OWNER")
    github_cms_template_repo: str | None = Field(default=None, alias="KALPZERO_GITHUB_CMS_TEMPLATE_REPO")
    github_ecommerce_template_owner: str | None = Field(default=None, alias="KALPZERO_GITHUB_ECOMMERCE_TEMPLATE_OWNER")
    github_ecommerce_template_repo: str | None = Field(default=None, alias="KALPZERO_GITHUB_ECOMMERCE_TEMPLATE_REPO")
    github_repo_prefix: str = Field(default="kalp-biz", alias="KALPZERO_GITHUB_REPO_PREFIX")
    github_default_branch: str = Field(default="main", alias="KALPZERO_GITHUB_DEFAULT_BRANCH")
    website_repo_private: bool = Field(default=True, alias="KALPZERO_WEBSITE_REPO_PRIVATE")
    website_provider: str = Field(default="github_self_hosted", alias="KALPZERO_WEBSITE_PROVIDER")
    website_root_domain: str | None = Field(default="kalptree.xyz", alias="KALPZERO_WEBSITE_ROOT_DOMAIN")
    website_local_repo_root: str = Field(
        default="/mnt/data/kalp-business-api/.business-sites",
        validation_alias=AliasChoices("KALPZERO_WEBSITE_LOCAL_REPO_ROOT"),
    )
    website_samples_root: str | None = Field(
        default=None,
        alias="KALPZERO_WEBSITE_SAMPLES_ROOT",
    )
    website_sample_tenant_slug: str = Field(
        default="kalp-sample-ecommerce",
        alias="KALPZERO_WEBSITE_SAMPLE_TENANT_SLUG",
    )
    website_templates_root: str = Field(
        default=str(Path(__file__).resolve().parents[3] / "website-templates"),
        alias="KALPZERO_WEBSITE_TEMPLATES_ROOT",
    )
    website_app_host: str = Field(default="127.0.0.1", alias="KALPZERO_WEBSITE_APP_HOST")
    website_app_port_start: int = Field(default=3400, alias="KALPZERO_WEBSITE_APP_PORT_START")
    website_app_port_end: int = Field(default=4399, alias="KALPZERO_WEBSITE_APP_PORT_END")
    website_app_process_prefix: str = Field(
        default="kalpzero-site",
        alias="KALPZERO_WEBSITE_APP_PROCESS_PREFIX",
    )
    website_public_url_mode: str = Field(default="subdomain", alias="KALPZERO_WEBSITE_PUBLIC_URL_MODE")
    website_allow_legacy_runtime_secrets: bool = Field(
        default=False,
        alias="KALPZERO_WEBSITE_ALLOW_LEGACY_RUNTIME_SECRETS",
    )
    website_domain_provisioner_command: str = Field(
        default="/usr/local/sbin/kalpzero-domain-provision",
        alias="KALPZERO_WEBSITE_DOMAIN_PROVISIONER_COMMAND",
    )
    website_domain_provisioner_sudo: bool = Field(
        default=True,
        alias="KALPZERO_WEBSITE_DOMAIN_PROVISIONER_SUDO",
    )
    website_acme_email: str | None = Field(default=None, alias="KALPZERO_WEBSITE_ACME_EMAIL")
    website_server_public_ip: str | None = Field(default=None, alias="KALPZERO_SERVER_PUBLIC_IP")
    website_reserved_subdomains: str = Field(
        default="www,api,docs,admin,zero,biz,intel,ops",
        alias="KALPZERO_WEBSITE_RESERVED_SUBDOMAINS",
    )
    cloudinary_api_key: str | None = Field(default=None, alias="KALPZERO_CLOUDINARY_API_KEY")
    cloudinary_api_secret: str | None = Field(default=None, alias="KALPZERO_CLOUDINARY_API_SECRET")
    cloudinary_name: str | None = Field(default=None, alias="KALPZERO_CLOUDINARY_NAME")

    swagger_auth_enabled: bool = Field(default=True, alias="KALPZERO_SWAGGER_AUTH_ENABLED")
    swagger_username: str = Field(default="admin", alias="KALPZERO_SWAGGER_USERNAME")
    swagger_password: str = Field(default="admin", alias="KALPZERO_SWAGGER_PASSWORD")

    kalpseo_api_url: str = Field(default="http://localhost:8013", alias="KALPSEO_API_URL")
    kalpseo_api_key: str | None = Field(default=None, alias="KALPSEO_API_KEY")

    smtp_host: str | None = Field(default=None, alias="KALPZERO_SMTP_HOST")
    smtp_port: int | None = Field(default=None, alias="KALPZERO_SMTP_PORT")
    smtp_username: str | None = Field(default=None, alias="KALPZERO_SMTP_USERNAME")
    smtp_password: str | None = Field(default=None, alias="KALPZERO_SMTP_PASSWORD")
    smtp_from_email: str | None = Field(default=None, alias="KALPZERO_SMTP_FROM_EMAIL")
    smtp_from_name: str | None = Field(default=None, alias="KALPZERO_SMTP_FROM_NAME")
    smtp_encryption: str | None = Field(default=None, alias="KALPZERO_SMTP_ENCRYPTION")
    default_email_enabled: bool = Field(default=False, alias="KALP_DEFAULT_EMAIL_ENABLED")
    default_email_fixed_templates: str = Field(
        default=(
            "business.form.submitted,commerce.order.confirmed,"
            "security.user.welcome,work.approval.requested,work.item.assigned,"
            "commerce.order.created,order-confirmation,invoice,general.notification"
        ),
        alias="KALP_DEFAULT_EMAIL_FIXED_TEMPLATES",
    )
    email_smtp_private_host_allowlist: str = Field(
        default="", alias="KALP_EMAIL_SMTP_PRIVATE_HOST_ALLOWLIST"
    )
    email_verification_max_age_hours: int = Field(
        default=24, alias="KALP_EMAIL_VERIFICATION_MAX_AGE_HOURS"
    )
    email_connection_activation_enabled: bool = Field(
        default=False, alias="KALP_EMAIL_CONNECTION_ACTIVATION_ENABLED"
    )
    email_dispatch_queue_enabled: bool = Field(
        default=False, alias="KALP_EMAIL_DISPATCH_QUEUE_ENABLED"
    )
    email_delivery_worker_enabled: bool = Field(
        default=False, alias="KALP_EMAIL_DELIVERY_WORKER_ENABLED"
    )
    growth_delivery_enabled: bool = Field(default=False, alias="KALP_GROWTH_DELIVERY_ENABLED")
    growth_meta_redirect_uri: str = Field(default="", alias="KALP_GROWTH_META_REDIRECT_URI")
    email_legacy_direct_send_enabled: bool = Field(
        default=True, alias="KALP_EMAIL_LEGACY_DIRECT_SEND_ENABLED"
    )
    email_delivery_tenant_allowlist: str = Field(
        default="", alias="KALP_EMAIL_DELIVERY_TENANT_ALLOWLIST"
    )
    email_receipt_ingest_token: str | None = Field(
        default=None, alias="KALP_EMAIL_RECEIPT_INGEST_TOKEN"
    )
    email_daily_tenant_limit: int = Field(
        default=500, ge=1, le=100000, alias="KALP_EMAIL_DAILY_TENANT_LIMIT"
    )
    email_hourly_recipient_limit: int = Field(
        default=10, ge=1, le=1000, alias="KALP_EMAIL_HOURLY_RECIPIENT_LIMIT"
    )
    system_user_password: str | None = Field(default=None, alias="KALPZERO_SYSTEM_USER_PASSWORD")
    skip_startup_migrations: bool = Field(default=False, alias="KALP_SKIP_STARTUP_MIGRATIONS")
    shipping_webhook_secret: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "KALPZERO_SHIPPING_WEBHOOK_SECRET",
            "KALP_SHIPPING_WEBHOOK_SECRET",
        ),
        description="Shared secret required for shipping carrier status webhooks.",
    )
    allow_mock_payments: bool = Field(
        default=False,
        validation_alias=AliasChoices(
            "KALPZERO_ALLOW_MOCK_PAYMENTS",
            "KALP_ALLOW_MOCK_PAYMENTS",
        ),
        description="Development-only flag to allow mock payments. Ignored in production.",
    )
    shipping_tracking_poller_enabled: bool = Field(default=True, alias="KALP_SHIPPING_TRACKING_POLLER_ENABLED")
    abandoned_cart_sweep_enabled: bool = Field(
        default=True, alias="KALP_ABANDONED_CART_SWEEP_ENABLED"
    )
    abandoned_cart_sweep_interval_seconds: int = Field(
        default=900, ge=30, le=86400, alias="KALP_ABANDONED_CART_SWEEP_INTERVAL_SECONDS"
    )
    abandoned_cart_inactivity_minutes: int = Field(
        default=60, ge=5, le=60 * 24 * 30, alias="KALP_ABANDONED_CART_INACTIVITY_MINUTES"
    )
    abandoned_cart_max_reminders: int = Field(
        default=2, ge=1, le=5, alias="KALP_ABANDONED_CART_MAX_REMINDERS"
    )
    abandoned_cart_reminder_cooldown_hours: int = Field(
        default=24, ge=1, le=168, alias="KALP_ABANDONED_CART_REMINDER_COOLDOWN_HOURS"
    )


    model_config = SettingsConfigDict(
        env_file=str(ROOT_ENV_FILE),
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )

    @field_validator("jwt_secret", "encryption_key")
    @classmethod
    def validate_required_secrets(cls, value: str) -> str:
        if value.lower() in FORBIDDEN_SECRET_VALUES or len(value) < 32:
            raise ValueError("Secrets must be unique and at least 32 characters long.")
        return value

    @field_validator("rnd_service_token")
    @classmethod
    def validate_rnd_service_token(cls, value: str | None) -> str | None:
        if value is not None and len(value.strip()) < 32:
            raise ValueError("KALP_RND_SERVICE_TOKEN must contain at least 32 characters.")
        return value.strip() if value else None

    @field_validator("email_receipt_ingest_token")
    @classmethod
    def validate_email_receipt_token(cls, value: str | None) -> str | None:
        if value is not None and len(value.strip()) < 32:
            raise ValueError("KALP_EMAIL_RECEIPT_INGEST_TOKEN must contain at least 32 characters.")
        return value.strip() if value else None

    @property
    def database_url(self) -> str:
        return self.control_database_url

    @property
    def mongo_url(self) -> str:
        return self.runtime_mongo_url

    @property
    def redis_url(self) -> str:
        return self.ops_redis_url

    @field_validator("website_provider")
    @classmethod
    def validate_website_provider(cls, value: str) -> str:
        normalized = value.strip().lower()
        if normalized not in {"github_self_hosted"}:
            raise ValueError("KALPZERO_WEBSITE_PROVIDER must be github_self_hosted.")
        return normalized

    @field_validator("website_public_url_mode")
    @classmethod
    def validate_website_public_url_mode(cls, value: str) -> str:
        normalized = value.strip().lower()
        if normalized not in {"path", "subdomain"}:
            raise ValueError("KALPZERO_WEBSITE_PUBLIC_URL_MODE must be path or subdomain.")
        return normalized

    @property
    def website_root_host(self) -> str:
        explicit = (self.website_root_domain or "").strip().lower()
        if explicit:
            return explicit
        parsed = urlparse(self.public_web_url)
        return parsed.hostname.lower() if parsed.hostname else "kalptree.xyz"

    @property
    def website_samples_root_path(self) -> Path:
        explicit = (self.website_samples_root or "").strip()
        if explicit:
            return Path(explicit).expanduser()
        sites_root = Path(self.website_local_repo_root).expanduser()
        return sites_root.parent / ".business-samples"

    @property
    def website_reserved_subdomain_labels(self) -> set[str]:
        return {
            entry.strip().lower()
            for entry in self.website_reserved_subdomains.split(",")
            if entry.strip()
        }

    @property
    def default_email_template_keys(self) -> set[str]:
        return {
            entry.strip()
            for entry in self.default_email_fixed_templates.split(",")
            if entry.strip()
        }

    @property
    def email_smtp_private_hosts(self) -> set[str]:
        return {
            entry.strip().lower().rstrip(".")
            for entry in self.email_smtp_private_host_allowlist.split(",")
            if entry.strip()
        }

    @property
    def email_delivery_tenants(self) -> set[str]:
        return {
            entry.strip()
            for entry in self.email_delivery_tenant_allowlist.split(",")
            if entry.strip()
        }


@lru_cache
def get_settings() -> Settings:
    return Settings()


# ---------------------------------------------------------------------------
# SEO / KalpSEO config values (imported by app.services.seo_service.*)
# ---------------------------------------------------------------------------

def _read_int(name: str, default: int) -> int:
    import os
    raw = os.getenv(name)
    if raw is None:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _read_float(name: str, default: float) -> float:
    import os
    raw = os.getenv(name)
    if raw is None:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


SEO_BENCHMARK_YEAR = 2026

DEFAULT_COMPANY_NAME = "This Website"
DEFAULT_REPORT_AUDIENCE = "Management Board"
DEFAULT_SERVICE_PILLARS = [
    "Primary service visibility",
    "Commercial search positioning",
    "Market discovery",
]
DEFAULT_MARKET_FOCUS_KEYWORDS = [
    "primary service",
    "commercial intent",
    "customer demand",
]

CRAWL_MAX_PAGES = _read_int("SEO_SPY_CRAWL_MAX_PAGES", 500)
CRAWL_MAX_DEPTH = _read_int("SEO_SPY_CRAWL_MAX_DEPTH", 5)
BROKEN_LINK_CHECK_LIMIT = _read_int("SEO_SPY_BROKEN_LINK_CHECK_LIMIT", 20)
HTTP_TIMEOUT_SECONDS = _read_float("SEO_SPY_HTTP_TIMEOUT_SECONDS", 8.0)
COMPETITOR_FETCH_TIMEOUT_SECONDS = _read_float("SEO_SPY_COMPETITOR_FETCH_TIMEOUT_SECONDS", 5.0)
CRAWL_RETRY_DELAY_SECONDS = _read_float("SEO_SPY_CRAWL_RETRY_DELAY_SECONDS", 0.35)

MONGO_URL = os.getenv("MONGO_URL", "mongodb://localhost:27017")
MONGODB_DB_NAME = os.getenv("MONGODB_DB_NAME", "seo_spy_agent")

PROJECT_ROOT = Path(__file__).resolve().parents[2]
TEMPLATES_DIR = PROJECT_ROOT / "app" / "templates"
REPORTS_DIR = Path("/tmp/reports") if os.getenv("VERCEL") == "1" else PROJECT_ROOT / "reports"

SEO_BENCHMARKS = {
    "title_length": {"min": 50, "max": 60, "label": "50-60 characters"},
    "meta_description_length": {"min": 140, "max": 160, "label": "140-160 characters"},
    "h1_count": {"target": 1, "label": "Exactly 1 H1"},
    "viewport_meta": {"target": True, "label": "Viewport meta present for mobile-first indexing"},
    "alt_text_coverage": {"target": 100, "label": "100% descriptive alt-text coverage"},
    "internal_link_density": {"min": 65, "max": 100, "label": "65%+ internal link density"},
    "canonical": {"target": True, "label": "Self-referencing canonical tag present"},
}

AUDIT_WEIGHTS = {
    "metadata": 20,
    "headings": 20,
    "technical": 20,
    "performance": 15,
    "links": 15,
    "accessibility": 10,
}

SITEWIDE_BENCHMARKS = {
    "title_coverage": {"min": 90, "label": "90%+ sampled pages with optimized titles"},
    "meta_description_coverage": {"min": 85, "label": "85%+ sampled pages with optimized meta descriptions"},
    "h1_compliance": {"min": 90, "label": "90%+ sampled pages with exactly one H1"},
    "canonical_coverage": {"min": 95, "label": "95%+ sampled pages with canonical tags"},
    "indexability_coverage": {"min": 90, "label": "90%+ sampled pages indexable unless intentionally excluded"},
    "structured_data_coverage": {"min": 50, "label": "50%+ sampled pages with structured data"},
    "social_metadata_coverage": {"min": 80, "label": "80%+ sampled pages with Open Graph or Twitter metadata"},
    "substantive_content_coverage": {"min": 70, "label": "70%+ sampled pages with at least 300 words of substantive copy"},
    "alt_text_coverage": {"min": 95, "label": "95%+ sitewide alt-text coverage across sampled images"},
    "broken_internal_link_ratio": {"max": 2, "label": "0-2% broken internal links across checked samples"},
    "unique_title_coverage": {"min": 100, "label": "100% unique titles across sampled pages"},
    "unique_meta_coverage": {"min": 100, "label": "100% unique meta descriptions across sampled pages"},
}

SITEWIDE_AUDIT_WEIGHTS = {
    "metadata": 30,
    "content": 20,
    "indexation": 20,
    "serp": 15,
    "integrity": 15,
}

PRIORITY_ORDER = {
    "High": 0,
    "Medium": 1,
    "Low": 2,
}
