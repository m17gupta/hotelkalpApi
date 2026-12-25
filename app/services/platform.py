from urllib.parse import urlparse

from typing import Any

from fastapi import HTTPException

import json

import logging
import re

logger = logging.getLogger(__name__)

from copy import deepcopy

from app.schemas.requests import PermanentDeleteRequest

from sqlalchemy import select

from sqlalchemy.orm import Session

from cryptography.fernet import Fernet

from app.db.mongo import (

    RuntimeDocumentStore,

    build_runtime_database_name,

    describe_tenant_runtime_document_store,

    get_runtime_document_store,

    get_runtime_mongo_database,

    provision_runtime_document_store_for_tenant,

)

from app.db.models import AgencyModel, TenantWebsiteDomainModel, UserModel

from app.core.config import Settings, get_settings
from app.services.website_hosts import reserved_website_host

from app.repositories import platform as platform_repository

from app.services.errors import ConflictError, NotFoundError, ValidationError

from app.services.auth import create_user, hash_password

from app.schemas.requests import RegisterRequest

from app.services.website_provisioning import (

    get_missing_website_automation_settings,

    provision_business_website,

    resolve_public_website_host,

    serialize_website_deployment,

    sync_self_hosted_website_domains,

)

from app.services.site_templates import build_template_assignment, upsert_template_assignment

from app.services.vertical_definitions import approved_vertical_projections

from app.services.website_workspace import initialize_website_workspace

from app.db.mongo_serialization import serialize_mongo
from app.utils.dictionaries import deep_merge

from pymongo import ReturnDocument

from app.schemas.requests import (

    BusinessBlueprintPayloadRequest,

)

from typing import Any

from datetime import datetime, UTC



cipher = Fernet("z0lI1j4f2G5A4uXzM8x2nJ6V9kQ0cR7wYp3Fh8sTgUQ=")



BASE_MODULES = [

    "platform.auth",

    "platform.registry",

    "platform.audit",

    "imports.pipeline",

    "publishing.pages",

    "ai.runtime",

]



VERTICAL_MODULES = {

    "commerce": [

        "commerce.catalog",

        "commerce.inventory",

        "commerce.orders",

        "commerce.fulfillment",

        "commerce.finance",

    ],

    "travel": ["travel.packages", "travel.leads"],

    "hotel": [

        "hotel.properties",

        "hotel.inventory",

        "hotel.reservations",

        "hotel.operations",

    ],

    "portfolio": [],

    "real_estate": [
        "real_estate.companies", "real_estate.properties", "real_estate.crm",
        "real_estate.visits", "real_estate.analytics",
    ],

    "rental": [
        "rental.fleet", "rental.availability", "rental.bookings",
        "rental.operations", "rental.finance", "rental.analytics",
    ],

    "clinic": ["clinic.appointments", "clinic.patients", "clinic.tests", "clinic.medicines", "clinic.management"],

    "single_doctor": ["single_doctor.website"],

    "school": ["school.operations"],

    "lms": ["lms.learning"],

    "construction": ["construction.projects", "construction.inspections"],

    "event": ["event.events", "event.registrations"],

}



BASE_FEATURES = [

    "hybrid-tenancy",

    "fail-closed-rbac",

    "import-dry-run",

    "outbox-events",

    "tenant-ai-governance",

]



ONBOARDING_VERTICALS = {"portfolio", "commerce", "hotel", "clinic", "travel", "rental"}



VERTICAL_LABEL_MAPPING = {

    "Retail & Commerce": "commerce",

    "ecommerce": "commerce",

    "ecom": "commerce",

    "Hospitality & Tourism": "hotel",

    "Real Estate & Property": "real_estate",

    "Rental": "rental",

    "Car Rental": "rental",

    "Vehicle Rental": "rental",

    "Healthcare & Medical": "clinic",

    "Portfolio": "portfolio",
    "Business Portfolio": "portfolio",
    "business_portfolio": "portfolio",

    "CMS (Content Management System)": "portfolio",

    "cms (content management system)": "portfolio",

    "cms": "portfolio",

    "website": "portfolio",

    "general": "portfolio",

}



def normalize_vertical_pack(vertical_pack: str) -> str:

    if not isinstance(vertical_pack, str):

        return ""

    val = vertical_pack.strip().lower()

    for k, v in VERTICAL_LABEL_MAPPING.items():

        if k.lower() == val:

            return v

    return val

KNOWN_VERTICALS = set(VERTICAL_MODULES.keys())



BLUEPRINT_METADATA_FIELDS = [



    "admin_email", "adminPassword", "templates", "toneTags",

    "primaryGoal", "masterPrompt",

]



VERTICAL_READINESS = {

    "commerce": {

        "status": "pilot_ready",

        "modules": VERTICAL_MODULES["commerce"],

        "capabilities": [

            "catalog governance",

            "warehouse and stock control",

            "fulfillment and shipment operations",

            "pricing and tax",

            "payments and refunds",

            "invoice issuance",

        ],

    },

    "hotel": {

        "status": "pilot_ready",

        "modules": VERTICAL_MODULES["hotel"],

        "capabilities": [

            "property and inventory",

            "reservation lifecycle",

            "operations and staff",

            "folio, payment, refund, and invoice",

        ],

    },

    "travel": {

        "status": "pilot_ready",

        "modules": VERTICAL_MODULES["travel"],

        "capabilities": [

            "packages, itineraries and supplier catalogues",

            "locations and departures",

            "lead pipeline",

        ],

    },

    "rental": {
        "status": "pilot_ready",
        "modules": VERTICAL_MODULES["rental"],
        "capabilities": [
            "fleet and vehicle profiles",
            "time-based availability",
            "deterministic quotes and bookings",
            "handover, return and inspections",
            "deposits, charges and settlement",
        ],
    },

}



def serialize_agency(agency) -> dict[str, object]:

    raw_domains = getattr(agency, "whitelabel_domains", None) or []

    legacy_domain = getattr(agency, "whitelabel_domain", None)

    domains = [d for d in raw_domains if d]

    if legacy_domain and legacy_domain not in domains:

        domains = [legacy_domain, *domains]

    return {

        "id": str(agency.id),

        "slug": agency.slug,

        "name": agency.name,

        "region": agency.region,

        "owner_user_id": str(agency.owner_user_id),

        "created_at": agency.created_at.isoformat(),

        "languages": agency.languages,

        "currencies": agency.currencies,

        "whitelabel_domains": domains,

        "whitelabel_domain": domains[0] if domains else None,

        "whitelabel_nginx_config_filename": getattr(

            agency, "whitelabel_nginx_config_filename", None

        ),

    }





def _normalize_agency_whitelabel_domain(value: str) -> str:

    raw_value = (value or "").strip()

    if not raw_value:

        return ""



    if "://" in raw_value:

        parsed = urlparse(raw_value)

        if parsed.scheme.lower() not in {"http", "https"}:

            raise ValidationError("White-label domains must use http or https when a scheme is supplied.")

        if parsed.username or parsed.password or parsed.query or parsed.fragment:

            raise ValidationError("Enter a hostname without credentials, query parameters, or fragments.")

        if parsed.path not in {"", "/"}:

            raise ValidationError("Enter a hostname without a URL path.")

        try:

            if parsed.port is not None:

                raise ValidationError("Enter a hostname without a port.")

        except ValueError as exc:

            raise ValidationError("Enter a valid white-label domain.") from exc

        hostname = parsed.hostname or ""

    else:

        if any(character in raw_value for character in "/?#@:"):

            raise ValidationError("Enter a hostname without a scheme, path, credentials, or port.")

        hostname = raw_value



    normalized = hostname.strip().lower().rstrip(".")

    if len(normalized) > 253:

        raise ValidationError("White-label domain must be 253 characters or fewer.")



    labels = normalized.split(".")

    label_pattern = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")

    if (

        len(labels) < 2

        or labels[-1].isdigit()

        or any(not label_pattern.fullmatch(label) for label in labels)

    ):

        raise ValidationError("Enter a valid domain such as portal.example.com.")

    return normalized





def _agency_whitelabel_nginx_filename(agency: AgencyModel) -> str:

    existing_filename = (agency.whitelabel_nginx_config_filename or "").strip().lower()

    if re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,127}", existing_filename):

        return existing_filename



    safe_slug = re.sub(r"[^a-z0-9-]+", "-", agency.slug.lower()).strip("-") or "agency"

    safe_slug = re.sub(r"-{2,}", "-", safe_slug)[:80].rstrip("-") or "agency"

    id_suffix = re.sub(r"[^a-z0-9]+", "", str(agency.id).lower())[:12] or "config"

    return f"agency-{safe_slug}-{id_suffix}-whitelabel"[:128].rstrip("-.")





def update_agency_whitelabel_domains(

    db: Session,

    settings: Settings,

    *,

    agency: AgencyModel,

    domains: list[str],

    actor_user_id: str,

) -> dict[str, object]:

    normalized_domains: list[str] = []

    seen_domains: set[str] = set()

    for value in domains:

        normalized = _normalize_agency_whitelabel_domain(value)

        if not normalized or normalized in seen_domains:

            continue

        seen_domains.add(normalized)

        normalized_domains.append(normalized)



    for domain in normalized_domains:
        if reserved_website_host(settings, domain):
            raise ConflictError(f"Domain '{domain}' is reserved for the platform.")

    for other_agency in platform_repository.list_agencies(db):

        if str(other_agency.id) == str(agency.id):

            continue

        other_domains = {

            str(domain).strip().lower().rstrip(".")

            for domain in (other_agency.whitelabel_domains or [])

            if domain

        }

        if other_agency.whitelabel_domain:

            other_domains.add(other_agency.whitelabel_domain.strip().lower().rstrip("."))

        duplicate_domains = seen_domains.intersection(other_domains)

        if duplicate_domains:

            duplicate = sorted(duplicate_domains)[0]

            raise ConflictError(f"Domain '{duplicate}' is already assigned to another agency.")



    for domain in normalized_domains:

        historical_domain = platform_repository.get_tenant_website_domain_by_host(db, host=domain)

        current_domain = db.scalar(

            select(TenantWebsiteDomainModel).where(TenantWebsiteDomainModel.host == domain)

        )

        if historical_domain is not None or current_domain is not None:

            raise ConflictError(f"Domain '{domain}' is already assigned to a Business website.")



    old_domains = {

        str(domain).strip().lower().rstrip(".")

        for domain in (agency.whitelabel_domains or [])

        if domain

    }

    if agency.whitelabel_domain:

        old_domains.add(agency.whitelabel_domain.strip().lower().rstrip("."))



    config_filename = _agency_whitelabel_nginx_filename(agency)

    from app.services.deployment_pipeline import NginxService, SSLService



    nginx_status = NginxService.sync_agency_whitelabel_config(

        config_name=config_filename,

        server_names=normalized_domains,

        sudo=settings.website_domain_provisioner_sudo,

        sudo_password=settings.system_user_password,

    )

    if normalized_domains:

        domains_changed = old_domains != seen_domains

        only_added_domains = bool(old_domains) and old_domains < seen_domains

        replaced_or_removed_domains = bool(old_domains) and domains_changed and not only_added_domains

        owner_email = str(agency.owner_user_id or "").strip()

        acme_email = settings.website_acme_email

        if not acme_email and "@" in owner_email and "." in owner_email.rsplit("@", 1)[-1]:

            acme_email = owner_email

        ssl_status = SSLService.provision_certificate_for_domains(

            normalized_domains,

            acme_email or "admin@kalptree.xyz",

            certificate_name=config_filename,

            expand=only_added_domains,

            force_renewal=replaced_or_removed_domains,

            sudo=settings.website_domain_provisioner_sudo,

            sudo_password=settings.system_user_password,

        )

    else:

        ssl_status = SSLService.delete_certificate(

            config_filename,

            sudo=settings.website_domain_provisioner_sudo,

            sudo_password=settings.system_user_password,

        )



    agency.whitelabel_domains = normalized_domains

    agency.whitelabel_domain = normalized_domains[0] if normalized_domains else None

    agency.whitelabel_nginx_config_filename = config_filename if normalized_domains else None

    db.add(agency)

    platform_repository.create_audit_event(

        db,

        tenant_id=None,

        actor_user_id=actor_user_id,

        action="platform.agency.whitelabel_domains.updated",

        subject_type="agency",

        subject_id=str(agency.id),

        metadata_json={

            "domains": normalized_domains,

            "nginx_config_filename": config_filename if normalized_domains else None,

            "nginx_status": nginx_status,

            "ssl_status": ssl_status,

        },

    )

    db.commit()

    db.refresh(agency)



    response = serialize_agency(agency)

    response["whitelabel_nginx_status"] = nginx_status

    response["whitelabel_ssl_status"] = ssl_status

    return response





