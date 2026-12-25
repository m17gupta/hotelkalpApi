from __future__ import annotations

import base64
import hashlib
import ipaddress
import re
import socket
from copy import copy
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlparse

from cryptography.fernet import Fernet
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import AuditEventModel, OperationalJobModel, PlatformConfigurationModel
from app.repositories.platform import create_audit_event
from app.services.errors import ConflictError, ValidationError


CONFIGURATION_CATALOG: dict[str, dict[str, Any]] = {
    "NEXT_PUBLIC_KALP_PROVISIONING_PROFILE": {
        "owner": "kalp-admin",
        "purpose": "Selects the guarded onboarding provisioning mode compiled into Kalp Admin",
        "requiredFor": ["Admin onboarding"],
        "sensitive": False,
        "inputType": "text",
        "validationMode": "format",
        "settingsField": None,
    },
    "NEXT_PUBLIC_KALP_ENVIRONMENT_ID": {
        "owner": "kalp-admin",
        "purpose": "Identifies the Admin environment sent with guarded provisioning requests",
        "requiredFor": ["Admin onboarding"],
        "sensitive": False,
        "inputType": "text",
        "validationMode": "format",
        "settingsField": None,
    },
    "KALP_BUSINESS_API_URL": {
        "owner": "kalp-admin",
        "purpose": "Server-side Business Core proxy target used by Kalp Admin",
        "requiredFor": ["Admin API proxy", "onboarding"],
        "sensitive": False,
        "inputType": "url",
        "validationMode": "connectivity",
        "settingsField": None,
        "validationPath": "/health/live",
    },
    "KALP_NON_PRODUCTION_API_HOSTS": {
        "owner": "kalp-admin",
        "purpose": "Allowlist of Business Core hosts that Admin may proxy to outside production",
        "requiredFor": ["local and non-production onboarding"],
        "sensitive": False,
        "inputType": "text",
        "validationMode": "format",
        "settingsField": None,
    },
    "KALPZERO_PROVISIONING_PROFILE": {
        "owner": "kalp-business-api",
        "purpose": "Enables or disables the guarded Business Core provisioning surface",
        "requiredFor": ["Business Core onboarding"],
        "sensitive": False,
        "inputType": "text",
        "validationMode": "format",
        "settingsField": "provisioning_profile",
    },
    "KALPZERO_ENV": {
        "owner": "kalp-business-api",
        "purpose": "Declares the Business Core deployment environment",
        "requiredFor": ["Business Core policy", "onboarding"],
        "sensitive": False,
        "inputType": "text",
        "validationMode": "format",
        "settingsField": "env",
    },
    "KALPZERO_ENVIRONMENT_ID": {
        "owner": "kalp-business-api",
        "purpose": "Environment identity that must match Admin provisioning requests",
        "requiredFor": ["Business Core onboarding"],
        "sensitive": False,
        "inputType": "text",
        "validationMode": "format",
        "settingsField": "environment_id",
    },
    "KALPZERO_RUNTIME_MONGO_URL": {
        "owner": "kalp-business-api",
        "purpose": "Tenant-isolated runtime documents and Blueprint content",
        "requiredFor": ["onboarding", "CMS", "ecommerce", "Studio"],
        "sensitive": True,
        "inputType": "url",
        "validationMode": "connectivity",
        "settingsField": "runtime_mongo_url",
    },
    "KALPZERO_OPS_REDIS_URL": {
        "owner": "kalp-business-api",
        "purpose": "Cache, queue and operational coordination",
        "requiredFor": ["onboarding", "Operations"],
        "sensitive": True,
        "inputType": "url",
        "validationMode": "connectivity",
        "settingsField": "ops_redis_url",
    },
    "KALPZERO_GITHUB_TOKEN": {
        "owner": "kalp-business-api",
        "purpose": "Create and update generated website repositories",
        "requiredFor": ["GitHub onboarding", "generated-site updates"],
        "sensitive": True,
        "inputType": "password",
        "validationMode": "connectivity",
        "settingsField": "github_token",
    },
    "KALPZERO_GITHUB_REPO_OWNER": {
        "owner": "kalp-business-api",
        "purpose": "Owner or organization for generated repositories",
        "requiredFor": ["GitHub onboarding"],
        "sensitive": False,
        "inputType": "text",
        "validationMode": "connectivity",
        "settingsField": "github_repo_owner",
        "dependencies": ["KALPZERO_GITHUB_TOKEN"],
    },
    "KALPZERO_GITHUB_TEMPLATE_OWNER": {
        "owner": "kalp-business-api",
        "purpose": "Owner of the approved default website template repository",
        "requiredFor": ["website onboarding"],
        "sensitive": False,
        "inputType": "text",
        "validationMode": "connectivity",
        "settingsField": "github_template_owner",
        "dependencies": ["KALPZERO_GITHUB_TOKEN"],
    },
    "KALPZERO_GITHUB_TEMPLATE_REPO": {
        "owner": "kalp-business-api",
        "purpose": "Name of the approved default website template repository",
        "requiredFor": ["website onboarding"],
        "sensitive": False,
        "inputType": "text",
        "validationMode": "connectivity",
        "settingsField": "github_template_repo",
        "dependencies": ["KALPZERO_GITHUB_TOKEN", "KALPZERO_GITHUB_TEMPLATE_OWNER"],
    },
    "KALPZERO_GITHUB_CMS_TEMPLATE_OWNER": {
        "owner": "kalp-business-api",
        "purpose": "Owner of the approved CMS template repository",
        "requiredFor": ["CMS onboarding"],
        "sensitive": False,
        "inputType": "text",
        "validationMode": "connectivity",
        "settingsField": "github_cms_template_owner",
        "dependencies": ["KALPZERO_GITHUB_TOKEN"],
    },
    "KALPZERO_GITHUB_CMS_TEMPLATE_REPO": {
        "owner": "kalp-business-api",
        "purpose": "Name of the approved CMS template repository",
        "requiredFor": ["CMS onboarding"],
        "sensitive": False,
        "inputType": "text",
        "validationMode": "connectivity",
        "settingsField": "github_cms_template_repo",
        "dependencies": ["KALPZERO_GITHUB_TOKEN", "KALPZERO_GITHUB_CMS_TEMPLATE_OWNER"],
    },
    "KALPZERO_GITHUB_ECOMMERCE_TEMPLATE_OWNER": {
        "owner": "kalp-business-api",
        "purpose": "Owner of the approved ecommerce template repository",
        "requiredFor": ["ecommerce onboarding"],
        "sensitive": False,
        "inputType": "text",
        "validationMode": "connectivity",
        "settingsField": "github_ecommerce_template_owner",
        "dependencies": ["KALPZERO_GITHUB_TOKEN"],
    },
    "KALPZERO_GITHUB_ECOMMERCE_TEMPLATE_REPO": {
        "owner": "kalp-business-api",
        "purpose": "Name of the approved ecommerce template repository",
        "requiredFor": ["ecommerce onboarding"],
        "sensitive": False,
        "inputType": "text",
        "validationMode": "connectivity",
        "settingsField": "github_ecommerce_template_repo",
        "dependencies": [
            "KALPZERO_GITHUB_TOKEN",
            "KALPZERO_GITHUB_ECOMMERCE_TEMPLATE_OWNER",
        ],
    },
    "KALPZERO_VERCEL_TOKEN": {
        "owner": "kalp-business-api",
        "purpose": "Read connected Vercel projects for tenant deployment tracking",
        "requiredFor": ["Vercel deployment selection", "tenant website tracking"],
        "sensitive": True,
        "inputType": "password",
        "validationMode": "connectivity",
        "settingsField": "vercel_token",
    },
    "KALPZERO_VERCEL_TEAM_ID": {
        "owner": "kalp-business-api",
        "purpose": "Optional Vercel team scope used when browsing connected deployment projects",
        "requiredFor": ["team-scoped Vercel deployment selection"],
        "sensitive": False,
        "inputType": "text",
        "validationMode": "connectivity",
        "settingsField": "vercel_team_id",
        "dependencies": ["KALPZERO_VERCEL_TOKEN"],
    },
    "KALPZERO_OPENAI_API_KEY": {
        "owner": "kalp-business-api",
        "purpose": "OpenAI-backed routing, content and governed assistant capabilities",
        "requiredFor": ["AI routing", "content assistance", "Kalp Companion"],
        "sensitive": True,
        "inputType": "password",
        "validationMode": "connectivity",
        "settingsField": "openai_api_key",
    },
    "KALPZERO_WEBSITE_ROOT_DOMAIN": {
        "owner": "kalp-business-api",
        "purpose": "Root DNS zone used for tenant website subdomains",
        "requiredFor": ["website provisioning", "tenant domains"],
        "sensitive": False,
        "inputType": "text",
        "validationMode": "connectivity",
        "settingsField": "website_root_domain",
    },
    "KALPZERO_PUBLIC_WEB_URL": {
        "owner": "kalp-business-api",
        "purpose": "Canonical public Kalp Admin URL",
        "requiredFor": ["login callbacks", "cross-service links"],
        "sensitive": False,
        "inputType": "url",
        "validationMode": "connectivity",
        "settingsField": "public_web_url",
        "validationPath": "",
    },
    "KALPZERO_PUBLIC_API_URL": {
        "owner": "kalp-business-api",
        "purpose": "Canonical public Business Core API URL",
        "requiredFor": ["service discovery", "generated-site APIs"],
        "sensitive": False,
        "inputType": "url",
        "validationMode": "connectivity",
        "settingsField": "public_api_url",
        "validationPath": "/health/live",
    },
    "KALP_INTELLIGENCE_API_URL": {
        "owner": "kalp-business-api",
        "purpose": "Server-to-server endpoint for Kalp Intelligence and Kalp Companion",
        "requiredFor": ["Kalp Companion", "AI operations"],
        "sensitive": False,
        "inputType": "url",
        "validationMode": "connectivity",
        "settingsField": "intelligence_api_url",
        "validationPath": "/healthz",
    },
    "KALPZERO_SERVER_PUBLIC_IP": {
        "owner": "kalp-business-api",
        "purpose": "DNS target for self-hosted tenant subdomains",
        "requiredFor": ["self-hosted deployment"],
        "sensitive": False,
        "inputType": "text",
        "validationMode": "format",
        "settingsField": "website_server_public_ip",
    },
    "KALPZERO_WEBSITE_ACME_EMAIL": {
        "owner": "kalp-business-api",
        "purpose": "TLS certificate registration and expiry notices",
        "requiredFor": ["HTTPS tenant domains"],
        "sensitive": False,
        "inputType": "email",
        "validationMode": "format",
        "settingsField": "website_acme_email",
    },
}

