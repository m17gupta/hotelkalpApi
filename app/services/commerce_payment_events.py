from datetime import UTC, datetime
from hashlib import sha256
import json
from typing import Any

from bson import ObjectId
from pymongo.errors import DuplicateKeyError

from app.core.config import get_settings
from app.db.mongo import get_runtime_motor_database
from app.services.commerce_inventory import consume_order_inventory, release_order_inventory
from app.services.errors import ConflictError, NotFoundError, ValidationError
from app.utils.payment.base import NormalizedPaymentEvent, PaymentEventType


def _db(db_name: str):
    return get_runtime_motor_database(get_settings(), database_name=db_name)


def _identifier(value: str) -> Any:
    try:
        return ObjectId(value)
    except Exception:
        return value


async def _resolve_order(db_name: str, event: NormalizedPaymentEvent) -> tuple[dict[str, Any], dict[str, Any] | None]:
    database = _db(db_name)
    intent = None
    if event.gateway_order_id:
        intent = await database["commerce_payment_intents"].find_one({"gatewayOrderId": event.gateway_order_id})
    order = None
    if intent:
        order = await database["commerce_orders"].find_one({"_id": _identifier(str(intent["orderId"]))})
    if not order and event.internal_order_id:
        order = await database["commerce_orders"].find_one({"orderNumber": event.internal_order_id})
        if not order:
            order = await database["commerce_orders"].find_one({"_id": _identifier(event.internal_order_id)})
    if not order:
        raise NotFoundError("Webhook does not reference a known tenant order")
    return order, intent


def _validate_money(order: dict[str, Any], event: NormalizedPaymentEvent, *, refund: bool = False) -> int:
    if event.amount is None or event.amount < 0:
        raise ValidationError("Webhook amount is missing or invalid")
    if event.currency and event.currency.upper() != str(order.get("currency", "")).upper():
        raise ConflictError("Webhook currency does not match the order")
    amount = int(event.amount)
    if refund:
        refundable = int(order.get("paid_minor", order.get("total_minor", 0))) - int(order.get("refunded_minor", 0))
        if amount > refundable:
            raise ConflictError("Webhook refund exceeds the remaining paid amount")
    elif amount != int(order.get("total_minor", 0)):
        raise ConflictError("Webhook payment amount does not match the order total")
    return amount