def get_agency_by_id(db: Session, *, agency_id: str) -> dict[str, object]:

    agency = platform_repository.get_agency_by_id(db, agency_id)

    if agency is None:

        raise NotFoundError(f"Agency '{agency_id}' was not found.")

    return serialize_agency(agency)





def serialize_tenant(

    tenant,

    *,

    settings: Settings | None = None,

    bootstrap: dict[str, object] | None = None,

    website_deployment=None,

    website_domains: list[object] | None = None,

) -> dict[str, object]:

    vertical_packs = tenant.vertical_packs if isinstance(tenant.vertical_packs, list) else [tenant.vertical_packs]

    payload = {

        "id": str(tenant.id),

        "agency_id": str(tenant.agency_id),

        "slug": tenant.slug,

        "display_name": tenant.display_name,

        "infra_mode": tenant.infra_mode,

        "vertical_packs": vertical_packs,

        "business_type": tenant.business_type,

        "feature_flags": tenant.feature_flags,

        "dedicated_profile_id": str(tenant.dedicated_profile_id) if tenant.dedicated_profile_id else None,

        "mongo_db_name": tenant.mongo_db_name,

        "created_at": tenant.created_at.isoformat(),

        "admin_email":tenant.admin_email

    }

    if settings is not None:

        resolved_bootstrap = bootstrap

        if resolved_bootstrap is None:

            from app.services import publishing as publishing_service

            try:

                resolved_bootstrap = publishing_service.summarize_tenant_runtime_documents(

                    get_runtime_document_store(settings),

                    tenant_slug=tenant.slug,

                    database_name=tenant.mongo_db_name,

                )

            except Exception:

                resolved_bootstrap = {

                    "seeded_documents": [],

                    "seeded_document_count": 0,

                    "page_slugs": [],

                }



        payload["runtime_documents"] = {

            **describe_tenant_runtime_document_store(settings, tenant_slug=tenant.slug),

            "bootstrap": resolved_bootstrap,

        }

    payload["website_deployment"] = serialize_website_deployment(website_deployment, domains=website_domains)

    return payload





def serialize_audit_event(event) -> dict[str, object]:

    return {

        "id": str(event.id),

        "tenant_id": str(event.tenant_id) if event.tenant_id else None,

        "tenant_name": event.tenant_name,

        "actor_user_id": str(event.actor_user_id),

        "actor_email": event.actor_email,

        "action": event.action,

        "description": event.description,

        "subject_type": event.subject_type,

        "subject_id": str(event.subject_id),

        "request_path": event.request_path,

        "request_method": event.request_method,

        "status_code": event.status_code,

        "ip_address": event.ip_address,

        "user_agent": event.user_agent,

        "metadata": sanitize_evidence(event.metadata_json),

        "created_at": event.created_at.isoformat(),

    }





def serialize_outbox_event(event) -> dict[str, object]:

    return {

        "id": str(event.id),

        "tenant_id": str(event.tenant_id) if event.tenant_id else None,

        "aggregate_id": str(event.aggregate_id),

        "event_name": event.event_name,

        "payload": sanitize_evidence(event.payload_json),

        "status": event.status,

        "created_at": event.created_at.isoformat(),

    }





_SENSITIVE_EVIDENCE_KEYS = {

    "access_token", "api_key", "authorization", "connection_string", "cookie",

    "credential", "credentials", "password", "private_key", "refresh_token",

    "secret", "token",

}





def _is_sensitive_evidence_key(key: object) -> bool:

    normalized = str(key).lower().replace("-", "_")

    return normalized in _SENSITIVE_EVIDENCE_KEYS or any(

        marker in normalized

        for marker in (

            "api_key", "authorization", "connection_string", "cookie",

            "credential", "password", "private_key", "secret", "token",

        )

    )





def sanitize_evidence(value):

    if isinstance(value, dict):

        return {

            str(key): (

                "[REDACTED]"

                if _is_sensitive_evidence_key(key)

                else sanitize_evidence(item)

            )

            for key, item in value.items()

        }

    if isinstance(value, list):

        return [sanitize_evidence(item) for item in value]

    return value





def _url_scheme(url: str) -> str:

    parsed = urlparse(url)

    if "+" in parsed.scheme:

        return parsed.scheme.split("+", maxsplit=1)[0]

    return parsed.scheme





def _first_non_empty_string(*values: object) -> str | None:

    for value in values:

        if isinstance(value, str):

            normalized = value.strip()

            if normalized:

                return normalized

    return None





def _legacy_metadata_from_v2_blueprint(blueprint) -> dict[str, Any]:

    from app.services.blueprint_v2 import serialize_v2_as_v1



    data = blueprint.model_dump(mode="json")

    payload = serialize_v2_as_v1(blueprint).get("payload", {})

    business = data.get("business") if isinstance(data.get("business"), dict) else {}

    tenant = data.get("tenant") if isinstance(data.get("tenant"), dict) else {}

    brand = business.get("brand") if isinstance(business.get("brand"), dict) else {}

    brand_taglines = (

        brand.get("brandTaglines")

        if isinstance(brand.get("brandTaglines"), dict)

        else {}

    )

    contact = business.get("contact") if isinstance(business.get("contact"), dict) else {}

    communications = (

        contact.get("communications")

        if isinstance(contact.get("communications"), dict)

        else {}

    )

    platform = data.get("platform") if isinstance(data.get("platform"), dict) else {}



    return {

        "businessProfile": payload.get("businessProfile", {}),

        "brandAssets": payload.get("brandAssets", {}),

        "brandValue": {

            "values": brand.get("values") or brand.get("coreValues") or [],

            "brandTaglines": {

                "primary_slogan": _first_non_empty_string(

                    brand_taglines.get("primary_slogan"),

                    brand.get("tagline"),

                )

                or "",

                "secondary_message": _first_non_empty_string(

                    brand_taglines.get("secondary_message"),

                )

                or "",

                "short_message": _first_non_empty_string(

                    brand_taglines.get("short_message"),

                )

                or "",

            },

            "socialMedia": brand.get("socialMedia") or brand.get("socialLinks") or [],

        },

        "localization": payload.get("localization", {}),

        "commerce": payload.get("commerce", {}),

        "enabled_modules": payload.get("enabled_modules", []),

        "enabled_features": payload.get("enabled_features", []),

        "business_type": business.get("businessType") or payload.get("business_type"),

        "admin_email": _first_non_empty_string(

            tenant.get("primaryAdminEmail"),

            communications.get("primaryEmail"),

            payload.get("admin_email"),

        ),

        "vertical_packs": platform.get("packs") or payload.get("vertical_packs") or [],

    }





def _canonicalize_onboarding_blueprint(

    *,

    tenant,

    extra_metadata: dict[str, Any],

    business_blueprint: dict[str, Any],

    agency_slug: str,

    infra_mode: str,

    admin_email: str | None,

):

    from app.schemas.blueprint_v2 import BlueprintV2

    from app.services import publishing as publishing_service

    from app.services.blueprint_v2 import extend_blueprint



    merged = deepcopy(

        publishing_service._default_blueprint_v2(

            tenant,

            extra_metadata,

        )

    )

    deep_merge(merged, business_blueprint)



    tenant_section = merged.setdefault("tenant", {})

    tenant_section["id"] = str(getattr(tenant, "id", ""))

    tenant_section["slug"] = getattr(tenant, "slug", "")

    tenant_section["agencySlug"] = agency_slug

    tenant_section["deploymentMode"] = infra_mode



    resolved_admin_email = _first_non_empty_string(

        business_blueprint.get("admin_email"),

        tenant_section.get("primaryAdminEmail")

        if isinstance(tenant_section, dict)

        else None,

        admin_email,

    )

    if resolved_admin_email:

        tenant_section["primaryAdminEmail"] = resolved_admin_email



    return extend_blueprint(BlueprintV2.model_validate(merged))





def _configuration_requirements(settings: Settings) -> list[dict[str, object]]:

    """Return redacted configuration readiness; never return secret values."""



    def requirement(

        key: str,

        *,

        owner: str,

        purpose: str,

        configured: bool | None,

        required_for: list[str],

        source_hint: str,

        sensitive: bool = True,

    ) -> dict[str, object]:

        return {

            "key": key,

            "owner": owner,

            "purpose": purpose,

            "configured": configured,

            "requiredFor": required_for,

            "sourceHint": source_hint,

            "sensitive": sensitive,

        }



    github_source = (

        "GitHub account Settings > Developer settings > fine-grained token; "

        "limit repository access to Kalp templates and generated sites."

    )

    infrastructure_source = "Obtain from the current in-house server or database administrator."

    return [

        requirement(

            "KALP_CONTROL_DATABASE_URL",

            owner="kalp-business-api",

            purpose="PostgreSQL control-plane authority",

            configured=_url_scheme(settings.control_database_url) in {"postgres", "postgresql"},

            required_for=["onboarding", "KCP", "publishing"],

            source_hint="Create a dedicated PostgreSQL database and least-privilege application role.",

        ),

        requirement(

            "KALP_MONGO_URL",

            owner="kalp-business-api",

            purpose="Tenant-isolated runtime documents and Blueprint content",

            configured=settings.runtime_doc_store_mode == "mongo" and bool(settings.runtime_mongo_url),

            required_for=["onboarding", "CMS", "ecommerce", "Studio"],

            source_hint="MongoDB Atlas Connect > Drivers, or the self-hosted Mongo administrator.",

        ),

        requirement(

            "KALP_REDIS_URL",

            owner="kalp-business-api",

            purpose="Cache, queue and operational coordination",

            configured=_url_scheme(settings.ops_redis_url) in {"redis", "rediss"},

            required_for=["onboarding", "Operations"],

            source_hint="Redis provider connection details or the in-house Redis administrator.",

        ),

        requirement(

            "KALPZERO_JWT_SECRET",

            owner="kalp-business-api",

            purpose="Authenticated service and Admin sessions",

            configured=bool(settings.jwt_secret),

            required_for=["login", "Admin", "internal APIs"],

            source_hint="Generate with a cryptographic secret generator; share only with approved JWT verifiers.",

        ),

        requirement(

            "KALPZERO_ENCRYPTION_KEY",

            owner="kalp-business-api",

            purpose="Encryption of protected integration material",

            configured=bool(settings.encryption_key),

            required_for=["credentials", "integrations"],

            source_hint="Generate independently from the JWT secret and store in the server secret store.",

        ),

        requirement(

            "KALPZERO_GITHUB_TOKEN",

            owner="kalp-business-api",

            purpose="Create and update generated website repositories",

            configured=bool(settings.github_token),

            required_for=["GitHub onboarding", "generated-site updates"],

            source_hint=github_source,

        ),

        requirement(

            "KALPZERO_GITHUB_REPO_OWNER",

            owner="kalp-business-api",

            purpose="Owner/organization for generated repositories",

            configured=bool(settings.github_repo_owner),

            required_for=["GitHub onboarding"],

            source_hint="Use the GitHub user or organization that owns generated tenant repositories.",

            sensitive=False,

        ),

        requirement(

            "KALPZERO_GITHUB_ECOMMERCE_TEMPLATE_OWNER/REPO",

            owner="kalp-business-api",

            purpose="Canonical ecommerce template coordinates",

            configured=bool(

                settings.github_ecommerce_template_owner

                and settings.github_ecommerce_template_repo

            ),

            required_for=["ecommerce onboarding"],

            source_hint="Use the approved ecommerce template repository owner and repository name.",

            sensitive=False,

        ),

        requirement(

            "KALPZERO_SERVER_PUBLIC_IP",

            owner="kalp-business-api",

            purpose="DNS target for self-hosted tenant subdomains",

            configured=bool(settings.website_server_public_ip),

            required_for=["self-hosted deployment"],

            source_hint=infrastructure_source,

            sensitive=False,

        ),

        requirement(

            "KALPZERO_WEBSITE_ACME_EMAIL",

            owner="kalp-business-api",

            purpose="TLS certificate registration and expiry notices",

            configured=bool(settings.website_acme_email),

            required_for=["HTTPS tenant domains"],

            source_hint="Use the monitored platform operations email address.",

            sensitive=False,

        ),

        requirement(

            "KALP_OPS_SERVICE_TOKEN",

            owner="kalp-operations",

            purpose="Operations worker authentication to Business Core",

            configured=None,

            required_for=["build", "deploy", "rollback"],

            source_hint="Issue an operations-worker JWT from the same Business Core trust configuration.",

        ),

        requirement(

            "KALP_SITE_REPO_ROOT / KALP_SITE_RUNTIME_ROOT",

            owner="kalp-operations",

            purpose="Allowed checkout and immutable runtime roots",

            configured=None,

            required_for=["self-hosted deployment", "rollback"],

            source_hint=infrastructure_source,

            sensitive=False,

        ),

    ]





