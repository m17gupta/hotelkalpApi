from __future__ import annotations

import asyncio
import logging
import smtplib
import ssl
import threading
from datetime import UTC, datetime
from email.message import EmailMessage
from email.utils import formataddr
from typing import Any, Optional

from bson import ObjectId
from pymongo import MongoClient

from app.core.config import Settings, get_settings

logger = logging.getLogger("commerce.order.emails")


def _to_object_id(val: Any) -> Any:
    if isinstance(val, ObjectId):
        return val
    try:
        return ObjectId(str(val))
    except Exception:
        return val


def _order_filter(order_id: Any) -> dict[str, Any]:
    oid = _to_object_id(order_id)
    return {
        "$or": [
            {"_id": oid},
            {"_id": str(order_id)},
            {"id": str(order_id)},
            {"orderNumber": str(order_id)},
            {"order_number": str(order_id)},
        ]
    }


def _format_money(amount: float | int | None, currency: str = "USD") -> str:
    if amount is None:
        amount = 0.0
    val = float(amount)
    curr_upper = (currency or "USD").upper()
    symbols = {
        "USD": "$",
        "INR": "₹",
        "EUR": "€",
        "GBP": "£",
        "CAD": "CA$",
        "AUD": "AU$",
    }
    sym = symbols.get(curr_upper)
    if sym:
        return f"{sym}{val:,.2f}"
    return f"{curr_upper} {val:,.2f}"


def _get_tenant_admin_email(mongo_db, bp: dict, settings: Settings) -> str:
    # 1. Blueprint communications & contact
    contact = bp.get("business", {}).get("contact") or {}
    comms = contact.get("communications") or {}
    email = (
        comms.get("primaryEmail")
        or comms.get("supportEmail")
        or contact.get("email")
        or bp.get("business", {}).get("email")
        or (bp.get("metadata") or {}).get("admin_email")
    )
    if email and "@" in str(email):
        return str(email).strip().lower()

    # 2. Check Postgres TenantModel or UserModel if available
    try:
        from app.db.session import get_session_factory
        from app.db.models import TenantModel, UserModel

        factory = get_session_factory(settings.database_url)
        with factory() as session:
            tenant = session.query(TenantModel).filter(
                (TenantModel.mongo_db_name == mongo_db.name) | (TenantModel.slug == mongo_db.name.replace("kp_", ""))
            ).first()
            if tenant:
                if tenant.admin_email and "@" in tenant.admin_email:
                    return tenant.admin_email.strip().lower()
                admin_user = session.query(UserModel).filter(
                    UserModel.tenant_id == tenant.id,
                    UserModel.role == "tenant_admin"
                ).first()
                if admin_user and admin_user.email and "@" in admin_user.email:
                    return admin_user.email.strip().lower()
    except Exception as exc:
        logger.debug("Could not resolve tenant admin email from Postgres: %s", exc)

    # 3. Fallback to default platform email or known admin
    return settings.smtp_from_email or "zero@kalptree.xyz"


