from app.core import database
from collections import Counter, defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
import asyncio
import pytz
import json
import hashlib
from collections import defaultdict
from sqlalchemy.orm import Session
from app.db.mongo_serialization import serialize_mongo
from app.repositories import commerce as commerce_repository
from app.repositories import platform as platform_repository
from app.services.errors import ConflictError, NotFoundError, ValidationError
from app.utils.payment.base import PaymentEventType
from fastapi import APIRouter, Depends, HTTPException, Body,status, Request, Cookie, Header
from bson import ObjectId


# Removed Beanie imports


COUPON_DISCOUNT_TYPES = {"fixed", "percent"}
ATTRIBUTE_ACTIVE_STATUSES = {"active", "archived"}
PAYMENT_RECORD_STATUSES = {"authorized", "captured", "failed"}
WAREHOUSE_ACTIVE_STATUSES = {"active", "inactive"}
STOCK_LEDGER_ENTRY_TYPES = {"adjustment", "reservation", "release", "fulfillment", "restock"}
FULFILLMENT_STATUSES = {"pending_pick", "packed", "shipped", "delivered", "cancelled"}
SHIPMENT_STATUSES = {"shipped", "delivered", "cancelled"}
RETURN_STATUSES = {"requested", "approved", "rejected", "received", "completed", "cancelled"}
RETURN_RESOLUTION_TYPES = {"refund", "exchange"}
RETURN_STATUS_TRANSITIONS: dict[str, set[str]] = {
    "requested": {"approved", "rejected", "cancelled"},
    "approved": {"received", "cancelled"},
    "received": {"completed"},
    "rejected": set(),
    "completed": set(),
    "cancelled": set(),
}
SETTLEMENT_STATUSES = {"draft", "reported", "reconciled", "closed", "disputed"}
SETTLEMENT_ENTRY_TYPES = {"payment", "refund", "fee", "adjustment"}
SETTLEMENT_STATUS_TRANSITIONS: dict[str, set[str]] = {
    "draft": {"reported", "reconciled", "disputed"},
    "reported": {"reconciled", "closed", "disputed"},
    "reconciled": {"closed", "disputed"},
    "disputed": {"reconciled", "closed"},
    "closed": set(),
}


def _value(model: dict[str, Any], *keys: str, default: Any = None) -> Any:
    for key in keys:
        if key in model and model[key] is not None:
            return model[key]
    return default


def _iso(value: Any) -> Any:
    return value.isoformat() if hasattr(value, "isoformat") else value


def _dedupe_strings(values: list[str], *, default: list[str] | None = None) -> list[str]:
    deduped: list[str] = []
    seen: set[str] = set()
    for raw in values:
        value = raw.strip()
        if not value or value in seen:
            continue
        deduped.append(value)
        seen.add(value)
    if deduped:
        return deduped
    return list(default or [])

def is_valid_mongo_id(id_str):
    return ObjectId.is_valid(id_str)

def _serialize_vendor(model) -> dict[str, object]:
    created_at = _value(model, "created_at", "createdAt")
    return {
        "id": str(model["id"]),
        "name": model["name"],
        "slug": model["slug"],
        "code": model.get("code"),
        "description": model.get("description"),
        "contact_name": model.get("contact_name"),
        "contact_email": model.get("contact_email"),
        "contact_phone": model.get("contact_phone"),
        "status": model["status"],
        "created_at": _iso(created_at),
    }


def _serialize_collection(model) -> dict[str, object]:
    created_at = _value(model, "created_at", "createdAt")
    return {
        "id": str(model["id"]),
        "name": model["name"],
        "slug": model["slug"],
        "description": model.get("description"),
        "status": model["status"],
        "sort_order": model.get("sort_order", 0),
        "created_at": _iso(created_at),
    }


def _serialize_warehouse(model) -> dict[str, object]:
    created_at = _value(model, "created_at", "createdAt")
    return {
        "id": str(model["id"]),
        "name": model["name"],
        "slug": model["slug"],
        "code": model.get("code"),
        "city": model.get("city"),
        "country": model.get("country"),
        "status": model["status"],
        "is_default": model.get("is_default", False),
        "created_at": _iso(created_at),
    }


def _serialize_warehouse_stock(model) -> dict[str, object]:
    created_at = _value(model, "created_at", "createdAt")
    on_hand = model.get("on_hand_quantity", 0)
    reserved = model.get("reserved_quantity", 0)
    low_stock_threshold = model.get("low_stock_threshold", 0)
    available_quantity = on_hand - reserved
    return {
        "id": str(model["id"]),
        "warehouse_id": str(model["warehouse_id"]),
        "variant_id": str(model["variant_id"]),
        "on_hand_quantity": on_hand,
        "reserved_quantity": reserved,
        "available_quantity": available_quantity,
        "low_stock_threshold": low_stock_threshold,
        "is_below_threshold": available_quantity <= low_stock_threshold if low_stock_threshold > 0 else False,
        "created_at": _iso(created_at),
    }


def _serialize_stock_ledger_entry(model) -> dict[str, object]:
    created_at = _value(model, "created_at", "createdAt")
    return {
        "id": str(model["id"]),
        "warehouse_id": str(model["warehouse_id"]),
        "variant_id": str(model["variant_id"]),
        "entry_type": model["entry_type"],
        "quantity_delta": model["quantity_delta"],
        "balance_after": model["balance_after"],
        "reserved_after": model.get("reserved_after", 0),
        "reference_type": model.get("reference_type"),
        "reference_id": str(model.get("reference_id")) if model.get("reference_id") else None,
        "notes": model.get("notes"),
        "recorded_by_user_id": model["recorded_by_user_id"],
        "created_at": _iso(created_at),
    }


def _serialize_tax_profile(model) -> dict[str, object]:
    created_at = _value(model, "created_at", "createdAt")
    return {
        "id": str(model["id"]),
        "name": model["name"],
        "code": model.get("code"),
        "description": model.get("description"),
        "prices_include_tax": model.get("prices_include_tax", False),
        "rules": model.get("rules", model.get("rules_json", [])),
        "status": model["status"],
        "created_at": _iso(created_at),
    }


def _serialize_price_list_item(model) -> dict[str, object]:
    return {
        "id": str(model["id"]),
        "price_list_id": str(model["price_list_id"]),
        "variant_id": str(model["variant_id"]),
        "price_minor": model["price_minor"],
    }


def _serialize_price_list(model, items_by_price_list: dict[str, list[dict[str, object]]]) -> dict[str, object]:
    created_at = _value(model, "created_at", "createdAt")
    return {
        "id": str(model["id"]),
        "name": model["name"],
        "slug": model["slug"],
        "currency": model["currency"],
        "customer_segment": model.get("customer_segment"),
        "description": model.get("description"),
        "status": model["status"],
        "items": items_by_price_list.get(str(model["id"]), []),
        "created_at": _iso(created_at),
    }