def get_onboarding_readiness(

    settings: Settings,

    *,

    db: Session | None = None,

    requested_vertical_pack: str | None = None,

    requested_vertical_packs: list[str] | None = None,

    infra_mode: str | None = None,

    dedicated_profile_id: str | None = None,

) -> dict[str, object]:

    dynamic_projections = approved_vertical_projections(db) if db is not None else {}

    dynamic_canonical = {

        projection["key"]: projection

        for projection in dynamic_projections.values()

    }

    supported_verticals = set(ONBOARDING_VERTICALS)

    supported_verticals.update(

        key

        for key, projection in dynamic_canonical.items()

        if projection["onboardingEligible"]

    )

    known_verticals = set(KNOWN_VERTICALS) | set(dynamic_projections)

    requested_verticals: list[str] = []

    for vertical in [requested_vertical_pack, *(requested_vertical_packs or [])]:

        normalized = normalize_vertical_pack(vertical) if vertical else ""

        projection = dynamic_projections.get(normalized)

        canonical = projection["key"] if projection else normalized

        if canonical and canonical not in requested_verticals:

            requested_verticals.append(canonical)

    blockers: list[str] = []

    warnings: list[str] = []

    checks: list[dict[str, str]] = []



    is_test_env = settings.env == "test"



    control_driver = _url_scheme(settings.control_database_url)

    if control_driver == "sqlite":

        message = "Control plane is running on SQLite. Business onboarding requires Postgres."

        if is_test_env:

            warnings.append(message)

            checks.append({"key": "control_plane", "status": "warn", "detail": message})

        else:

            blockers.append(message)

            checks.append({"key": "control_plane", "status": "fail", "detail": message})

    else:

        checks.append({"key": "control_plane", "status": "pass", "detail": f"Control plane driver is {control_driver}."})



    runtime_mode = settings.runtime_doc_store_mode

    if runtime_mode != "mongo":

        message = f"Runtime document store mode is '{runtime_mode}'. Business onboarding requires 'mongo'."

        if is_test_env:

            warnings.append(message)

            checks.append({"key": "runtime_documents", "status": "warn", "detail": message})

        else:

            blockers.append(message)

            checks.append({"key": "runtime_documents", "status": "fail", "detail": message})

    else:

        checks.append({"key": "runtime_documents", "status": "pass", "detail": "Runtime documents are configured for MongoDB."})



    ops_driver = _url_scheme(settings.ops_redis_url)

    if ops_driver != "redis":

        message = f"Ops cache and queue driver is '{ops_driver}'. Business onboarding requires Redis."

        blockers.append(message)

        checks.append({"key": "ops_cache_queue", "status": "fail", "detail": message})

    else:

        checks.append({"key": "ops_cache_queue", "status": "pass", "detail": "Ops cache and queue are configured for Redis."})



    if infra_mode == "dedicated" and not dedicated_profile_id:

        blockers.append("Dedicated tenant onboarding requires a dedicated_profile_id.")

    if infra_mode == "shared" and dedicated_profile_id:

        blockers.append("Shared tenant onboarding must not include a dedicated_profile_id.")



    for requested_vertical in requested_verticals:

        if requested_vertical not in known_verticals and requested_vertical not in dynamic_canonical:

            blockers.append(f"Unknown vertical pack requested: {requested_vertical}.")

            continue



        if requested_vertical not in supported_verticals:

            blockers.append(

                f"Requested vertical pack is not approved for onboarding yet: {requested_vertical}."

            )

            continue



        projection = dynamic_canonical.get(requested_vertical)

        if projection:

            known_infrastructure_checks = {

                "postgresql", "mongodb", "redis", "website_automation"

            }

            unverified_requirements = sorted(

                set(projection["infrastructureRequirements"])

                - known_infrastructure_checks

            )

            if unverified_requirements:

                blockers.append(

                    "Approved vertical has infrastructure requirements without an onboarding verifier: "

                    + ", ".join(unverified_requirements)

                    + "."

                )



    if settings.env != "production":

        warnings.append(

            f"Environment is '{settings.env}'. Use production-grade infra and secrets before onboarding external businesses."

        )



    missing_website_settings = get_missing_website_automation_settings(settings)

    if missing_website_settings:

        detail = "Business website automation is not configured. Missing: " + ", ".join(missing_website_settings) + "."

        warnings.append(detail)

        checks.append({"key": "website_automation", "status": "warn", "detail": detail})

    else:

        automation_detail = (

            "GitHub template repo automation and self-hosted website deployment are configured."

            if settings.website_provider == "github_self_hosted"

            else "GitHub template repo automation and Vercel deployment automation are configured."

        )

        checks.append(

            {

                "key": "website_automation",

                "status": "pass",

                "detail": automation_detail,

            }

        )



    return {

        "ready": not blockers,

        "environment": settings.env,

        # Human-readable environment and immutable provisioning authority are
        # deliberately separate. Clients must echo only this server-issued ID
        # in X-Kalp-Environment-Id; "development" is not an authority token.
        "environment_id": settings.environment_id,

        "supported_vertical_packs": sorted(supported_verticals),

        "planned_vertical_packs": sorted(

            (KNOWN_VERTICALS | set(dynamic_canonical)) - supported_verticals

        ),

        "requested_vertical_packs": requested_verticals,

        "infra_mode": infra_mode,

        "blockers": blockers,

        "warnings": warnings,

        "checks": checks,

        "configuration_requirements": _configuration_requirements(settings),

        "vertical_readiness": ({

            vertical: (

                {

                    "status": "approved",

                    "source": "approved-vertical-definition",

                    "version": dynamic_canonical[vertical]["version"],

                    "checksum": dynamic_canonical[vertical]["checksum"],

                    "modules": dynamic_canonical[vertical]["modules"],

                    "capabilities": dynamic_canonical[vertical]["capabilities"],

                    "readiness": dynamic_canonical[vertical]["readiness"],

                }

                if vertical in dynamic_canonical

                else VERTICAL_READINESS[vertical]

            )

            for vertical in requested_verticals

            if vertical in dynamic_canonical or vertical in VERTICAL_READINESS

        } or {

            vertical: VERTICAL_READINESS[vertical]

            for vertical in sorted(ONBOARDING_VERTICALS)

            if vertical in VERTICAL_READINESS

        }),

    }





def assert_onboarding_ready(

    settings: Settings,

    *,

    db: Session | None = None,

    vertical_pack: str,

    infra_mode: str,

    dedicated_profile_id: str | None,

) -> None:

    readiness = get_onboarding_readiness(

        settings,

        db=db,

        requested_vertical_pack=vertical_pack,

        infra_mode=infra_mode,

        dedicated_profile_id=dedicated_profile_id,

    )

    if not readiness["ready"]:

        raise ValidationError("Tenant onboarding blocked: " + " ".join(readiness["blockers"]))





def create_agency(

    db: Session,

    *,

    actor_user_id: str,

    slug: str,

    name: str,

    region: str,

    owner_user_id: str,

    password: str,

    associate_actor_legacy: bool = True,

) -> dict[str, object]:

    if platform_repository.get_agency_by_slug(db, slug):

        raise ConflictError(f"Agency slug '{slug}' already exists.")



    agency = platform_repository.create_agency(

        db,

        slug=slug,

        name=name,

        region=region,

        owner_user_id=owner_user_id,

        hashed_password=hash_password(password),

    )



    if owner_user_id and password:

        existing_user = db.scalar(select(UserModel).where(UserModel.email == owner_user_id))

        if not existing_user:

            try:

                create_user(

                    db,

                    RegisterRequest(

                        email=owner_user_id,

                        password=password,

                        role="agency",

                        agency_slug=slug,

                        name=name.split("@", 1)[0],

                        agency_id = agency.id

                    ),

                )

            except Exception as exc:

                raise ValidationError(f"Failed to create agency owner user: {exc}") from exc

        else:

            # Associate existing user with the agency if not already associated

            if not existing_user.agency_id:

                existing_user.agency_id = agency.id

                db.add(existing_user)



    platform_repository.create_audit_event(

        db,

        tenant_id=None,

        actor_user_id=actor_user_id,

        action="platform.agency.created",

        subject_type="agency",

        subject_id=str(agency.id),

        metadata_json={"slug": agency.slug},

    )

    # Associate the agency with the actor user

    user = db.scalar(select(UserModel).where(UserModel.id == actor_user_id))

    if user and associate_actor_legacy:

        user.agency_id = agency.id

        db.add(user)



    db.commit()



    return serialize_agency(agency)





def list_all_agencies(db: Session) -> list[dict[str, object]]:

    return [serialize_agency(item) for item in platform_repository.list_agencies(db)]