def resolve_smtp_and_brand_sync(mongo_db, settings: Settings) -> dict[str, Any]:
    # Query business_blueprints_v2 ONLY
    bp = None
    try:
        bp = mongo_db["business_blueprints_v2"].find_one({"document_key": "blueprint"})
        if not bp:
            bp = mongo_db["business_blueprints_v2"].find_one({})
    except Exception as exc:
        logger.warning("Failed to read business_blueprints_v2: %s", exc)

    bp = bp or {}
    business_info = bp.get("business") or {}
    business_name = (
        business_info.get("name")
        or bp.get("name")
        or settings.smtp_from_name
        or "Kalp Store"
    )

    brand = business_info.get("brand") or {}
    logo_url = (
        brand.get("logoUrl")
        or brand.get("logoRef")
        or (bp.get("brandAssets") or {}).get("logoUrl")
        or (brand.get("businessDna") or {}).get("logoUrl")
    )
    if not logo_url and brand.get("logos") and isinstance(brand["logos"], list) and len(brand["logos"]) > 0:
        logo_url = brand["logos"][0].get("url")

    primary_color = (brand.get("colors") or {}).get("primary") or "#D9547A"
    tenant_admin_email = _get_tenant_admin_email(mongo_db, bp, settings)

    # Check blueprint SMTP
    integrations = bp.get("integrations") or {}
    email_cfg = integrations.get("email") if isinstance(integrations, dict) else {}
    blueprint_smtp = bp.get("smtpDetails") or bp.get("smtp") or email_cfg

    smtp_host = None
    smtp_port = None
    smtp_username = None
    smtp_password = None
    from_email = None
    from_name = business_name
    encryption = "SSL"

    if isinstance(blueprint_smtp, dict) and blueprint_smtp.get("host") and blueprint_smtp.get("port"):
        smtp_host = str(blueprint_smtp.get("host")).strip()
        try:
            smtp_port = int(blueprint_smtp.get("port"))
        except (ValueError, TypeError):
            smtp_port = 465
        smtp_username = str(blueprint_smtp.get("username") or "").strip()
        smtp_password = str(blueprint_smtp.get("password") or "").strip()
        from_email = str(blueprint_smtp.get("fromEmail") or blueprint_smtp.get("from_email") or smtp_username).strip()
        if blueprint_smtp.get("fromName") or blueprint_smtp.get("from_name"):
            from_name = str(blueprint_smtp.get("fromName") or blueprint_smtp.get("from_name")).strip()
        encryption = str(blueprint_smtp.get("encryption") or ("SSL" if smtp_port == 465 else "TLS")).upper()

    # Fallback to .env platform settings if blueprint SMTP is missing or incomplete
    if not smtp_host or not smtp_password or not from_email:
        smtp_host = settings.smtp_host or "smtp.hostinger.com"
        smtp_port = int(settings.smtp_port or 465)
        smtp_username = settings.smtp_username or "zero@kalptree.xyz"
        smtp_password = settings.smtp_password or "@ETFt74j"
        from_email = settings.smtp_from_email or "zero@kalptree.xyz"
        from_name = business_name or settings.smtp_from_name or "KalpTree"
        encryption = (settings.smtp_encryption or ("SSL" if smtp_port == 465 else "TLS")).upper()

    return {
        "business_name": business_name,
        "logo_url": logo_url or "",
        "primary_color": primary_color,
        "tenant_admin_email": tenant_admin_email,
        "smtp": {
            "host": smtp_host,
            "port": smtp_port,
            "username": smtp_username,
            "password": smtp_password,
            "from_email": from_email,
            "from_name": from_name,
            "encryption": encryption,
        },
    }