CONFIGURATION_CATALOG.update(
    {
        "KALPZERO_CONTROL_DATABASE_URL": {
            "owner": "kalp-business-api + DBA",
            "purpose": "PostgreSQL control-plane authority required before managed staging can operate",
            "requiredFor": ["authentication", "tenancy", "platform bootstrap"],
            "sensitive": True,
            "inputType": "password",
            "validationMode": "connectivity",
            "settingsField": "control_database_url",
            "classification": "server_only_environment",
            "storageAuthority": "approved server secret environment or vault reference",
            "stageable": False,
            "activationOwner": "DevOps + DBA",
        },
        "KALPZERO_CONTROL_SCHEMA_AUTO_CREATE": {
            "owner": "Business Core + DBA",
            "purpose": "Controls governed development/test schema bootstrap; production should remain false and use reviewed migrations",
            "requiredFor": ["database governance"],
            "sensitive": False,
            "inputType": "boolean",
            "validationMode": "format",
            "settingsField": "control_schema_auto_create",
            "classification": "server_only_environment",
            "storageAuthority": "versioned deployment environment",
            "stageable": False,
            "activationOwner": "DevOps + DBA",
        },
        "KALPZERO_ALLOW_MANUAL_DATABASE_MUTATION": {
            "owner": "Platform Owner + DBA",
            "purpose": "Temporary audited maintenance window for raw database/table/row mutation; normally false",
            "requiredFor": ["exceptional database maintenance only"],
            "sensitive": False,
            "inputType": "boolean",
            "validationMode": "format",
            "settingsField": "allow_manual_database_mutation",
            "classification": "server_only_environment",
            "storageAuthority": "time-bounded versioned deployment environment",
            "stageable": False,
            "activationOwner": "Platform Owner + DBA",
        },
        "KALPZERO_JWT_SECRET": {
            "owner": "Platform Security",
            "purpose": "Business Core JWT signing key and temporary shared-verifier compatibility",
            "requiredFor": ["authentication", "service compatibility"],
            "sensitive": True,
            "inputType": "password",
            "validationMode": "format",
            "settingsField": "jwt_secret",
            "classification": "server_only_environment",
            "storageAuthority": "approved vault reference injected into each owning service",
            "stageable": False,
            "activationOwner": "Platform Security + DevOps",
        },
        "KALPZERO_ENCRYPTION_KEY": {
            "owner": "Platform Security",
            "purpose": "Root key protecting encrypted staged configuration",
            "requiredFor": ["platform configuration staging"],
            "sensitive": True,
            "inputType": "password",
            "validationMode": "format",
            "settingsField": "encryption_key",
            "classification": "server_only_environment",
            "storageAuthority": "approved vault reference injected into Business Core",
            "stageable": False,
            "activationOwner": "Platform Security + DevOps",
        },
        "KALPZERO_PROVISIONING_PROFILE": {
            "owner": "Release Engineering",
            "purpose": "Fail-closed production or explicitly controlled non-production provisioning policy",
            "requiredFor": ["onboarding", "tenant provisioning"],
            "sensitive": False,
            "inputType": "text",
            "validationMode": "format",
            "settingsField": "provisioning_profile",
            "classification": "server_only_environment",
            "storageAuthority": "versioned deployment environment",
            "stageable": False,
            "activationOwner": "Release Engineering",
        },
        "KALPZERO_ENVIRONMENT_ID": {
            "owner": "Release Engineering",
            "purpose": "Stable environment identity used to prevent cross-environment provisioning",
            "requiredFor": ["onboarding", "tenant provisioning", "audit evidence"],
            "sensitive": False,
            "inputType": "text",
            "validationMode": "format",
            "settingsField": "environment_id",
            "classification": "server_only_environment",
            "storageAuthority": "versioned deployment environment",
            "stageable": False,
            "activationOwner": "Release Engineering",
        },
        "NEXT_PUBLIC_KALP_PROVISIONING_PROFILE": {
            "owner": "kalp-admin release",
            "purpose": "Public Admin build declaration matched against Business Core provisioning policy",
            "requiredFor": ["onboarding UI"],
            "sensitive": False,
            "inputType": "text",
            "validationMode": "format",
            "classification": "build_time_public_configuration",
            "storageAuthority": "Admin build pipeline",
            "stageable": False,
            "activationOwner": "Admin Release Engineering",
        },
        "NEXT_PUBLIC_KALP_ENVIRONMENT_ID": {
            "owner": "kalp-admin release",
            "purpose": "Public Admin build environment identity matched against Business Core",
            "requiredFor": ["onboarding UI", "environment mismatch prevention"],
            "sensitive": False,
            "inputType": "text",
            "validationMode": "format",
            "classification": "build_time_public_configuration",
            "storageAuthority": "Admin build pipeline",
            "stageable": False,
            "activationOwner": "Admin Release Engineering",
        },
        "KALP_BUSINESS_API_URL": {
            "owner": "kalp-admin release",
            "purpose": "Server-only Business Core proxy target used by Admin",
            "requiredFor": ["Admin API proxy", "onboarding"],
            "sensitive": False,
            "inputType": "url",
            "validationMode": "connectivity",
            "classification": "server_only_environment",
            "storageAuthority": "Admin runtime environment",
            "stageable": False,
            "activationOwner": "Admin Release Engineering",
        },
        "KALP_NON_PRODUCTION_API_HOSTS": {
            "owner": "kalp-admin release",
            "purpose": "Non-production server-side proxy host allowlist",
            "requiredFor": ["local and non-production onboarding"],
            "sensitive": False,
            "inputType": "text",
            "validationMode": "format",
            "classification": "server_only_environment",
            "storageAuthority": "Admin runtime environment",
            "stageable": False,
            "activationOwner": "Admin Release Engineering",
        },
        "KALPZERO_ENV": {
            "owner": "Release Engineering",
            "purpose": "Business Core deployment environment safety boundary",
            "requiredFor": ["authentication policy", "onboarding"],
            "sensitive": False,
            "inputType": "text",
            "validationMode": "format",
            "settingsField": "env",
            "classification": "server_only_environment",
            "storageAuthority": "versioned deployment environment",
            "stageable": False,
            "activationOwner": "Release Engineering",
        },
        "EVIDENCE_GITHUB_RUNNER": {
            "owner": "DevOps",
            "purpose": "Detected runner online state, labels and last-seen deployment evidence",
            "requiredFor": ["controlled deployment"],
            "sensitive": False,
            "inputType": "text",
            "validationMode": "connectivity",
            "classification": "detected_operational_evidence",
            "storageAuthority": "Operations evidence registry",
            "stageable": False,
            "activationOwner": "Operations",
        },
        "EVIDENCE_SERVER_TARGET": {
            "owner": "DevOps",
            "purpose": "Detected server identity, executor, health, TLS and rollback evidence",
            "requiredFor": ["controlled deployment", "rollback"],
            "sensitive": False,
            "inputType": "text",
            "validationMode": "connectivity",
            "classification": "detected_operational_evidence",
            "storageAuthority": "Operations server-target registry",
            "stageable": False,
            "activationOwner": "Operations",
        },
    }
)

