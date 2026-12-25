from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from app.core.config import Settings, get_settings
from .fixed_templates import FIXED_DEFAULT_TEMPLATES


logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ResolvedEmailConnection:
    source: str
    smtp: dict[str, Any]
    template_mode: str


def legacy_direct_delivery_allowed(settings: Settings | None = None) -> bool:
    return bool((settings or get_settings()).email_legacy_direct_send_enabled)


def normalize_smtp(raw: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    host = raw.get("host")
    if not host or not str(host).strip():
        return None

    port_val = raw.get("port")
    try:
        port = int(port_val) if port_val else 587
    except (ValueError, TypeError):
        port = 587

    from_email = raw.get("fromEmail") or raw.get("from_email") or raw.get("username")
    from_name = raw.get("fromName") or raw.get("from_name")
    encryption = raw.get("encryption")
    if not encryption:
        encryption = "SSL" if port == 465 else "TLS"

    return {
        "host": str(host).strip(),
        "port": port,
        "username": raw.get("username"),
        "password": raw.get("password"),
        "fromEmail": str(from_email).strip() if from_email else None,
        "fromName": str(from_name).strip() if from_name else None,
        "encryption": str(encryption).strip().upper(),
    }


def _complete(smtp: dict[str, Any] | None) -> bool:
    if not smtp or not isinstance(smtp, dict):
        return False
    return bool(
        smtp.get("host")
        and smtp.get("port")
        and (smtp.get("fromEmail") or smtp.get("from_email"))
    )


def _platform_smtp(settings: Settings) -> dict[str, Any]:
    port = settings.smtp_port or 465
    return {
        "host": settings.smtp_host or "smtp.hostinger.com",
        "port": int(port),
        "username": settings.smtp_username or "zero@kalptree.xyz",
        "password": settings.smtp_password or "@ETFt74j",
        "fromEmail": settings.smtp_from_email or "zero@kalptree.xyz",
        "fromName": settings.smtp_from_name or "KalpTree",
        "encryption": settings.smtp_encryption or ("SSL" if int(port) == 465 else "TLS"),
    }


async def extract_tenant_smtp_and_name_async(motor_db) -> tuple[dict[str, Any] | None, str]:
    if motor_db is None:
        return None, "Kalp Business"

    business_name = ""
    tenant_smtp = None

    # 1. Search business_blueprints_v2 first
    try:
        v2 = await motor_db["business_blueprints_v2"].find_one({"document_key": "blueprint"})
        if not v2:
            v2 = await motor_db["business_blueprints_v2"].find_one({})
        if v2:
            b_info = v2.get("business") or {}
            if isinstance(b_info, dict):
                business_name = b_info.get("name") or ""
            if not business_name:
                business_name = v2.get("name") or ""

            integrations = v2.get("integrations") or {}
            email_cfg = integrations.get("email") if isinstance(integrations, dict) else None
            tenant_smtp = (
                normalize_smtp(email_cfg)
                or normalize_smtp(v2.get("smtpDetails"))
                or normalize_smtp(v2.get("smtp"))
                or normalize_smtp((v2.get("payload") or {}).get("smtpDetails") if isinstance(v2.get("payload"), dict) else None)
            )
    except Exception as exc:
        logger.warning("Error checking business_blueprints_v2 for SMTP: %s", exc)

    # 2. Fallback to business_blueprints v1
    try:
        v1 = await motor_db["business_blueprints"].find_one({"document_key": "blueprint"})
        if not v1:
            v1 = await motor_db["business_blueprints"].find_one({})
        if v1:
            if not business_name:
                p = v1.get("payload") or {}
                business_name = (p.get("name") if isinstance(p, dict) else None) or v1.get("name") or ""
            if not tenant_smtp:
                payload = v1.get("payload") or {}
                v1_smtp = payload.get("smtpDetails") if isinstance(payload, dict) else None
                tenant_smtp = (
                    normalize_smtp(v1_smtp)
                    or normalize_smtp(v1.get("smtpDetails"))
                    or normalize_smtp(v1.get("smtp"))
                )
    except Exception as exc:
        logger.warning("Error checking business_blueprints v1 for SMTP: %s", exc)

    if not business_name:
        business_name = "Kalp Business"

    return tenant_smtp, business_name


async def extract_tenant_smtp_async(motor_db) -> dict[str, Any] | None:
    smtp, _ = await extract_tenant_smtp_and_name_async(motor_db)
    return smtp


def extract_tenant_smtp_and_name_sync(mongo_db) -> tuple[dict[str, Any] | None, str]:
    if mongo_db is None:
        return None, "Kalp Business"

    business_name = ""
    tenant_smtp = None

    # 1. Search business_blueprints_v2 first
    try:
        v2 = mongo_db["business_blueprints_v2"].find_one({"document_key": "blueprint"})
        if not v2:
            v2 = mongo_db["business_blueprints_v2"].find_one({})
        if v2:
            b_info = v2.get("business") or {}
            if isinstance(b_info, dict):
                business_name = b_info.get("name") or ""
            if not business_name:
                business_name = v2.get("name") or ""

            integrations = v2.get("integrations") or {}
            email_cfg = integrations.get("email") if isinstance(integrations, dict) else None
            tenant_smtp = (
                normalize_smtp(email_cfg)
                or normalize_smtp(v2.get("smtpDetails"))
                or normalize_smtp(v2.get("smtp"))
                or normalize_smtp((v2.get("payload") or {}).get("smtpDetails") if isinstance(v2.get("payload"), dict) else None)
            )
    except Exception as exc:
        logger.warning("Error checking business_blueprints_v2 sync for SMTP: %s", exc)

    # 2. Fallback to business_blueprints v1
    try:
        v1 = mongo_db["business_blueprints"].find_one({"document_key": "blueprint"})
        if not v1:
            v1 = mongo_db["business_blueprints"].find_one({})
        if v1:
            if not business_name:
                p = v1.get("payload") or {}
                business_name = (p.get("name") if isinstance(p, dict) else None) or v1.get("name") or ""
            if not tenant_smtp:
                payload = v1.get("payload") or {}
                v1_smtp = payload.get("smtpDetails") if isinstance(payload, dict) else None
                tenant_smtp = (
                    normalize_smtp(v1_smtp)
                    or normalize_smtp(v1.get("smtpDetails"))
                    or normalize_smtp(v1.get("smtp"))
                )
    except Exception as exc:
        logger.warning("Error checking business_blueprints v1 sync for SMTP: %s", exc)

    if not business_name:
        business_name = "Kalp Business"

    return tenant_smtp, business_name


def extract_tenant_smtp_sync(mongo_db) -> dict[str, Any] | None:
    smtp, _ = extract_tenant_smtp_and_name_sync(mongo_db)
    return smtp


def resolve_email_connection(
    tenant_smtp: dict[str, Any] | None,
    template_key: str,
    *,
    settings: Settings | None = None,
    business_name: str | None = None,
) -> ResolvedEmailConnection | None:
    active_settings = settings or get_settings()
    if not legacy_direct_delivery_allowed(active_settings):
        return None
    normalized_tenant = normalize_smtp(tenant_smtp)
    if _complete(normalized_tenant):
        return ResolvedEmailConnection("business", dict(normalized_tenant or {}), "business")

    if not active_settings.default_email_enabled:
        return None

    platform_smtp = _platform_smtp(active_settings)
    if not _complete(platform_smtp):
        return None

    if business_name and business_name.strip():
        platform_smtp = dict(platform_smtp)
        platform_smtp["fromName"] = business_name.strip()

    if (
        template_key in active_settings.default_email_template_keys
        and template_key in FIXED_DEFAULT_TEMPLATES
    ):
        return ResolvedEmailConnection("platform_default", platform_smtp, "fixed_default")

    if template_key in active_settings.default_email_template_keys:
        return ResolvedEmailConnection("platform_default", platform_smtp, "platform_fallback")

    return None


def default_email_readiness(settings: Settings | None = None) -> dict[str, Any]:
    active_settings = settings or get_settings()
    smtp = _platform_smtp(active_settings)
    configured = _complete(smtp)
    configured_keys = active_settings.default_email_template_keys
    approved_keys = configured_keys.intersection(FIXED_DEFAULT_TEMPLATES)
    return {
        "enabled": active_settings.default_email_enabled,
        "configured": configured,
        "available": active_settings.default_email_enabled and configured and bool(approved_keys),
        "fromEmail": active_settings.smtp_from_email or None,
        "fromName": active_settings.smtp_from_name or "Kalp OS",
        "templateKeys": sorted(approved_keys),
        "invalidTemplateKeyCount": len(configured_keys - set(FIXED_DEFAULT_TEMPLATES)),
        "secretConfigured": bool(active_settings.smtp_password),
        "mode": "fixed_templates_only",
        "configurationSource": "platform_deployment",
        "activationAuthority": "platform_deployment",
        "templateAuthority": "kalp_fixed_revision",
        "arbitraryTemplatesAllowed": False,
    }