def build_order_email_content(
    order: dict[str, Any],
    event_type: str,
    brand_info: dict[str, Any],
    extra_context: Optional[dict[str, Any]] = None,
) -> tuple[str, str, str]:
    """
    Returns (subject, html_body, text_body).
    """
    extra = extra_context or {}
    business_name = brand_info.get("business_name") or "Store"
    logo_url = brand_info.get("logo_url") or ""
    primary_color = brand_info.get("primary_color") or "#D9547A"

    order_num = order.get("orderNumber") or order.get("order_number") or str(order.get("_id"))
    currency = str(order.get("currency") or "USD")

    # Extract pricing
    pricing = order.get("pricing") or {}
    subtotal_val = (
        order.get("subtotal")
        or (float(order.get("subtotal_minor") or 0) / 100.0)
        or float(pricing.get("subtotal") or 0.0)
    )
    shipping_val = (
        float(order.get("shipping_minor") or 0) / 100.0
        if "shipping_minor" in order
        else float(pricing.get("shipping") or 0.0)
    )
    discount_val = (
        float(order.get("discount_minor") or 0) / 100.0
        if "discount_minor" in order
        else float(pricing.get("discount") or 0.0)
    )
    tax_val = (
        float(order.get("tax_minor") or 0) / 100.0
        if "tax_minor" in order
        else float(pricing.get("tax") or 0.0)
    )
    total_val = (
        order.get("total")
        or order.get("totalAmount")
        or (float(order.get("total_minor") or 0) / 100.0)
        or float(pricing.get("total") or 0.0)
    )

    # Shipping Address
    addr = order.get("shippingAddress") or order.get("shipping_address") or {}
    first_name = addr.get("firstName") or addr.get("first_name") or ""
    last_name = addr.get("lastName") or addr.get("last_name") or ""
    customer_name = f"{first_name} {last_name}".strip() or order.get("customer_name") or "Valued Customer"
    addr_line1 = addr.get("address1") or addr.get("line1") or addr.get("street") or ""
    addr_line2 = addr.get("address2") or addr.get("line2") or ""
    city = addr.get("city") or ""
    state = addr.get("state") or addr.get("province") or ""
    postal = addr.get("postalCode") or addr.get("zip") or addr.get("zipCode") or ""
    country = addr.get("countryCode") or addr.get("country") or ""
    phone = addr.get("phone") or ""

    addr_parts = [p for p in [addr_line1, addr_line2, f"{city}, {state} {postal}".strip(", "), country] if p]
    formatted_address = "<br>".join(addr_parts) if addr_parts else "Standard Shipping Address"

    # Payment Method label
    raw_pm = str(order.get("paymentMethod") or (order.get("payment") or {}).get("method") or "COD").lower()
    if raw_pm in {"cod", "cash_on_delivery"}:
        payment_method_label = "Cash on Delivery (COD)"
    elif "razorpay" in raw_pm:
        payment_method_label = "Online Payment (Razorpay)"
    elif "stripe" in raw_pm:
        payment_method_label = "Online Payment (Stripe)"
    elif "paypal" in raw_pm:
        payment_method_label = "PayPal"
    else:
        payment_method_label = raw_pm.upper()

    # Event configuration
    badge_bg = "#10b981"
    badge_text = "CONFIRMED"
    hero_title = "Thank You for Your Order!"
    hero_sub = "We have received your order and are preparing it with care."
    subject = f"Order Confirmed: #{order_num} - {business_name}"

    if event_type == "order_shipped":
        badge_bg = "#3b82f6"
        badge_text = "SHIPPED"
        hero_title = "Your Order is on the Way!"
        hero_sub = "Great news! Your package has been handed over to the courier."
        subject = f"Your Order #{order_num} Has Shipped - {business_name}"
    elif event_type == "order_delivered":
        badge_bg = "#059669"
        badge_text = "DELIVERED"
        hero_title = "Your Order Has Been Delivered!"
        hero_sub = "Your package has arrived. We hope you love your purchase!"
        subject = f"Delivered: Order #{order_num} - {business_name}"
    elif event_type == "order_cancelled":
        badge_bg = "#ef4444"
        badge_text = "CANCELLED"
        hero_title = "Order Cancellation Notice"
        reason = extra.get("reason") or "Order was cancelled upon request."
        hero_sub = f"Your order #{order_num} has been cancelled. Reason: {reason}"
        subject = f"Order #{order_num} Cancelled - {business_name}"
    elif event_type == "order_refunded":
        badge_bg = "#8b5cf6"
        badge_text = "REFUNDED"
        hero_title = "Refund Processed"
        refund_amount = extra.get("amount_minor")
        ref_text = f" of {_format_money(float(refund_amount) / 100.0, currency)}" if refund_amount else ""
        hero_sub = f"A refund{ref_text} has been successfully processed for order #{order_num}."
        subject = f"Refund Confirmation for Order #{order_num} - {business_name}"

    # Items table rows
    items = order.get("items") or []
    item_rows_html = []
    item_text_list = []

    for item in items:
        name = item.get("name") or "Product"
        qty = int(item.get("quantity") or 1)
        item_price_minor = item.get("unitPriceMinor") or item.get("unit_price_minor")
        if item_price_minor is not None:
            unit_price = float(item_price_minor) / 100.0
        else:
            unit_price = float(item.get("price") or 0.0)
        line_total = unit_price * qty
        img = item.get("image") or ""
        variant_desc = item.get("variantTitle") or ""
        if not variant_desc and item.get("selectedOptions"):
            opts = item["selectedOptions"]
            if isinstance(opts, dict):
                variant_desc = ", ".join(f"{k}: {v}" for k, v in opts.items())

        img_html = f'<img src="{img}" alt="{name}" style="width: 54px; height: 54px; object-fit: cover; border-radius: 8px; border: 1px solid #e2e8f0; margin-right: 14px; vertical-align: middle;">' if img else ''
        variant_html = f'<div style="font-size: 12px; color: #64748b; margin-top: 2px;">{variant_desc}</div>' if variant_desc else ''

        item_rows_html.append(f"""
        <tr style="border-bottom: 1px solid #f1f5f9;">
            <td style="padding: 14px 0; vertical-align: middle;">
                <div style="display: flex; align-items: center;">
                    {img_html}
                    <div>
                        <div style="font-weight: 600; color: #1e293b; font-size: 14px;">{name}</div>
                        {variant_html}
                        <div style="font-size: 12px; color: #94a3b8; margin-top: 2px;">Qty: {qty} &times; {_format_money(unit_price, currency)}</div>
                    </div>
                </div>
            </td>
            <td style="padding: 14px 0; text-align: right; vertical-align: middle; font-weight: 600; color: #0f172a; font-size: 14px;">
                {_format_money(line_total, currency)}
            </td>
        </tr>
        """)
        item_text_list.append(f"- {name} (Qty: {qty}) - {_format_money(line_total, currency)}")

    items_html = "\n".join(item_rows_html)

    # Tracking section if available
    tracking_number = extra.get("tracking_number") or order.get("tracking_number")
    carrier = extra.get("carrier") or order.get("carrier")
    tracking_html = ""
    if tracking_number:
        tracking_html = f"""
        <div style="margin: 20px 0; padding: 16px; background-color: #f0fdf4; border: 1px solid #bbf7d0; border-radius: 10px;">
            <div style="font-size: 13px; font-weight: 600; color: #166534; text-transform: uppercase; letter-spacing: 0.5px;">Tracking Information</div>
            <div style="font-size: 15px; color: #15803d; margin-top: 4px;">
                Carrier: <strong>{carrier or 'Courier'}</strong> &bull; Tracking #: <strong>{tracking_number}</strong>
            </div>
        </div>
        """

    logo_header_html = (
        f'<img src="{logo_url}" alt="{business_name}" style="max-height: 48px; max-width: 180px; object-fit: contain; margin-bottom: 8px;">'
        if logo_url
        else f'<span style="font-size: 24px; font-weight: 700; color: {primary_color}; letter-spacing: -0.5px;">{business_name}</span>'
    )

    html = f"""<!DOCTYPE html>
<html>
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>{subject}</title>
  <style>
    body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; background-color: #f8fafc; margin: 0; padding: 24px 12px; color: #334155; }}
    .card {{ max-width: 600px; margin: 0 auto; background: #ffffff; border-radius: 16px; overflow: hidden; border: 1px solid #e2e8f0; box-shadow: 0 4px 12px rgba(0,0,0,0.04); }}
    .header {{ padding: 28px 32px 20px; text-align: center; border-bottom: 1px solid #f1f5f9; }}
    .hero {{ padding: 28px 32px; text-align: center; background: #fafaf9; border-bottom: 1px solid #f1f5f9; }}
    .badge {{ display: inline-block; padding: 4px 14px; font-size: 11px; font-weight: 700; letter-spacing: 1px; color: #ffffff; border-radius: 9999px; background-color: {badge_bg}; margin-bottom: 14px; }}
    .hero-title {{ font-size: 22px; font-weight: 700; color: #0f172a; margin: 0 0 8px; }}
    .hero-sub {{ font-size: 14px; color: #64748b; line-height: 1.5; margin: 0; }}
    .content {{ padding: 28px 32px; }}
    .meta-box {{ display: flex; justify-content: space-between; background: #f8fafc; border-radius: 10px; padding: 14px 18px; margin-bottom: 24px; font-size: 13px; }}
    .table-wrap {{ width: 100%; border-collapse: collapse; margin-bottom: 24px; }}
    .summary-table {{ width: 100%; border-collapse: collapse; font-size: 14px; }}
    .summary-table td {{ padding: 6px 0; }}
    .total-row td {{ padding-top: 14px; border-top: 2px solid #e2e8f0; font-size: 16px; font-weight: 700; color: #0f172a; }}
    .info-grid {{ display: flex; gap: 20px; margin-top: 28px; padding-top: 24px; border-top: 1px solid #f1f5f9; }}
    .info-col {{ flex: 1; }}
    .info-title {{ font-size: 12px; font-weight: 700; text-transform: uppercase; letter-spacing: 0.5px; color: #94a3b8; margin-bottom: 8px; }}
    .info-body {{ font-size: 13px; line-height: 1.6; color: #334155; }}
    .footer {{ padding: 24px 32px; background: #f8fafc; border-top: 1px solid #f1f5f9; text-align: center; font-size: 12px; color: #94a3b8; }}
  </style>
</head>
<body>
  <div class="card">
    <div class="header">
      {logo_header_html}
    </div>
    <div class="hero">
      <div class="badge">{badge_text}</div>
      <h1 class="hero-title">{hero_title}</h1>
      <p class="hero-sub">{hero_sub}</p>
    </div>
    <div class="content">
      <div class="meta-box">
        <div><strong>Order ID:</strong> #{order_num}</div>
        <div><strong>Date:</strong> {datetime.now(UTC).strftime('%b %d, %Y')}</div>
      </div>

      {tracking_html}

      <div style="font-weight: 700; font-size: 15px; color: #0f172a; margin-bottom: 12px;">Order Summary</div>
      <table class="table-wrap">
        <tbody>
          {items_html}
        </tbody>
      </table>

      <table class="summary-table">
        <tbody>
          <tr>
            <td style="color: #64748b;">Subtotal</td>
            <td style="text-align: right; color: #334155;">{_format_money(subtotal_val, currency)}</td>
          </tr>
          <tr>
            <td style="color: #64748b;">Shipping</td>
            <td style="text-align: right; color: #334155;">{"Free" if shipping_val == 0 else _format_money(shipping_val, currency)}</td>
          </tr>
          {f'<tr><td style="color: #10b981;">Discount</td><td style="text-align: right; color: #10b981;">-{_format_money(discount_val, currency)}</td></tr>' if discount_val > 0 else ''}
          {f'<tr><td style="color: #64748b;">Tax</td><td style="text-align: right; color: #334155;">{_format_money(tax_val, currency)}</td></tr>' if tax_val > 0 else ''}
          <tr class="total-row">
            <td>Grand Total</td>
            <td style="text-align: right; color: {primary_color};">{_format_money(total_val, currency)}</td>
          </tr>
        </tbody>
      </table>

      <div class="info-grid">
        <div class="info-col">
          <div class="info-title">Shipping Address</div>
          <div class="info-body">
            <strong>{customer_name}</strong><br>
            {formatted_address}<br>
            {f'Phone: {phone}' if phone else ''}
          </div>
        </div>
        <div class="info-col">
          <div class="info-title">Payment Method</div>
          <div class="info-body">
            <strong>{payment_method_label}</strong><br>
            Status: {order.get('paymentStatus', 'pending').capitalize()}
          </div>
        </div>
      </div>
    </div>
    <div class="footer">
      Thank you for shopping with <strong>{business_name}</strong>.<br>
      If you have any questions or need assistance, simply reply to this email.<br><br>
      &copy; {datetime.now(UTC).year} {business_name}. All rights reserved.
    </div>
  </div>
</body>
</html>"""

    text = f"""
{business_name} - {subject}
--------------------------------------------------
{hero_title}
{hero_sub}

Order Number: #{order_num}
Date: {datetime.now(UTC).strftime('%b %d, %Y')}

Items:
""" + "\n".join(item_text_list) + f"""

Subtotal: {_format_money(subtotal_val, currency)}
Shipping: {"Free" if shipping_val == 0 else _format_money(shipping_val, currency)}
Total: {_format_money(total_val, currency)}

Shipping To:
{customer_name}
{addr_line1} {addr_line2}
{city}, {state} {postal} {country}

Payment Method: {payment_method_label}

Thank you for shopping with {business_name}!
"""

    return subject, html, text