for _key, _definition in CONFIGURATION_CATALOG.items():
    _definition.setdefault(
        "classification",
        "encrypted_secret_input_vault_reference"
        if _definition["sensitive"]
        else "safe_managed_configuration",
    )
    _definition.setdefault(
        "storageAuthority",
        "encrypted platform_configuration staging store",
    )
    _definition.setdefault("stageable", True)
    _definition.setdefault("setRoles", ["platform_owner", "super_admin", "platform_admin"])
    _definition.setdefault("readRoles", ["platform_owner", "super_admin", "platform_admin"])
    _definition.setdefault("validateRoles", ["platform_owner", "super_admin", "platform_admin"])
    _definition.setdefault("activationOwner", "Operations + owning service")
    _definition.setdefault(
        "redaction",
        "never_return_raw; expose configured state, version and validation evidence only",
    )
    _definition.setdefault(
        "restartRequirement",
        "controlled restart or immutable deployment required after staging",
    )
    _definition.setdefault(
        "rollback",
        "restore the prior approved vault/environment reference and redeploy; never copy a raw value from Admin",
    )

VALIDATION_ACTION = "platform.configuration.validated"
ADMIN_EXPERIENCE_ACTIVATION_KEYS = {
    "KALPZERO_RUNTIME_MONGO_URL",
    "KALPZERO_OPS_REDIS_URL",
    "KALPZERO_PUBLIC_WEB_URL",
    "KALPZERO_PUBLIC_API_URL",
    "KALP_INTELLIGENCE_API_URL",
}
GITHUB_METADATA_RUNTIME_KEYS = {
    "KALPZERO_GITHUB_REPO_OWNER",
    "KALPZERO_GITHUB_TEMPLATE_OWNER",
    "KALPZERO_GITHUB_TEMPLATE_REPO",
    "KALPZERO_GITHUB_CMS_TEMPLATE_OWNER",
    "KALPZERO_GITHUB_CMS_TEMPLATE_REPO",
    "KALPZERO_GITHUB_ECOMMERCE_TEMPLATE_OWNER",
    "KALPZERO_GITHUB_ECOMMERCE_TEMPLATE_REPO",
}
_SLUG_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9_.-]{0,98}[A-Za-z0-9])?$")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _fernet(settings: Settings) -> Fernet:
    material = hashlib.sha256(settings.encryption_key.encode()).digest()
    return Fernet(base64.urlsafe_b64encode(material))


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _active_configuration(settings: Settings) -> dict[str, bool]:
    return {
        "NEXT_PUBLIC_KALP_PROVISIONING_PROFILE": False,
        "NEXT_PUBLIC_KALP_ENVIRONMENT_ID": False,
        "KALP_BUSINESS_API_URL": False,
        "KALP_NON_PRODUCTION_API_HOSTS": False,
        "KALPZERO_PROVISIONING_PROFILE": bool(settings.provisioning_profile),
        "KALPZERO_ENV": bool(settings.env),
        "KALPZERO_ENVIRONMENT_ID": bool(settings.environment_id),
        **{
            key: bool(getattr(settings, definition.get("settingsField", ""), None))
            for key, definition in CONFIGURATION_CATALOG.items()
        },
    }