def create_tenant(

    db: Session,

    settings: Settings,

    *,

    actor_user_id: str,

    agency_slug: str,

    slug: str,

    display_name: str,

    infra_mode: str,

    vertical_pack: str,

    business_type: str | None,

    admin_email: str | None,

    admin_password: str | None = None,

    templates: list[dict[str, Any]] | None = None,

    tone_tags: list[dict[str, Any]] | None = None,

    primary_goal: dict[str, Any] | None = None,

    master_prompt: str | None = None,

    primary_domains: list[str] | None,

    languages: list[str] | None,

    primary_language: str | None,

    feature_flags: list[str],

    dedicated_profile_id: str | None,

    businessProfile: dict[str, Any] | None = None,

    brandAssets: dict[str, Any] | None = None,

    brandValue: dict[str, Any] | None = None,

    localization: dict[str, Any] | None = None,

    commerce: dict[str, Any] | None = None,

    mediaConfiguration: dict[str, Any] | None = None,

    enabledModules: list[str] | None = None,

    business_blueprint: dict[str, Any] | None = None,

    jobs: dict[str, Any] | None = None,

    website_seed: dict[str, Any] | None = None,

    associate_actor_legacy: bool = True,

    requested_tenant_id: str | None = None,

    authority_capability_codes: list[str] | None = None,

    skip_mongodb_bootstrap: bool = False,

) -> dict[str, object]:



    agency = platform_repository.get_agency_by_slug(db, agency_slug)

    if agency is None:

        raise NotFoundError(f"Agency '{agency_slug}' was not found.")



    # Normalize vertical_pack if it matches a known industry label

    vertical_pack = normalize_vertical_pack(vertical_pack)



    from app.services.capabilities import normalize_capability_codes

    feature_flags = normalize_capability_codes(

        feature_flags,

        vertical=vertical_pack,

        allowed_codes=authority_capability_codes,

    )



    if platform_repository.get_tenant_by_slug(db, slug):

        raise ConflictError(f"Tenant slug '{slug}' already exists.")



    assert_onboarding_ready(

        settings,

        db=db,

        vertical_pack=vertical_pack,

        infra_mode=infra_mode,

        dedicated_profile_id=dedicated_profile_id,

    )



    mongo_db_name = build_runtime_database_name(settings, tenant_slug=slug)



    tenant = platform_repository.create_tenant(

        db,

        agency_id=agency.id,

        slug=slug,

        display_name=display_name,

        infra_mode=infra_mode,

        vertical_pack=vertical_pack,

        business_type=business_type,

        feature_flags=feature_flags,

        dedicated_profile_id=dedicated_profile_id,

        mongo_db_name=mongo_db_name,

        admin_email=admin_email,

        tenant_id=requested_tenant_id,

    )

    

    if not skip_mongodb_bootstrap:

        runtime_provisioning = provision_runtime_document_store_for_tenant(

            settings,

            tenant_slug=tenant.slug,

            vertical_pack=tenant.vertical_packs,

        )

    else:

        runtime_provisioning = {

            "database": mongo_db_name,

            "status": "pending_devops",

        }



    from app.services import publishing as publishing_service



    normalized_languages: list[str] = []

    seen_languages: set[str] = set()

    for value in languages or []:

        if not isinstance(value, str):

            continue

        normalized_value = value.strip().lower().replace("_", "-")

        if not normalized_value or normalized_value in seen_languages:

            continue

        seen_languages.add(normalized_value)

        normalized_languages.append(normalized_value)

    resolved_primary_language = (

        primary_language.strip().lower().replace("_", "-")

        if isinstance(primary_language, str) and primary_language.strip()

        else ""

    )

    if resolved_primary_language and resolved_primary_language not in seen_languages:

        normalized_languages.insert(0, resolved_primary_language)

        seen_languages.add(resolved_primary_language)

    if not normalized_languages:

        normalized_languages = [resolved_primary_language or "en"]

    if not resolved_primary_language:

        resolved_primary_language = normalized_languages[0]



    admin_theme = publishing_service._theme_for_vertical("", admin=True)

    public_theme = publishing_service._theme_for_vertical("", admin=False)



    from app.services.blueprint_modules import profile_for_vertical

    try:

        vertical_profile = profile_for_vertical(vertical_pack)

        default_modules = vertical_profile.get("modules") or []

    except Exception:

        default_modules = [

            "publishing.pages",

            "publishing.discovery",

            "publishing.blueprints",

        ]



    resolved_modules = enabledModules if (enabledModules and len(enabledModules) > 0) else default_modules



    extra_metadata = {

        "tenant_id": str(tenant.id),

        "tenant_slug": tenant.slug,

        "version": 1,

        "business_label": tenant.display_name,

        "vertical_packs": tenant.vertical_packs,

        "enabled_modules": resolved_modules,

        "enabled_features": list(dict.fromkeys([*(vertical_profile.get("features", []) if vertical_pack in {"hotel", "travel"} else []), *(feature_flags or [])])),

        "admin_email": admin_email,

        "adminPassword": admin_password,

        "templates": templates,

        "toneTags": tone_tags,

        "primaryGoal": primary_goal,

        "masterPrompt": master_prompt,

        "agency_slug": agency_slug,

        "business_type": business_type,

        "infra_mode":    infra_mode,

        "businessProfile": {

        "businessInfo": {

            "name": tenant.display_name,

            "industry":    "",

            "legalName":   "",

            "foundedDate": "",

        },

        "communications": {

            "supportEmail": "",

            "salesEmail":   "",

            "pressEmail":   "",

            "primaryEmail": "",

        },

        "contactInfo": {

            "primaryPhone": "",

            "whatsapp":     "",

            "website":      "",

            "workingHours": "",

        },

        "legalRegulatory": {

            "registrationNumber": "",

            "taxId":              "",

        },

    },

        "brandAssets": {

            "admin_theme":  admin_theme,

            "public_theme": public_theme,

            "logo": "",

            "icon": ""

        },

        "brandValue": {

            "values": [],

            "brandTaglines": {

                "primary_slogan": "",

                "secondary_message": "",

                "short_message": "",

            },

            "socialMedia": [], 

        },

        "commerce": {

        "storeConfig": {

            "address": {

                "line1":      "",

                "line2":      "",

                "city":       "",

                "state":      "",

                "postalCode": "",

                "country":    "",

            },

            "taxRegistration": {

                "type":        "GSTIN",   # "GSTIN" | "VAT" | "EIN" | "OTHER"

                "number":      "",

                "legalEntity": "",

            },

            "orderNumber": {

                "prefix":     "ORD-",

                "suffix":     "",

                "padding":    5,

                "nextNumber": 1001,

            },

        },

        "currenciesTaxes": {

            "currency": {

                "baseCurrency": "USD",

            },

            "formatting": {

                "symbolPosition":    "before",   # "before" | "after"

                "thousandsSeparator": ",",        # "," | "." | " "

                "decimalSeparator":   ".",        # "." | ","

                "decimalPlaces":      2,

            },

            "tax": {

                "pricesIncludeTax": False,

                "taxRules": [],

                # each entry: {

                #   "id": str, "label": str, "rate": float,

                #   "region": str, "inclusive": bool, "enabled": bool

                # }

            },

        },

        "paymentProviders": {

            "gateways": [

                {"id": "stripe",   "name": "Stripe",   "enabled": False, "publicKey": "", "testMode": True},

                {"id": "razorpay", "name": "Razorpay", "enabled": False, "publicKey": "", "testMode": True},

                {"id": "paypal",   "name": "PayPal",   "enabled": False, "publicKey": "", "testMode": True},

            ],

            "manualMethods": [{"id": "cod", "label": "Cash on delivery", "enabled": True}, {"id": "cash", "label": "Pay at pickup", "enabled": True}],

            # each entry: { "id": str, "label": str, "instructions": str, "enabled": bool }

        },

        "shippingRegions": {

            "localFulfillment": {

                "localPickup":   True,

                "localDelivery": False,

            },

            "freeShipping": {

                "threshold": 0,

            },

            "zones": [],

            # each entry: {

            #   "id": str, "name": str, "regions": [],

            #   "rateType": "flat" | "weight",

            #   "flatRate": float, "weightRate": float, "enabled": bool

            # }

        },

        "checkoutPolicies": {

            "customerAccounts": {

                "guestCheckout":  True,

                "requireAccount": False,

                "marketingOptIn": False,

            },

            "requiredFields": {

                "requirePhone":   False,

                "requireCompany": False,

            },

            "policies": {

                "refund":   {"label": "Refund / return policy", "url": ""},

                "shipping": {"label": "Shipping policy",        "url": ""},

                "terms":    {"label": "Terms of service",        "url": ""},

                "privacy":  {"label": "Privacy policy",          "url": ""},

            },

        },

        },

        "mediaConfiguration": {

            "selectedProvider": "local",

            "cloudinary": {

                "cloudName": "",

                "apiKey": "",

                "apiSecret": "",

            },

            "s3": {

                "bucketName": "",

                "region": "",

                "accessKeyId": "",

                "secretAccessKey": "",

                "endpoint": "",

            },

        },

        "localization": localization,

        "jobs": jobs,

    }



    if(businessProfile):

        deep_merge(extra_metadata["businessProfile"], businessProfile)

    if(brandAssets):

        deep_merge(extra_metadata["brandAssets"], brandAssets)

    if(brandValue):

        deep_merge(extra_metadata["brandValue"], brandValue)

    if(localization):

        extra_metadata["localization"] = localization

    if(commerce):

        deep_merge(extra_metadata["commerce"], commerce)

    if(mediaConfiguration):

        deep_merge(extra_metadata["mediaConfiguration"], mediaConfiguration)

    if(enabledModules):

        extra_metadata["enabled_modules"] = enabledModules

    if not skip_mongodb_bootstrap and business_blueprint:

        for key in BLUEPRINT_METADATA_FIELDS:

            if key in business_blueprint and business_blueprint[key] is not None:

                extra_metadata[key] = business_blueprint[key]

        nested_admin_email = _first_non_empty_string(

            business_blueprint.get("admin_email"),

            (

                business_blueprint.get("tenant", {}).get("primaryAdminEmail")

                if isinstance(business_blueprint.get("tenant"), dict)

                else None

            ),

            (

                business_blueprint.get("business", {})

                .get("contact", {})

                .get("communications", {})

                .get("primaryEmail")

                if isinstance(business_blueprint.get("business"), dict)

                and isinstance(

                    business_blueprint.get("business", {}).get("contact"),

                    dict,

                )

                and isinstance(

                    business_blueprint.get("business", {})

                    .get("contact", {})

                    .get("communications"),

                    dict,

                )

                else None

            ),

        )

        if nested_admin_email is not None:

            admin_email = nested_admin_email

            extra_metadata["admin_email"] = nested_admin_email

        if "adminPassword" in business_blueprint and business_blueprint["adminPassword"] is not None:

            admin_password = business_blueprint["adminPassword"]

        try:

            canonical_blueprint = _canonicalize_onboarding_blueprint(

                tenant=tenant,

                extra_metadata=extra_metadata,

                business_blueprint=business_blueprint,

                agency_slug=agency_slug,

                infra_mode=infra_mode,

                admin_email=admin_email,

            )

        except Exception as exc:

            raise ValidationError(

                f"Provided business_blueprint is invalid: {exc}"

            ) from exc

        extra_metadata.update(_legacy_metadata_from_v2_blueprint(canonical_blueprint))

        extra_metadata["business_blueprint"] = canonical_blueprint.model_dump(

            mode="json"

        )

    if not skip_mongodb_bootstrap:

        runtime_bootstrap = publishing_service.bootstrap_tenant_runtime_documents(

            get_runtime_document_store(settings),

            tenant,

            extra_metadata=extra_metadata,

        )

        runtime_database = get_runtime_mongo_database(settings, database_name=tenant.mongo_db_name)



        # Seed the canonical Blueprint V2 before initializing KCP and Studio

        # projections. Blueprint remains the business-intent authority used by

        # capability updates, KCP pins and the Studio workspace.

        from app.services.blueprint_v2 import (

            BlueprintService,

            HISTORY_COLLECTION,

            ensure_blueprint_v2_indexes,

        )

        from app.schemas.blueprint_v2 import BlueprintV2



        try:

            ensure_blueprint_v2_indexes(runtime_database)

            if (

                isinstance(extra_metadata.get("business_blueprint"), dict)

                and extra_metadata["business_blueprint"]

            ):

                v2_blueprint = BlueprintV2.model_validate(

                    extra_metadata["business_blueprint"]

                ).model_dump(mode="json")

            else:

                v2_blueprint = publishing_service._default_blueprint_v2(

                    tenant,

                    extra_metadata,

                )

            runtime_database["business_blueprints_v2"].replace_one(

                {"tenant.id": str(tenant.id)},

                v2_blueprint,

                upsert=True,

            )

            runtime_database[HISTORY_COLLECTION].insert_one(

                {

                    **v2_blueprint,

                    "recordedAt": datetime.now(UTC),

                    "recordedBy": "onboarding",

                }

            )

        except Exception:

            # Preserve existing onboarding behavior while making initialization

            # failures explicit in logs. Downstream Blueprint-dependent operations

            # continue to fail closed if the canonical document is unavailable.

            import logging



            logging.getLogger(__name__).exception(

                "Blueprint V2 initialization failed during tenant creation"

            )



        try:

            from app.repositories.kcp import ensure_kcp_tenant_indexes



            ensure_kcp_tenant_indexes(runtime_database)

        except Exception:

            # Reversible KCP indexes are also initialized lazily by the internal API.

            import logging

            logging.getLogger(__name__).exception(

                "KCP tenant index initialization failed during tenant creation"

            )



        website_template_assignment = upsert_template_assignment(

            runtime_database,

            build_template_assignment(

                settings,

                tenant_slug=tenant.slug,

                vertical=tenant.vertical_packs,

            ),

        )

        website_workspace = initialize_website_workspace(

            runtime_database,

            tenant=tenant,

            extra_metadata=extra_metadata,

            website_seed=website_seed,

        )

        

        serialized_website_workspace = serialize_mongo(website_workspace)



        from app.services.knowledge import bootstrap_onboarding_profile

        bootstrap_onboarding_profile(

            db,

            get_runtime_mongo_database(settings),

            tenant=tenant,

            actor_id=actor_user_id,

            profile={

                "business": {

                    "name": tenant.display_name,

                    "industry": (

                        (extra_metadata.get("businessProfile") or {})

                        .get("businessInfo", {})

                        .get("industry", "")

                        if isinstance(extra_metadata.get("businessProfile"), dict)

                        else ""

                    ),

                    "businessType": extra_metadata.get("business_type") or business_type or "",

                },

                "vertical": tenant.vertical_packs,

                "modules": list(extra_metadata.get("enabled_modules") or []),

                "capabilities": list(extra_metadata.get("enabled_features") or feature_flags),

                "localization": extra_metadata.get("localization") or {},

                "website": {

                    "template": serialize_mongo(website_template_assignment),

                    "workspace": serialized_website_workspace,

                    "categorySeeds": list((website_seed or {}).get("categories") or []),

                    "attributeSeeds": list((website_seed or {}).get("attributes") or []),

                    "businessContexts": list((website_seed or {}).get("businessContexts") or []),

                },

            },

        )

    else:

        runtime_bootstrap = {"seeded_document_count": 0}

        serialized_website_workspace = {}

        website_template_assignment = None

 



    

    platform_repository.create_audit_event(

        db,

        tenant_id=str(tenant.id),

        actor_user_id=actor_user_id,

        action="platform.tenant.created",

        subject_type="tenant",

        subject_id=str(tenant.id),

        metadata_json={

            "slug": tenant.slug,

            "agency_slug": agency.slug,

            "runtime_database": runtime_provisioning["database"],

            "seeded_document_count": runtime_bootstrap["seeded_document_count"],

            "website_workspace": serialized_website_workspace,

        },

    )

    

    platform_repository.enqueue_outbox_event(

        db,

        tenant_id=str(tenant.id),

        aggregate_id=str(tenant.id),

        event_name="tenant.provisioned",

        payload_json={

            "tenant_slug": tenant.slug,

            "infra_mode": tenant.infra_mode,

            "vertical_packs": tenant.vertical_packs,

            "runtime_documents": {

                **runtime_provisioning,

                "bootstrap": runtime_bootstrap,

                "website_workspace": serialized_website_workspace,

            },

        },

    )

    # Associate the tenant and agency with the actor user

    user = db.scalar(select(UserModel).where(UserModel.id == actor_user_id))

    if user and associate_actor_legacy:

        user.tenant_id = str(tenant.id)

        user.agency_id = agency.id

        db.add(user)



    if admin_email and admin_password:

        existing_user = db.scalar(select(UserModel).where(UserModel.email == admin_email))

        if not existing_user:

            try:

                vert = str(tenant.vertical_packs or vertical_pack or "").strip().lower()

                role_for_vertical = f"{vert}_admin" if vert in ("hotel", "travel", "cms") else "tenant_admin"

                create_user(

                    db,

                    RegisterRequest(

                        email=admin_email,

                        password=admin_password,

                        role=role_for_vertical,

                        tenant_slug=slug,

                        istenantowner=True,

                        name=admin_email.split("@", 1)[0],

                    ),

                )

            except Exception as exc:

                raise ValidationError(f"Failed to create tenant admin user: {exc}") from exc

        else:

            # Associate existing user with the tenant if not already associated

            if not existing_user.tenant_id:

                existing_user.tenant_id = str(tenant.id)

                db.add(existing_user)



    db.commit()

    website_deployment = None

    website_domains = []



    return serialize_tenant(

        tenant,

        settings=settings,

        bootstrap={

            **runtime_provisioning,

            **runtime_bootstrap,

            "website_workspace": serialized_website_workspace,

            "website_template_assignment": serialize_mongo(website_template_assignment),

        },

        website_deployment=website_deployment,

        website_domains=website_domains,

    )