def _serialize_coupon(model) -> dict[str, object]:
    created_at = _value(model, "created_at", "createdAt")
    return {
        "id": str(model["id"]),
        "code": model["code"],
        "description": model.get("description"),
        "discount_type": model["discount_type"],
        "discount_value": model["discount_value"],
        "minimum_subtotal_minor": model.get("minimum_subtotal_minor", 0),
        "maximum_discount_minor": model.get("maximum_discount_minor"),
        "applicable_category_ids": [str(id) for id in model.get("applicable_category_ids", [])],
        "applicable_variant_ids": [str(id) for id in model.get("applicable_variant_ids", [])],
        "status": model["status"],
        "created_at": _iso(created_at),
    }


def _serialize_payment(model) -> dict[str, object]:
    return {
        "id": str(model["id"]),
                "order_id": str(model["order_id"]),
        "amount_minor": model["amount_minor"],
        "currency": model["currency"],
        "provider": model["provider"],
        "payment_method": model["payment_method"],
        "status": model["status"],
        "reference": model.get("reference"),
        "notes": model.get("notes"),
        "received_at": model.get("received_at"),
        "recorded_by_user_id": model["recorded_by_user_id"],
        "created_at": _iso(model.get("created_at")),
    }


def _serialize_refund(model) -> dict[str, object]:
    return {
        "id": str(model["id"]),
                "order_id": str(model["order_id"]),
        "payment_id": str(model["payment_id"]),
        "amount_minor": model["amount_minor"],
        "currency": model["currency"],
        "reason": model.get("reason"),
        "reference": model.get("reference"),
        "status": model["status"],
        "refunded_at": model.get("refunded_at"),
        "recorded_by_user_id": model["recorded_by_user_id"],
        "created_at": _iso(model.get("created_at")),
    }


def _serialize_invoice(model) -> dict[str, object]:
    return {
        "id": str(model["id"]),
                "order_id": str(model["order_id"]),
        "customer_id": str(model["customer_id"]),
        "invoice_number": model["invoice_number"],
        "status": model["status"],
        "currency": model["currency"],
        "subtotal_minor": model["subtotal_minor"],
        "discount_minor": model["discount_minor"],
        "tax_minor": model["tax_minor"],
        "total_minor": model["total_minor"],
        "issued_at": model.get("issued_at"),
        "issued_by_user_id": model["issued_by_user_id"],
        "created_at": _iso(model.get("created_at")),
    }


def _serialize_return_line(model) -> dict[str, object]:
    return {
        "id": str(model["id"]),
        "return_id": str(model["return_id"]),
        "order_line_id": str(model.get("order_line_id")) if model.get("order_line_id") else None,
        "variant_id": str(model["variant_id"]),
        "quantity": model["quantity"],
        "resolution_type": model["resolution_type"],
        "replacement_variant_id": str(model.get("replacement_variant_id")) if model.get("replacement_variant_id") else None,
        "restock_on_receive": model.get("restock_on_receive", False),
        "line_amount_minor": model.get("line_amount_minor", 0),
        "notes": model.get("notes"),
        "created_at": _iso(model.get("created_at")),
    }


def _serialize_return(model, lines_by_return: dict[str, list[dict[str, object]]]) -> dict[str, object]:
    return {
        "id": str(model["id"]),
                "order_id": str(model["order_id"]),
        "return_number": model["return_number"],
        "status": model["status"],
        "reason_summary": model.get("reason_summary"),
        "notes": model.get("notes"),
        "inventory_restocked": model.get("inventory_restocked", False),
        "requested_at": model.get("requested_at"),
        "approved_at": model.get("approved_at"),
        "received_at": model.get("received_at"),
        "closed_at": model.get("closed_at"),
        "created_by_user_id": model["created_by_user_id"],
        "closed_by_user_id": model.get("closed_by_user_id"),
        "lines": lines_by_return.get(str(model["id"]), []),
        "created_at": _iso(model.get("created_at")),
    }


def _serialize_settlement_entry(model, *, payment=None, refund=None) -> dict[str, object]:
    return {
        "id": str(model["id"]),
        "settlement_id": str(model["settlement_id"]),
        "entry_type": model["entry_type"],
        "payment_id": str(model.get("payment_id")) if model.get("payment_id") else None,
        "refund_id": str(model.get("refund_id")) if model.get("refund_id") else None,
        "amount_minor": model["amount_minor"],
        "label": model.get("label"),
        "notes": model.get("notes"),
        "payment": _serialize_payment(payment) if payment is not None else None,
        "refund": _serialize_refund(refund) if refund is not None else None,
        "created_at": _iso(model.get("created_at")),
    }


def _serialize_settlement(model, entries_by_settlement: dict[str, list[dict[str, object]]]) -> dict[str, object]:
    return {
        "id": str(model["id"]),
                "settlement_number": model["settlement_number"],
        "provider": model["provider"],
        "settlement_reference": model.get("settlement_reference"),
        "currency": model["currency"],
        "status": model["status"],
        "payments_minor": model.get("payments_minor", 0),
        "refunds_minor": model.get("refunds_minor", 0),
        "fees_minor": model.get("fees_minor", 0),
        "adjustments_minor": model.get("adjustments_minor", 0),
        "net_minor": model.get("net_minor", 0),
        "reported_at": model.get("reported_at"),
        "reconciled_at": model.get("reconciled_at"),
        "closed_at": model.get("closed_at"),
        "notes": model.get("notes"),
        "created_by_user_id": model["created_by_user_id"],
        "closed_by_user_id": model.get("closed_by_user_id"),
        "entries": entries_by_settlement.get(str(model["id"]), []),
        "created_at": _iso(model.get("created_at")),
    }



def _serialize_attribute_set(model) -> dict[str, object]:
    data = {
        "id": str(model["id"]),
        "name": model["name"],
        "key": model["key"],
        "appliesTo": model.get("appliesTo", "product"),
        "description": model.get("description"),
        "attributes": model.get("attributes", []),
        "vertical_bindings": model.get("vertical_bindings", []),
    }

    if "createdAt" in model:
        data["createdAt"] = (
            model["createdAt"].isoformat()
            if hasattr(model["createdAt"], "isoformat")
            else model["createdAt"]
        )

    if "updatedAt" in model:
        data["updatedAt"] = (
            model["updatedAt"].isoformat()
            if hasattr(model["updatedAt"], "isoformat")
            else model["updatedAt"]
        )

    return data


def _serialize_variant(model) -> dict[str, object]:
    created_at = _value(model, "created_at", "createdAt")
    updated_at = _value(model, "updated_at", "updatedAt")
    title = _value(model, "title", "label")
    price = _value(model, "price", "price_minor", default=0.0)
    stock = _value(model, "stock", "inventory_quantity", default=0)
    attribute_values = model.get("attributeValues", model.get("attribute_values", []))
    compare_at_price = model.get("compareAtPrice", model.get("compare_at_price"))
    image_id = model.get("imageId", model.get("image_id"))
    return {
        "id": str(model["id"]),
        "productId": str(_value(model, "productId", "product_id")),
        "sku": model["sku"],
        "title": title,
        "price": price,
        "currency": model.get("currency", "INR"),
        "stock": stock,
        "attributeValues": attribute_values,
        "compareAtPrice": compare_at_price,
        "imageId": image_id,
        "status": model.get("status", "active"),
        "createdAt": _iso(created_at),
        "updatedAt": _iso(updated_at),
    }