def _active_value(settings: Settings, definition: dict[str, Any]) -> str | None:
    value = getattr(settings, str(definition.get("settingsField") or ""), None)
    if value is None:
        return None
    normalized = str(value).strip()
    return normalized or None


def settings_with_active_configuration(
    db: Session,
    settings: Settings,
    keys: set[str],
) -> tuple[Settings, dict[str, str]]:
    """Overlay active managed values while preserving Settings fallbacks.

    Staged rows are intentionally ignored. The source map is safe to expose,
    but the returned Settings object remains server-internal because it may
    contain secrets.
    """

    updates: dict[str, Any] = {}
    sources: dict[str, str] = {}
    rows = _staged_rows(db)
    for key in keys:
        definition = CONFIGURATION_CATALOG.get(key)
        if definition is None or not definition.get("stageable"):
            continue
        settings_field = str(definition.get("settingsField") or "")
        if not settings_field:
            continue
        row = rows.get(key)
        if row is not None and row.status == "active":
            try:
                updates[settings_field] = _fernet(settings).decrypt(
                    row.encrypted_value.encode()
                ).decode()
                sources[key] = "active_managed_configuration"
                continue
            except Exception:
                # Fail closed to the last known process configuration. The
                # configuration inventory will still show the invalid row.
                sources[key] = "managed_value_unreadable_fallback"
        if _active_value(settings, definition) is not None:
            sources.setdefault(key, "environment_or_safe_default")
        else:
            sources.setdefault(key, "missing")
    if hasattr(settings, "model_copy"):
        resolved = settings.model_copy(update=updates)
    else:
        # Lightweight service tests and bounded workers may pass a compatible
        # settings object rather than the Pydantic Settings class.
        resolved = copy(settings)
        for field, value in updates.items():
            setattr(resolved, field, value)
    return resolved, sources


