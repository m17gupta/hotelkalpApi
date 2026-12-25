from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
import html
import logging
from typing import Any
from urllib.parse import quote, urlparse
from uuid import uuid4

from bson import ObjectId
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.db.models import BusinessLifecycleModel, TenantModel, UserModel
from app.db.mongo import get_runtime_motor_database
from app.db.session import get_session_factory
from app.services import commerce_cart
from app.services.email_connections import (
    _fernet,
    active_smtp_configuration,
    platform_default_smtp_configuration,
)
from app.services.email_smtp_transport import SMTPHandoffResult, handoff_direct_message
from app.services.errors import NotFoundError, ValidationError
from app.services.features import FEATURE_ABANDONED_CART, is_feature_enabled
from worker.notification_service.common.connection_resolver import (
    extract_tenant_smtp_and_name_async,
    normalize_smtp,
)

logger = logging.getLogger("commerce.abandoned_cart")

RECOVERY_LOG_COLLECTION = "commerce_cart_recovery_logs"
CLAIM_STALE_MINUTES = 5

_CURRENCY_SYMBOLS = {
    "INR": "₹",
    "USD": "$",
    "EUR": "€",
    "GBP": "£",
    "CAD": "CA$",
    "AUD": "AU$",
}


def _to_object_id(value: Any) -> Any:
    if isinstance(value, ObjectId):
        return value
    try:
        return ObjectId(str(value))
    except Exception:
        return value


def _motor_db(db_name: str, settings: Settings | None = None):
    return get_runtime_motor_database(settings or get_settings(), database_name=db_name)


def _format_minor_money(amount_minor: Any, currency: str | None = "INR") -> str:
    try:
        major = int(amount_minor or 0) / 100.0
    except (TypeError, ValueError):
        major = 0.0
    curr = str(currency or "INR").upper()
    sym = _CURRENCY_SYMBOLS.get(curr)
    if sym:
        return f"{sym}{major:,.2f}"
    return f"{curr} {major:,.2f}"