def _serialize_product(model, variants_by_product: dict[str, list[dict[str, object]]]) -> dict[str, object]:
    p_id = str(model["id"])
    product_variants = variants_by_product.get(p_id, [])
    category_ids = [str(item) for item in model.get("categoryIds", model.get("category_ids", []))]
    attribute_set_ids = [str(item) for item in model.get("attributeSetIds", model.get("attribute_set_id", []))]
    vendor_id = str(model["vendorId"]) if model.get("vendorId") else (str(model["vendor_id"]) if model.get("vendor_id") else None)
    collection_ids = [str(item) for item in model.get("collectionIds", model.get("collection_ids", []))]
    seo_title = model.get("seoTitle", model.get("seo_title"))
    seo_description = model.get("seoDescription", model.get("seo_description"))
    product_attributes = model.get("productAttributes", model.get("product_attributes", []))
    created_at = model.get("createdAt")
    updated_at = model.get("updatedAt")
    return {
        "id": p_id,
        "name": model["name"],
        "slug": model["slug"],
        "sku": model.get("sku"),
        "description": model.get("description"),
        "status": model["status"],
        "type": model.get("type", "physical"),
        "categoryIds": category_ids,
        "attributeSetIds": attribute_set_ids,
        "categorySlugs": model.get("categorySlugs", []),
        "attributeSetSlugs": model.get("attributeSetSlugs", []),
        "pricing": model.get("pricing", {}),
        "options": model.get("options", []),
        "gallery": model.get("gallery", []),
        "primaryImageId": model.get("primaryImageId"),
        "primaryCategoryId": model.get("primaryCategoryId"),
        "relatedProductIds": [str(item) for item in model.get("relatedProductIds", [])],
        "templateKey": model.get("templateKey"),
        "formId": model.get("formId"),
        "price": model.get("price", 0.0),
        "manufacturer": model.get("manufacturer"),
        "tags": model.get("tags", []),
        "vendorId": vendor_id,
        "collectionIds": collection_ids,
        "seoTitle": seo_title,
        "seoDescription": seo_description,
        "productAttributes": product_attributes,
        "variants": product_variants,
        "createdAt": _iso(created_at),
        "updatedAt": _iso(updated_at),
    }

def _serialize_order_line(model) -> dict[str, object]:
    return {
        "id": str(model["id"]),
        "product_id": str(model["product_id"]),
        "variant_id": str(model["variant_id"]),
        "allocated_warehouse_id": str(model.get("allocated_warehouse_id")) if model.get("allocated_warehouse_id") else None,
        "quantity": model["quantity"],
        "fulfilled_quantity": model.get("fulfilled_quantity", 0),
        "unit_price_minor": model["unit_price_minor"],
        "line_total_minor": model["line_total_minor"],
    }

def _serialize_fulfillment_line(model) -> dict[str, object]:
    return {
        "id": str(model["id"]),
        "fulfillment_id": str(model["fulfillment_id"]),
        "order_line_id": str(model["order_line_id"]),
        "variant_id": str(model["variant_id"]),
        "quantity": model["quantity"],
        "created_at": _iso(model.get("created_at")),
    }


def _serialize_fulfillment(model, lines_by_fulfillment: dict[str, list[dict[str, object]]]) -> dict[str, object]:
    return {
        "id": str(model["id"]),
                "order_id": str(model["order_id"]),
        "warehouse_id": str(model["warehouse_id"]),
        "fulfillment_number": model["fulfillment_number"],
        "status": model["status"],
        "created_by_user_id": model["created_by_user_id"],
        "packed_at": model.get("packed_at"),
        "shipped_at": model.get("shipped_at"),
        "delivered_at": model.get("delivered_at"),
        "lines": lines_by_fulfillment.get(str(model["id"]), []),
        "created_at": _iso(model.get("created_at")),
    }


def _serialize_shipment(model) -> dict[str, object]:
    return {
        "id": str(model["id"]),
                "fulfillment_id": str(model["fulfillment_id"]),
        "carrier": model.get("carrier"),
        "service_level": model.get("service_level"),
        "tracking_number": model.get("tracking_number"),
        "status": model["status"],
        "shipped_at": model.get("shipped_at"),
        "delivered_at": model.get("delivered_at"),
        "metadata": model.get("metadata_json", {}),
        "created_at": _iso(model.get("created_at")),
    }


def _serialize_order(
    model,
    lines_by_order: dict[str, list[dict[str, object]]],
    *,
    payments: list | None = None,
    refunds: list | None = None,
    invoices: list | None = None,
    returns: list | None = None,
) -> dict[str, Any]:
    order_id = str(model["id"])
    customer_id = model.get("customer_id")
    price_list_id = model.get("price_list_id")
    tax_profile_id = model.get("tax_profile_id")
    coupon_code = model.get("coupon_code")
    payment_status = model.get("payment_status", model.get("paymentStatus", "pending"))
    fulfillment_status = model.get("fulfillment_status", model.get("fulfillmentStatus", "unfulfilled"))
    order_number = model.get("order_number", model.get("orderNumber"))
    created_at = _value(model, "created_at", "createdAt")
    updated_at = _value(model, "updated_at", "updatedAt")
    return {
        "id": order_id,
        "tenant_id": str(model["tenant_id"]) if model.get("tenant_id") is not None else None,
        "customer_id": str(customer_id) if customer_id is not None else None,
        "price_list_id": str(price_list_id) if price_list_id else None,
        "tax_profile_id": str(tax_profile_id) if tax_profile_id else None,
        "coupon_code": coupon_code,
        "status": model.get("status", "pending"),
        "currency": model.get("currency", "INR"),
        "subtotal_minor": model.get("subtotal_minor", 0),
        "discount_minor": model.get("discount_minor", 0),
        "tax_minor": model.get("tax_minor", 0),
        "total_minor": model.get("total_minor", 0),
        "payment_status": payment_status,
        "paymentStatus": payment_status,
        "paid_minor": model.get("paid_minor", 0),
        "refunded_minor": model.get("refunded_minor", 0),
        "balance_minor": model.get("balance_minor", 0),
        "invoice_number": model.get("invoice_number"),
        "invoice_issued_at": model.get("invoice_issued_at"),
        "inventory_reserved": model.get("inventory_reserved", False),
        "placed_at": model.get("placed_at"),
        "fulfillment_status": fulfillment_status,
        "fulfillmentStatus": fulfillment_status,
        "lines": lines_by_order.get(order_id, []),
        "payments": [_serialize_payment(item) for item in payments] if payments is not None else None,
        "refunds": [_serialize_refund(item) for item in refunds] if refunds is not None else None,
        "invoices": [_serialize_invoice(item) for item in invoices] if invoices is not None else None,
        "returns": returns,
        "order_number": order_number,
        "orderNumber": order_number,
        "created_at": _iso(created_at),
        "createdAt": _iso(created_at),
        "updated_at": _iso(updated_at),
        "updatedAt": _iso(updated_at),
    }