def _format_error(key: str, value: str) -> str | None:
    if key in {"NEXT_PUBLIC_KALP_PROVISIONING_PROFILE", "KALPZERO_PROVISIONING_PROFILE"}:
        return None if value in {"disabled", "non-production", "production"} else "Use disabled, non-production, or production."
    if key == "KALPZERO_ENV":
        return None if value in {"development", "test", "staging", "production"} else "Use development, test, staging, or production."
    if key in {"NEXT_PUBLIC_KALP_ENVIRONMENT_ID", "KALPZERO_ENVIRONMENT_ID"}:
        return None if _SLUG_RE.fullmatch(value) else "Use a stable environment identifier containing letters, numbers, dots, dashes, or underscores."
    if key == "KALP_NON_PRODUCTION_API_HOSTS":
        hosts = [candidate.strip() for candidate in value.split(",") if candidate.strip()]
        if not hosts:
            return "Provide one or more comma-separated hostnames."
        if all("/" not in host and "://" not in host and " " not in host for host in hosts):
            return None
        return "Use comma-separated hostnames without schemes or paths."
    if key == "KALPZERO_RUNTIME_MONGO_URL":
        return None if value.startswith(("mongodb://", "mongodb+srv://")) else "Use a mongodb:// or mongodb+srv:// URI."
    if key == "KALPZERO_OPS_REDIS_URL":
        return None if value.startswith(("redis://", "rediss://")) else "Use a redis:// or rediss:// URI."
    if key in {"KALP_BUSINESS_API_URL", "KALPZERO_PUBLIC_WEB_URL", "KALPZERO_PUBLIC_API_URL", "KALP_INTELLIGENCE_API_URL"}:
        parsed = urlparse(value)
        return None if parsed.scheme in {"http", "https"} and parsed.netloc else "Use a complete http:// or https:// URL."
    if key == "KALPZERO_GITHUB_TOKEN":
        return None if len(value) >= 20 else "The GitHub credential is shorter than the supported token format."
    if key == "KALPZERO_VERCEL_TOKEN":
        return None if len(value) >= 20 else "The Vercel credential is shorter than the supported token format."
    if key == "KALPZERO_OPENAI_API_KEY":
        return None if value.startswith("sk-") and len(value) >= 20 else "Use an OpenAI project or API key beginning with sk-."
    if key in {
        "KALPZERO_GITHUB_REPO_OWNER",
        "KALPZERO_GITHUB_TEMPLATE_OWNER",
        "KALPZERO_GITHUB_TEMPLATE_REPO",
        "KALPZERO_GITHUB_CMS_TEMPLATE_OWNER",
        "KALPZERO_GITHUB_CMS_TEMPLATE_REPO",
        "KALPZERO_GITHUB_ECOMMERCE_TEMPLATE_OWNER",
        "KALPZERO_GITHUB_ECOMMERCE_TEMPLATE_REPO",
        "KALPZERO_VERCEL_TEAM_ID",
    }:
        if key == "KALPZERO_VERCEL_TEAM_ID":
            return None if _SLUG_RE.fullmatch(value) else "Use a valid Vercel team identifier."
        return None if _SLUG_RE.fullmatch(value) else "Use a valid GitHub owner or repository name."
    if key == "KALPZERO_WEBSITE_ROOT_DOMAIN":
        parsed = urlparse(f"//{value}", scheme="https")
        return None if parsed.hostname and "." in parsed.hostname and "/" not in value else "Use a root hostname such as kalptree.xyz."
    if key == "KALPZERO_SERVER_PUBLIC_IP":
        try:
            ipaddress.ip_address(value)
            return None
        except ValueError:
            return "Use a valid IPv4 or IPv6 address."
    if key == "KALPZERO_WEBSITE_ACME_EMAIL":
        return None if _EMAIL_RE.fullmatch(value) else "Use a valid certificate-notification email address."
    return None


def _staged_rows(db: Session) -> dict[str, PlatformConfigurationModel]:
    return {
        row.key: row
        for row in db.scalars(select(PlatformConfigurationModel)).all()
    }


def _effective_value(
    db: Session,
    settings: Settings,
    key: str,
    *,
    staged: dict[str, PlatformConfigurationModel] | None = None,
) -> tuple[str | None, int, str]:
    definition = CONFIGURATION_CATALOG[key]
    rows = staged if staged is not None else _staged_rows(db)
    row = rows.get(key)
    if row is not None:
        try:
            return _fernet(settings).decrypt(row.encrypted_value.encode()).decode(), row.version, "staged"
        except Exception:
            return None, row.version, "staged"
    return _active_value(settings, definition), 0, "active"


def _latest_validation_by_key(db: Session) -> dict[str, AuditEventModel]:
    rows = db.scalars(
        select(AuditEventModel)
        .where(
            AuditEventModel.action == VALIDATION_ACTION,
            AuditEventModel.subject_type == "platform_configuration",
        )
        .order_by(AuditEventModel.created_at.desc())
    ).all()
    latest: dict[str, AuditEventModel] = {}
    for row in rows:
        latest.setdefault(row.subject_id, row)
    return latest


