"""Shared commerce service functions that span multiple entities.

These functions aggregate logic from multiple repositories/services and are
kept here to avoid circular imports during the refactoring transition.
"""
from datetime import datetime, UTC
from typing import Any
from sqlalchemy.orm import Session

from app.services.errors import NotFoundError, ValidationError
from app.repositories.commerce import (
    orders as orders_repo,
    stock as stock_repo,
    fulfillments as fulfillments_repo,
    shipments as shipments_repo,
    payments as payments_repo,
    refunds as refunds_repo,
    returns as returns_repo,
    settlements as settlements_repo,
    invoices as invoices_repo,
    tax_profiles as tax_profiles_repo,
    price_lists as price_lists_repo,
    coupons as coupons_repo,
    commerce_shared as shared_repo,
)
from app.db.mongo import get_runtime_motor_database
from app.core.config import get_settings


# ── Stock ──────────────────────────────────────────────────────────────

async def list_stock_levels(
    db: Session, *, tenant_slug: str, db_name: str,
    warehouse_id: str | None = None, variant_id: str | None = None,
) -> list[dict]:
    return await stock_repo.list_stock_levels(
        db, tenant_slug=tenant_slug, db_name=db_name,
        warehouse_id=warehouse_id, variant_id=variant_id,
    )


async def list_stock_ledger(
    db: Session, *, tenant_slug: str, db_name: str,
    warehouse_id: str | None = None, variant_id: str | None = None,
) -> list[dict]:
    return await stock_repo.list_stock_ledger(
        db, tenant_slug=tenant_slug, db_name=db_name,
        warehouse_id=warehouse_id, variant_id=variant_id,
    )


async def adjust_stock(
    db: Session, *, tenant_slug: str, db_name: str, actor_user_id: str,
    warehouse_id: str, variant_id: str, quantity_delta: int,
    notes: str | None = None, low_stock_threshold: int | None = None,
) -> dict:
    return await stock_repo.adjust_stock(
        db, tenant_slug=tenant_slug, db_name=db_name,
        actor_user_id=actor_user_id, warehouse_id=warehouse_id,
        variant_id=variant_id, quantity_delta=quantity_delta,
        notes=notes, low_stock_threshold=low_stock_threshold,
    )


async def create_warehouse_stock(db: Session, *, tenant_slug: str, db_name: str, **data) -> dict:
    return await stock_repo.create_warehouse_stock(
        db, tenant_slug=tenant_slug, db_name=db_name, **data
    )


async def create_stock_ledger_entry(db: Session, *, tenant_slug: str, db_name: str, **data) -> dict:
    return await stock_repo.create_stock_ledger_entry(
        db, tenant_slug=tenant_slug, db_name=db_name, **data
    )


# ── Tax Profiles ───────────────────────────────────────────────────────

async def list_tax_profiles(db: Session, *, tenant_slug: str, db_name: str) -> list[dict]:
    return await tax_profiles_repo.list_tax_profiles(db, tenant_slug=tenant_slug, db_name=db_name)


async def create_tax_profile(db: Session, *, tenant_slug: str, db_name: str, **data) -> dict:
    return await tax_profiles_repo.create_tax_profile(db, tenant_slug=tenant_slug, db_name=db_name, **data)


# ── Price Lists ────────────────────────────────────────────────────────

async def list_price_lists(db: Session, *, tenant_slug: str, db_name: str) -> list[dict]:
    return await price_lists_repo.list_price_lists(db, tenant_slug=tenant_slug, db_name=db_name)


async def create_price_list(db: Session, *, tenant_slug: str, db_name: str, **data) -> dict:
    return await price_lists_repo.create_price_list(db, tenant_slug=tenant_slug, db_name=db_name, **data)


async def create_price_list_item(db: Session, *, tenant_slug: str, db_name: str, **data) -> dict:
    return await price_lists_repo.create_price_list_item(
        db, tenant_slug=tenant_slug, db_name=db_name, **data
    )


