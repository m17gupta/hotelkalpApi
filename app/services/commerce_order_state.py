from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Dict, List, Optional, Set
from bson import ObjectId
from pymongo import ReturnDocument

from app.core.config import get_settings
from app.db.mongo import get_runtime_motor_database
from app.services.errors import ConflictError, NotFoundError, ValidationError

# Valid Order Lifecycle Statuses
ORDER_STATUS_PENDING_PAYMENT = "pending_payment"
ORDER_STATUS_CONFIRMED = "confirmed"
ORDER_STATUS_PROCESSING = "processing"
ORDER_STATUS_COMPLETED = "completed"
ORDER_STATUS_CANCELLED = "cancelled"
ORDER_STATUS_PAYMENT_FAILED = "payment_failed"

VALID_ORDER_STATUSES: Set[str] = {
    ORDER_STATUS_PENDING_PAYMENT,
    ORDER_STATUS_CONFIRMED,
    ORDER_STATUS_PROCESSING,
    ORDER_STATUS_COMPLETED,
    ORDER_STATUS_CANCELLED,
    ORDER_STATUS_PAYMENT_FAILED,
}

# Valid Payment Statuses
PAYMENT_STATUS_PENDING = "pending"
PAYMENT_STATUS_AUTHORIZED = "authorized"
PAYMENT_STATUS_PAID = "paid"
PAYMENT_STATUS_PARTIALLY_REFUNDED = "partially_refunded"
PAYMENT_STATUS_REFUNDED = "refunded"
PAYMENT_STATUS_FAILED = "failed"
PAYMENT_STATUS_VOID = "void"

VALID_PAYMENT_STATUSES: Set[str] = {
    PAYMENT_STATUS_PENDING,
    PAYMENT_STATUS_AUTHORIZED,
    PAYMENT_STATUS_PAID,
    PAYMENT_STATUS_PARTIALLY_REFUNDED,
    PAYMENT_STATUS_REFUNDED,
    PAYMENT_STATUS_FAILED,
    PAYMENT_STATUS_VOID,
}

# Valid Derived Fulfillment Statuses
FULFILLMENT_STATUS_UNFULFILLED = "unfulfilled"
FULFILLMENT_STATUS_PARTIALLY_FULFILLED = "partially_fulfilled"
FULFILLMENT_STATUS_FULFILLED = "fulfilled"
FULFILLMENT_STATUS_PARTIALLY_DELIVERED = "partially_delivered"
FULFILLMENT_STATUS_DELIVERED = "delivered"
FULFILLMENT_STATUS_RETURNED = "returned"

VALID_FULFILLMENT_STATUSES: Set[str] = {
    FULFILLMENT_STATUS_UNFULFILLED,
    FULFILLMENT_STATUS_PARTIALLY_FULFILLED,
    FULFILLMENT_STATUS_FULFILLED,
    FULFILLMENT_STATUS_PARTIALLY_DELIVERED,
    FULFILLMENT_STATUS_DELIVERED,
    FULFILLMENT_STATUS_RETURNED,
}

# State machine transition rules:
# Map of target_status -> Set of allowed from_statuses
ALLOWED_STATUS_TRANSITIONS: Dict[str, Set[str]] = {
    ORDER_STATUS_PENDING_PAYMENT: {ORDER_STATUS_PAYMENT_FAILED},
    ORDER_STATUS_CONFIRMED: {ORDER_STATUS_PENDING_PAYMENT, "placed"},
    ORDER_STATUS_PAYMENT_FAILED: {ORDER_STATUS_PENDING_PAYMENT},
    ORDER_STATUS_PROCESSING: {ORDER_STATUS_CONFIRMED, "placed"},
    ORDER_STATUS_COMPLETED: {ORDER_STATUS_PROCESSING},
    ORDER_STATUS_CANCELLED: {
        ORDER_STATUS_PENDING_PAYMENT,
        ORDER_STATUS_PAYMENT_FAILED,
        ORDER_STATUS_CONFIRMED,
        ORDER_STATUS_PROCESSING,
        "placed",
    },
}