def list_all_tenants(db: Session, settings: Settings, *, agency_id: str | None = None) -> list[dict[str, object]]:

    from app.services.business_activity import add_business_dates
    return add_business_dates(db, [

        _serialize_tenant_with_details(

            db,

            settings,

            item,

            bootstrap={"seeded_documents": [], "seeded_document_count": 0, "page_slugs": []},

        )

        for item in platform_repository.list_tenants(db, agency_id=agency_id)

    ])





def delete_tenant(

    db: Session,

    settings: Settings,

    *,

    tenant_slug: str,

    purge_tenant_db: bool = False,

) -> dict[str, object]:

    tenant = get_tenant_or_raise(db, tenant_slug=tenant_slug)

    tenant_id = str(tenant.id)

    resolved_tenant_slug = tenant.slug

    tenant_database_name = tenant.mongo_db_name

    agency_id = tenant.agency_id



    # The user request asks to always delete the MongoDB database that the business is aligned with,

    # and all other things related to that tenant.

    purge_tenant_db = True

    tenant_database_purged = False



    try:

        # 1. Delete Vercel project and website deployment records from database (without committing)

        from app.services.website_provisioning import delete_tenant_website_deployment_records

        delete_tenant_website_deployment_records(db, tenant_id=tenant_id, commit=False)



        # 2 & 3 & 4. Cascade delete tenant, users, and related records from database
        platform_repository.delete_tenant_cascade(db, tenant_id=tenant_id)

        # 5. Commit all Postgres changes atomically BEFORE destructive external deletes
        # so a Postgres rollback can never leave MongoDB permanently dropped.
        db.commit()

    except Exception as exc:
        db.rollback()
        logger.exception("Tenant deletion failed, rolled back all Postgres changes for tenant=%s: %s", tenant_id, exc)
        raise exc

    # 6. Drop MongoDB database after authoritative Postgres commit
    if tenant_database_name:
        try:
            from app.db.mongo import get_mongo_client
            logger.info("Deleting MongoDB database: %s", tenant_database_name)
            client = get_mongo_client(settings.runtime_mongo_url)
            client.drop_database(tenant_database_name)
            tenant_database_purged = True
            logger.info("MongoDB database deleted successfully: %s", tenant_database_name)
        except Exception as exc:
            logger.exception(
                "Tenant %s deleted in Postgres, but failed to drop MongoDB database %s: %s",
                tenant_id,
                tenant_database_name,
                exc,
            )

    # 7. Delete Git repo (best-effort after Postgres commit)
    try:
        from app.services.website_provisioning import build_repository_name, _request_json, GITHUB_API_BASE, GITHUB_API_VERSION
        if settings.github_token and settings.github_repo_owner:
            actual_repo_name = build_repository_name(settings, tenant_slug=resolved_tenant_slug)
            _request_json(
                "DELETE",
                f"{GITHUB_API_BASE}/repos/{settings.github_repo_owner}/{actual_repo_name}",
                headers={
                    "Accept": "application/vnd.github+json",
                    "Authorization": f"Bearer {settings.github_token}",
                    "X-GitHub-Api-Version": GITHUB_API_VERSION,
                },
            )
    except Exception as e:
        # We ignore Git repo deletion errors since the repo might not exist on GitHub
        logger.warning("Ignoring GitHub repository deletion error for tenant=%s: %s", tenant_id, e)



    # Invalidate directory cache after successful commit

    invalidate_tenant_directory_cache(

        tenant_id=tenant_id,

        slug=resolved_tenant_slug,

        agency_id=str(agency_id) if agency_id else None,

    )



    result: dict[str, object] = {

        "deleted": True,

        "tenant_slug": resolved_tenant_slug,

        "tenant_database_purge_requested": purge_tenant_db,

        "tenant_database_purged": tenant_database_purged,

    }

    return result



def invalidate_tenant_directory_cache(

    *,

    tenant_id: str,

    slug: str,

    agency_id: str | None,

    previous_slug: str | None = None,

    previous_agency_id: str | None = None,

) -> None:

    """Drop Redis caches that embed tenant directory/summary data.



    ``list_all_tenants`` caches ``all_tenants:global`` / ``all_tenants:agency_*``

    for one hour, and ``get_current_tenant_summary`` caches ``tenant_summary:*``

    keyed by whatever ``session.tenant_id`` was at read time (the tenant UUID

    for tenant-scoped sessions, or the slug when a platform operator used the

    singular endpoint). Any write that mutates tenant rows -- or their

    serialized website-deployment state -- must call this, or the directory

    keeps serving stale rows until the TTL expires.

    """

    summary_keys = {tenant_id, slug, previous_slug} - {None}

    agency_keys = {agency_id, previous_agency_id} - {None}

    pass





async def update_tenant(db:Session, settings:Settings, tenant_id:str, payload:dict[str, Any]):

    tenant=platform_repository.get_tenant_by_id(db, tenant_id)

    if not tenant:

        raise NotFoundError(f"Tenant '{tenant_id}' was not found.")

    previous_slug = tenant.slug

    previous_agency_id = str(tenant.agency_id) if tenant.agency_id else None

    updated_tenant = platform_repository.update_tenant(db, tenant, payload)

    if "agency_id" in payload:
        agency = platform_repository.get_agency_by_id(db, payload["agency_id"])
        if agency is not None:
            logger.debug("Updating tenant %s agencySlug to %s", tenant.id, agency.slug)
            import asyncio

            def _sync_agency_slug() -> None:
                mongodb = get_runtime_mongo_database(get_settings(), database_name=tenant.mongo_db_name)
                mongodb["business_blueprints_v2"].update_one(
                    {"tenant.id": str(tenant.id)},
                    {"$set": {"tenant.agencySlug": agency.slug}},
                )

            await asyncio.to_thread(_sync_agency_slug)

    db.commit()

    invalidate_tenant_directory_cache(

        tenant_id=str(updated_tenant.id),

        slug=updated_tenant.slug,

        agency_id=str(updated_tenant.agency_id) if updated_tenant.agency_id else None,

        previous_slug=previous_slug,

        previous_agency_id=previous_agency_id,

    )

    return serialize_tenant(updated_tenant)



def get_onboarding_readiness_report(

    settings: Settings,

    *,

    db: Session | None = None,

    requested_vertical_pack: str | None = None,

    requested_vertical_packs: list[str] | None = None,

    infra_mode: str | None = None,

    dedicated_profile_id: str | None = None,

) -> dict[str, object]:

    return get_onboarding_readiness(

        settings,

        db=db,

        requested_vertical_pack=requested_vertical_pack,

        requested_vertical_packs=requested_vertical_packs,

        infra_mode=infra_mode,

        dedicated_profile_id=dedicated_profile_id,

    )





def get_tenant_or_raise(db: Session, *, tenant_slug: str):

    tenant = platform_repository.get_tenant_by_slug(db, tenant_slug)

    if tenant is None:

        tenant = platform_repository.get_tenant_by_id(db, tenant_slug)

    if tenant is None:

        raise NotFoundError(f"Tenant '{tenant_slug}' was not found.")

    return tenant





def get_registry_snapshot(db: Session, *, tenant_slug: str) -> dict[str, object]:

    tenant = get_tenant_or_raise(db, tenant_slug=tenant_slug)



    modules = list(BASE_MODULES)

    tenant_verticals = (

        tenant.vertical_packs

        if isinstance(tenant.vertical_packs, list)

        else [tenant.vertical_packs]

    )

    dynamic_projections = approved_vertical_projections(db)

    vertical_definitions: list[dict[str, object]] = []

    dynamic_features: list[str] = []

    for raw_vertical in tenant_verticals:

        vertical = normalize_vertical_pack(raw_vertical)

        projection = dynamic_projections.get(vertical)

        if projection:

            modules.extend(projection["modules"])

            dynamic_features.extend(projection["capabilities"])

            dynamic_features.extend(projection["features"])

            vertical_definitions.append({

                "key": projection["key"],

                "version": projection["version"],

                "checksum": projection["checksum"],

                "source": projection["source"],

            })

        elif vertical in VERTICAL_MODULES:

            modules.extend(VERTICAL_MODULES[vertical])

            vertical_definitions.append({

                "key": vertical,

                "version": None,

                "checksum": None,

                "source": "legacy-code-registry",

            })



    features = list(BASE_FEATURES)

    features.extend(tenant.feature_flags)

    features.extend(dynamic_features)

    if tenant.infra_mode == "dedicated":

        features.append("dedicated-infra-profile")



    return {

        "tenant_id": tenant.slug,

        "tenant_record_id": str(tenant.id),

        "agency_id": str(tenant.agency_id),

        "modules": sorted(set(modules)),

        "features": sorted(set(features)),

        "vertical_definitions": vertical_definitions,

        "generated_at": tenant.created_at.isoformat(),

    }





def get_current_tenant_summary(db: Session, settings: Settings, *, tenant_slug: str) -> dict[str, object]:

    tenant = get_tenant_or_raise(db, tenant_slug=tenant_slug)

    return _serialize_tenant_with_details(db, settings, tenant)