# ── Coupons ────────────────────────────────────────────────────────────

async def list_coupons(
    db: Session, *, tenant_slug: str, db_name: str,
    search: str | None = None,
    status: str | None = None,
    discount_type: str | None = None,
    page: int = 1,
    per_page: int = 50,
) -> tuple[list[dict], int]:
    return await coupons_repo.list_coupons(
        db, tenant_slug=tenant_slug, db_name=db_name,
        search=search, status=status, discount_type=discount_type,
        page=page, per_page=per_page,
    )


async def create_coupon(db: Session, *, tenant_slug: str, db_name: str, **data) -> dict:
    return await coupons_repo.create_coupon(db, tenant_slug=tenant_slug, db_name=db_name, **data)


async def update_coupon(db_name: str, *, coupon_id: str, data: dict) -> dict:
    return await coupons_repo.update_coupon(db_name, coupon_id=coupon_id, data=data)


async def delete_coupon(db_name: str, *, coupon_id: str) -> bool:
    return await coupons_repo.delete_coupon(db_name, coupon_id=coupon_id)


async def validate_coupon(db_name: str, *, code: str, **kwargs) -> dict:
    return await coupons_repo.validate_coupon(db_name, code=code, **kwargs)


# ── Orders ─────────────────────────────────────────────────────────────

async def list_orders(db: Session, *, tenant_slug: str, db_name: str, **filters) -> tuple[list[dict], int]:
    return await orders_repo.list_orders(db, tenant_slug=tenant_slug, db_name=db_name, **filters)


async def create_order(db: Session, *, tenant_slug: str, **data) -> dict:
    return await orders_repo.create_order(db, tenant_slug=tenant_slug, **data)


async def _order_or_raise(db_name: str, order_id: str) -> dict:
    return await orders_repo._order_or_raise(db_name, order_id)


async def update_order_status(db_name: str, order_id: str, payload: dict) -> dict:
    return await orders_repo.update_order_status(db_name, order_id, payload)


async def update_order(db_name: str, order_id: str, payload: dict) -> dict:
    return await orders_repo.update_order(db_name, order_id, payload)


async def delete_order(db_name: str, order_id: str) -> bool:
    return await orders_repo.delete_order(db_name, order_id)


async def get_order_finance_detail(db: Session, *, tenant_slug: str, db_name: str, order_id: str) -> dict:
    return await orders_repo.get_order_finance_detail(db, tenant_slug=tenant_slug, db_name=db_name, order_id=order_id)


async def issue_order_invoice(db: Session, *, tenant_slug: str, db_name: str, actor_user_id: str, order_id: str) -> dict:
    return await orders_repo.issue_order_invoice(db, tenant_slug=tenant_slug, db_name=db_name, actor_user_id=actor_user_id, order_id=order_id)


async def process_order(*, db_name: str, event: Any, provider: str) -> dict:
    from app.services.commerce_payment_events import process_payment_event
    return await process_payment_event(db_name=db_name, event=event, provider=provider)


# ── Fulfillments ───────────────────────────────────────────────────────

async def list_fulfillments(db: Session, *, tenant_slug: str, db_name: str, order_id: str | None = None) -> list[dict]:
    return await fulfillments_repo.list_fulfillments(db, tenant_slug=tenant_slug, db_name=db_name, order_id=order_id)


async def create_fulfillment(db: Session, *, tenant_slug: str, db_name: str, **data) -> dict:
    return await fulfillments_repo.create_fulfillment(db, tenant_slug=tenant_slug, db_name=db_name, **data)


async def update_fulfillment_status(db: Session, *, tenant_slug: str, db_name: str, **data) -> dict:
    return await fulfillments_repo.update_fulfillment_status(db, tenant_slug=tenant_slug, db_name=db_name, **data)


# ── Shipments ──────────────────────────────────────────────────────────