def send_order_email_sync(
    db_name: str,
    order_or_id: Any,
    event_type: str,
    extra_context: Optional[dict[str, Any]] = None,
) -> bool:
    """
    Synchronous worker execution function that performs the actual SMTP transmission.
    Should be called inside a background thread/task.
    """
    settings = get_settings()
    client = MongoClient(settings.mongo_url, directConnection=True)
    try:
        mongo_db = client[db_name]

        # 1. Fetch order document
        if isinstance(order_or_id, dict) and order_or_id.get("_id") and order_or_id.get("items"):
            order = order_or_id
        else:
            order = mongo_db["commerce_orders"].find_one(_order_filter(order_or_id))

        if not order:
            logger.warning("send_order_email_sync: Order not found in db=%s id=%s", db_name, order_or_id)
            return False

        order_id = str(order["_id"])
        order_num = order.get("orderNumber") or order.get("order_number") or order_id

        # 2. Resolve Customer Recipient
        customer_email = (
            order.get("email")
            or (order.get("shippingAddress") or {}).get("email")
            or (order.get("customer") or {}).get("email")
            or (order.get("billingAddress") or {}).get("email")
        )
        if not customer_email or "@" not in str(customer_email):
            logger.warning("send_order_email_sync: No valid customer email for order=%s", order_num)
            return False

        customer_email = str(customer_email).strip().lower()

        # 3. Deduplication check (only 1 confirmation email per order)
        sent_events = order.get("email_notifications_sent") or []
        if event_type in sent_events and event_type in {"order_confirmed", "order_delivered", "order_cancelled"}:
            logger.info("send_order_email_sync: Notification '%s' already sent for order=%s", event_type, order_num)
            return True

        # 4. Resolve Brand & SMTP details
        brand_info = resolve_smtp_and_brand_sync(mongo_db, settings)
        smtp = brand_info["smtp"]
        business_name = brand_info["business_name"]
        tenant_admin_email = brand_info["tenant_admin_email"]

        # 5. Build Content
        subject, html, text = build_order_email_content(order, event_type, brand_info, extra_context)

        # 6. Compose Message
        msg = EmailMessage()
        msg["Subject"] = subject
        msg["From"] = formataddr((smtp["from_name"], smtp["from_email"]))
        msg["To"] = customer_email
        if tenant_admin_email and tenant_admin_email != customer_email:
            msg["Bcc"] = tenant_admin_email

        msg.set_content(text)
        msg.add_alternative(html, subtype="html")

        # 7. Deliver via SMTP
        host = smtp["host"]
        port = smtp["port"]
        username = smtp["username"]
        password = smtp["password"]
        encryption = smtp["encryption"]

        context = ssl.create_default_context()
        if encryption == "SSL" or port == 465:
            server = smtplib.SMTP_SSL(host, port, timeout=15, context=context)
        else:
            server = smtplib.SMTP(host, port, timeout=15)
            server.ehlo()
            server.starttls(context=context)
            server.ehlo()

        try:
            if username and password:
                server.login(username, password)
            server.send_message(msg)
            logger.info(
                "Order email delivered event=%s order=%s to=%s bcc=%s via %s",
                event_type, order_num, customer_email, tenant_admin_email, host
            )
        finally:
            try:
                server.quit()
            except Exception:
                pass

        # 8. Record sent state in MongoDB
        try:
            mongo_db["commerce_orders"].update_one(
                {"_id": order["_id"]},
                {
                    "$addToSet": {"email_notifications_sent": event_type},
                    "$set": {"last_email_sent_at": datetime.now(UTC)},
                }
            )
            mongo_db["commerce_order_email_logs"].insert_one({
                "order_id": order_id,
                "order_number": order_num,
                "event_type": event_type,
                "to": customer_email,
                "bcc": tenant_admin_email,
                "subject": subject,
                "sent_at": datetime.now(UTC),
                "status": "delivered",
            })
        except Exception as db_exc:
            logger.debug("Failed to record email sent status in db: %s", db_exc)

        return True

    except Exception as exc:
        logger.error("Failed to send order email event=%s order=%s: %s", event_type, order_or_id, exc, exc_info=True)
        return False
    finally:
        client.close()


def trigger_order_email(
    db_name: str,
    order_or_id: Any,
    event_type: str,
    extra_context: Optional[dict[str, Any]] = None,
) -> None:
    """
    Non-blocking, asynchronous background entrypoint.
    Runs the email delivery in a background daemon thread so it never delays API responses.
    """
    def _run():
        send_order_email_sync(db_name, order_or_id, event_type, extra_context)

    thread = threading.Thread(target=_run, daemon=True, name=f"OrderEmail-{event_type}")
    thread.start()
