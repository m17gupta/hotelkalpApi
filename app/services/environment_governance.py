from __future__ import annotations

import os
import re
from collections.abc import Mapping
from typing import Any

from sqlalchemy.orm import Session

from app.core.config import Settings
from app.services.platform_configuration import (
    CONFIGURATION_CATALOG,
    GITHUB_METADATA_RUNTIME_KEYS,
    settings_with_active_configuration,
)


# These values are the current Business Core root-of-trust. Removing any of
# them before a compatible runtime resolver exists would prevent a service
# from starting or reaching its authoritative stores.
MINIMAL_BOOTSTRAP_KEYS = (
    "KALP_CONTROL_DATABASE_URL",
    "KALP_MONGO_URL",
    "KALP_REDIS_URL",
    "KALP_JWT_SECRET",
    "KALP_ENCRYPTION_KEY",
)

LEGACY_ENVIRONMENT_ALIASES: dict[str, tuple[str, ...]] = {
    "KALP_CONTROL_DATABASE_URL": ("KALPZERO_CONTROL_DATABASE_URL", "KALPZERO_DATABASE_URL"),
    "KALP_MONGO_URL": ("KALPZERO_RUNTIME_MONGO_URL", "KALPZERO_MONGO_URL", "MONGO_URL", "MONGODB_URI"),
    "KALP_REDIS_URL": ("KALPZERO_OPS_REDIS_URL", "KALPZERO_REDIS_URL", "REDIS_URL"),
    "KALP_JWT_SECRET": ("KALPZERO_JWT_SECRET", "JWT_SECRET_KEY", "JWT_SECRET"),
    "KALP_ENCRYPTION_KEY": ("KALPZERO_ENCRYPTION_KEY",),
    "KALP_OPENAI_API_KEY": ("KALPZERO_OPENAI_API_KEY", "OPENAI_API_KEY"),
}

_SENSITIVE_NAME_RE = re.compile(
    r"(?:SECRET|TOKEN|PASSWORD|PRIVATE(?:_|$)|API_?KEY|DATABASE_URL|MONGO(?:DB)?_(?:URL|URI)|REDIS_URL)",
    re.IGNORECASE,
)


def _configured(environ: Mapping[str, str], key: str) -> bool:
    return bool(str(environ.get(key) or "").strip())


def environment_governance_projection(
    environ: Mapping[str, str] | None = None,
    *,
    db: Session | None = None,
    settings: Settings | None = None,
) -> dict[str, Any]:
    """Return key-name-only environment posture; never serialize values."""

    source = environ if environ is not None else os.environ
    bootstrap = []
    missing = []
    for key in MINIMAL_BOOTSTRAP_KEYS:
        aliases = LEGACY_ENVIRONMENT_ALIASES.get(key, ())
        active_source = key if _configured(source, key) else next(
            (alias for alias in aliases if _configured(source, alias)),
            None,
        )
        if active_source is None:
            missing.append(key)
        bootstrap.append(
            {
                "key": key,
                "configured": active_source is not None,
                "source": "canonical" if active_source == key else "legacy_alias" if active_source else "missing",
                "legacyAliasInUse": active_source if active_source and active_source != key else None,
            }
        )

    alias_findings = []
    for canonical, aliases in LEGACY_ENVIRONMENT_ALIASES.items():
        present = [alias for alias in aliases if _configured(source, alias)]
        if present:
            alias_findings.append(
                {
                    "severity": "warning",
                    "category": "legacy_alias",
                    "keys": present,
                    "message": f"Move to {canonical}, then remove the legacy alias after one verified release.",
                }
            )

    public_findings = []
    for key in sorted(source):
        if key.startswith(("NEXT_PUBLIC_", "VITE_", "PUBLIC_")) and _SENSITIVE_NAME_RE.search(key):
            public_findings.append(
                {
                    "severity": "critical",
                    "category": "public_secret_name",
                    "keys": [key],
                    "message": "A secret-looking variable uses a browser-public prefix. Remove it from the client build immediately.",
                }
            )

    managed_keys = sorted(
        key
        for key, definition in CONFIGURATION_CATALOG.items()
        if definition.get("stageable")
    )
    derived_keys = sorted(
        key
        for key, definition in CONFIGURATION_CATALOG.items()
        if definition.get("classification") in {
            "build_time_public_configuration",
            "detected_operational_evidence",
        }
    )
    findings = public_findings + alias_findings
    status = "critical" if public_findings else "warning" if alias_findings or missing else "clear"

    migration_groups: list[dict[str, Any]] = []
    if db is not None and settings is not None:
        _, github_sources = settings_with_active_configuration(
            db, settings, GITHUB_METADATA_RUNTIME_KEYS
        )
        migration_groups.append(
            {
                "key": "github_repository_metadata",
                "status": (
                    "active_managed"
                    if any(source_name == "active_managed_configuration" for source_name in github_sources.values())
                    else "environment_fallback"
                ),
                "managedActive": sum(
                    source_name == "active_managed_configuration"
                    for source_name in github_sources.values()
                ),
                "environmentFallback": sum(
                    source_name == "environment_or_safe_default"
                    for source_name in github_sources.values()
                ),
                "missing": sum(source_name == "missing" for source_name in github_sources.values()),
                "scope": "Repository bootstrap owner and approved CMS/ecommerce template metadata",
                "secretsIncluded": False,
            }
        )

    return {
        "contractVersion": "kalp.environment-governance.v1",
        "status": status,
        "policy": (
            "Environment variables are limited to process bootstrap and root-of-trust values. "
            "Mutable settings belong in encrypted Business Core configuration; operational state is detected, not typed."
        ),
        "valueExposure": "No environment value, digest, credential, connection string, or masked fragment is returned.",
        "minimalBootstrap": bootstrap,
        "summary": {
            "requiredBootstrap": len(MINIMAL_BOOTSTRAP_KEYS),
            "configuredBootstrap": len(MINIMAL_BOOTSTRAP_KEYS) - len(missing),
            "missingBootstrap": len(missing),
            "managedConfiguration": len(managed_keys),
            "derivedOrDetected": len(derived_keys),
            "findings": len(findings),
        },
        "managedConfigurationKeys": managed_keys,
        "derivedOrDetectedKeys": derived_keys,
        "findings": findings,
        "migrationGroups": migration_groups,
        "monitoring": [
            {
                "key": "runtime_public_namespace",
                "status": "active",
                "detail": "Checks environment key names for secret-like browser-public variables without reading values into the response.",
            },
            {
                "key": "configuration_response_redaction",
                "status": "active",
                "detail": "Business Core returns state, validation and version metadata; raw staged values remain encrypted and are never returned.",
            },
            {
                "key": "repository_and_build_scan",
                "status": "operations_evidence_required",
                "detail": "Operations must publish a sanitized secret-scan result for tracked files, build output and deployment logs before release approval.",
            },
        ],
        "migrationRule": "detect -> shadow read -> compare -> activate -> verify -> remove alias",
    }
