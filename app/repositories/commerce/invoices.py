import asyncio
import logging
from typing import Any
from datetime import datetime
import re
from sqlalchemy.orm import Session
from fastapi import HTTPException

logger = logging.getLogger(__name__)


def _json_safe(value: Any) -> Any:
    from bson import ObjectId
    from datetime import date, datetime

    if isinstance(value, ObjectId):
        return str(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_json_safe(item) for item in value]
    return value


async def list_invoices(
    db: Session, *, tenant_slug: str, db_name: str, order_id: str | None = None,
    search: str | None = None, status: str | None = None,
    page: int = 1, per_page: int = 50,
) -> tuple[list[dict[str, Any]], int]:
    from app.db.mongo import get_runtime_motor_database
    from app.core.config import get_settings
    mongo_db = get_runtime_motor_database(get_settings(), database_name=db_name)
    filters: dict[str, Any] = {}
    if order_id:
        filters["order_id"] = order_id
    if status and status != "all":
        filters["status"] = status
    if search and search.strip():
        pattern = re.escape(search.strip())
        filters["$or"] = [
            {"invoice_number": {"$regex": pattern, "$options": "i"}},
            {"order_id": {"$regex": pattern, "$options": "i"}},
            {"order_number": {"$regex": pattern, "$options": "i"}},
            {"customer_id": {"$regex": pattern, "$options": "i"}},
            {"customer_name": {"$regex": pattern, "$options": "i"}},
            {"customer_email": {"$regex": pattern, "$options": "i"}},
        ]
    cursor = (
        mongo_db["commerce_invoices"]
        .find(filters)
        .sort("createdAt", -1)
        .skip((page - 1) * per_page)
        .limit(per_page)
    )
    total, items = await asyncio.gather(
        mongo_db["commerce_invoices"].count_documents(filters),
        cursor.to_list(length=per_page),
    )
    public_items = []
    for item in items:
        public = _json_safe(item)
        public["id"] = str(public.pop("_id"))
        public_items.append(public)
    return public_items, total


async def get_invoice(db_name: str, invoice_id_or_number: str, *, create_missing: bool = True) -> dict[str, Any] | None:
    from app.db.mongo import get_runtime_motor_database
    from app.core.config import get_settings
    from bson import ObjectId

    mongo_db = get_runtime_motor_database(get_settings(), database_name=db_name)
    query: dict[str, Any] = {"$or": [
        {"invoice_number": invoice_id_or_number},
        {"order_id": invoice_id_or_number},
        {"order_number": invoice_id_or_number},
    ]}
    try:
        query["$or"].append({"_id": ObjectId(invoice_id_or_number)})
    except Exception:
        pass
    inv = await mongo_db["commerce_invoices"].find_one(query)
    if not inv and not create_missing:
        return None
    if not inv:
        order_query: dict[str, Any] = {"$or": [
            {"orderNumber": invoice_id_or_number},
            {"order_number": invoice_id_or_number},
        ]}
        try:
            order_query["$or"].append({"_id": ObjectId(invoice_id_or_number)})
        except Exception:
            pass
        order = await mongo_db["commerce_orders"].find_one(order_query)
        if order:
            from app.repositories.commerce.orders import issue_order_invoice
            return await issue_order_invoice(None, tenant_slug="", db_name=db_name, actor_user_id="system", order_id=str(order["_id"]))
        return None
    public = _json_safe(inv)
    public["id"] = str(public.pop("_id"))
    return public


async def create_invoice(
    db_name: str, *, data: dict[str, Any]
) -> dict[str, Any]:
    from app.db.mongo import get_runtime_motor_database
    from app.core.config import get_settings
    mongo_db = get_runtime_motor_database(get_settings(), database_name=db_name)
    result = await mongo_db["commerce_invoices"].insert_one(data)
    data["id"] = str(result.inserted_id)
    return data