def _validation_projection(
    key: str,
    definition: dict[str, Any],
    *,
    active: bool,
    row: PlatformConfigurationModel | None,
    event: AuditEventModel | None,
    is_restart_required: bool,
) -> dict[str, Any]:
    version = row.version if row else 0
    metadata = event.metadata_json if event else {}
    evidence_version = metadata.get("version")
    evidence_matches = bool(event) and evidence_version is not None and int(evidence_version) == version
    if evidence_matches:
        validation_status = str(metadata.get("status") or "invalid")
    elif event:
        validation_status = "stale"
    elif row:
        validation_status = "pending"
    elif active:
        validation_status = "unverified"
    else:
        validation_status = "missing"
    validation_source = str(metadata.get("source") or "") if evidence_matches else None
    live_verification_status = (
        "verified"
        if (
            active
            and not is_restart_required
            and validation_status == "valid"
            and validation_source == "active"
            and definition["validationMode"] == "connectivity"
        )
        else "restart_required"
        if is_restart_required
        else "verification_required"
        if active and definition["validationMode"] == "connectivity"
        else "not_applicable"
        if active
        else "blocked"
    )
    return {
        "inputType": definition["inputType"],
        "validationMode": definition["validationMode"],
        "dependencies": list(definition.get("dependencies") or []),
        "validationStatus": validation_status,
        "validationMessage": metadata.get("message") if evidence_matches else None,
        "validationSource": validation_source,
        "validatedAt": event.created_at.isoformat() if evidence_matches and event else None,
        "validatedBy": event.actor_user_id if evidence_matches and event else None,
        "liveVerificationStatus": live_verification_status,
    }


def list_platform_configuration(db: Session, settings: Settings) -> dict[str, object]:
    staged = _staged_rows(db)
    validations = _latest_validation_by_key(db)
    active = _active_configuration(settings)
    items = []
    for key, definition in CONFIGURATION_CATALOG.items():
        row = staged.get(key)
        
        # Check active value digest to see if it matches the DB value
        is_active_matching = False
        if row is not None:
            active_val = _active_value(settings, definition)
            if active_val is not None:
                active_digest = _digest(active_val)
                is_active_matching = (row.value_digest == active_digest)
                
        is_restart_required = row is not None and (row.status == "staged" or not is_active_matching)
        is_staged = row is not None and row.status == "staged"
        
        if active.get(key, False) and not is_restart_required:
            activation_status = "active"
        elif row is not None or is_restart_required:
            activation_status = "restart_required"
        else:
            activation_status = "missing"
            
        items.append(
            {
                "key": key,
                **definition,
                "active": active.get(key, False),
                "staged": is_staged,
                "activationStatus": activation_status,
                "version": row.version if row else 0,
                "updatedAt": row.updated_at.isoformat() if row else None,
                "updatedBy": row.updated_by if row else None,
                "maskedValue": "••••••••" if row and definition["sensitive"] else ("configured" if row else None),
                "savedStatus": "saved" if row is not None or active.get(key, False) else "missing",
                "resolutionPath": f"/settings/platform-connections#configuration-{key}",
                **_validation_projection(
                    key,
                    definition,
                    active=active.get(key, False),
                    row=row,
                    event=validations.get(key),
                    is_restart_required=is_restart_required,
                ),
            }
        )
    return {
        "items": items,
        "activationPolicy": "Staged values require a controlled Operations deployment or restart before becoming active.",
    }


def admin_experience_activation_gate(
    db: Session,
    settings: Settings,
) -> dict[str, Any]:
    items = list_platform_configuration(db, settings)["items"]
    required = [
        item for item in items
        if item["key"] in ADMIN_EXPERIENCE_ACTIVATION_KEYS
    ]
    activation_blockers = [
        {
            "key": item["key"],
            "activationStatus": item["activationStatus"],
            "reason": "The saved value has not been activated in the running service.",
            "resolutionPath": item["resolutionPath"],
        }
        for item in required
        if item["activationStatus"] != "active"
    ]
    intelligence = next(
        item for item in required if item["key"] == "KALP_INTELLIGENCE_API_URL"
    )
    verification_blockers = (
        [
            {
                "key": intelligence["key"],
                "activationStatus": intelligence["activationStatus"],
                "reason": "The active Intelligence /healthz endpoint has no current successful verification.",
                "resolutionPath": intelligence["resolutionPath"],
            }
        ]
        if (
            intelligence["activationStatus"] == "active"
            and intelligence["liveVerificationStatus"] != "verified"
        )
        else []
    )
    blockers = activation_blockers + verification_blockers
    return {
        "ready": not blockers,
        "requiredKeys": sorted(ADMIN_EXPERIENCE_ACTIVATION_KEYS),
        "blockers": blockers,
        "policy": (
            "Tenant Admin experience assignment requires active Mongo, Redis, "
            "Admin, Business Core and Intelligence connections. Staged values "
            "must first be activated through a controlled restart/deployment, "
            "and the active Intelligence /healthz endpoint must be verified."
        ),
    }


def stage_platform_configuration(
    db: Session,
    settings: Settings,
    *,
    key: str,
    value: str,
    expected_version: int,
    actor_user_id: str,
) -> dict[str, object]:
    definition = CONFIGURATION_CATALOG.get(key)
    if definition is None:
        raise ValidationError(f"Platform configuration key '{key}' is not managed by this API.")
    if not definition["stageable"]:
        raise ValidationError(
            f"Platform configuration key '{key}' is {definition['classification']} and cannot be staged through Admin."
        )
    normalized = value.strip()
    if not normalized:
        raise ValidationError("Configuration value must not be empty.")
    format_error = _format_error(key, normalized)
    if format_error:
        raise ValidationError(format_error)

    row = db.scalar(select(PlatformConfigurationModel).where(PlatformConfigurationModel.key == key))
    current_version = row.version if row else 0
    value_digest = _digest(normalized)
    if row is not None and row.value_digest == value_digest:
        return next(
            item
            for item in list_platform_configuration(db, settings)["items"]
            if item["key"] == key
        )
    if current_version != expected_version:
        raise ConflictError(
            f"Configuration version conflict for '{key}': expected {expected_version}, found {current_version}."
        )

    encrypted = _fernet(settings).encrypt(normalized.encode()).decode()
    if row is None:
        row = PlatformConfigurationModel(
            key=key,
            encrypted_value=encrypted,
            value_digest=value_digest,
            sensitive=bool(definition["sensitive"]),
            status="staged",
            version=1,
            updated_by=actor_user_id,
        )
        db.add(row)
    else:
        row.encrypted_value = encrypted
        row.value_digest = value_digest
        row.status = "staged"
        row.version += 1
        row.updated_by = actor_user_id

    create_audit_event(
        db,
        tenant_id=None,
        actor_user_id=actor_user_id,
        action="platform.configuration.staged",
        subject_type="platform_configuration",
        subject_id=key,
        description=f"Staged platform configuration {key}",
        metadata_json={
            "key": key,
            "version": row.version,
            "sensitive": bool(definition["sensitive"]),
            "activationStatus": "restart_required",
        },
    )
    db.commit()
    return next(
        item
        for item in list_platform_configuration(db, settings)["items"]
        if item["key"] == key
    )