# Allowed actors per transition: (from_status, to_status) -> allowed actor types
ALLOWED_TRANSITION_ACTORS: Dict[tuple[str, str], Set[str]] = {
    (ORDER_STATUS_PENDING_PAYMENT, ORDER_STATUS_CONFIRMED): {"webhook", "system", "operator"},
    (ORDER_STATUS_PENDING_PAYMENT, ORDER_STATUS_PAYMENT_FAILED): {"webhook", "system"},
    (ORDER_STATUS_PENDING_PAYMENT, ORDER_STATUS_CANCELLED): {"customer", "operator", "system"},
    (ORDER_STATUS_PAYMENT_FAILED, ORDER_STATUS_PENDING_PAYMENT): {"customer", "system"},
    (ORDER_STATUS_PAYMENT_FAILED, ORDER_STATUS_CANCELLED): {"customer", "operator", "system"},
    (ORDER_STATUS_CONFIRMED, ORDER_STATUS_PROCESSING): {"system", "operator"},
    (ORDER_STATUS_CONFIRMED, ORDER_STATUS_CANCELLED): {"customer", "operator"},
    (ORDER_STATUS_PROCESSING, ORDER_STATUS_CANCELLED): {"operator"},
    (ORDER_STATUS_PROCESSING, ORDER_STATUS_COMPLETED): {"system"},
    ("placed", ORDER_STATUS_CANCELLED): {"customer", "operator", "system"},
    ("placed", ORDER_STATUS_CONFIRMED): {"webhook", "system", "operator"},
    ("placed", ORDER_STATUS_PROCESSING): {"system", "operator"},
}


def _to_object_id(val: Any) -> Any:
    if isinstance(val, ObjectId):
        return val
    try:
        return ObjectId(str(val))
    except Exception:
        return val


def _order_filter(order_id: Any) -> dict:
    oid = _to_object_id(order_id)
    return {"$or": [{"_id": oid}, {"_id": str(order_id)}, {"id": str(order_id)}]}


async def get_order_by_id(db_name: str, order_id: str) -> dict:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    doc = await db["commerce_orders"].find_one(_order_filter(order_id))
    if not doc:
        raise NotFoundError(f"Order '{order_id}' not found")
    return doc


def get_available_actions(order: dict, actor_role: Optional[str] = None) -> dict[str, bool]:
    """Compute available actions for an order based on current state and actor role.
    
    Roles:
    - Operator: platform_owner, agency_admin, tenant_admin, operator
    - Customer: customer, authenticated user, guest
    """
    is_operator_user = actor_role in {
        "platform_owner",
        "agency_admin",
        "tenant_admin",
        "tenant_editor",
        "operator",
        "support",
    } or actor_role is None  # Defaults to operator if not specified in admin context

    status = str(order.get("status") or "")
    payment_status = str(order.get("paymentStatus") or order.get("payment_status") or "")
    fulfillment_status = str(order.get("fulfillmentStatus") or "")
    payment_method = str(order.get("paymentMethod") or (order.get("payment") or {}).get("method") or "").lower()
    is_cod = payment_method in {"cod", "cash_on_delivery", "cash"}

    # Cancellation check
    can_cancel = False
    if is_operator_user:
        if status in {ORDER_STATUS_PENDING_PAYMENT, ORDER_STATUS_PAYMENT_FAILED, ORDER_STATUS_CONFIRMED}:
            can_cancel = True
        elif status == ORDER_STATUS_PROCESSING:
            # Operator can only cancel if no shipment has been shipped
            can_cancel = fulfillment_status not in {
                FULFILLMENT_STATUS_FULFILLED,
                FULFILLMENT_STATUS_PARTIALLY_DELIVERED,
                FULFILLMENT_STATUS_DELIVERED,
            }
    else:
        # Customer can cancel only in pending_payment, payment_failed, confirmed
        if status in {ORDER_STATUS_PENDING_PAYMENT, ORDER_STATUS_PAYMENT_FAILED, ORDER_STATUS_CONFIRMED}:
            can_cancel = True

    # Record COD payment: operator only, COD order, confirmed/processing/completed, not yet paid
    can_record_cod = (
        is_operator_user
        and is_cod
        and payment_status != PAYMENT_STATUS_PAID
        and status in {ORDER_STATUS_CONFIRMED, ORDER_STATUS_PROCESSING, ORDER_STATUS_COMPLETED}
    )

    # Issue invoice: operator only, confirmed or processing, invoice not yet issued
    has_invoice = bool(order.get("invoice_id") or order.get("invoice_number"))
    can_issue_invoice = (
        is_operator_user
        and not has_invoice
        and status in {ORDER_STATUS_CONFIRMED, ORDER_STATUS_PROCESSING}
    )

    # Ship: operator only, order in confirmed or processing
    can_ship = (
        is_operator_user
        and status in {ORDER_STATUS_CONFIRMED, ORDER_STATUS_PROCESSING}
        and fulfillment_status in {FULFILLMENT_STATUS_UNFULFILLED, FULFILLMENT_STATUS_PARTIALLY_FULFILLED}
    )

    # Mark shipment delivered: operator only, if fulfillment status is fulfilled/partially_delivered
    can_mark_delivered = (
        is_operator_user
        and fulfillment_status in {FULFILLMENT_STATUS_FULFILLED, FULFILLMENT_STATUS_PARTIALLY_DELIVERED}
    )

    # Retry payment: customer only, when payment failed
    can_retry_payment = (
        not is_operator_user
        and status == ORDER_STATUS_PAYMENT_FAILED
    )

    # Return: customer or operator when completed or delivered
    can_return = (
        status == ORDER_STATUS_COMPLETED
        or fulfillment_status in {FULFILLMENT_STATUS_DELIVERED, FULFILLMENT_STATUS_PARTIALLY_DELIVERED}
    )

    # Shipping actions
    can_buy_label = can_ship and order.get('fulfillmentMethod') != 'pickup'
    can_void_label = is_operator_user and status in {ORDER_STATUS_CONFIRMED, ORDER_STATUS_PROCESSING}
    can_retry_push = is_operator_user and order.get("shipstation_sync_status") in {"failed", "pending"}

    return {
        "cancel": can_cancel,
        "record_cod_payment": can_record_cod,
        "issue_invoice": can_issue_invoice,
        "ship": can_ship,
        "buy_label": can_buy_label,
        "void_label": can_void_label,
        "retry_push_shipping": can_retry_push,
        "mark_shipment_delivered": can_mark_delivered,
        "retry_payment": can_retry_payment,
        "return": can_return,
    }