async def process_payment_event(*, db_name: str, event: NormalizedPaymentEvent, provider: str) -> dict[str, Any]:
    database = _db(db_name)
    event_id = event.event_id or sha256(json.dumps(event.raw, sort_keys=True).encode()).hexdigest()
    events = database["commerce_webhook_events"]
    await events.create_index([("provider", 1), ("eventId", 1)], unique=True, name="commerce_webhook_event_unique")
    existing = await events.find_one({"provider": provider, "eventId": event_id})
    if existing:
        if existing.get("status") == "processed":
            return {"success": True, "status": "duplicate", "eventId": event_id}
        if existing.get("status") != "failed":
            return {"success": True, "status": "processing", "eventId": event_id}
        claimed = await events.update_one(
            {"provider": provider, "eventId": event_id, "status": "failed"},
            {"$set": {"status": "processing", "retriedAt": datetime.now(UTC)}, "$inc": {"attempts": 1}},
        )
        if claimed.matched_count != 1:
            return {"success": True, "status": "processing", "eventId": event_id}
    try:
        await events.insert_one({"provider": provider, "eventId": event_id, "status": "processing", "receivedAt": datetime.now(UTC)})
    except DuplicateKeyError:
        return {"success": True, "status": "duplicate", "eventId": event_id}

    try:
        order, intent = await _resolve_order(db_name, event)
        order_id = str(order["_id"])
        tenant_id = str(order.get("tenant_id") or order.get("tenantId") or "")
        now = datetime.now(UTC)
        update: dict[str, Any]
        if event.event_type == PaymentEventType.PAYMENT_SUCCESS:
            amount = _validate_money(order, event)
            if order.get("paymentStatus") in {"paid", "partially_refunded", "refunded"}:
                if int(order.get("paid_minor", 0)) != amount:
                    raise ConflictError("A different payment is already recorded for this order")
                update = {"updatedAt": now}
            elif order.get("inventory_released", False):
                raise ConflictError("Payment succeeded after inventory was released; manual reconciliation is required")
            else:
                if order.get("inventoryReservationIds"):
                    consumed = await consume_order_inventory(db_name=db_name, tenant_id=tenant_id, order_id=order_id)
                    if consumed < 1:
                        raise ConflictError("Payment succeeded without an active inventory reservation")
                from app.services.commerce_order_state import transition_order_status, set_payment_status
                await transition_order_status(
                    db_name=db_name,
                    order_id=order_id,
                    to_status="confirmed",
                    actor={"type": "webhook", "id": provider},
                    reason=f"Payment captured via {provider} ({event.transaction_id})",
                )
                await set_payment_status(
                    db_name=db_name,
                    order_id=order_id,
                    to_status="paid",
                    actor={"type": "webhook", "id": provider},
                    reason=f"Payment captured ({event.transaction_id})",
                    payment_fields={
                        "paid_minor": amount,
                        "balance_minor": 0,
                        "paidAt": now.isoformat(),
                        "inventory_reserved": False,
                        "inventory_consumed": bool(order.get("inventoryReservationIds")),
                    },
                )
                try:
                    await database["commerce_payments"].create_index(
                        [("provider", 1), ("providerEventId", 1)],
                        unique=True,
                        name="commerce_payment_event_unique",
                        sparse=True,
                    )
                except Exception:
                    pass
                await database["commerce_payments"].insert_one({
                    "order_id": order_id, "amount_minor": amount, "currency": order["currency"],
                    "provider": provider, "payment_method": event.payment_method or provider,
                    "status": "captured", "reference": event.transaction_id,
                    "providerEventId": event_id, "received_at": now.isoformat(), "recorded_by_user_id": "provider-webhook",
                    "createdAt": now, "updatedAt": now,
                })
        elif event.event_type == PaymentEventType.PAYMENT_FAILED:
            if order.get("paymentStatus") in {"paid", "partially_refunded", "refunded"}:
                raise ConflictError("A failure event cannot replace a captured payment")
            await release_order_inventory(db_name=db_name, tenant_id=tenant_id, order_id=order_id, reason="payment_failed")
            from app.services.commerce_order_state import transition_order_status, set_payment_status
            await transition_order_status(
                db_name=db_name,
                order_id=order_id,
                to_status="payment_failed",
                actor={"type": "webhook", "id": provider},
                reason=event.failure_reason or "Payment failed",
            )
            await set_payment_status(
                db_name=db_name,
                order_id=order_id,
                to_status="failed",
                actor={"type": "webhook", "id": provider},
                reason=event.failure_reason or "Payment failed",
                payment_fields={
                    "inventory_reserved": False,
                    "paymentFailureReason": event.failure_reason,
                },
            )
        elif event.event_type == PaymentEventType.REFUND_PROCESSED:
            if int(order.get("paid_minor", 0)) <= 0:
                raise ConflictError("A refund cannot be recorded before a captured payment")
            amount = _validate_money(order, event, refund=True)
            refunded = int(order.get("refunded_minor", 0)) + amount
            paid = int(order.get("paid_minor", order.get("total_minor", 0)))
            from app.services.commerce_order_state import set_payment_status
            target_payment_status = "refunded" if refunded == paid else "partially_refunded"
            await set_payment_status(
                db_name=db_name,
                order_id=order_id,
                to_status=target_payment_status,
                actor={"type": "webhook", "id": provider},
                reason=f"Refund processed ({event.transaction_id})",
                payment_fields={
                    "refunded_minor": refunded,
                    "balance_minor": max(0, paid - refunded),
                },
            )
            pending_refund = await database["commerce_refunds"].find_one({
                "order_id": order_id,
                "provider": provider,
                "status": {"$in": ["requested", "processing", "requires_action"]},
                "amount_minor": amount,
            }, sort=[("createdAt", 1)])
            refund_update = {
                "reference": event.transaction_id,
                "providerEventId": event_id,
                "status": "succeeded",
                "refunded_at": now.isoformat(),
                "updatedAt": now,
            }
            if pending_refund:
                await database["commerce_refunds"].update_one(
                    {"_id": pending_refund["_id"]}, {"$set": refund_update}
                )
            else:
                await database["commerce_refunds"].insert_one({
                    "order_id": order_id, "amount_minor": amount, "currency": order["currency"],
                    "provider": provider, "createdAt": now, **refund_update,
                })

        if intent:
            intent_status = "succeeded" if event.event_type == PaymentEventType.PAYMENT_SUCCESS else "failed" if event.event_type == PaymentEventType.PAYMENT_FAILED else intent.get("status")
            await database["commerce_payment_intents"].update_one({"_id": intent["_id"]}, {"$set": {"status": intent_status, "updatedAt": now}})
        await events.update_one({"provider": provider, "eventId": event_id}, {"$set": {"status": "processed", "orderId": order_id, "processedAt": now}})
        return {"success": True, "status": "processed", "eventId": event_id, "orderId": order_id}
    except Exception as exc:
        await events.update_one({"provider": provider, "eventId": event_id}, {"$set": {"status": "failed", "error": str(exc), "failedAt": datetime.now(UTC)}})
        raise