def _http_check(url: str, *, headers: dict[str, str] | None = None) -> tuple[bool, str]:
    import httpx

    try:
        response = httpx.get(
            url,
            headers=headers,
            timeout=5.0,
            follow_redirects=True,
        )
    except Exception as exc:
        return False, f"Connection failed: {type(exc).__name__}."
    if response.status_code >= 400:
        return False, f"Service responded with HTTP {response.status_code}."
    return True, f"Service responded with HTTP {response.status_code}."


def _connectivity_check(
    key: str,
    value: str,
    effective: dict[str, str],
) -> tuple[str, str]:
    try:
        if key == "KALPZERO_RUNTIME_MONGO_URL":
            from pymongo import MongoClient

            client = MongoClient(value, serverSelectionTimeoutMS=5000, connectTimeoutMS=5000)
            client.admin.command("ping")
            client.close()
            return "valid", "MongoDB accepted a live ping."
        if key == "KALPZERO_OPS_REDIS_URL":
            from redis import Redis

            client = Redis.from_url(value, socket_connect_timeout=5, socket_timeout=5)
            client.ping()
            client.close()
            return "valid", "Redis accepted a live ping."
        if key == "KALPZERO_GITHUB_TOKEN":
            ok, message = _http_check(
                "https://api.github.com/user",
                headers={"Authorization": f"Bearer {value}", "Accept": "application/vnd.github+json"},
            )
            return ("valid" if ok else "invalid"), message
        if key == "KALPZERO_VERCEL_TOKEN":
            ok, message = _http_check(
                "https://api.vercel.com/v2/user",
                headers={"Authorization": f"Bearer {value}"},
            )
            return ("valid" if ok else "invalid"), message
        if key in {
            "KALPZERO_GITHUB_REPO_OWNER",
            "KALPZERO_GITHUB_TEMPLATE_OWNER",
            "KALPZERO_GITHUB_CMS_TEMPLATE_OWNER",
            "KALPZERO_GITHUB_ECOMMERCE_TEMPLATE_OWNER",
        }:
            token = effective.get("KALPZERO_GITHUB_TOKEN")
            if not token:
                return "blocked", "Add or activate KALPZERO_GITHUB_TOKEN before validating this owner."
            ok, message = _http_check(
                f"https://api.github.com/orgs/{value}",
                headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"},
            )
            if not ok:
                ok, message = _http_check(
                    f"https://api.github.com/users/{value}",
                    headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"},
                )
            return ("valid" if ok else "invalid"), message
        if key in {
            "KALPZERO_GITHUB_TEMPLATE_REPO",
            "KALPZERO_GITHUB_CMS_TEMPLATE_REPO",
            "KALPZERO_GITHUB_ECOMMERCE_TEMPLATE_REPO",
        }:
            token = effective.get("KALPZERO_GITHUB_TOKEN")
            owner_key = {
                "KALPZERO_GITHUB_TEMPLATE_REPO": "KALPZERO_GITHUB_TEMPLATE_OWNER",
                "KALPZERO_GITHUB_CMS_TEMPLATE_REPO": "KALPZERO_GITHUB_CMS_TEMPLATE_OWNER",
                "KALPZERO_GITHUB_ECOMMERCE_TEMPLATE_REPO": "KALPZERO_GITHUB_ECOMMERCE_TEMPLATE_OWNER",
            }[key]
            owner = effective.get(owner_key)
            if not token or not owner:
                template_kind = (
                    "ecommerce"
                    if key == "KALPZERO_GITHUB_ECOMMERCE_TEMPLATE_REPO"
                    else "CMS"
                    if key == "KALPZERO_GITHUB_CMS_TEMPLATE_REPO"
                    else "default"
                )
                return "blocked", f"Add the GitHub token and {template_kind} template owner before validating this repository."
            ok, message = _http_check(
                f"https://api.github.com/repos/{owner}/{value}",
                headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"},
            )
            return ("valid" if ok else "invalid"), message
        if key == "KALPZERO_VERCEL_TEAM_ID":
            token = effective.get("KALPZERO_VERCEL_TOKEN")
            if not token:
                return "blocked", "Add or activate KALPZERO_VERCEL_TOKEN before validating this team."
            ok, message = _http_check(
                f"https://api.vercel.com/v2/teams/{value}",
                headers={"Authorization": f"Bearer {token}"},
            )
            return ("valid" if ok else "invalid"), message
        if key == "KALPZERO_OPENAI_API_KEY":
            ok, message = _http_check(
                "https://api.openai.com/v1/models",
                headers={"Authorization": f"Bearer {value}"},
            )
            return ("valid" if ok else "invalid"), message
        if key == "KALPZERO_WEBSITE_ROOT_DOMAIN":
            socket.getaddrinfo(value, None)
            return "valid", "The root domain resolves through DNS."
        if key in {"KALP_BUSINESS_API_URL", "KALPZERO_PUBLIC_WEB_URL", "KALPZERO_PUBLIC_API_URL", "KALP_INTELLIGENCE_API_URL"}:
            path = str(CONFIGURATION_CATALOG[key].get("validationPath") or "")
            ok, message = _http_check(value.rstrip("/") + path)
            return ("valid" if ok else "invalid"), message
    except Exception as exc:
        return "invalid", f"Validation failed: {type(exc).__name__}."
    return "valid", "The value passed its required format checks."