def sync_tenant_website_domains(

    db: Session,

    settings: Settings,

    *,

    actor_user_id: str,

    tenant_slug: str,

) -> dict[str, object]:

    tenant = get_tenant_or_raise(db, tenant_slug=tenant_slug)

    deployment = platform_repository.get_tenant_website_deployment(db, tenant_id=str(tenant.id))

    provider = (deployment.provider if deployment is not None else settings.website_provider).strip().lower()

    if provider != "github_self_hosted":

        raise ValidationError("Website domain sync is available only for the self-hosted website provider.")



    sync_self_hosted_website_domains(

        db,

        settings,

        tenant=tenant,

        actor_user_id=actor_user_id,

    )



    return _serialize_tenant_with_details(db, settings, tenant)





def sync_tenant_website_workspace(

    db: Session,

    settings: Settings,

    *,

    actor_user_id: str,

    tenant_slug: str,

) -> dict[str, object]:

    """Idempotently bring an existing business onto the DB-first Studio contract."""

    tenant = get_tenant_or_raise(db, tenant_slug=tenant_slug)

    runtime_database = get_runtime_mongo_database(settings, database_name=tenant.mongo_db_name)

    blueprint = runtime_database["business_blueprints_v2"].find_one(

        {"tenant.id": str(tenant.id)}

    ) or runtime_database["business_blueprints_v2"].find_one({}) or {}

    extra_metadata = blueprint

    if not isinstance(extra_metadata, dict):

        extra_metadata = {}



    state = initialize_website_workspace(

        runtime_database,

        tenant=tenant,

        extra_metadata=extra_metadata,

    )

    serialized_state = serialize_mongo(state)

    platform_repository.create_audit_event(

        db,

        tenant_id=str(tenant.id),

        actor_user_id=actor_user_id,

        action="platform.tenant.website_workspace.synced",

        subject_type="tenant",

        subject_id=str(tenant.id),

        metadata_json={"website_workspace": serialized_state},

    )

    db.commit()

    return {

        "tenant": serialize_mongo(_serialize_tenant_with_details(db, settings, tenant)),

        "website_workspace": serialized_state,

        "studio_url": f"/{tenant.slug}/studio",

    }





def resolve_public_tenant_by_host(db: Session, settings: Settings, *, host: str) -> dict[str, object]:

    resolved = resolve_public_website_host(db, settings, host=host)

    if resolved is None:

        raise NotFoundError(f"Host '{host}' is not mapped to a public tenant.")

    return resolved





def list_audit_events_for_scope(db: Session, *, tenant_slug: str, include_all_tenants: bool = False, **filters):

    tenant_id = None if tenant_slug == "platform_control" else get_tenant_or_raise(db, tenant_slug=tenant_slug).id

    items, total = platform_repository.list_audit_events(

        db, tenant_id=tenant_id, include_all_tenants=include_all_tenants, **filters

    )

    return [serialize_audit_event(item) for item in items], total





def list_outbox_events_for_scope(db: Session, *, tenant_slug: str, include_all_tenants: bool = False, **filters):

    tenant_id = None if tenant_slug == "platform_control" else get_tenant_or_raise(db, tenant_slug=tenant_slug).id

    items, total = platform_repository.list_outbox_events(

        db, tenant_id=tenant_id, include_all_tenants=include_all_tenants, **filters

    )

    return [serialize_outbox_event(item) for item in items], total





def _serialize_tenant_with_details(

    db: Session,

    settings: Settings,

    tenant,

    *,

    bootstrap: dict[str, object] | None = None,

) -> dict[str, object]:

    website_deployment = platform_repository.get_tenant_website_deployment(db, tenant_id=str(tenant.id))

    website_domains = platform_repository.list_tenant_website_domains(db, tenant_id=str(tenant.id))

    return serialize_tenant(

        tenant,

        settings=settings,

        bootstrap=bootstrap,

        website_deployment=website_deployment,

        website_domains=website_domains,

    )





def _encrypt_if_not_encrypted(val: str) -> str:

    if not val:

        return val

    try:

        cipher.decrypt(val.encode())

        return val

    except Exception:

        return cipher.encrypt(val.encode()).decode()





def _mask_value(val: str) -> str:

    if not val:

        return val

    length = len(val)

    if length <= 8:

        if length <= 4:

            return "*" * length

        return val[0] + "*" * (length - 2) + val[-1]

    return val[:4] + "*" * (length - 8) + val[-4:]





def _decrypt_and_mask(val: str) -> str:

    if not val:

        return val

    try:

        decrypted = cipher.decrypt(val.encode()).decode()

        return _mask_value(decrypted)

    except Exception:

        return _mask_value(val)





def decrypt_legacy_encrypted_value(value: str) -> str:

    """Decrypt recognized legacy Fernet ciphertext for one-time governed migration."""

    if not value:

        return ""

    try:

        return cipher.decrypt(value.encode()).decode()

    except Exception as exc:

        raise ValueError("Legacy credential is not recognized encrypted material") from exc





def _get_existing_cloudinary_value(existing_doc: dict | None, field: str) -> str:

    if not existing_doc:

        return ""

    payload = existing_doc.get("payload", {})

    media_conf = payload.get("mediaConfiguration", {})

    cloudinary = media_conf.get("cloudinary", {})

    return cloudinary.get(field) or ""





def _get_existing_v2_media_value(existing_doc: dict | None, field: str) -> str:

    if not existing_doc:

        return ""

    media_config = existing_doc.get("mediaConfiguration")

    if isinstance(media_config, dict):

        cloudinary_config = media_config.get("cloudinary")

        if isinstance(cloudinary_config, dict) and cloudinary_config.get(field):

            return cloudinary_config.get(field) or ""

    integrations = existing_doc.get("integrations", {})

    media = integrations.get("media", {}) if isinstance(integrations, dict) else {}

    if media.get(field):

        return media.get(field) or ""

    cloudinary = media.get("cloudinary", {}) if isinstance(media, dict) else {}

    if isinstance(cloudinary, dict):

        return cloudinary.get(field) or ""

    return ""





def _get_media_config_value(media: dict, *keys: str) -> str:

    for key in keys:

        value = media.get(key)

        if value:

            return value

    cloudinary = media.get("cloudinary")

    if isinstance(cloudinary, dict):

        for key in keys:

            value = cloudinary.get(key)

            if value:

                return value

    return ""





def _normalize_v2_media_integration(

    inner: dict[str, Any],

    *,

    existing_v2_doc: dict | None,

    existing_legacy_doc: dict | None,

) -> None:

    integrations = inner.setdefault("integrations", {})

    if not isinstance(integrations, dict):

        return



    media = integrations.get("media")

    if not isinstance(media, dict):

        media = {}

        integrations["media"] = media



    legacy_media = inner.get("mediaConfiguration")

    legacy_cloudinary = None

    if isinstance(legacy_media, dict) and legacy_media.get("selectedProvider") == "cloudinary":

        legacy_cloudinary = legacy_media.get("cloudinary")



    nested_cloudinary = media.get("cloudinary")

    if isinstance(nested_cloudinary, dict):

        media.setdefault("provider", nested_cloudinary.get("provider") or "cloudinary")

        media.setdefault("enabled", True)

        for source_key, target_key in (

            ("cloudName", "cloudName"),

            ("cloud_name", "cloudName"),

            ("apiKey", "apiKey"),

            ("api_key", "apiKey"),

            ("apiSecret", "apiSecret"),

            ("api_secret", "apiSecret"),

        ):

            if nested_cloudinary.get(source_key) and not media.get(target_key):

                media[target_key] = nested_cloudinary[source_key]



    if legacy_cloudinary and isinstance(legacy_cloudinary, dict):

        media.setdefault("provider", "cloudinary")

        media.setdefault("enabled", True)

        media.setdefault("mode", "live")

        for source_key, target_key in (

            ("cloudName", "cloudName"),

            ("cloud_name", "cloudName"),

            ("apiKey", "apiKey"),

            ("api_key", "apiKey"),

            ("apiSecret", "apiSecret"),

            ("api_secret", "apiSecret"),

        ):

            if legacy_cloudinary.get(source_key) and not media.get(target_key):

                media[target_key] = legacy_cloudinary[source_key]



    if not media:

        return



    media.setdefault("provider", "cloudinary")

    media.setdefault("enabled", True)

    media.setdefault("mode", "live")

    media.setdefault("credentialRef", f"business-blueprint-v2://integrations/media/{media.get('provider', 'cloudinary')}")



    for field in ("apiKey", "apiSecret"):

        if field not in media:

            continue

        value = media.get(field)

        if value and "*" in str(value):

            media[field] = (

                _get_existing_v2_media_value(existing_v2_doc, field)

                or _get_existing_cloudinary_value(existing_legacy_doc, field)

            )

        elif value:

            try:

                media[field] = _encrypt_if_not_encrypted(str(value))

            except Exception:

                pass



    cloud_name = _get_media_config_value(media, "cloudName", "cloud_name")

    api_key = _get_media_config_value(media, "apiKey", "api_key")

    api_secret = _get_media_config_value(media, "apiSecret", "api_secret")

    for field in ("cloudName", "cloud_name", "apiKey", "api_key", "apiSecret", "api_secret", "cloudinary"):

        media.pop(field, None)

    if cloud_name and api_key and api_secret:

        inner["mediaConfiguration"] = {

            "selectedProvider": "cloudinary",

            "cloudinary": {

                "cloudName": cloud_name,

                "apiKey": api_key,

                "apiSecret": api_secret,

            },

        }





def _get_existing_s3_value(existing_doc: dict | None, field: str) -> str:

    if not existing_doc:

        return ""

    payload = existing_doc.get("payload", {})

    media_conf = payload.get("mediaConfiguration", {})

    s3 = media_conf.get("s3", {})

    return s3.get(field) or ""





def _get_existing_smtp_value(existing_doc: dict | None, field: str) -> str:

    if not existing_doc:

        return ""

    payload = existing_doc.get("payload", {})

    smtp_details = payload.get("smtpDetails", {})

    return smtp_details.get(field) or ""





def _get_existing_gateway_value(existing_doc: dict | None, gateway_id: str, field: str) -> str:

    if not existing_doc:

        return ""

    payload = existing_doc.get("payload", {})

    commerce = payload.get("commerce", {})

    payment_providers = commerce.get("paymentProviders", {})

    gateways = payment_providers.get("gateways", [])

    for gateway in gateways:

        if isinstance(gateway, dict) and gateway.get("id") == gateway_id:

            return gateway.get(field) or ""

    return ""





def _get_existing_provider_value(existing_doc: dict | None, provider_id: str, field: str) -> str:

    if not existing_doc:

        return ""

    payload = existing_doc.get("payload", {})

    commerce = payload.get("commerce", {})

    shipping_providers = commerce.get("shippingProviders", {})

    providers = shipping_providers.get("providers", [])

    for provider in providers:

        if isinstance(provider, dict) and provider.get("id") == provider_id:

            return provider.get(field) or ""

    return ""





COMPATIBILITY_RESPONSE_FIELDS = (

    "mediaConfiguration",

    "smtpDetails",

    "analytics_tracking",

    "tags",

    "domains",

    "permalinkDetails",

    "invoiceTemplate",

    "invoiceCss",

    "features",

    "features_gated",

    "feature_gating_version",

    "enabled_features",

)



V2_STRIP_FIELDS = {

    "analytics_tracking",

    "mediaConfiguration",

    "smtpDetails",

}