def _valid_email(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = value.strip().lower()
    if not cleaned or "@" not in cleaned or " " in cleaned or "." not in cleaned.rsplit("@", 1)[-1]:
        return None
    return cleaned


async def get_tenant_blueprint_async(
    db_name: str,
    *,
    tenant_id: str | None = None,
    tenant_slug: str | None = None,
    settings: Settings | None = None,
) -> dict[str, Any]:
    """Load the tenant's active blueprint from MongoDB (v2 preferred, v1 fallback)."""
    db = _motor_db(db_name, settings)
    queries: list[dict[str, Any]] = []
    if tenant_id:
        queries.append({"tenant.id": str(tenant_id)})
    if tenant_slug:
        queries.append({"tenant.slug": str(tenant_slug)})
    queries.extend([{"document_key": "blueprint"}, {}])

    col = db["business_blueprints_v2"]
    for query in queries:
        doc = await col.find_one(query)
        if doc:
            return doc
    return {}


async def is_abandoned_cart_enabled_for_tenant(
    db_name: str,
    *,
    tenant_id: str | None = None,
    tenant_slug: str | None = None,
    blueprint_doc: dict[str, Any] | None = None,
    settings: Settings | None = None,
) -> bool:
    doc = blueprint_doc if blueprint_doc is not None else await get_tenant_blueprint_async(
        db_name, tenant_id=tenant_id, tenant_slug=tenant_slug, settings=settings
    )
    return is_feature_enabled(FEATURE_ABANDONED_CART, doc, tenant_id=tenant_id)


def _decrypt_blueprint_password(password: Any, settings: Settings) -> str | None:
    if not password or not isinstance(password, str):
        return None
    if password.startswith("gAAAA"):
        try:
            return _fernet(settings).decrypt(password.encode()).decode()
        except Exception:
            return password
    return password


def _smtp_is_usable(smtp: dict[str, Any] | None) -> bool:
    return bool(
        isinstance(smtp, dict)
        and smtp.get("host")
        and smtp.get("port")
        and (smtp.get("fromEmail") or smtp.get("username"))
    )


def _platform_fallback_smtp(settings: Settings, business_name: str) -> dict[str, Any] | None:
    governed = platform_default_smtp_configuration(settings)
    if governed:
        resolved = dict(governed)
        if business_name:
            resolved["fromName"] = business_name
        return resolved

    host = getattr(settings, "smtp_host", None)
    from_email = getattr(settings, "smtp_from_email", None) or getattr(settings, "smtp_username", None)
    if not host or not from_email:
        return None

    port = int(getattr(settings, "smtp_port", None) or 465)
    raw_enc = str(getattr(settings, "smtp_encryption", None) or ("SSL" if port == 465 else "STARTTLS")).upper()
    encryption = "STARTTLS" if raw_enc == "TLS" else raw_enc
    return {
        "host": str(host).strip(),
        "port": port,
        "username": getattr(settings, "smtp_username", None),
        "password": getattr(settings, "smtp_password", None),
        "fromEmail": str(from_email).strip(),
        "fromName": business_name or getattr(settings, "smtp_from_name", None) or "Kalp OS",
        "encryption": encryption,
        "connectionId": None,
        "credentialRef": None,
    }


def _resolve_tenant_context_from_sql(
    db_name: str,
    *,
    tenant_id: str | None = None,
    settings: Settings | None = None,
) -> tuple[str | None, str | None, str | None]:
    """Return (tenant_id, slug, display_name) from PostgreSQL when available."""
    active_settings = settings or get_settings()
    try:
        session_factory = get_session_factory(active_settings.database_url)
        with session_factory() as sql_db:
            tenant = (
                sql_db.scalar(select(TenantModel).where(TenantModel.id == tenant_id))
                if tenant_id
                else sql_db.scalar(select(TenantModel).where(TenantModel.mongo_db_name == db_name))
            )
            if tenant:
                return tenant.id, tenant.slug, tenant.display_name
    except Exception as exc:
        logger.debug("SQL tenant lookup skipped for db=%s: %s", db_name, exc)
    return tenant_id, None, None


async def resolve_smtp_for_abandoned_cart(
    db_name: str,
    *,
    tenant_id: str | None = None,
    sql_db: Session | None = None,
    settings: Settings | None = None,
) -> dict[str, Any]:
    """Resolve SMTP in priority order: Tenant active SQL connection -> Tenant Blueprint SMTP -> Platform Default SMTP."""
    active_settings = settings or get_settings()
    motor_db = _motor_db(db_name, active_settings)
    resolved_tenant_id, tenant_slug, sql_display_name = _resolve_tenant_context_from_sql(
        db_name, tenant_id=tenant_id, settings=active_settings
    )

    blueprint_smtp_raw, business_name = await extract_tenant_smtp_and_name_async(motor_db)
    if (not business_name or business_name == "Kalp Business") and sql_display_name:
        business_name = sql_display_name

    # 1. Verified active governed SQL SMTP connection
    if resolved_tenant_id:
        try:
            if sql_db is not None:
                governed = active_smtp_configuration(sql_db, active_settings, resolved_tenant_id)
            else:
                session_factory = get_session_factory(active_settings.database_url)
                with session_factory() as own_db:
                    governed = active_smtp_configuration(own_db, active_settings, resolved_tenant_id)
            if _smtp_is_usable(governed):
                cfg = dict(governed)
                cfg.setdefault("fromName", business_name)
                return {
                    "provider": "tenant_smtp",
                    "businessName": business_name,
                    "tenantSlug": tenant_slug,
                    "smtp": cfg,
                }
        except Exception as exc:
            logger.debug("SQL email connection check skipped for tenant=%s: %s", resolved_tenant_id, exc)

    # 2. Tenant Blueprint SMTP (integrations.email / smtpDetails / smtp)
    normalized_bp = normalize_smtp(blueprint_smtp_raw)
    if _smtp_is_usable(normalized_bp):
        cfg = dict(normalized_bp)
        if cfg.get("password"):
            cfg["password"] = _decrypt_blueprint_password(cfg["password"], active_settings)
        if not cfg.get("fromName"):
            cfg["fromName"] = business_name
        if str(cfg.get("encryption") or "").upper() == "TLS":
            cfg["encryption"] = "STARTTLS"
        return {
            "provider": "tenant_smtp",
            "businessName": business_name,
            "tenantSlug": tenant_slug,
            "smtp": cfg,
        }

    # 3. Platform Default SMTP fallback
    fallback = _platform_fallback_smtp(active_settings, business_name)
    if _smtp_is_usable(fallback):
        return {
            "provider": "platform_default",
            "businessName": business_name,
            "tenantSlug": tenant_slug,
            "smtp": fallback,
        }

    return {
        "provider": "none",
        "businessName": business_name,
        "tenantSlug": tenant_slug,
        "smtp": None,
    }


def _normalize_base_url(candidate: Any) -> str | None:
    if not isinstance(candidate, str):
        return None
    raw = candidate.strip().rstrip("/")
    if not raw:
        return None
    if not raw.startswith(("http://", "https://")):
        raw = f"https://{raw}"
    parsed = urlparse(raw)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return None
    return f"{parsed.scheme}://{parsed.netloc}{parsed.path}".rstrip("/")


def resolve_storefront_base_url(
    blueprint_doc: dict[str, Any] | None,
    *,
    tenant_slug: str | None = None,
    explicit_url: str | None = None,
    settings: Settings | None = None,
) -> str:
    active_settings = settings or get_settings()
    if normalized := _normalize_base_url(explicit_url):
        return normalized

    bp = blueprint_doc or {}
    payload = bp.get("payload") if isinstance(bp.get("payload"), dict) else bp
    website = bp.get("website") or payload.get("website") or {}
    domains = bp.get("domains") or payload.get("domains") or {}
    business = bp.get("business") or payload.get("business") or {}
    contact = business.get("contact") if isinstance(business.get("contact"), dict) else {}

    candidates = [
        website.get("primaryDomain") if isinstance(website, dict) else None,
        website.get("storefrontUrl") if isinstance(website, dict) else None,
        website.get("url") if isinstance(website, dict) else None,
        domains.get("primary") if isinstance(domains, dict) else None,
        contact.get("website"),
        business.get("website") if isinstance(business, dict) else None,
    ]
    for candidate in candidates:
        if normalized := _normalize_base_url(candidate):
            return normalized

    root_host = (getattr(active_settings, "website_root_host", None) or "").strip()
    if tenant_slug and root_host and "localhost" not in root_host:
        return f"https://{tenant_slug}.{root_host}"

    return (getattr(active_settings, "public_web_url", None) or "http://localhost:3000").rstrip("/")


async def resolve_cart_recipient(
    db_name: str,
    cart: dict[str, Any],
    *,
    explicit_email: str | None = None,
    settings: Settings | None = None,
) -> tuple[str | None, str | None]:
    """Return (email, customer_name) from explicit input, cart doc, Mongo customers, or SQL users."""
    if email := _valid_email(explicit_email):
        return email, None

    if email := _valid_email(cart.get("email")):
        return email, cart.get("customerName")

    user_id = str(cart.get("userId") or "").strip()
    if not user_id:
        return None, None

    active_settings = settings or get_settings()
    motor_db = _motor_db(db_name, active_settings)
    id_candidates: list[Any] = [user_id]
    oid = _to_object_id(user_id)
    if isinstance(oid, ObjectId):
        id_candidates.append(oid)

    customer = await motor_db["customers"].find_one({"_id": {"$in": id_candidates}})
    if not customer:
        customer = await motor_db["customers"].find_one({"userId": {"$in": id_candidates}})
    if customer:
        email = _valid_email(customer.get("contactEmail") or customer.get("email"))
        name = (
            customer.get("name")
            or " ".join(part for part in [customer.get("firstName") or customer.get("first_name"), customer.get("lastName") or customer.get("last_name")] if part).strip()
            or None
        )
        if email:
            return email, name

    try:
        session_factory = get_session_factory(active_settings.database_url)
        with session_factory() as sql_db:
            user = sql_db.get(UserModel, user_id)
            if user and (email := _valid_email(user.email)):
                return email, getattr(user, "full_name", None) or getattr(user, "name", None)
    except Exception as exc:
        logger.debug("SQL user lookup skipped for cart userId=%s: %s", user_id, exc)

    return None, None


async def enrich_abandoned_carts_with_recipients(
    db_name: str,
    carts: list[dict[str, Any]],
    *,
    settings: Settings | None = None,
) -> list[dict[str, Any]]:
    """Populate `resolvedEmail` / `email` on abandoned cart listings when a registered userId is linked."""
    if not carts:
        return carts

    missing_user_ids = {
        str(cart.get("userId"))
        for cart in carts
        if not _valid_email(cart.get("email")) and cart.get("userId")
    }
    customer_emails: dict[str, str] = {}
    if missing_user_ids:
        id_candidates: list[Any] = list(missing_user_ids)
        for uid in missing_user_ids:
            oid = _to_object_id(uid)
            if isinstance(oid, ObjectId):
                id_candidates.append(oid)
        motor_db = _motor_db(db_name, settings)
        cursor = motor_db["customers"].find({"_id": {"$in": id_candidates}}, {"email": 1, "contactEmail": 1})
        for doc in await cursor.to_list(length=len(id_candidates)):
            if email := _valid_email(doc.get("contactEmail") or doc.get("email")):
                customer_emails[str(doc["_id"])] = email

    for cart in carts:
        email = _valid_email(cart.get("email"))
        if not email and cart.get("userId"):
            email = customer_emails.get(str(cart["userId"]))
            if not email:
                email, _ = await resolve_cart_recipient(db_name, cart, settings=settings)
            if email:
                cart["resolvedEmail"] = email
                cart.setdefault("email", email)
        elif email:
            cart["resolvedEmail"] = email
    return carts


def build_recovery_email_content(
    cart: dict[str, Any],
    *,
    business_name: str,
    recovery_url: str,
    customer_name: str | None = None,
    blueprint_doc: dict[str, Any] | None = None,
    coupon_code: str | None = None,
    custom_message: str | None = None,
    attempt_number: int = 1,
) -> tuple[str, str, str]:
    bp = blueprint_doc or {}
    brand = ((bp.get("business") or {}).get("brand") or {}) if isinstance(bp.get("business"), dict) else {}
    primary_color = str((brand.get("colors") or {}).get("primary") or "#111827")
    greeting_name = customer_name.strip() if customer_name else "there"

    items = cart.get("items") or []
    cart_currency = str(cart.get("currency") or (items[0].get("currency") if items else None) or "INR").upper()
    subtotal_minor = int(
        cart.get("subtotalMinor")
        or sum(max(0, int(it.get("unitPriceMinor") or 0)) * max(0, int(it.get("quantity") or 0)) for it in items)
    )
    total_formatted = _format_minor_money(subtotal_minor, cart_currency)

    subject = (
        f"You left something in your cart at {business_name}"
        if attempt_number <= 1
        else f"Reminder: Your {business_name} cart is waiting"
    )
    if coupon_code:
        subject = f"{subject} (Use code {coupon_code.strip().upper()})"

    item_text_lines: list[str] = []
    item_html_rows: list[str] = []
    for item in items:
        title = str(item.get("name") or "Product")
        variant = str(item.get("variantTitle") or "").strip()
        qty = max(1, int(item.get("quantity") or 1))
        unit_minor = int(item.get("unitPriceMinor") or 0)
        line_total = _format_minor_money(unit_minor * qty, item.get("currency") or cart_currency)
        full_label = f"{title} ({variant})" if variant else title
        item_text_lines.append(f"- {full_label} x {qty}: {line_total}")

        safe_label = html.escape(title)
        safe_variant = f"<div style='font-size:12px;color:#64748b;'>{html.escape(variant)}</div>" if variant else ""
        item_html_rows.append(
            "<tr>"
            f"<td style='padding:10px 8px;border-bottom:1px solid #e2e8f0;'><strong>{safe_label}</strong>{safe_variant}</td>"
            f"<td style='padding:10px 8px;border-bottom:1px solid #e2e8f0;text-align:center;'>{qty}</td>"
            f"<td style='padding:10px 8px;border-bottom:1px solid #e2e8f0;text-align:right;font-weight:600;'>{html.escape(line_total)}</td>"
            "</tr>"
        )

    coupon_text = f"\nUse promo code {coupon_code.strip().upper()} at checkout.\n" if coupon_code else ""
    extra_note_text = f"\n{custom_message.strip()}\n" if custom_message and custom_message.strip() else ""
    text_body = (
        f"Hi {greeting_name},\n\n"
        f"You left {len(items)} item(s) in your shopping bag at {business_name}."
        f"{extra_note_text}{coupon_text}\n"
        + "\n".join(item_text_lines)
        + f"\n\nCart Total: {total_formatted}\n\n"
        f"Resume your checkout in one click:\n{recovery_url}\n\n"
        f"Thanks,\n{business_name}"
    )

    coupon_html = ""
    if coupon_code and coupon_code.strip():
        safe_code = html.escape(coupon_code.strip().upper())
        coupon_html = (
            "<div style='margin:18px 0;padding:12px 16px;background:#f0fdf4;border:1px dashed #22c55e;border-radius:8px;text-align:center;'>"
            f"<span style='font-size:13px;color:#166534;'>Complete your order now with code <strong style='letter-spacing:1px;'>{safe_code}</strong></span>"
            "</div>"
        )

    extra_note_html = (
        f"<p style='color:#334155;font-size:14px;line-height:1.6;'>{html.escape(custom_message.strip())}</p>"
        if custom_message and custom_message.strip()
        else ""
    )

    safe_brand = html.escape(business_name)
    safe_url = html.escape(recovery_url, quote=True)
    html_body = f"""<!DOCTYPE html>
<html>
<head><meta charset="utf-8"></head>
<body style="font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Arial,sans-serif;background:#f8fafc;margin:0;padding:24px;color:#0f172a;">
  <div style="max-width:580px;margin:0 auto;background:#ffffff;border:1px solid #e2e8f0;border-radius:12px;padding:32px;">
    <div style="font-size:18px;font-weight:700;color:{html.escape(primary_color)};margin-bottom:12px;">{safe_brand}</div>
    <h2 style="margin:0 0 12px;font-size:20px;color:#0f172a;">Your items are waiting for you</h2>
    <p style="color:#475569;font-size:14px;line-height:1.6;">Hi {html.escape(greeting_name)}, you left the following item(s) in your cart. Restore your bag anytime with one click:</p>
    {extra_note_html}
    <table style="width:100%;border-collapse:collapse;margin:18px 0;">
      <thead>
        <tr style="background:#f8fafc;color:#475569;font-size:12px;text-transform:uppercase;">
          <th style="padding:8px;text-align:left;">Item</th>
          <th style="padding:8px;text-align:center;">Qty</th>
          <th style="padding:8px;text-align:right;">Price</th>
        </tr>
      </thead>
      <tbody>{''.join(item_html_rows)}</tbody>
      <tfoot>
        <tr>
          <td colspan="2" style="padding:12px 8px 4px;text-align:right;font-weight:700;">Subtotal:</td>
          <td style="padding:12px 8px 4px;text-align:right;font-weight:700;">{html.escape(total_formatted)}</td>
        </tr>
      </tfoot>
    </table>
    {coupon_html}
    <div style="text-align:center;margin:26px 0 18px;">
      <a href="{safe_url}" target="_blank" style="display:inline-block;background:{html.escape(primary_color)};color:#ffffff;text-decoration:none;font-weight:600;font-size:14px;padding:12px 28px;border-radius:8px;">Restore My Cart</a>
    </div>
    <p style="font-size:12px;color:#94a3b8;word-break:break-all;border-top:1px solid #f1f5f9;padding-top:16px;">
      Or open this link: <a href="{safe_url}" style="color:#475569;">{safe_url}</a>
    </p>
  </div>
</body>
</html>"""
    return subject, html_body, text_body


async def _log_recovery_attempt(
    db_name: str,
    *,
    cart_id: str,
    recipient: str | None,
    provider: str,
    attempt_number: int,
    status: str,
    error: str | None = None,
    message_id: str | None = None,
    coupon_code: str | None = None,
    settings: Settings | None = None,
) -> None:
    try:
        col = _motor_db(db_name, settings)[RECOVERY_LOG_COLLECTION]
        await col.insert_one({
            "cartId": _to_object_id(cart_id),
            "cartIdStr": str(cart_id),
            "recipient": recipient,
            "provider": provider,
            "attemptNumber": attempt_number,
            "status": status,
            "error": error,
            "messageId": message_id,
            "couponCode": coupon_code.strip().upper() if coupon_code else None,
            "createdAt": datetime.now(UTC),
        })
    except Exception as exc:
        logger.debug("Could not write recovery log for cart=%s: %s", cart_id, exc)


async def send_recovery_email_for_cart(
    db_name: str,
    cart_id: str,
    *,
    tenant_id: str | None = None,
    tenant_slug: str | None = None,
    explicit_email: str | None = None,
    storefront_url: str | None = None,
    coupon_code: str | None = None,
    custom_message: str | None = None,
    respect_limits: bool = True,
    sql_db: Session | None = None,
    settings: Settings | None = None,
    blueprint_doc: dict[str, Any] | None = None,
    smtp_resolution: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Atomically claim and send one abandoned cart recovery email using tenant SMTP or platform fallback."""
    active_settings = settings or get_settings()
    motor_db = _motor_db(db_name, active_settings)
    collection = motor_db["commerce_carts"]
    now = datetime.now(UTC)
    claim_id = str(uuid4())
    stale_cutoff = now - timedelta(minutes=CLAIM_STALE_MINUTES)

    cart_filter: dict[str, Any] = {
        "_id": _to_object_id(cart_id),
        "status": "abandoned",
        "recoveryOptOut": {"$ne": True},
        "$and": [
            {"items": {"$exists": True}},
            {"items": {"$ne": None}},
            {"items": {"$ne": []}},
            {
                "$or": [
                    {"recoveryClaimedAt": {"$exists": False}},
                    {"recoveryClaimedAt": None},
                    {"recoveryClaimedAt": {"$lte": stale_cutoff}},
                ]
            },
        ],
    }

    if respect_limits:
        max_reminders = int(getattr(active_settings, "abandoned_cart_max_reminders", 2))
        cooldown_cutoff = now - timedelta(hours=int(getattr(active_settings, "abandoned_cart_reminder_cooldown_hours", 24)))
        cart_filter["$and"].extend([
            {
                "$or": [
                    {"recoveryEmailCount": {"$exists": False}},
                    {"recoveryEmailCount": None},
                    {"recoveryEmailCount": {"$lt": max_reminders}},
                ]
            },
            {
                "$or": [
                    {"lastRecoveryEmailAt": {"$exists": False}},
                    {"lastRecoveryEmailAt": None},
                    {"lastRecoveryEmailAt": {"$lte": cooldown_cutoff}},
                ]
            },
        ])

    claimed = await collection.find_one_and_update(
        cart_filter,
        {"$set": {"recoveryClaimedAt": now, "recoveryClaimId": claim_id}},
        return_document=True,
    )
    if not claimed:
        existing = await collection.find_one({"_id": _to_object_id(cart_id)})
        if not existing:
            raise NotFoundError("Abandoned cart not found.")
        return {
            "sent": False,
            "skipped": True,
            "reason": "ineligible_or_cooldown",
            "cartId": str(existing["_id"]),
        }

    try:
        recipient, customer_name = await resolve_cart_recipient(
            db_name, claimed, explicit_email=explicit_email, settings=active_settings
        )
        if not recipient:
            await collection.update_one(
                {"_id": claimed["_id"], "recoveryClaimId": claim_id},
                {
                    "$set": {
                        "recoveryClaimedAt": None,
                        "recoveryClaimId": None,
                        "recoveryEmailStatus": "skipped",
                        "recoveryEmailError": "missing_recipient_email",
                    },
                },
            )
            return {
                "sent": False,
                "skipped": True,
                "reason": "missing_recipient_email",
                "cartId": str(claimed["_id"]),
            }

        resolved_smtp = smtp_resolution if smtp_resolution is not None else await resolve_smtp_for_abandoned_cart(
            db_name, tenant_id=tenant_id, sql_db=sql_db, settings=active_settings
        )
        smtp_cfg = resolved_smtp.get("smtp")
        provider = resolved_smtp["provider"]
        business_name = resolved_smtp["businessName"]
        resolved_slug = tenant_slug or resolved_smtp.get("tenantSlug")

        if not smtp_cfg:
            await collection.update_one(
                {"_id": claimed["_id"], "recoveryClaimId": claim_id},
                {
                    "$set": {
                        "recoveryClaimedAt": None,
                        "recoveryClaimId": None,
                        "recoveryEmailStatus": "failed",
                        "recoveryEmailError": "smtp_not_configured",
                    },
                },
            )
            await _log_recovery_attempt(
                db_name,
                cart_id=str(claimed["_id"]),
                recipient=recipient,
                provider="none",
                attempt_number=int(claimed.get("recoveryEmailCount") or 0) + 1,
                status="failed",
                error="smtp_not_configured",
                coupon_code=coupon_code,
                settings=active_settings,
            )
            return {
                "sent": False,
                "skipped": False,
                "reason": "smtp_not_configured",
                "cartId": str(claimed["_id"]),
                "recipient": recipient,
                "provider": "none",
            }

        bp_doc = blueprint_doc if blueprint_doc is not None else await get_tenant_blueprint_async(
            db_name, tenant_id=tenant_id, tenant_slug=resolved_slug, settings=active_settings
        )
        base_url = resolve_storefront_base_url(
            bp_doc,
            tenant_slug=resolved_slug,
            explicit_url=storefront_url,
            settings=active_settings,
        )
        recovery_token = commerce_cart.create_cart_recovery_token(db_name, str(claimed["_id"]))
        recovery_url = f"{base_url}/?recover_cart={quote(recovery_token, safe='')}"
        attempt_number = int(claimed.get("recoveryEmailCount") or 0) + 1

        subject, html_body, text_body = build_recovery_email_content(
            claimed,
            business_name=business_name,
            recovery_url=recovery_url,
            customer_name=customer_name,
            blueprint_doc=bp_doc,
            coupon_code=coupon_code,
            custom_message=custom_message,
            attempt_number=attempt_number,
        )

        handoff: SMTPHandoffResult = await asyncio.to_thread(
            handoff_direct_message,
            smtp_cfg,
            recipients=[recipient],
            subject=subject,
            text=text_body,
            html=html_body,
        )

        if handoff.outcome == "accepted":
            update_fields: dict[str, Any] = {
                "lastRecoveryEmailAt": now,
                "recoveryEmailStatus": "sent",
                "recoveryEmailProvider": provider,
                "recoveryEmailRecipient": recipient,
                "recoveryEmailError": None,
                "recoveryClaimedAt": None,
            }
            if not claimed.get("recoveryEmailSentAt"):
                update_fields["recoveryEmailSentAt"] = now

            await collection.update_one(
                {"_id": claimed["_id"], "recoveryClaimId": claim_id},
                {
                    "$set": {**update_fields, "recoveryClaimId": None},
                    "$inc": {"recoveryEmailCount": 1},
                },
            )
            await _log_recovery_attempt(
                db_name,
                cart_id=str(claimed["_id"]),
                recipient=recipient,
                provider=provider,
                attempt_number=attempt_number,
                status="sent",
                message_id=handoff.provider_message_id,
                coupon_code=coupon_code,
                settings=active_settings,
            )
            return {
                "sent": True,
                "skipped": False,
                "cartId": str(claimed["_id"]),
                "recipient": recipient,
                "provider": provider,
                "attemptNumber": attempt_number,
                "recoveryUrl": recovery_url,
            }

        await collection.update_one(
            {"_id": claimed["_id"], "recoveryClaimId": claim_id},
            {
                "$set": {
                    "recoveryClaimedAt": None,
                    "recoveryClaimId": None,
                    "recoveryEmailStatus": "failed",
                    "recoveryEmailProvider": provider,
                    "recoveryEmailRecipient": recipient,
                    "recoveryEmailError": handoff.error_code or "smtp_delivery_failed",
                },
            },
        )
        await _log_recovery_attempt(
            db_name,
            cart_id=str(claimed["_id"]),
            recipient=recipient,
            provider=provider,
            attempt_number=attempt_number,
            status="failed",
            error=handoff.error_code or "smtp_delivery_failed",
            coupon_code=coupon_code,
            settings=active_settings,
        )
        return {
            "sent": False,
            "skipped": False,
            "reason": handoff.error_code or "smtp_delivery_failed",
            "cartId": str(claimed["_id"]),
            "recipient": recipient,
            "provider": provider,
        }
    except Exception:
        await collection.update_one(
            {"_id": claimed["_id"], "recoveryClaimId": claim_id},
            {"$set": {"recoveryClaimedAt": None, "recoveryClaimId": None}},
        )
        raise


async def run_abandoned_cart_recovery_sweep(
    db_name: str,
    *,
    tenant_id: str | None = None,
    tenant_slug: str | None = None,
    inactivity_minutes: int | None = None,
    limit: int = 25,
    storefront_url: str | None = None,
    coupon_code: str | None = None,
    sql_db: Session | None = None,
    settings: Settings | None = None,
) -> dict[str, Any]:
    """Detect abandoned carts for a tenant and send reminder emails when FEATURE_ABANDONED_CART is ON."""
    active_settings = settings or get_settings()
    bp_doc = await get_tenant_blueprint_async(
        db_name, tenant_id=tenant_id, tenant_slug=tenant_slug, settings=active_settings
    )
    if not await is_abandoned_cart_enabled_for_tenant(
        db_name,
        tenant_id=tenant_id,
        tenant_slug=tenant_slug,
        blueprint_doc=bp_doc,
        settings=active_settings,
    ):
        return {
            "enabled": False,
            "skipped": True,
            "reason": "FEATURE_DISABLED",
            "marked": 0,
            "sent": 0,
            "failed": 0,
            "results": [],
        }

    cutoff_minutes = inactivity_minutes or int(getattr(active_settings, "abandoned_cart_inactivity_minutes", 60))
    carts, total = await commerce_cart.list_abandoned_carts(
        db_name,
        inactivity_minutes=cutoff_minutes,
        page=1,
        per_page=limit,
    )

    sent = 0
    failed = 0
    skipped = 0
    results: list[dict[str, Any]] = []
    # Preload SMTP resolution once per tenant sweep instead of re-querying per cart (N+1).
    smtp_resolution = (
        await resolve_smtp_for_abandoned_cart(
            db_name, tenant_id=tenant_id, sql_db=sql_db, settings=active_settings
        )
        if carts
        else None
    )
    for cart in carts:
        res = await send_recovery_email_for_cart(
            db_name,
            cart["id"],
            tenant_id=tenant_id,
            tenant_slug=tenant_slug,
            storefront_url=storefront_url,
            coupon_code=coupon_code,
            respect_limits=True,
            sql_db=sql_db,
            settings=active_settings,
            blueprint_doc=bp_doc,
            smtp_resolution=smtp_resolution,
        )
        results.append(res)
        if res.get("sent"):
            sent += 1
        elif res.get("skipped"):
            skipped += 1
        else:
            failed += 1

    return {
        "enabled": True,
        "skipped": False,
        "totalAbandoned": total,
        "processed": len(carts),
        "sent": sent,
        "skippedCount": skipped,
        "failed": failed,
        "results": results,
    }


async def get_abandoned_cart_overview(
    db_name: str,
    *,
    tenant_id: str | None = None,
    tenant_slug: str | None = None,
    limit_logs: int = 20,
    settings: Settings | None = None,
) -> dict[str, Any]:
    """Return feature activation state, active SMTP source, and recent recovery email logs."""
    active_settings = settings or get_settings()
    enabled = await is_abandoned_cart_enabled_for_tenant(
        db_name, tenant_id=tenant_id, tenant_slug=tenant_slug, settings=active_settings
    )
    smtp_info = await resolve_smtp_for_abandoned_cart(
        db_name, tenant_id=tenant_id, settings=active_settings
    )
    smtp = smtp_info.get("smtp") or {}
    logs_cursor = (
        _motor_db(db_name, active_settings)[RECOVERY_LOG_COLLECTION]
        .find({})
        .sort("createdAt", -1)
        .limit(limit_logs)
    )
    raw_logs = await logs_cursor.to_list(length=limit_logs)
    logs = [
        {
            "id": str(doc.get("_id")),
            "cartId": str(doc.get("cartIdStr") or doc.get("cartId") or ""),
            "recipient": doc.get("recipient"),
            "provider": doc.get("provider"),
            "attemptNumber": doc.get("attemptNumber", 1),
            "status": doc.get("status"),
            "error": doc.get("error"),
            "couponCode": doc.get("couponCode"),
            "createdAt": doc.get("createdAt"),
        }
        for doc in raw_logs
    ]
    return {
        "featureEnabled": enabled,
        "smtpMode": smtp_info["provider"],
        "smtpConfigured": smtp_info["provider"] != "none",
        "smtpHost": smtp.get("host"),
        "fromEmail": smtp.get("fromEmail"),
        "fromName": smtp.get("fromName") or smtp_info["businessName"],
        "inactivityMinutes": int(getattr(active_settings, "abandoned_cart_inactivity_minutes", 60)),
        "maxReminders": int(getattr(active_settings, "abandoned_cart_max_reminders", 2)),
        "cooldownHours": int(getattr(active_settings, "abandoned_cart_reminder_cooldown_hours", 24)),
        "recentLogs": logs,
    }


class AbandonedCartPoller:
    """Background async poller that runs periodic abandoned-cart recovery sweeps."""

    def __init__(self, interval_seconds: int | None = None) -> None:
        self._interval_override = interval_seconds
        self._task: asyncio.Task[None] | None = None
        self._stopped = False

    @property
    def interval_seconds(self) -> int:
        if self._interval_override is not None:
            return self._interval_override
        return int(getattr(get_settings(), "abandoned_cart_sweep_interval_seconds", 900))

    def start(self) -> asyncio.Task[None] | None:
        settings = get_settings()
        if not getattr(settings, "abandoned_cart_sweep_enabled", True):
            return None
        self._stopped = False
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return None
        if self._task is None or self._task.done():
            self._task = loop.create_task(self._poll_loop())
        return self._task

    async def stop(self) -> None:
        self._stopped = True
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass

    async def _poll_loop(self) -> None:
        from app.db.redis import acquire_worker_lock, release_worker_lock

        # Yield briefly on startup so FastAPI server finishes booting before the first sweep.
        try:
            await asyncio.sleep(min(30, self.interval_seconds))
        except asyncio.CancelledError:
            return
        while not self._stopped:
            settings = get_settings()
            lock_key = "kalp:lock:abandoned_cart_poller"
            token = await asyncio.to_thread(
                acquire_worker_lock,
                settings.ops_redis_url,
                lock_key,
                ttl_seconds=max(60, int(self.interval_seconds // 2)),
            )
            if token is not None:
                try:
                    await self.sweep_all_tenants()
                except Exception as exc:
                    logger.warning("Scheduled abandoned cart sweep failed: %s", exc)
                finally:
                    await asyncio.to_thread(release_worker_lock, settings.ops_redis_url, lock_key, token)
            else:
                logger.debug("Skipping abandoned cart sweep; another worker holds %s", lock_key)
            try:
                await asyncio.sleep(self.interval_seconds)
            except asyncio.CancelledError:
                break

    @staticmethod
    def _load_commerce_tenants(database_url: str) -> list[tuple[str, str, str]]:
        session_factory = get_session_factory(database_url)
        with session_factory() as sql_db:
            rows = sql_db.execute(
                select(
                    TenantModel.id,
                    TenantModel.slug,
                    TenantModel.mongo_db_name,
                    TenantModel.vertical_packs,
                ).where(TenantModel.mongo_db_name.is_not(None))
            ).all()
            suspended_ids = set(
                sql_db.scalars(
                    select(BusinessLifecycleModel.tenant_id).where(BusinessLifecycleModel.status != "active")
                ).all()
            )
            tenants: list[tuple[str, str, str]] = []
            for tid, slug, db_name, vertical_packs in rows:
                if tid in suspended_ids or not db_name:
                    continue
                verticals = {v.strip().lower() for v in str(vertical_packs or "").split(",") if v.strip()}
                if "commerce" in verticals:
                    tenants.append((tid, slug, db_name))
            return tenants

    async def sweep_all_tenants(self) -> dict[str, Any]:
        settings = get_settings()
        try:
            tenants = await asyncio.to_thread(self._load_commerce_tenants, settings.database_url)
        except Exception as exc:
            logger.debug("Unable to enumerate tenants for abandoned cart sweep: %s", exc)
            return {"tenants": 0, "sent": 0, "skippedTenants": 0}

        total_sent = 0
        skipped_tenants = 0
        processed_tenants = 0
        for tenant_id, tenant_slug, db_name in tenants:
            try:
                outcome = await run_abandoned_cart_recovery_sweep(
                    db_name,
                    tenant_id=tenant_id,
                    tenant_slug=tenant_slug,
                    settings=settings,
                )
                if outcome.get("skipped"):
                    skipped_tenants += 1
                else:
                    processed_tenants += 1
                    total_sent += int(outcome.get("sent") or 0)
            except Exception as exc:
                logger.debug("Abandoned cart sweep failed for tenant=%s: %s", tenant_slug, exc)

        return {
            "tenants": processed_tenants,
            "skippedTenants": skipped_tenants,
            "sent": total_sent,
        }


abandoned_cart_poller = AbandonedCartPoller()