async def _audit(db: Session, *, tenant_id: str, actor_user_id: str, action: str, subject_type: str, subject_id: str, metadata: dict[str, object]) -> None:

    platform_repository.create_audit_event(
        db,
        tenant_id=tenant_id,
        actor_user_id=actor_user_id,
        action=action,
        subject_type=subject_type,
        subject_id=subject_id,
        metadata_json=metadata)


async def _outbox_order(db: Session, *, db_name: str, tenant_id: str, order) -> None:
    print("outbox_order  ---->",tenant_id,)
# Removed JIT call
    platform_repository.enqueue_outbox_event(
        db,
        tenant_id=tenant_id,
        aggregate_id=order["id"],
        event_name="commerce.order.created",
        payload_json={
            "order_id": order["id"],
            "customer_id": order.get("customer_id") or order.get("userId"),
            "orderNumber": order.get("orderNumber"),
            "userEmail": order.get("email") or order.get("userEmail"),
            "status": order.get("status") or (order.get("statusHistory") or [{}])[0].get("status", "pending"),
            "total_minor": order.get("total_minor") or order.get("total"),
            "email": order.get("email") or order.get("userEmail"),
            "createdAt": order.get("createdAt"),
            # Full payload for email template rendering
            "items": order.get("items", []),
            "pricing": order.get("pricing", {}),
            "shippingAddress": order.get("shippingAddress", {}),
            "billingAddress": order.get("billingAddress", {}),
            "payment": order.get("payment", {}),
            "shipping": order.get("shipping", {}),
        })
    
    # Email delivery is owned by the transactional outbox notification worker.
    # Direct provider calls here caused duplicate delivery and bypassed retries.


async def _outbox_invoice(db: Session, *, db_name: str, tenant_id: str, order) -> None:

# Removed JIT call
    platform_repository.enqueue_outbox_event(
        db,
        tenant_id=tenant_id,
        aggregate_id=order["id"],
        event_name="invoice.issued",
        payload_json={
            "order_id": order["id"],
            "customer_id": order["customer_id"],
            "invoice_number": order.get("invoice_number"),
            "total_minor": order["total_minor"],
        })


async def _outbox_fulfillment(db: Session, *, db_name: str, tenant_id: str, fulfillment) -> None:

# Removed JIT call
    platform_repository.enqueue_outbox_event(
        db,
        tenant_id=tenant_id,
        aggregate_id=fulfillment["id"],
        event_name="commerce.fulfillment.updated",
        payload_json={
            "fulfillment_id": fulfillment["id"],
            "order_id": fulfillment["order_id"],
            "warehouse_id": fulfillment["warehouse_id"],
            "status": fulfillment["status"],
        })


async def _outbox_shipment(db: Session, *, db_name: str, tenant_id: str, shipment) -> None:

# Removed JIT call
    platform_repository.enqueue_outbox_event(
        db,
        tenant_id=tenant_id,
        aggregate_id=shipment["id"] if isinstance(shipment, dict) else shipment.id,
        event_name="commerce.shipment.updated",
        payload_json={
            "shipment_id": shipment["id"] if isinstance(shipment, dict) else shipment.id,
            "fulfillment_id": shipment["fulfillment_id"] if isinstance(shipment, dict) else shipment.fulfillment_id,
            "tracking_number": shipment["tracking_number"] if isinstance(shipment, dict) else shipment.tracking_number,
            "status": shipment["status"] if isinstance(shipment, dict) else shipment.status,
        })


async def _outbox_return(db: Session, *, db_name: str, tenant_id: str, return_request) -> None:

# Removed JIT call
    platform_repository.enqueue_outbox_event(
        db,
        tenant_id=tenant_id,
        aggregate_id=return_request["id"] if isinstance(return_request, dict) else return_request.id,
        event_name="commerce.return.updated",
        payload_json={
            "return_id": return_request["id"] if isinstance(return_request, dict) else return_request.id,
            "order_id": return_request["order_id"] if isinstance(return_request, dict) else return_request.order_id,
            "return_number": return_request["return_number"] if isinstance(return_request, dict) else return_request.return_number,
            "status": return_request["status"] if isinstance(return_request, dict) else return_request.status,
        })


async def _outbox_settlement(db: Session, *, db_name: str, tenant_id: str, settlement) -> None:

# Removed JIT call
    platform_repository.enqueue_outbox_event(
        db,
        tenant_id=tenant_id,
        aggregate_id=settlement["id"] if isinstance(settlement, dict) else settlement.id,
        event_name="commerce.settlement.updated",
        payload_json={
            "settlement_id": settlement["id"] if isinstance(settlement, dict) else settlement.id,
            "settlement_number": settlement["settlement_number"] if isinstance(settlement, dict) else settlement.settlement_number,
            "provider": settlement["provider"] if isinstance(settlement, dict) else settlement.provider,
            "status": settlement["status"] if isinstance(settlement, dict) else settlement.status,
            "net_minor": settlement["net_minor"] if isinstance(settlement, dict) else settlement.net_minor,
        })


async def _warehouse_or_raise(db_name: str, *, tenant_id: str, warehouse_id: str):

# Removed JIT call
    warehouse = await commerce_repository.get_warehouse(db_name, warehouse_id=warehouse_id)
    if warehouse is None:
        raise NotFoundError(f"Commerce warehouse '{warehouse_id}' was not found.")
    return warehouse


async def _fulfillment_or_raise(db_name: str, *, tenant_id: str, fulfillment_id: str):

# Removed JIT call
    fulfillment = await commerce_repository.get_fulfillment(db_name, fulfillment_id=fulfillment_id)
    if fulfillment is None:
        raise NotFoundError(f"Commerce fulfillment '{fulfillment_id}' was not found.")
    return fulfillment


async def _shipment_or_raise(db_name: str, *, tenant_id: str, shipment_id: str):

    shipment = await commerce_repository.get_shipment(db_name, shipment_id=shipment_id)
    if shipment is None:
        raise NotFoundError(f"Commerce shipment '{shipment_id}' was not found.")
    return shipment


async def _payment_or_raise(db_name: str, *, tenant_id: str, payment_id: str):

    payment = await commerce_repository.get_payment(db_name, payment_id=payment_id)
    if payment is None:
        raise NotFoundError(f"Commerce payment '{payment_id}' was not found.")
    return payment


async def _return_or_raise(db_name: str, *, tenant_id: str, return_id: str):

    return_request = await commerce_repository.get_return(db_name, return_id=return_id)
    if return_request is None:
        raise NotFoundError(f"Commerce return '{return_id}' was not found.")
    return return_request


async def _settlement_or_raise(db_name: str, *, tenant_id: str, settlement_id: str):

    settlement = await commerce_repository.get_settlement(db_name, settlement_id=settlement_id)
    if settlement is None:
        raise NotFoundError(f"Commerce settlement '{settlement_id}' was not found.")
    return settlement