def _mask_compatibility_sections(payload: dict[str, Any]) -> None:

    media_config = payload.get("mediaConfiguration")

    if isinstance(media_config, dict):

        if media_config.get("selectedProvider") == "cloudinary":

            cloudinary = media_config.get("cloudinary", {})

            if isinstance(cloudinary, dict):

                if "apiKey" in cloudinary and cloudinary["apiKey"]:

                    cloudinary["apiKey"] = _decrypt_and_mask(cloudinary["apiKey"])

                if "apiSecret" in cloudinary and cloudinary["apiSecret"]:

                    cloudinary["apiSecret"] = _decrypt_and_mask(cloudinary["apiSecret"])

        s3 = media_config.get("s3", {})

        if isinstance(s3, dict) and "secretAccessKey" in s3 and s3["secretAccessKey"]:

            s3["secretAccessKey"] = _decrypt_and_mask(s3["secretAccessKey"])



    smtp_details = payload.get("smtpDetails")

    if isinstance(smtp_details, dict) and "password" in smtp_details and smtp_details["password"]:

        smtp_details["password"] = _decrypt_and_mask(smtp_details["password"])



    commerce = payload.get("commerce")

    if isinstance(commerce, dict):

        payment_providers = commerce.get("paymentProviders")

        if isinstance(payment_providers, dict):

            gateways = payment_providers.get("gateways")

            if isinstance(gateways, list):

                for gateway in gateways:

                    if isinstance(gateway, dict):

                        if "apiKey" in gateway and gateway["apiKey"]:

                            gateway["apiKey"] = _decrypt_and_mask(gateway["apiKey"])

                        if "apiSecret" in gateway and gateway["apiSecret"]:

                            gateway["apiSecret"] = _decrypt_and_mask(gateway["apiSecret"])

                        if "webhookSecret" in gateway and gateway["webhookSecret"]:

                            gateway["webhookSecret"] = _decrypt_and_mask(gateway["webhookSecret"])



        shipping_providers = commerce.get("shippingProviders")

        if isinstance(shipping_providers, dict):

            providers = shipping_providers.get("providers")

            if isinstance(providers, list):

                for provider in providers:

                    if isinstance(provider, dict):

                        if "apiToken" in provider and provider["apiToken"]:

                            provider["apiToken"] = _decrypt_and_mask(provider["apiToken"])

                        if "username" in provider and provider["username"]:

                            provider["username"] = _decrypt_and_mask(provider["username"])

                        if "password" in provider and provider["password"]:

                            provider["password"] = _decrypt_and_mask(provider["password"])





def _mask_v2_integrations(doc: dict[str, Any]) -> None:

    integrations = doc.get("integrations")

    if not isinstance(integrations, dict):

        return

    media = integrations.get("media")

    if isinstance(media, dict):

        for field in ("apiKey", "apiSecret"):

            if media.get(field):

                media[field] = _decrypt_and_mask(str(media[field]))

        cloudinary = media.get("cloudinary")

        if isinstance(cloudinary, dict):

            for field in ("apiKey", "api_key", "apiSecret", "api_secret"):

                if cloudinary.get(field):

                    cloudinary[field] = _decrypt_and_mask(str(cloudinary[field]))





def _relocate_inline_v2_media_credentials(doc: dict[str, Any]) -> bool:

    changed = False

    

    # 1. Relocate mediaConfiguration to integrations.media

    media_conf = doc.get("mediaConfiguration")

    if isinstance(media_conf, dict):

        provider = media_conf.get("selectedProvider") or "cloudinary"

        integrations = doc.setdefault("integrations", {})

        if not isinstance(integrations, dict):

            integrations = {}

            doc["integrations"] = integrations

        media_integ = integrations.setdefault("media", {})

        if not isinstance(media_integ, dict):

            media_integ = {}

            integrations["media"] = media_integ

            

        media_integ["provider"] = provider

        if "enabled" in media_conf:

            media_integ["enabled"] = media_conf["enabled"]

        if "mode" in media_conf:

            media_integ["mode"] = media_conf["mode"]

        if "credentialRef" in media_conf:

            media_integ["credentialRef"] = media_conf["credentialRef"]

            

        prov_conf = media_conf.get(provider)

        if isinstance(prov_conf, dict):

            for k, v in prov_conf.items():

                media_integ[k] = v

                

        doc.pop("mediaConfiguration", None)

        changed = True

    elif "mediaConfiguration" in doc:

        doc.pop("mediaConfiguration", None)

        changed = True

        

    # 2. Relocate smtpDetails to integrations.email

    smtp_conf = doc.get("smtpDetails")

    if isinstance(smtp_conf, dict):

        integrations = doc.setdefault("integrations", {})

        if not isinstance(integrations, dict):

            integrations = {}

            doc["integrations"] = integrations

        email_integ = integrations.setdefault("email", {})

        if not isinstance(email_integ, dict):

            email_integ = {}

            integrations["email"] = email_integ

            

        email_integ["provider"] = "smtp"

        if "enabled" in smtp_conf:

            email_integ["enabled"] = smtp_conf["enabled"]

        if "mode" in smtp_conf:

            email_integ["mode"] = smtp_conf["mode"]

        if "credentialRef" in smtp_conf:

            email_integ["credentialRef"] = smtp_conf["credentialRef"]

            

        for k, v in smtp_conf.items():

            if k not in {"enabled", "mode", "credentialRef"}:

                email_integ[k] = v

                

        doc.pop("smtpDetails", None)

        changed = True

    elif "smtpDetails" in doc:

        doc.pop("smtpDetails", None)

        changed = True

        

    return changed





def _overlay_legacy_compatibility_fields(

    serialized: dict[str, Any],

    legacy_doc: dict[str, Any] | None,

) -> dict[str, Any]:

    if not legacy_doc or "payload" in serialized:

        return serialized



    legacy_serialized = serialize_mongo(legacy_doc)

    legacy_payload = legacy_serialized.get("payload", {})

    if not isinstance(legacy_payload, dict):

        return serialized



    for key in COMPATIBILITY_RESPONSE_FIELDS:

        if key in legacy_payload:

            if key not in serialized or not serialized[key]:

                serialized[key] = legacy_payload[key]

        elif legacy_doc and key in legacy_doc:

            if key not in serialized or not serialized[key]:

                serialized[key] = legacy_doc[key]



    _mask_compatibility_sections(serialized)

    return serialized





def select_business_blueprint_record(db, identity: str | None, *, tenant_slug: str | None = None):

    """Prefer the selected identity over insertion order in legacy duplicate DBs."""

    collection = db["business_blueprints_v2"]

    if identity:

        canonical = collection.find_one({"tenant.id": str(identity)})

        if canonical is not None:

            return canonical

        # Registered slug is a compatibility alias, never a database selector.

        alias = tenant_slug or identity

        rows = list(collection.find({"tenant.slug": str(alias)}).limit(2))

        return rows[0] if len(rows) == 1 else None

    # Callers without an identity may only use an unambiguous record.

    rows = list(collection.find({}).limit(2))

    return rows[0] if len(rows) == 1 else None





def get_business_blueprint(

    store: RuntimeDocumentStore,

    *,

    tenant_id: str | None = None,

    tenant_slug: str | None = None,

    database_name: str | None = None,

) -> dict[str, object]:

    db = get_runtime_mongo_database(get_settings(), database_name=database_name)

    doc = select_business_blueprint_record(db, tenant_id, tenant_slug=tenant_slug)

    if isinstance(doc, dict) and _relocate_inline_v2_media_credentials(doc):

        db["business_blueprints_v2"].replace_one({"_id": doc["_id"]}, doc)

    if doc is None:

        raise NotFoundError(f"Blueprint not found in database '{database_name}'")



    if doc and "payload" in doc:

        docin = doc["payload"]

        if isinstance(docin, dict):

            _mask_compatibility_sections(docin)

    

    serialized = serialize_mongo(doc)

    if "integrations" in serialized:

        _mask_v2_integrations(serialized)

    serialized.get("payload", {}).pop("adminPassword", None)



    if not serialized.get("mediaConfiguration"):

        media = (serialized.get("integrations") or {}).get("media")

        if isinstance(media, dict):

            provider = media.get("provider") or media.get("selectedProvider") or "cloudinary"

            c_dict = media.get("cloudinary") if isinstance(media.get("cloudinary"), dict) else {}

            s_dict = media.get("s3") if isinstance(media.get("s3"), dict) else {}

            serialized["mediaConfiguration"] = {

                "selectedProvider": provider,

                "cloudinary": {

                    "cloudName": media.get("cloudName") or media.get("cloud_name") or c_dict.get("cloudName") or c_dict.get("cloud_name") or "",

                    "apiKey": media.get("apiKey") or media.get("api_key") or c_dict.get("apiKey") or c_dict.get("api_key") or "",

                    "apiSecret": media.get("apiSecret") or media.get("api_secret") or c_dict.get("apiSecret") or c_dict.get("api_secret") or "",

                },

                "s3": {

                    "bucketName": media.get("bucketName") or media.get("bucket_name") or s_dict.get("bucketName") or s_dict.get("bucket_name") or "",

                    "region": media.get("region") or s_dict.get("region") or "",

                    "accessKeyId": media.get("accessKeyId") or media.get("access_key_id") or s_dict.get("accessKeyId") or s_dict.get("access_key_id") or "",

                    "secretAccessKey": media.get("secretAccessKey") or media.get("secret_access_key") or s_dict.get("secretAccessKey") or s_dict.get("secret_access_key") or "",

                    "endpoint": media.get("endpoint") or s_dict.get("endpoint") or "",

                },

            }

            serialized["media_configuration"] = serialized["mediaConfiguration"]



    return serialized





def _preserve_or_encrypt_secret(value: Any, get_existing_fn: Any, *, field_name: str) -> Any:
    """Preserve existing stored secret when masked, otherwise encrypt before persistence.

    Fails closed instead of silently storing plaintext credentials if encryption fails.
    """
    if value and isinstance(value, str) and "*" in value:
        return get_existing_fn()
    if value:
        try:
            return _encrypt_if_not_encrypted(value)
        except Exception as exc:
            logger.exception("Failed to encrypt blueprint secret field '%s': %s", field_name, exc)
            raise ValidationError(f"Unable to securely encrypt secret field '{field_name}'.") from exc
    return value