def normalize_actor_type(actor_type: Optional[str]) -> str:
    raw = (actor_type or "system").lower().strip()
    if raw in {
        "platform_owner",
        "agency_admin",
        "tenant_admin",
        "tenant_editor",
        "operator",
        "support",
        "admin",
    }:
        return "operator"
    if raw in {"customer", "client", "buyer", "user"}:
        return "customer"
    if raw in {"webhook"}:
        return "webhook"
    if raw in {"system"}:
        return "system"
    return raw


async def transition_order_status(
    db_name: str,
    order_id: str,
    to_status: str,
    actor: dict[str, Any],
    reason: Optional[str] = None,
    extra_updates: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Atomically transition order lifecycle status according to the state machine.
    
    actor: {"type": "customer"|"operator"|"system"|"webhook", "id": str}
    """
    if to_status not in VALID_ORDER_STATUSES:
        raise ValidationError(
            f"Invalid target order status '{to_status}'. Must be one of: {sorted(VALID_ORDER_STATUSES)}"
        )

    actor_type = normalize_actor_type(actor.get("type"))
    actor_id = str(actor.get("id") or "system")

    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    current_order = await get_order_by_id(db_name, order_id)
    current_status = str(current_order.get("status") or "")

    # Terminal state check
    if current_status in {ORDER_STATUS_COMPLETED, ORDER_STATUS_CANCELLED}:
        raise ConflictError(
            f"Order '{order_id}' is in terminal status '{current_status}' and cannot transition to '{to_status}'."
        )

    # Idempotent no-op check
    if current_status == to_status:
        return current_order

    allowed_from = ALLOWED_STATUS_TRANSITIONS.get(to_status, set())
    if current_status not in allowed_from:
        allowed_next = [s for s, valid_from in ALLOWED_STATUS_TRANSITIONS.items() if current_status in valid_from]
        raise ConflictError(
            f"Cannot transition order '{order_id}' from '{current_status}' to '{to_status}'. "
            f"Allowed next statuses from '{current_status}': {sorted(allowed_next)}"
        )

    # Actor authorization check
    allowed_actors = ALLOWED_TRANSITION_ACTORS.get((current_status, to_status), set())
    if allowed_actors and actor_type not in allowed_actors:
        raise ConflictError(
            f"Actor type '{actor_type}' is not authorized to transition order from '{current_status}' to '{to_status}'. "
            f"Allowed actor types: {sorted(allowed_actors)}"
        )

    # Specific guard: processing -> cancelled only if no shipment has been shipped
    if current_status == ORDER_STATUS_PROCESSING and to_status == ORDER_STATUS_CANCELLED:
        active_shipments = await db["commerce_shipments"].count_documents({
            "fulfillment_id": {
                "$in": [
                    str(f["_id"])
                    for f in await db["commerce_fulfillments"].find({
                        "order_id": str(order_id),
                        "status": {"$ne": "cancelled"},
                    }).to_list(100)
                ]
            },
            "status": {
                "$in": [
                    "shipped", "label_created", "in_transit",
                    "out_for_delivery", "delivery_attempted",
                    "exception", "delivered",
                ]
            },
        })
        if active_shipments > 0:
            raise ConflictError(
                f"Order '{order_id}' cannot be cancelled because {active_shipments} shipment(s) have already shipped."
            )

    now = datetime.now(UTC)
    history_entry = {
        "field": "status",
        "from": current_status,
        "to": to_status,
        "actor_type": actor_type,
        "actor_id": actor_id,
        "reason": reason,
        "at": now.isoformat(),
    }

    set_fields: dict[str, Any] = {
        "status": to_status,
        "updatedAt": now,
    }
    if extra_updates:
        set_fields.update(extra_updates)

    # Atomic find_one_and_update filtering on current status
    oid = _to_object_id(order_id)
    update_filter = {
        "$or": [{"_id": oid}, {"_id": str(order_id)}, {"id": str(order_id)}],
        "status": current_status,
    }
    update_doc = {
        "$set": set_fields,
        "$push": {"statusHistory": history_entry},
    }

    updated_order = await db["commerce_orders"].find_one_and_update(
        update_filter,
        update_doc,
        return_document=ReturnDocument.AFTER,
    )

    if not updated_order:
        # State changed concurrently
        refreshed = await db["commerce_orders"].find_one(_order_filter(order_id))
        refreshed_status = refreshed.get("status") if refreshed else "unknown"
        raise ConflictError(
            f"Order transition conflict on '{order_id}'. Expected status '{current_status}', but current status is '{refreshed_status}'."
        )

    # Trigger background non-blocking ShipStation sync on order confirmation (Mode B)
    if to_status == ORDER_STATUS_CONFIRMED and not bool(updated_order.get("isTest")):
        try:
            import asyncio
            from app.services.commerce_shipping import push_order_to_shipstation
            asyncio.create_task(push_order_to_shipstation(db_name=db_name, order_id=str(order_id)))
        except Exception:
            pass

    # Trigger background email notifications for lifecycle events
    if to_status == ORDER_STATUS_CONFIRMED:
        try:
            from app.services.commerce_order_emails import trigger_order_email
            trigger_order_email(db_name, updated_order, "order_confirmed")
        except Exception:
            pass
    elif to_status == ORDER_STATUS_COMPLETED:
        try:
            from app.services.commerce_order_emails import trigger_order_email
            trigger_order_email(db_name, updated_order, "order_delivered")
        except Exception:
            pass
    elif to_status == ORDER_STATUS_CANCELLED:
        try:
            from app.services.commerce_order_emails import trigger_order_email
            trigger_order_email(db_name, updated_order, "order_cancelled", extra_context={"reason": reason})
        except Exception:
            pass

    return updated_order


async def set_payment_status(
    db_name: str,
    order_id: str,
    to_status: str,
    actor: dict[str, Any],
    reason: Optional[str] = None,
    payment_fields: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Atomically update order paymentStatus and statusHistory."""
    if to_status not in VALID_PAYMENT_STATUSES:
        raise ValidationError(
            f"Invalid target payment status '{to_status}'. Must be one of: {sorted(VALID_PAYMENT_STATUSES)}"
        )

    actor_type = normalize_actor_type(actor.get("type"))
    actor_id = str(actor.get("id") or "system")

    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    current_order = await get_order_by_id(db_name, order_id)
    current_payment_status = str(current_order.get("paymentStatus") or current_order.get("payment_status") or "pending")

    if current_payment_status == to_status and not payment_fields:
        return current_order

    now = datetime.now(UTC)
    history_entry = {
        "field": "paymentStatus",
        "from": current_payment_status,
        "to": to_status,
        "actor_type": actor_type,
        "actor_id": actor_id,
        "reason": reason,
        "at": now.isoformat(),
    }

    set_fields: dict[str, Any] = {
        "paymentStatus": to_status,
        "payment_status": to_status,
        "updatedAt": now,
    }
    if payment_fields:
        set_fields.update(payment_fields)

    oid = _to_object_id(order_id)
    update_filter = {
        "$or": [{"_id": oid}, {"_id": str(order_id)}, {"id": str(order_id)}],
    }
    update_doc = {
        "$set": set_fields,
        "$push": {"statusHistory": history_entry},
    }

    updated = await db["commerce_orders"].find_one_and_update(
        update_filter,
        update_doc,
        return_document=ReturnDocument.AFTER,
    )

    if not updated:
        raise NotFoundError(f"Order '{order_id}' not found")

    return updated


async def recompute_fulfillment_status(
    db_name: str,
    order_id: str,
    actor: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Recompute the derived fulfillmentStatus from active fulfillments and shipments."""
    actor = actor or {"type": "system", "id": "system"}
    actor_type = str(actor.get("type") or "system")
    actor_id = str(actor.get("id") or "system")

    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    order = await get_order_by_id(db_name, order_id)

    ordered_items = {
        str(item.get("orderLineId")): int(item.get("quantity", 0))
        for item in order.get("items") or []
        if item.get("orderLineId")
    }
    total_ordered_qty = sum(ordered_items.values())

    active_fulfillments = await db["commerce_fulfillments"].find({
        "order_id": str(order_id),
        "status": {"$ne": "cancelled"},
    }).to_list(1000)

    if not active_fulfillments:
        # Check if full return occurred
        returns = await db["commerce_returns"].find({
            "order_id": str(order_id),
            "status": "completed",
        }).to_list(100)
        derived = FULFILLMENT_STATUS_RETURNED if returns else FULFILLMENT_STATUS_UNFULFILLED
    else:
        fulfillment_ids = [str(f["_id"]) for f in active_fulfillments]
        shipments = await db["commerce_shipments"].find({
            "fulfillment_id": {"$in": fulfillment_ids},
            "status": {"$ne": "cancelled"},
        }).to_list(1000)
        shipment_by_f_id = {str(s["fulfillment_id"]): s for s in shipments}

        lines = await db["commerce_fulfillment_lines"].find({
            "fulfillment_id": {"$in": fulfillment_ids},
        }).to_list(2000)

        qty_fulfilled = 0
        qty_shipped = 0
        qty_delivered = 0

        for line in lines:
            q = int(line.get("quantity", 0))
            qty_fulfilled += q
            f_id = str(line.get("fulfillment_id"))
            shipment = shipment_by_f_id.get(f_id)
            dispatched_statuses = {
                "shipped", "label_created", "in_transit",
                "out_for_delivery", "delivery_attempted", "exception", "delivered",
            }
            if shipment:
                s_status = str(shipment.get("status") or "")
                if s_status in dispatched_statuses:
                    qty_shipped += q
                if s_status == "delivered":
                    qty_delivered += q
            else:
                f_doc = next((f for f in active_fulfillments if str(f["_id"]) == f_id), None)
                if f_doc:
                    f_status = str(f_doc.get("status") or "")
                    if f_status in dispatched_statuses:
                        qty_shipped += q
                    if f_status == "delivered":
                        qty_delivered += q

        if total_ordered_qty > 0 and qty_delivered >= total_ordered_qty:
            derived = FULFILLMENT_STATUS_DELIVERED
        elif qty_delivered > 0:
            derived = FULFILLMENT_STATUS_PARTIALLY_DELIVERED
        elif total_ordered_qty > 0 and qty_shipped >= total_ordered_qty:
            derived = FULFILLMENT_STATUS_FULFILLED
        elif qty_shipped > 0 or qty_fulfilled > 0:
            derived = FULFILLMENT_STATUS_PARTIALLY_FULFILLED
        else:
            derived = FULFILLMENT_STATUS_UNFULFILLED

    current_fulfillment_status = str(
        order.get("fulfillmentStatus") or order.get("fulfillment_status") or FULFILLMENT_STATUS_UNFULFILLED
    )

    now = datetime.now(UTC)
    if derived != current_fulfillment_status:
        history_entry = {
            "field": "fulfillmentStatus",
            "from": current_fulfillment_status,
            "to": derived,
            "actor_type": actor_type,
            "actor_id": actor_id,
            "reason": "Derived from fulfillment/shipment activity",
            "at": now.isoformat(),
        }
        set_dict: dict[str, Any] = {
            "fulfillmentStatus": derived,
            "fulfillment_status": derived,
            "updatedAt": now,
        }
        if derived == FULFILLMENT_STATUS_DELIVERED:
            set_dict["delivered_at"] = now.isoformat()

        oid = _to_object_id(order_id)
        update_filter = {
            "$or": [{"_id": oid}, {"_id": str(order_id)}, {"id": str(order_id)}],
        }
        order = await db["commerce_orders"].find_one_and_update(
            update_filter,
            {"$set": set_dict, "$push": {"statusHistory": history_entry}},
            return_document=ReturnDocument.AFTER,
        )

    # Automatic state transitions triggered by fulfillment status changes:
    # 1. processing -> completed when fulfillment becomes delivered (COD paymentStatus stays pending)
    if derived == FULFILLMENT_STATUS_DELIVERED and str(order.get("status") or "") == ORDER_STATUS_PROCESSING:
        order = await transition_order_status(
            db_name=db_name,
            order_id=order_id,
            to_status=ORDER_STATUS_COMPLETED,
            actor={"type": "system", "id": "fulfillment-delivered-trigger"},
            reason="All fulfillments delivered",
        )

    return order