async def _invoice_number(db_name: str, order) -> str:
    invoice_number = order.get("invoice_number")
    if invoice_number:
        return invoice_number
        
    from app.db.mongo import get_runtime_motor_database
    from app.core.config import get_settings
    
    mongo_db = get_runtime_motor_database(get_settings(), database_name=db_name)
    blueprint = await mongo_db["business_blueprints_v2"].find_one({})
    commerce_cfg = (((blueprint or {}).get("verticals") or {}).get("commerce") or {}).get("configuration") or {}
    store_cfg = commerce_cfg.get("storeConfig") or commerce_cfg.get("store") or {}
    invoice_format = store_cfg.get("invoiceNumber") if isinstance(store_cfg, dict) else None
        
    if invoice_format:
        prefix = invoice_format.get("prefix", "INV-")
        suffix = invoice_format.get("suffix", "")
        padding = int(invoice_format.get("padding", 5))
        
        next_nums_doc = await mongo_db["commerce_counters"].find_one({"document_key": "nextnumbers"})
        if not next_nums_doc:
            next_num = 1001
        else:
            next_num = int(next_nums_doc.get("nextinvoicenumber", next_nums_doc.get("nextinoivcenumber", 1001)))
            
        generated_num = f"{prefix}{str(next_num).zfill(padding)}{suffix}"
        
        await mongo_db["commerce_counters"].update_one(
            {"document_key": "nextnumbers"},
            {
                "$set": {
                    "tenant_slug": blueprint.get("tenant_slug") if blueprint else None,
                    "nextinvoicenumber": next_num + 1,
                    "nextinoivcenumber": next_num + 1, # fallback support
                }
            },
            upsert=True
        )
        return generated_num
        
    return f"INV-{order['id'][:8].upper()}"


def _fulfillment_number(order, count: int) -> str:
    return f"FUL-{order['id'][:6].upper()}-{count + 1:02d}"


def _return_number(order, count: int) -> str:
    return f"RET-{order['id'][:6].upper()}-{count + 1:02d}"


def _settlement_number(count: int) -> str:
    return f"SET-{count + 1:04d}"


async def _sync_variant_inventory_from_stocks(db_name: str, *, tenant_id: str, variant_ids: list[str]) -> None:

    deduped_variant_ids = _dedupe_strings(variant_ids)
    if not deduped_variant_ids:
        return
    stocks = await commerce_repository.list_warehouse_stocks_for_variants(db_name,
        variant_ids=deduped_variant_ids)
    available_by_variant: dict[str, int] = defaultdict(int)
    for stock in stocks:
        available_by_variant[stock["variant_id"]] += stock.get("on_hand_quantity", 0) - stock.get("reserved_quantity", 0)
    for variant_id in deduped_variant_ids:
        variant = await commerce_repository.get_variant(db_name, variant_id=variant_id)
        if variant is not None and variant_id in available_by_variant:
            new_qty = max(available_by_variant[variant_id], 0)
            await commerce_repository.update_variant(
                db_name,
                variant_id=variant_id,
                data={"inventory_quantity": new_qty, "stock": new_qty},
            )


async def _allocate_warehouse_stocks(db_name: str, *, tenant_id: str, variant_ids: list[str], quantities: dict[str, int]) -> dict[str, Any]:

    warehouses = await commerce_repository.list_warehouses(db_name)
    default_warehouse_ids = {warehouse["id"] for warehouse in warehouses if warehouse.get("is_default") and warehouse.get("status") == "active"}
    stocks = await commerce_repository.list_warehouse_stocks_for_variants(db_name,
        variant_ids=variant_ids)
    stocks_by_variant: dict[str, list[Any]] = defaultdict(list)
    for stock in stocks:
        warehouse = next((item for item in warehouses if item["id"] == stock["warehouse_id"]), None)
        if warehouse is None or warehouse.get("status") != "active":
            continue
        stocks_by_variant[stock["variant_id"]].append(stock)

    allocations: dict[str, Any] = {}
    for variant_id in variant_ids:
        requested = quantities[variant_id]
        candidate_stocks = stocks_by_variant.get(variant_id, [])
        candidate_stocks.sort(
            key=lambda item: (
                0 if item["warehouse_id"] in default_warehouse_ids else 1,
                _iso(_value(item, "created_at", "createdAt", default="")),
            )
        )
        allocated = next(
            (
                stock
                for stock in candidate_stocks
                if (stock.get("on_hand_quantity", 0) - stock.get("reserved_quantity", 0)) >= requested
            ),
            None)
        if allocated is None:
            raise ConflictError(f"Insufficient warehouse stock for variant '{variant_id}'.")
        allocations[variant_id] = allocated
    return allocations


async def _recalculate_order_finance(db_name: str, *, tenant_id: str, order) -> None:

    # Parallelize lookups
    payments_task = commerce_repository.list_payments(db_name, order_id=order["id"])
    refunds_task = commerce_repository.list_refunds(db_name, order_id=order["id"])
    
    payments, refunds = await asyncio.gather(payments_task, refunds_task)

    captured_minor = sum(item.get("amount_minor", 0) for item in payments if item.get("status") == "captured")
    refunded_minor = sum(item.get("amount_minor", 0) for item in refunds if item.get("status") == "processed")
    
    update_data: dict[str, Any] = {
        "paid_minor": captured_minor,
        "refunded_minor": refunded_minor,
        "balance_minor": max(order.get("total_minor", 0) - captured_minor, 0),
    }

    if refunded_minor >= captured_minor and captured_minor > 0:
        update_data["payment_status"] = "refunded"
    elif refunded_minor > 0:
        update_data["payment_status"] = "partially_refunded"
    elif captured_minor >= order.get("total_minor", 0) and order.get("total_minor", 0) > 0:
        update_data["payment_status"] = "paid"
    elif captured_minor > 0:
        update_data["payment_status"] = "partially_paid"
    elif any(item.get("status") == "authorized" for item in payments):
        update_data["payment_status"] = "authorized"
    elif payments and all(item.get("status") == "failed" for item in payments):
        update_data["payment_status"] = "failed"
    else:
        update_data["payment_status"] = "pending"

    final_status = update_data.get("payment_status", order.get("payment_status"))
    final_order_status = order["status"]
    if final_status == "paid" and final_order_status in {"draft", "placed"}:
        update_data["status"] = "paid"

    await commerce_repository.update_order(db_name, order_id=order["id"], data=update_data)


def _validate_attribute_definition(*, value_type: str, scope: str, options: list[dict[str, object]], is_variation_axis: bool) -> list[dict[str, object]]:
    if value_type not in ATTRIBUTE_VALUE_TYPES:
        raise ValidationError(f"Unsupported attribute value type '{value_type}'.")
    if scope not in ATTRIBUTE_SCOPES:
        raise ValidationError(f"Unsupported attribute scope '{scope}'.")

    normalized_options: list[dict[str, object]] = []
    option_values: set[str] = set()
    for option in options:
        raw_value = str(option.get("value", "")).strip()
        raw_label = str(option.get("label", "")).strip()
        if not raw_value or not raw_label:
            raise ValidationError("Attribute options require both value and label.")
        if raw_value in option_values:
            raise ValidationError(f"Duplicate attribute option '{raw_value}' is not allowed.")
        option_values.add(raw_value)
        normalized_options.append({"value": raw_value, "label": raw_label})

    if value_type in {"single_select", "multi_select"} and not normalized_options:
        raise ValidationError("Select attributes require at least one option.")
    if value_type not in {"single_select", "multi_select"} and normalized_options:
        raise ValidationError("Attribute options are only valid for select attributes.")
    if is_variation_axis and scope == "product":
        raise ValidationError("Variation-axis attributes cannot be product-only.")

    return normalized_options