def put_business_blueprint(

    store: RuntimeDocumentStore,

    *,

    payload: dict[str, Any],

    tenant_id: str,

    tenant_slug: str,

    actor_id: str | None = None,

    database_name: str | None = None,

    authority_session: Any = None,

) -> dict[str, Any]:

    db = get_runtime_mongo_database(get_settings(), database_name=database_name)



    existing_v2_doc = select_business_blueprint_record(db, tenant_id, tenant_slug=tenant_slug)



    # If the caller sends the entire document wrapper

    # { id, document_key, tenant_slug, payload: {...}, updatedAt },

    # extract the inner payload to avoid storing data at payload.payload.<field>.

    inner = payload.get("payload") if isinstance(payload.get("payload"), dict) else payload



    # Extract V1 compatibility fields from incoming payload if present

    media_config_to_save = inner.get("mediaConfiguration") if isinstance(inner, dict) else None

    smtp_details_to_save = inner.get("smtpDetails") if isinstance(inner, dict) else None



    # Run encryption checks on mediaConfiguration if present

    if isinstance(media_config_to_save, dict):

        if media_config_to_save.get("selectedProvider") == "cloudinary":

            cloudinary = media_config_to_save.get("cloudinary", {})

            if isinstance(cloudinary, dict):
                if "apiKey" in cloudinary:
                    cloudinary["apiKey"] = _preserve_or_encrypt_secret(
                        cloudinary["apiKey"],
                        lambda: _get_existing_v2_media_value(existing_v2_doc, "apiKey"),
                        field_name="media.cloudinary.apiKey",
                    )
                if "apiSecret" in cloudinary:
                    cloudinary["apiSecret"] = _preserve_or_encrypt_secret(
                        cloudinary["apiSecret"],
                        lambda: _get_existing_v2_media_value(existing_v2_doc, "apiSecret"),
                        field_name="media.cloudinary.apiSecret",
                    )

        s3 = media_config_to_save.get("s3", {})
        if isinstance(s3, dict) and "secretAccessKey" in s3:
            s3["secretAccessKey"] = _preserve_or_encrypt_secret(
                s3["secretAccessKey"],
                lambda: _get_existing_v2_media_value(existing_v2_doc, "secretAccessKey"),
                field_name="media.s3.secretAccessKey",
            )

    # Run encryption checks on smtpDetails if present
    if isinstance(smtp_details_to_save, dict):
        if "password" in smtp_details_to_save:
            smtp_details_to_save["password"] = _preserve_or_encrypt_secret(
                smtp_details_to_save["password"],
                lambda: (((existing_v2_doc or {}).get("integrations") or {}).get("email") or {}).get("password") or "",
                field_name="email.password",
            )



    is_v2 = isinstance(inner, dict) and "platform" in inner and "tenant" in inner

    if is_v2:

        # Update integrations structure for V2

        if "integrations" not in inner or not isinstance(inner["integrations"], dict):

            inner["integrations"] = {}



        if isinstance(media_config_to_save, dict):

            provider = media_config_to_save.get("selectedProvider") or "cloudinary"

            enabled = media_config_to_save.get("enabled", True)

            if isinstance(enabled, str):

                enabled = enabled.lower() == "true"

            media_integ = {

                "provider": provider,

                "enabled": enabled,

                "mode": media_config_to_save.get("mode") or "test",

                "credentialRef": media_config_to_save.get("credentialRef") or ""

            }

            if provider == "cloudinary" and "cloudinary" in media_config_to_save:

                media_integ.update(media_config_to_save["cloudinary"])

            elif provider == "s3" and "s3" in media_config_to_save:

                media_integ.update(media_config_to_save["s3"])

            inner["integrations"]["media"] = media_integ



        if isinstance(smtp_details_to_save, dict):

            enabled = smtp_details_to_save.get("enabled", True)

            if isinstance(enabled, str):

                enabled = enabled.lower() == "true"

            email_integ = {

                "provider": "smtp",

                "enabled": enabled,

                "mode": "test",

                "credentialRef": smtp_details_to_save.get("credentialRef") or ""

            }

            email_integ.update({

                k: v for k, v in smtp_details_to_save.items()

                if k not in {"enabled", "credentialRef"}

            })

            inner["integrations"]["email"] = email_integ

        inner = {

            key: value

            for key, value in inner.items()

            if key not in V2_STRIP_FIELDS

        }

        # Save directly to V2 collection

        selector = {"_id": existing_v2_doc["_id"]} if existing_v2_doc else {"tenant.id": tenant_id}

        from app.services.ai_activation import guard_activation_change
        guard_activation_change(authority_session, existing_v2_doc, inner)
        if (inner.get("tenant") or {}).get("id") != tenant_id:
            raise HTTPException(403, "Blueprint identity must match the selected business.")
        if existing_v2_doc:
            selector["metadata.blueprintVersion"] = (existing_v2_doc.get("metadata") or {}).get("blueprintVersion")
            inner.setdefault("metadata", {})["blueprintVersion"] = int(selector["metadata.blueprintVersion"] or 0) + 1
            if db["business_blueprints_v2"].replace_one(selector, inner).matched_count != 1:
                raise ValueError("Business Blueprint changed. Reload before saving.")
        else:
            db["business_blueprints_v2"].replace_one(selector, inner, upsert=True)

        from app.services.features.resolver import invalidate_feature_cache
        invalidate_feature_cache(database_name)
        invalidate_feature_cache(tenant_slug)
        invalidate_feature_cache(tenant_id)

        return get_business_blueprint(store, tenant_id=tenant_id, database_name=database_name, tenant_slug=tenant_slug)



    if "mediaConfiguration" in inner:

        config = inner["mediaConfiguration"]

        if isinstance(config, dict) and config.get("selectedProvider") == "cloudinary":

            cloudinary = config.get("cloudinary", {})

            if isinstance(cloudinary, dict):
                if "apiKey" in cloudinary:
                    cloudinary["apiKey"] = _preserve_or_encrypt_secret(
                        cloudinary["apiKey"],
                        lambda: _get_existing_v2_media_value(existing_v2_doc, "apiKey"),
                        field_name="media.cloudinary.apiKey",
                    )
                if "apiSecret" in cloudinary:
                    cloudinary["apiSecret"] = _preserve_or_encrypt_secret(
                        cloudinary["apiSecret"],
                        lambda: _get_existing_v2_media_value(existing_v2_doc, "apiSecret"),
                        field_name="media.cloudinary.apiSecret",
                    )

                v2_media_update = {

                    "mediaConfiguration": config,

                    "integrations": deepcopy((existing_v2_doc or {}).get("integrations") or {}),

                }

                _normalize_v2_media_integration(

                    v2_media_update,

                    existing_v2_doc=existing_v2_doc,

                    existing_legacy_doc=existing_doc,

                )

                media_integration = (v2_media_update.get("integrations") or {}).get("media")

                if isinstance(media_integration, dict):

                    db["business_blueprints_v2"].update_one(

                        {"tenant.id": tenant_id},

                        {

	                            "$set": {

	                                "tenant.id": tenant_id,

	                                "tenant.slug": tenant_slug,

	                                "integrations.media": media_integration,

	                                "mediaConfiguration": config,

	                                "audit.updatedAt": datetime.now(tz=UTC),

	                                "audit.updatedBy": actor_id,

	                            },

	                            "$setOnInsert": {

	                                "metadata.schemaVersion": "2.0.0",

	                                "metadata.blueprintVersion": 2,

                                "metadata.status": "active",

                            },

                        },

	                        upsert=True,

	                    )

                inner.pop("mediaConfiguration", None)

                if not inner:

                    return get_business_blueprint(store, database_name=database_name, tenant_slug=tenant_slug)

        s3 = config.get("s3", {})
        if isinstance(s3, dict) and "secretAccessKey" in s3:
            s3["secretAccessKey"] = _preserve_or_encrypt_secret(
                s3["secretAccessKey"],
                lambda: _get_existing_s3_value(existing_doc, "secretAccessKey"),
                field_name="media.s3.secretAccessKey",
            )

    if "smtpDetails" in inner:
        smtp_details = inner["smtpDetails"]
        if isinstance(smtp_details, dict) and "password" in smtp_details:
            smtp_details["password"] = _preserve_or_encrypt_secret(
                smtp_details["password"],
                lambda: _get_existing_smtp_value(existing_doc, "password"),
                field_name="smtpDetails.password",
            )



    if "commerce" in inner:

        commerce = inner["commerce"]

        if isinstance(commerce, dict):

            # Process paymentProviders

            payment_providers = commerce.get("paymentProviders")

            if isinstance(payment_providers, dict):

                gateways = payment_providers.get("gateways")

                if isinstance(gateways, list):

                    for gateway in gateways:

                        if isinstance(gateway, dict):
                            g_id = gateway.get("id")
                            for secret_field in ("apiKey", "apiSecret", "webhookSecret"):
                                if secret_field in gateway:
                                    gateway[secret_field] = _preserve_or_encrypt_secret(
                                        gateway[secret_field],
                                        lambda _gid=g_id, _f=secret_field: _get_existing_gateway_value(existing_doc, _gid, _f),
                                        field_name=f"commerce.paymentProviders.{secret_field}",
                                    )

            # Process shippingProviders
            shipping_providers = commerce.get("shippingProviders")
            if isinstance(shipping_providers, dict):
                providers = shipping_providers.get("providers")
                if isinstance(providers, list):
                    for provider in providers:
                        if isinstance(provider, dict):
                            p_id = provider.get("id")
                            for secret_field in ("apiToken", "username", "password"):
                                if secret_field in provider:
                                    provider[secret_field] = _preserve_or_encrypt_secret(
                                        provider[secret_field],
                                        lambda _pid=p_id, _f=secret_field: _get_existing_provider_value(existing_doc, _pid, _f),
                                        field_name=f"commerce.shippingProviders.{secret_field}",
                                    )



    from app.services.blueprint_v2 import (

        BlueprintV2,

        HISTORY_COLLECTION,

        _deep_merge,

        extend_blueprint,

        migrate_v1_to_v2,

        serialize_v2_as_v1,

    )



    base_payload: dict[str, Any] = {}

    if isinstance(existing_v2_doc, dict):

        try:

            existing_bp = extend_blueprint(BlueprintV2.model_validate({k: v for k, v in existing_v2_doc.items() if k != "_id"}))

            base_payload = serialize_v2_as_v1(existing_bp).get("payload") or {}

        except Exception:

            base_payload = {}

    merged_v1_payload = _deep_merge(base_payload, inner if isinstance(inner, dict) else {})

    migrated_v2 = migrate_v1_to_v2({"payload": merged_v1_payload}, tenant_id=tenant_id, tenant_slug=tenant_slug).blueprint

    if isinstance(existing_v2_doc, dict):

        existing_meta = existing_v2_doc.get("metadata") or {}

        migrated_v2.metadata.blueprintVersion = int(existing_meta.get("blueprintVersion") or 1) + 1

        if isinstance(existing_v2_doc.get("audit"), dict) and existing_v2_doc["audit"].get("createdAt"):

            migrated_v2.audit.createdAt = existing_v2_doc["audit"]["createdAt"]

        db[HISTORY_COLLECTION].insert_one({

            **{k: v for k, v in existing_v2_doc.items() if k != "_id"},

            "recordedAt": datetime.now(UTC),

            "recordedBy": actor_id or "platform",

        })

    migrated_v2.audit.updatedAt = datetime.now(UTC)

    migrated_v2.audit.updatedBy = actor_id or "platform"

    v2_doc_to_save = migrated_v2.model_dump(mode="json")

    for extra_key in ("features", "features_gated", "feature_gating_version", "enabled_features", "enabled_modules", "admin_navigation_order"):

        if extra_key in inner:

            v2_doc_to_save[extra_key] = inner[extra_key]

        elif isinstance(existing_v2_doc, dict) and extra_key in existing_v2_doc:

            v2_doc_to_save[extra_key] = existing_v2_doc[extra_key]

    selector = {"_id": existing_v2_doc["_id"]} if existing_v2_doc else {"tenant.id": tenant_id}

    from app.services.ai_activation import guard_activation_change
    guard_activation_change(authority_session, existing_v2_doc, v2_doc_to_save)
    if existing_v2_doc:
        selector["metadata.blueprintVersion"] = (existing_v2_doc.get("metadata") or {}).get("blueprintVersion")
        v2_doc_to_save.setdefault("metadata", {})["blueprintVersion"] = int(selector["metadata.blueprintVersion"] or 0) + 1
        if db["business_blueprints_v2"].replace_one(selector, v2_doc_to_save).matched_count != 1:
            raise ValueError("Business Blueprint changed. Reload before saving.")
    else:
        db["business_blueprints_v2"].replace_one(selector, v2_doc_to_save, upsert=True)



    from app.services.features.resolver import invalidate_feature_cache

    invalidate_feature_cache(database_name)

    invalidate_feature_cache(tenant_slug)

    invalidate_feature_cache(tenant_id)



    finalres = get_business_blueprint(store, tenant_id=tenant_id, database_name=database_name, tenant_slug=tenant_slug)

    return finalres





def delete_tenant_multiple(

    db: Session,

    settings: Settings,

    *,

    tenantIds: list[PermanentDeleteRequest],

) -> list[str]:



    tenantInfo = []

    for ids in tenantIds:

        tenant = get_tenant_or_raise(db, tenant_slug=ids.id)

        tenantInfo.append(tenant)

    

    tenantIdsList = [tenant.id for tenant in tenantInfo]

    mongoDbNames = [tenant.mongo_db_name for tenant in tenantInfo if tenant.mongo_db_name]



    # 2 & 3 & 4. Delete user, tenant, related records (delegated to repository)

    platform_repository.delete_tenant_many_cascade(db, tenant_ids=tenantIdsList)



    return mongoDbNames





def transfer_tenant_multiple(

    db: Session,

    settings: Settings,

    *,

    tenantIds: list[PermanentDeleteRequest],

    target_agent_id: str | None = None,

) -> None:

    

    if len(tenantIds) > 0:

        resolved_tenants = []

        for t in tenantIds:

            tenant_obj = get_tenant_or_raise(db, tenant_slug=t.id)

            resolved_tenants.append(

                PermanentDeleteRequest(

                    id=str(tenant_obj.id),

                    permanentDelete=t.permanentDelete,

                    transferAgencyId=t.transferAgencyId

                )

            )

        platform_repository.transfer_tenant_many_cascade(db, tenant_ids=resolved_tenants, target_agent_id=target_agent_id)





def delete_agency_docs(db: Session, settings: Settings, agency_id: str) -> dict[str, object]:

    if not agency_id:

        raise ValidationError("Agency ID is required")

    

    from app.db.models import AgencyModel

    from sqlalchemy import select

    

    agency = db.scalar(select(AgencyModel).where(AgencyModel.id == agency_id))

    if not agency:

        agency = db.scalar(select(AgencyModel).where(AgencyModel.slug == agency_id))

    if not agency:

        raise NotFoundError(f"Agency '{agency_id}' was not found.")

        

    platform_repository.delete_agency_many_cascade(db, agency.id)

    

    return {

        "success": True

    }



    