def validate_platform_configuration(
    db: Session,
    settings: Settings,
    *,
    key: str,
    actor_user_id: str,
) -> dict[str, Any]:
    definition = CONFIGURATION_CATALOG.get(key)
    if definition is None:
        raise ValidationError(f"Platform configuration key '{key}' is not managed by this API.")
    if not definition["stageable"]:
        raise ValidationError(
            f"Validation for '{key}' is owned by {definition['activationOwner']} and must use sanitized operational evidence."
        )

    staged = _staged_rows(db)
    value, version, source = _effective_value(db, settings, key, staged=staged)
    if not value:
        raise ValidationError("Add or activate a value before validation.")
    format_error = _format_error(key, value)
    if format_error:
        validation_status, message = "invalid", format_error
    else:
        effective = {
            candidate_key: candidate_value
            for candidate_key in CONFIGURATION_CATALOG
            if (candidate_value := _effective_value(db, settings, candidate_key, staged=staged)[0])
        }
        validation_status, message = (
            _connectivity_check(key, value, effective)
            if definition["validationMode"] == "connectivity"
            else ("valid", "The value passed its required format checks.")
        )

    validated_at = datetime.now(UTC)
    create_audit_event(
        db,
        tenant_id=None,
        actor_user_id=actor_user_id,
        action=VALIDATION_ACTION,
        subject_type="platform_configuration",
        subject_id=key,
        description=f"Validated platform configuration {key}",
        metadata_json={
            "key": key,
            "version": version,
            "source": source,
            "status": validation_status,
            "mode": definition["validationMode"],
            "message": message,
            "validatedAt": validated_at.isoformat(),
        },
    )
    db.commit()
    return {
        "key": key,
        "version": version,
        "source": source,
        "status": validation_status,
        "mode": definition["validationMode"],
        "message": message,
        "validatedAt": validated_at.isoformat(),
    }


def deploy_platform_configuration(
    db: Session,
    settings: Settings,
    *,
    actor_user_id: str,
) -> dict[str, Any]:
    staged_rows = db.scalars(
        select(PlatformConfigurationModel)
        .where(PlatformConfigurationModel.status == "staged")
        .order_by(PlatformConfigurationModel.key)
    ).all()
    if not staged_rows:
        raise ValidationError("No staged platform configuration changes are ready for activation.")

    projections = {
        str(item["key"]): item
        for item in list_platform_configuration(db, settings)["items"]
    }
    blockers = [
        row.key
        for row in staged_rows
        if projections.get(row.key, {}).get("validationStatus") != "valid"
    ]
    if blockers:
        raise ValidationError(
            "Validate every staged value before requesting activation. Waiting for: "
            + ", ".join(blockers)
        )

    requested_items = [
        {
            "key": row.key,
            "version": row.version,
            "owner": CONFIGURATION_CATALOG[row.key]["owner"],
            "sensitive": bool(CONFIGURATION_CATALOG[row.key]["sensitive"]),
            "validationStatus": "valid",
            "activationStatus": "staged",
            "valueIncluded": False,
        }
        for row in staged_rows
    ]
    fingerprint = hashlib.sha256(
        "|".join(f"{item['key']}:{item['version']}" for item in requested_items).encode()
    ).hexdigest()
    job_key = f"platform-configuration-activation:{fingerprint}"
    existing = db.scalar(
        select(OperationalJobModel).where(OperationalJobModel.job_key == job_key)
    )
    if existing is not None:
        return {
            "status": "handoff_created",
            "message": "This validated activation request is already waiting in Operations.",
            "jobId": existing.id,
            "requestedKeys": [item["key"] for item in requested_items],
            "activatedKeys": [],
            "valueIncluded": False,
            "operationsPath": "/platform/operations",
            "idempotent": True,
        }

    job = OperationalJobModel(
        job_key=job_key,
        category="configuration_activation",
        capability="ops.configuration.activate",
        risk_class="R2",
        status="awaiting_approval",
        scope_type="platform",
        tenant_id=None,
        requested_by=actor_user_id,
        correlation_id=f"config-activation-{fingerprint[:20]}",
        result_json={
            "schemaVersion": "kalp.platform-activation-handoff.v2",
            "items": requested_items,
            "valueIncluded": False,
            "executionOwner": "Operations",
            "executionRequired": True,
            "rollback": {
                "strategy": "restore the prior service-owned configuration revision",
                "requiresEvidence": True,
            },
        },
        evidence_refs=[],
    )
    db.add(job)
    db.flush()
    create_audit_event(
        db,
        tenant_id=None,
        actor_user_id=actor_user_id,
        action="platform.configuration.activation_requested",
        subject_type="operational_job",
        subject_id=job.id,
        description="Requested controlled activation of validated platform configuration",
        metadata_json={
            "jobId": job.id,
            "keys": [item["key"] for item in requested_items],
            "valueIncluded": False,
            "status": job.status,
        },
    )
    db.commit()
    return {
        "status": "handoff_created",
        "message": "Validated changes were sent to Operations for approval and controlled activation.",
        "jobId": job.id,
        "requestedKeys": [item["key"] for item in requested_items],
        "activatedKeys": [],
        "valueIncluded": False,
        "operationsPath": "/platform/operations",
        "idempotent": False,
    }


def restart_platform_server(settings: Settings) -> dict[str, Any]:
    del settings
    raise ValidationError(
        "Direct Admin restart is disabled. Send validated changes to Operations, where approval, deployment evidence and rollback are required."
    )