def _normalize_tax_rules(rules: list[dict[str, object]]) -> list[dict[str, object]]:
    normalized_rules: list[dict[str, object]] = []
    for rule in rules:
        label = str(rule.get("label", "")).strip()
        if not label:
            raise ValidationError("Tax rules require a label.")
        rate_basis_points = int(rule.get("rate_basis_points", 0))
        if rate_basis_points < 0:
            raise ValidationError("Tax rule rate_basis_points must be non-negative.")
        normalized_rules.append({"label": label, "rate_basis_points": rate_basis_points})
    if not normalized_rules:
        raise ValidationError("Tax profiles require at least one rule.")
    return normalized_rules


def _total_tax_basis_points(tax_profile) -> int:
    rules = tax_profile.get("rules", tax_profile.get("rules_json", [])) or []
    return sum(int(rule.get("rate_basis_points", 0)) for rule in rules)


def _normalize_attribute_value(model, value: object | None, *, owner: str) -> object | None:
    if value is None:
        raise ValidationError(f"{owner} attribute '{model['code']}' requires a value.")

    if model["value_type"] in {"text", "long_text", "color", "date"}:
        if not isinstance(value, str):
            raise ValidationError(f"{owner} attribute '{model['code']}' expects a string value.")
        normalized = value.strip()
        if not normalized:
            raise ValidationError(f"{owner} attribute '{model['code']}' cannot be empty.")
        return normalized

    if model["value_type"] == "number":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValidationError(f"{owner} attribute '{model['code']}' expects a numeric value.")
        return value

    if model["value_type"] == "boolean":
        if not isinstance(value, bool):
            raise ValidationError(f"{owner} attribute '{model['code']}' expects a boolean value.")
        return value

    allowed_options = {
        str(option["value"])
        for option in model.get("options", model.get("options_json", []))
    }
    if model["value_type"] == "single_select":
        if not isinstance(value, str):
            raise ValidationError(f"{owner} attribute '{model['code']}' expects a single option value.")
        normalized = value.strip()
        if normalized not in allowed_options:
            raise ValidationError(
                f"{owner} attribute '{model['code']}' must use one of the configured options."
            )
        return normalized

    if model["value_type"] == "multi_select":
        if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
            raise ValidationError(f"{owner} attribute '{model['code']}' expects a list of option values.")
        normalized_values = _dedupe_strings(value)
        if not normalized_values:
            raise ValidationError(f"{owner} attribute '{model['code']}' requires at least one option.")
        invalid = [item for item in normalized_values if item not in allowed_options]
        if invalid:
            raise ValidationError(
                f"{owner} attribute '{model['code']}' contains invalid options: {', '.join(invalid)}."
            )
        return normalized_values

    raise ValidationError(f"Unsupported attribute value type '{model['value_type']}'.")


def _validate_attribute_payload(*, attribute_lookup: dict[str, Any], values: list[dict[str, object]], allowed_scopes: set[str], owner: str) -> list[dict[str, object]]:
    seen: set[str] = set()
    normalized_values: list[dict[str, object]] = []

    for item in values:
        attribute_id = str(item["attribute_id"])
        if attribute_id in seen:
            raise ValidationError(f"Duplicate attribute assignment '{attribute_id}' in {owner}.")
        seen.add(attribute_id)
        attribute = attribute_lookup.get(attribute_id)
        if attribute is None:
            raise NotFoundError(f"Attribute '{attribute_id}' was not found.")
        if attribute.get("scope") not in allowed_scopes:
            raise ValidationError(
                f"Attribute '{attribute['code']}' cannot be assigned in {owner} due to scope mismatch."
            )
        normalized_values.append(
            {
                "attribute_id": attribute_id,
                "value": _normalize_attribute_value(attribute, item.get("value"), owner=owner),
            }
        )

    return normalized_values


def _validate_required_attributes(*, attribute_lookup: dict[str, Any], attribute_ids: list[str], normalized_product_attributes: list[dict[str, object]], normalized_variant_attributes: list[list[dict[str, object]]]) -> None:
    product_seen = {item["attribute_id"] for item in normalized_product_attributes}
    variant_seen_per_variant = [{item["attribute_id"] for item in values} for values in normalized_variant_attributes]

    for attribute_id in attribute_ids:
        attribute = attribute_lookup[attribute_id]
        if not attribute.get("is_required"):
            continue
        scope = attribute.get("scope")
        if scope in {"product", "both"} and attribute_id not in product_seen:
            raise ValidationError(f"Required product attribute '{attribute['code']}' is missing.")
        if scope in {"variant", "both"}:
            for index, seen in enumerate(variant_seen_per_variant, start=1):
                if attribute_id not in seen:
                    raise ValidationError(
                        f"Required variant attribute '{attribute['code']}' is missing on variant #{index}."
                    )


def _validate_variation_axes(*, attribute_lookup: dict[str, Any], normalized_variant_attributes: list[list[dict[str, object]]]) -> None:
    variation_axis_ids = [
        attribute_id
        for attribute_id, attribute in attribute_lookup.items()
        if attribute.get("is_variation_axis") and attribute.get("scope") in {"variant", "both"}
    ]
    if not variation_axis_ids:
        return

    seen_signatures: set[tuple[tuple[str, object], ...]] = set()
    for index, values in enumerate(normalized_variant_attributes, start=1):
        value_map = {item["attribute_id"]: item["value"] for item in values}
        missing_axis_ids = [attribute_id for attribute_id in variation_axis_ids if attribute_id not in value_map]
        if missing_axis_ids:
            missing_codes = [attribute_lookup[attribute_id]["code"] for attribute_id in missing_axis_ids]
            raise ValidationError(
                f"Variant #{index} is missing variation-axis values: {', '.join(missing_codes)}."
            )
        signature = tuple(
            sorted(
                (
                    attribute_id,
                    _attribute_value_signature(value_map[attribute_id]))
                for attribute_id in variation_axis_ids
            )
        )
        if signature in seen_signatures:
            raise ValidationError("Variant axis combinations must be unique within a product.")
        seen_signatures.add(signature)


def _invalidate_overview_cache(db_name: str):
    pass

def _invalidate_vendor_cache(db_name: str):
    pass

def _invalidate_collection_cache(db_name: str):
    pass

def _invalidate_warehouse_cache(db_name: str):
    pass

def _invalidate_stock_cache(db_name: str, warehouse_id: str | None, variant_id: str | None):
    pass

def _invalidate_tax_profile_cache(db_name: str):
    pass

def _invalidate_price_list_cache(db_name: str):
    pass

def _invalidate_coupon_cache(db_name: str):
    pass

def _invalidate_attribute_set_cache(db_name: str):
    pass

def _invalidate_product_cache(db_name: str, product_id: str | None = None, slug: str | None = None):
    pass

def _invalidate_category_cache(db_name: str, category_id: str | None = None, slug: str | None = None):
    pass