async def send_invoice_email(db_name: str, invoice_id: str, recipient_email: str | None = None) -> dict[str, Any]:
    invoice = await get_invoice(db_name, invoice_id, create_missing=False)
    if not invoice:
        raise HTTPException(status_code=404, detail="Invoice not found")

    target_email = recipient_email or invoice.get("customer_email") or (invoice.get("shipping_address") or {}).get("email")
    if not target_email:
        raise HTTPException(status_code=400, detail="Recipient email address is missing.")

    from app.core.config import get_settings
    from app.db.mongo import get_runtime_mongo_database
    from worker.notification_service.common.connection_resolver import extract_tenant_smtp_and_name_sync
    import smtplib
    from email.mime.text import MIMEText
    from email.mime.multipart import MIMEMultipart

    settings = get_settings()

    def _load_smtp_and_name():
        mongo_db = get_runtime_mongo_database(settings, database_name=db_name)
        return extract_tenant_smtp_and_name_sync(mongo_db)

    tenant_smtp, business_name = await asyncio.to_thread(_load_smtp_and_name)

    if tenant_smtp and tenant_smtp.get("host"):
        host = tenant_smtp["host"]
        port = int(tenant_smtp.get("port") or 465)
        username = tenant_smtp.get("username")
        password = tenant_smtp.get("password")
        from_email = tenant_smtp.get("fromEmail") or username
        from_name = tenant_smtp.get("fromName") or business_name
        use_ssl = tenant_smtp.get("encryption") == "SSL" or port == 465
    else:
        raise HTTPException(409, 'Configure this business email connection before sending invoice emails.')
    if not host or not from_email or not username or not password:
        raise HTTPException(409, 'Complete this business email connection before sending invoice emails.')
    if not re.fullmatch(r"[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+", target_email):
        raise HTTPException(422, 'Enter a valid recipient email address.')
    from html import escape
    def safe(value): return escape(str(value or ''))

    items_html = "".join([
        f"<tr><td style='padding:8px;border-bottom:1px solid #eee;'>{safe(it.get('name'))} {(' - ' + safe(it.get('variantTitle'))) if it.get('variantTitle') else ''}</td>"
        f"<td style='padding:8px;border-bottom:1px solid #eee;text-align:center;'>{safe(it.get('quantity'))}</td>"
        f"<td style='padding:8px;border-bottom:1px solid #eee;text-align:right;'>{safe(invoice.get('currency', 'INR'))} {float(it.get('price', 0)):.2f}</td>"
        f"<td style='padding:8px;border-bottom:1px solid #eee;text-align:right;'>{safe(invoice.get('currency', 'INR'))} {float(it.get('total', 0)):.2f}</td></tr>"
        for it in (invoice.get("items") or [])
    ])

    html_body = f"""
    <div style="font-family:Arial,sans-serif;max-width:600px;margin:0 auto;padding:24px;border:1px solid #e2e8f0;border-radius:12px;">
      <h1 style="font-size:20px;margin:0 0 16px;">{safe(business_name)}</h1>
      <h2 style="color:#063a1d;margin-top:0;">Invoice {safe(invoice.get('invoice_number'))}</h2>
      <p style="color:#64748b;">Order: <strong>{safe(invoice.get('order_number') or invoice.get('order_id'))}</strong></p>
      <p>Dear {safe(invoice.get('customer_name', 'Customer'))},</p>
      <p>Thank you for your order. Please find your invoice summary below:</p>
      <table style="width:100%;border-collapse:collapse;margin:20px 0;">
        <thead>
          <tr style="background:#f8fafc;color:#475569;font-size:12px;text-transform:uppercase;">
            <th style="padding:8px;text-align:left;">Item</th>
            <th style="padding:8px;text-align:center;">Qty</th>
            <th style="padding:8px;text-align:right;">Price</th>
            <th style="padding:8px;text-align:right;">Total</th>
          </tr>
        </thead>
        <tbody>
          {items_html}
        </tbody>
        <tfoot>
          <tr><td colspan="3" style="padding:8px;text-align:right;font-weight:bold;">Subtotal:</td><td style="padding:8px;text-align:right;">{safe(invoice.get('currency', 'INR'))} {float(invoice.get('subtotal', 0)):.2f}</td></tr>
          <tr><td colspan="3" style="padding:8px;text-align:right;">Discount:</td><td style="padding:8px;text-align:right;">−{safe(invoice.get('currency', 'INR'))} {float(invoice.get('discount', 0)):.2f}</td></tr>
          <tr><td colspan="3" style="padding:8px;text-align:right;">Shipping:</td><td style="padding:8px;text-align:right;">{safe(invoice.get('currency', 'INR'))} {float(invoice.get('shipping', 0)):.2f}</td></tr>
          <tr><td colspan="3" style="padding:8px;text-align:right;font-weight:bold;">Tax:</td><td style="padding:8px;text-align:right;">{safe(invoice.get('currency', 'INR'))} {float(invoice.get('tax', 0)):.2f}</td></tr>
          <tr><td colspan="3" style="padding:8px;text-align:right;font-weight:bold;">Grand Total:</td><td style="padding:8px;text-align:right;font-weight:bold;color:#063a1d;">{safe(invoice.get('currency', 'INR'))} {float(invoice.get('total', 0)):.2f}</td></tr>
        </tfoot>
      </table>
      <p style="color:#64748b;font-size:12px;margin-top:30px;">Invoice summary. Payment status is recorded separately. Contact the business for queries.</p>
    </div>
    """

    def _send_smtp() -> None:
        if use_ssl:
            with smtplib.SMTP_SSL(host, port, timeout=10) as server:
                if username and password:
                    server.login(username, password)
                server.sendmail(from_email, [target_email], msg.as_string())
        else:
            with smtplib.SMTP(host, port, timeout=10) as server:
                server.starttls()
                if username and password:
                    server.login(username, password)
                server.sendmail(from_email, [target_email], msg.as_string())

    try:
        msg = MIMEMultipart("alternative")
        msg["Subject"] = re.sub(r"[\r\n]", " ", f"Invoice {invoice.get('invoice_number')} for Order {invoice.get('order_number')}")
        msg["From"] = re.sub(r"[\r\n]", " ", f"{from_name} <{from_email}>")
        msg["To"] = target_email
        msg.attach(MIMEText(html_body, "html"))

        await asyncio.to_thread(_send_smtp)
        return {"success": True, "message": f"Invoice email accepted by mail server for {target_email}."}
    except Exception:
        logger.exception("Invoice email dispatch failed for invoice=%s db=%s", invoice_id, db_name)
        return {"success": False, "message": "Email dispatch failed. Check the business email connection and try again.", "recipient": target_email}
