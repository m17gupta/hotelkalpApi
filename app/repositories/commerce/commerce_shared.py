"""Shared commerce repository functions that span multiple entities.

These functions are kept here as they couple multiple entity operations (e.g., order
processing touches orders, inventory, payments). They will be gradually decomposed
as the refactoring matures.
"""
from collections import Counter, defaultdict
from datetime import UTC, datetime
from typing import Any
import json
import hashlib

from sqlalchemy.orm import Session
from app.repositories.base import MongoRepository
from app.repositories.commerce.orders import create_order as repo_create_order
from app.repositories.commerce.orders import get_order_by_id as repo_get_order
from app.repositories.commerce.stock import (
    adjust_stock as repo_adjust_stock,
    list_stock_levels as repo_list_stock_levels,
)
from app.repositories.commerce.invoices import create_invoice as repo_create_invoice
from app.services.errors import ValidationError


async def process_order(*, db_name: str, event: Any, provider: str) -> dict[str, Any]:
    """Process a payment event and update order status accordingly."""
    from app.utils.payment.base import PaymentEventType

    event_type = event.event_type

    if event_type == PaymentEventType.PAYMENT_SUCCEEDED:
        return await _handle_payment_succeeded(db_name, event, provider)

    if event_type == PaymentEventType.PAYMENT_FAILED:
        return await _handle_payment_failed(db_name, event, provider)

    if event_type == PaymentEventType.REFUND_SUCCEEDED:
        return await _handle_refund_succeeded(db_name, event, provider)

    raise ValueError(f"Unhandled payment event type: {event_type}")


async def _handle_payment_succeeded(db_name: str, event: Any, provider: str) -> dict[str, Any]:
    order = await repo_get_order(db_name, event.order_id)
    if not order:
        raise ValidationError(f"Order {event.order_id} not found")

    order_repo = MongoRepository(db_name, "CommerceOrder")
    await order_repo.update(event.order_id, {
        "payment_status": "paid",
        "status": "placed",
        "paid_minor": event.amount_minor,
        "balance_minor": max(0, order.get("total_minor", 0) - event.amount_minor),
        "updatedAt": datetime.now(UTC),
    })
    return {"success": True, "message": "Payment recorded"}


async def _handle_payment_failed(db_name: str, event: Any, provider: str) -> dict[str, Any]:
    order = await repo_get_order(db_name, event.order_id)
    if not order:
        raise ValidationError(f"Order {event.order_id} not found")

    order_repo = MongoRepository(db_name, "CommerceOrder")
    await order_repo.update(event.order_id, {
        "payment_status": "failed",
        "updatedAt": datetime.now(UTC),
    })
    return {"success": True, "message": "Payment failure recorded"}


async def _handle_refund_succeeded(db_name: str, event: Any, provider: str) -> dict[str, Any]:
    order = await repo_get_order(db_name, event.order_id)
    if not order:
        raise ValidationError(f"Order {event.order_id} not found")

    order_repo = MongoRepository(db_name, "CommerceOrder")
    await order_repo.update(event.order_id, {
        "refunded_minor": order.get("refunded_minor", 0) + event.amount_minor,
        "balance_minor": max(0, order.get("balance_minor", 0) - event.amount_minor),
        "updatedAt": datetime.now(UTC),
    })
    return {"success": True, "message": "Refund recorded"}