def _invalidate_manufacturer_cache(db_name: str):
    pass


async def list_warehouses(db: Session, *, tenant_slug: str, db_name: str) -> list[dict[str, object]]:
    return [_serialize_warehouse(item) for item in await commerce_repository.list_warehouses(db_name)]


async def create_warehouse(db: Session, *, db_name: str, tenant_slug: str, actor_user_id: str, name: str, slug: str, code: str, city: str | None, country: str | None, status: str, is_default: bool) -> dict[str, object]:
    normalized_slug = slug.strip().lower()
    normalized_code = code.strip().lower()
    if status not in WAREHOUSE_ACTIVE_STATUSES:
        raise ValidationError(f"Unsupported warehouse status '{status}'.")
    if await commerce_repository.find_warehouse_by_slug(db_name, slug=normalized_slug):
        raise ConflictError(f"Commerce warehouse slug '{normalized_slug}' already exists.")
    if await commerce_repository.find_warehouse_by_code(db_name, code=normalized_code):
        raise ConflictError(f"Commerce warehouse code '{normalized_code}' already exists.")

    if is_default:
        existing_warehouses = await commerce_repository.list_warehouses(db_name)
        for wh in existing_warehouses:
            if wh.get("is_default"):
                await commerce_repository.update_warehouse(db_name, warehouse_id=wh["id"], data={"is_default": False})

    warehouse = await commerce_repository.create_warehouse(db_name,
        name=name,
        slug=normalized_slug,
        code=normalized_code,
        city=city,
        country=country,
        status=status,
        is_default=is_default)
    # await _audit(
        # db, tenant_id=tenant_slug,
        # actor_user_id=actor_user_id,
        # action="commerce.warehouse.created",
        # subject_type="commerce_warehouse",
        # subject_id=str(warehouse["id"]),
        # metadata={"slug": normalized_slug, "code": normalized_code, "is_default": is_default})
    db.commit()
    _invalidate_warehouse_cache(db_name)
    return _serialize_warehouse(warehouse)


def _normalize_product_payload_for_runtime(payload: dict[str, Any]) -> dict[str, Any]:
    normalized = dict(payload)
    if "categoryIds" in payload or "category_ids" in payload:
        category_ids = [str(item) for item in payload.get("categoryIds", payload.get("category_ids", []))]
        normalized["categoryIds"] = category_ids
    
    if "attributeSetIds" in payload or "attribute_set_ids" in payload:
        attribute_set_ids = [str(item) for item in payload.get("attributeSetIds", payload.get("attribute_set_ids", []))]
        normalized["attributeSetIds"] = attribute_set_ids

    if "vendorId" in payload or "vendor_id" in payload:
        vendor_id = str(payload["vendorId"]) if payload.get("vendorId") else (str(payload["vendor_id"]) if payload.get("vendor_id") else None)
        normalized["vendorId"] = vendor_id
    
    if "collectionIds" in payload or "collection_ids" in payload:
        collection_ids = [str(item) for item in payload.get("collectionIds", payload.get("collection_ids", []))]
        normalized["collectionIds"] = collection_ids
    
    if "seoTitle" in payload or "seo_title" in payload:
        seo_title = payload.get("seoTitle", payload.get("seo_title"))
        normalized["seoTitle"] = seo_title
    
    if "seoDescription" in payload or "seo_description" in payload:
        seo_description = payload.get("seoDescription", payload.get("seo_description"))
        normalized["seoDescription"] = seo_description
    
    if "productAttributes" in payload or "product_attributes" in payload:
        product_attributes = payload.get("productAttributes", payload.get("product_attributes", []))
        normalized["productAttributes"] = product_attributes
    
    if "price" in payload and payload.get("price") is not None:
        normalized["price"] = payload["price"]
        if "pricing" not in normalized or not isinstance(normalized.get("pricing"), dict):
            normalized["pricing"] = {"price": payload["price"]}
        elif normalized["pricing"].get("price") is None or normalized["pricing"].get("price") == 0:
            normalized["pricing"]["price"] = payload["price"]
    elif normalized.get("pricing") and isinstance(normalized.get("pricing"), dict):
        pricing_price = normalized["pricing"].get("price")
        if pricing_price is not None:
            normalized["price"] = pricing_price

    if "images" in payload and payload.get("images") is not None:
        images = payload["images"]
        normalized["images"] = images
        if not normalized.get("gallery"):
            if isinstance(images, list):
                gallery = []
                for img in images:
                    if isinstance(img, dict):
                        gallery.append(img)
                    elif isinstance(img, str):
                        gallery.append({"id": img, "url": img})
                normalized["gallery"] = gallery

    if "tags" in payload and payload.get("tags") is not None:
        tags = payload["tags"]
        normalized["tags"] = tags
        if not normalized.get("tags"):
            if isinstance(tags, list):
                normalized["tags"] = tags

    if "manufacturer" in payload and payload.get("manufacturer") is not None:
        manufacturer = payload["manufacturer"]
        normalized["manufacturer"] = manufacturer
    
    return normalized


async def _reserve_inventory(db_name: str, *, tenant_id: str, variants: list, quantities: dict[str, int]) -> None:

# Removed JIT call
    for variant in variants:
        requested = quantities.get(variant["id"], 0)
        available_quantity = int(_value(variant, "inventory_quantity", "stock", default=0))
        if available_quantity < requested:
            raise ConflictError(f"Insufficient inventory for SKU '{variant['sku']}'.")
    for variant in variants:
        current_quantity = int(_value(variant, "inventory_quantity", "stock", default=0))
        new_qty = current_quantity - quantities.get(variant["id"], 0)
        await commerce_repository.update_variant(
            db_name,
            variant_id=variant["id"],
            data={"inventory_quantity": new_qty, "stock": new_qty},
        )


async def _restore_inventory(db_name: str, *, tenant_id: str, variants: list, quantities: dict[str, int]) -> None:

# Removed JIT call
    for variant in variants:
        current_quantity = int(_value(variant, "inventory_quantity", "stock", default=0))
        new_qty = current_quantity + quantities.get(variant["id"], 0)
        await commerce_repository.update_variant(
            db_name,
            variant_id=variant["id"],
            data={"inventory_quantity": new_qty, "stock": new_qty},
        )


async def _reserve_order_lines_against_warehouses(db_name: str, *, tenant_id: str, order, order_lines: list, actor_user_id: str) -> None:

# Removed JIT call
    variant_ids = [line["variant_id"] for line in order_lines]
    quantities = {line["variant_id"]: line.get("quantity", 0) - line.get("fulfilled_quantity", 0) for line in order_lines}
    allocations = await _allocate_warehouse_stocks(
        db_name,
        tenant_id=tenant_id,
        variant_ids=variant_ids,
        quantities=quantities,
    )
    for line in order_lines:
        variant_id = line["variant_id"]
        stock = allocations[variant_id]
        new_res = stock.get("reserved_quantity", 0) + quantities[variant_id]
        
        await commerce_repository.update_warehouse_stock(db_name, stock_id=stock["id"], data={"reserved_quantity": new_res})
        await commerce_repository.update_order_line(db_name, line_id=line["id"], data={"allocated_warehouse_id": stock["warehouse_id"]})

        await commerce_repository.create_stock_ledger_entry(db_name,
            warehouse_id=stock["warehouse_id"],
            variant_id=variant_id,
            entry_type="reservation",
            quantity_delta=0,
            balance_after=stock.get("on_hand_quantity", 0),
            reserved_after=new_res,
            reference_type="commerce_order",
            reference_id=order["id"],
            notes=f"Reserved stock for order {order['id']}.",
            recorded_by_user_id=actor_user_id)
    await _sync_variant_inventory_from_stocks(
        db_name,
        tenant_id=tenant_id,
        variant_ids=variant_ids,
    )