async def list_shipments(db: Session, *, tenant_slug: str, db_name: str, fulfillment_id: str | None = None) -> list[dict]:
    return await shipments_repo.list_shipments(db, tenant_slug=tenant_slug, db_name=db_name, fulfillment_id=fulfillment_id)


async def create_shipment(db: Session, *, tenant_slug: str, db_name: str, **data) -> dict:
    return await shipments_repo.create_shipment(db, tenant_slug=tenant_slug, db_name=db_name, **data)


async def update_shipment_status(db: Session, *, tenant_slug: str, db_name: str, **data) -> dict:
    return await shipments_repo.update_shipment_status(db, tenant_slug=tenant_slug, db_name=db_name, **data)


# ── Payments ───────────────────────────────────────────────────────────

async def list_payments(db: Session, *, tenant_slug: str, db_name: str, order_id: str | None = None) -> list[dict]:
    return await payments_repo.list_payments(db, tenant_slug=tenant_slug, db_name=db_name, order_id=order_id)


async def record_payment(db: Session, *, tenant_slug: str, db_name: str, **data) -> dict:
    return await payments_repo.record_payment(db, tenant_slug=tenant_slug, db_name=db_name, **data)


# ── Refunds ────────────────────────────────────────────────────────────

async def list_refunds(db: Session, *, tenant_slug: str, db_name: str, order_id: str | None = None) -> list[dict]:
    return await refunds_repo.list_refunds(db, tenant_slug=tenant_slug, db_name=db_name, order_id=order_id)


async def record_refund(db: Session, *, tenant_slug: str, db_name: str, **data) -> dict:
    return await refunds_repo.record_refund(db, tenant_slug=tenant_slug, db_name=db_name, **data)


# ── Returns ────────────────────────────────────────────────────────────

async def list_returns(db: Session, *, tenant_slug: str, db_name: str, order_id: str | None = None) -> list[dict]:
    return await returns_repo.list_returns(db, tenant_slug=tenant_slug, db_name=db_name, order_id=order_id)


async def get_return_detail(db: Session, *, tenant_slug: str, db_name: str, return_id: str) -> dict | None:
    return await returns_repo.get_return_detail(db, tenant_slug=tenant_slug, db_name=db_name, return_id=return_id)


async def create_return(db: Session, *, tenant_slug: str, db_name: str, **data) -> dict:
    return await returns_repo.create_return(db, tenant_slug=tenant_slug, db_name=db_name, **data)


async def update_return_status(db: Session, *, tenant_slug: str, db_name: str, **data) -> dict:
    return await returns_repo.update_return_status(db, tenant_slug=tenant_slug, db_name=db_name, **data)


# ── Invoices ───────────────────────────────────────────────────────────

async def list_invoices(db: Session, *, tenant_slug: str, db_name: str, **filters) -> tuple[list[dict], int]:
    return await invoices_repo.list_invoices(db, tenant_slug=tenant_slug, db_name=db_name, **filters)


# ── Settlements ────────────────────────────────────────────────────────

async def list_settlements(db: Session, *, tenant_slug: str, db_name: str) -> list[dict]:
    return await settlements_repo.list_settlements(db, tenant_slug=tenant_slug, db_name=db_name)


async def get_settlement_detail(db: Session, *, tenant_slug: str, db_name: str, settlement_id: str) -> dict | None:
    return await settlements_repo.get_settlement_detail(db, tenant_slug=tenant_slug, db_name=db_name, settlement_id=settlement_id)


async def create_settlement(db: Session, *, tenant_slug: str, db_name: str, **data) -> dict:
    return await settlements_repo.create_settlement(db, tenant_slug=tenant_slug, db_name=db_name, **data)


async def update_settlement_status(db: Session, *, tenant_slug: str, db_name: str, **data) -> dict:
    return await settlements_repo.update_settlement_status(db, tenant_slug=tenant_slug, db_name=db_name, **data)