async def _release_order_lines_from_warehouses(db_name: str, *, tenant_id: str, order, order_lines: list, actor_user_id: str) -> None:

# Removed JIT call
    touched_variant_ids: list[str] = []
    for line in order_lines:
        outstanding_quantity = max(line.get("quantity", 0) - line.get("fulfilled_quantity", 0), 0)
        allocated_wh_id = line.get("allocated_warehouse_id")
        if outstanding_quantity <= 0 or not allocated_wh_id:
            continue
        stock = await commerce_repository.get_warehouse_stock(db_name,
            warehouse_id=allocated_wh_id,
            variant_id=line["variant_id"])
        if stock is None:
            raise ConflictError("Allocated warehouse stock record is missing for order line release.")
        current_res = stock.get("reserved_quantity", 0)
        if current_res < outstanding_quantity:
            raise ConflictError("Warehouse reserved stock is lower than the order release quantity.")
        
        new_res = current_res - outstanding_quantity
        await commerce_repository.update_warehouse_stock(db_name, stock_id=stock["id"], data={"reserved_quantity": new_res})

        await commerce_repository.create_stock_ledger_entry(db_name,
            warehouse_id=allocated_wh_id,
            variant_id=line["variant_id"],
            entry_type="release",
            quantity_delta=0,
            balance_after=stock.get("on_hand_quantity", 0),
            reserved_after=new_res,
            reference_type="commerce_order",
            reference_id=order["id"],
            notes=f"Released reserved stock for cancelled order {order['id']}.",
            recorded_by_user_id=actor_user_id)
        touched_variant_ids.append(line["variant_id"])
    await _sync_variant_inventory_from_stocks(
        db_name,
        tenant_id=tenant_id,
        variant_ids=touched_variant_ids,
    )


async def _mark_order_fulfillment_state(db_name: str, *, tenant_id: str, order_lines: list, order) -> None:

# Removed JIT call
    if order_lines and all(line.get("fulfilled_quantity", 0) >= line.get("quantity", 0) for line in order_lines):
        await commerce_repository.update_order(db_name, order_id=order["id"], data={"status": "fulfilled"})


async def _delivered_quantities_by_order_line(db_name: str, *, tenant_id: str, order_id: str) -> dict[str, int]:

# Removed JIT call
    fulfillments = await commerce_repository.list_fulfillments(db_name, order_id=order_id)
    delivered_fulfillment_ids = [item["id"] for item in fulfillments if item.get("status") == "delivered"]
    delivered_quantities: dict[str, int] = defaultdict(int)
    if not delivered_fulfillment_ids:
        return delivered_quantities
    fulfillment_lines = await commerce_repository.list_fulfillment_lines(db_name,
        fulfillment_ids=delivered_fulfillment_ids)
    for line in fulfillment_lines:
        delivered_quantities[line["order_line_id"]] += line.get("quantity", 0)
    return delivered_quantities


async def _active_return_quantities_by_order_line(db_name: str, *, tenant_id: str, order_id: str, exclude_return_id: str | None = None) -> dict[str, int]:

# Removed JIT call
    return_requests = await commerce_repository.list_returns(db_name, order_id=order_id)
    active_returns = [
        item
        for item in return_requests
        if item.get("status") not in {"rejected", "cancelled"} and item["id"] != exclude_return_id
    ]
    active_return_ids = [item["id"] for item in active_returns]
    returned_quantities: dict[str, int] = defaultdict(int)
    if not active_return_ids:
        return returned_quantities
    return_lines = await commerce_repository.list_return_lines(db_name,
        return_ids=active_return_ids)
    for line in return_lines:
        returned_quantities[line["order_line_id"]] += line.get("quantity", 0)
    return returned_quantities


async def _resolve_restock_warehouse_for_line(db_name: str, *, tenant_id: str, order_line):

# Removed JIT call
    allocated_wh_id = order_line.get("allocated_warehouse_id")
    if allocated_wh_id:
        warehouse = await commerce_repository.get_warehouse(db_name,
            warehouse_id=allocated_wh_id)
        if warehouse is not None and warehouse.get("status") == "active":
            return warehouse

    active_default_warehouse = next(
        (
            item
            for item in await commerce_repository.list_warehouses(db_name)
            if item.get("is_default") and item.get("status") == "active"
        ),
        None)
    if active_default_warehouse is not None:
        return active_default_warehouse
    raise ConflictError("No active warehouse is available to receive returned stock.")


async def _restock_return_inventory(db_name: str, *, tenant_id: str, return_request, return_lines: list, order_line_lookup: dict[str, Any], actor_user_id: str) -> None:

# Removed JIT call
    touched_variant_ids: list[str] = []
    for line in return_lines:
        if not line.get("restock_on_receive"):
            continue
        order_line = order_line_lookup.get(line["order_line_id"])
        if order_line is None:
            raise ConflictError("Return line references an order line that no longer exists.")
        warehouse = await _resolve_restock_warehouse_for_line(
            db_name,
            tenant_id=tenant_id,
            order_line=order_line,
        )
        stock = await commerce_repository.get_warehouse_stock(db_name,
            warehouse_id=warehouse["id"],
            variant_id=line["variant_id"])
        if stock is None:
            stock = await commerce_repository.create_warehouse_stock(db_name,
                warehouse_id=warehouse["id"],
                variant_id=line["variant_id"],
                on_hand_quantity=0,
                reserved_quantity=0,
                low_stock_threshold=0)
        
        current_on_hand = stock.get("on_hand_quantity", 0)
        current_reserved = stock.get("reserved_quantity", 0)
        new_on_hand = current_on_hand + line.get("quantity", 0)
        
        await commerce_repository.update_warehouse_stock(db_name, stock_id=stock["id"], data={"on_hand_quantity": new_on_hand})

        await commerce_repository.create_stock_ledger_entry(db_name,
            warehouse_id=warehouse["id"],
            variant_id=line["variant_id"],
            entry_type="restock",
            quantity_delta=line.get("quantity", 0),
            balance_after=new_on_hand,
            reserved_after=current_reserved,
            reference_type="commerce_return",
            reference_id=return_request["id"],
            notes=f"Restocked inventory from return {return_request.get('return_number')}.",
            recorded_by_user_id=actor_user_id)
        touched_variant_ids.append(line["variant_id"])
    await _sync_variant_inventory_from_stocks(
        db_name,
        tenant_id=tenant_id,
        variant_ids=touched_variant_ids,
    )

