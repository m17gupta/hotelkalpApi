from __future__ import annotations

from typing import Any
from datetime import datetime, timezone
import uuid

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.models import (
    CommercialAccountModel,
    CommercialInvoiceModel,
    CommercialPlanModel,
    CommercialServiceProfileModel,
    CreditLedgerEntryModel,
    CreditReservationModel,
    CreditWalletModel,
)
from app.repositories import platform as platform_repository


VALID_OWNER_TYPES = {"agency", "business"}
VALID_SERVICE_TYPES = {"hosting", "maintenance", "support"}


def _tenant_id(owner_type: str, owner_id: str) -> str | None:
    return owner_id if owner_type == "business" else None


def _record_change(
    db: Session,
    *,
    tenant_id: str | None,
    actor_user_id: str,
    action: str,
    subject_type: str,
    subject_id: str,
    event_name: str,
    payload: dict[str, object],
) -> None:
    """Stage canonical audit and outbox evidence in the caller's transaction."""
    platform_repository.create_audit_event(
        db,
        tenant_id=tenant_id,
        actor_user_id=actor_user_id,
        action=action,
        subject_type=subject_type,
        subject_id=subject_id,
        metadata_json=payload,
    )
    platform_repository.enqueue_outbox_event(
        db,
        tenant_id=tenant_id,
        aggregate_id=subject_id,
        event_name=event_name,
        payload_json={"contract": f"{event_name}/v1", **payload},
    )


def _wallet_scope(db: Session, wallet: CreditWalletModel) -> tuple[str | None, str]:
    account = db.get(CommercialAccountModel, wallet.account_id)
    if account is None:
        raise LookupError("Commercial account was not found.")
    return _tenant_id(account.owner_type, account.owner_id), account.id


def _as_datetime(value: str | datetime | None) -> datetime | None:
    if value is None or isinstance(value, datetime):
        return value
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def issue_invoice(
    db: Session,
    *,
    account_id: str,
    line_items: list[dict[str, Any]],
    tax_minor: int = 0,
    period_start: str | datetime | None = None,
    period_end: str | datetime | None = None,
    due_at: str | datetime | None = None,
    bill_to_type: str | None = None,
    bill_to_id: str | None = None,
    recipient: dict[str, Any] | None = None,
    delivery_policy: str = "direct",
    notes: str | None = None,
    metadata: dict[str, Any] | None = None,
    actor_user_id: str = "system",
) -> CommercialInvoiceModel:
    account = db.get(CommercialAccountModel, account_id)
    if account is None:
        raise LookupError("Commercial account was not found.")
    if not line_items:
        raise ValueError("Invoice requires at least one line item.")
    normalized: list[dict[str, Any]] = []
    subtotal = 0
    for item in line_items:
        quantity = int(item.get("quantity", 1))
        unit_price = int(item.get("unit_price_minor", 0))
        if quantity <= 0 or unit_price < 0:
            raise ValueError("Invoice quantities and prices must be valid.")
        amount = quantity * unit_price
        subtotal += amount
        normalized.append({**item, "quantity": quantity, "unitPriceMinor": unit_price, "amountMinor": amount})
    if tax_minor < 0:
        raise ValueError("Invoice tax cannot be negative.")
    expected_policy = "agency_consolidated" if account.owner_type == "agency" else "direct"
    if delivery_policy != expected_policy:
        raise ValueError(f"This account requires the {expected_policy} invoice delivery policy.")
    target_type = bill_to_type or account.owner_type
    target_id = bill_to_id or account.owner_id
    if target_type not in VALID_OWNER_TYPES:
        raise ValueError("Invoice recipient must be an Agency or Business.")
    if target_type != account.owner_type or target_id != account.owner_id:
        raise ValueError("Payable invoice recipient must match the commercial account owner.")
    now = datetime.now(timezone.utc)
    invoice = CommercialInvoiceModel(
        account_id=account.id,
        invoice_number=f"KALP-{now:%Y%m}-{uuid.uuid4().hex[:8].upper()}",
        status="issued",
        currency=account.currency,
        subtotal_minor=subtotal,
        tax_minor=tax_minor,
        total_minor=subtotal + tax_minor,
        period_start=_as_datetime(period_start),
        period_end=_as_datetime(period_end),
        issued_at=now,
        due_at=_as_datetime(due_at),
        bill_to_type=target_type,
        bill_to_id=target_id,
        recipient_json=recipient or {},
        delivery_policy=delivery_policy,
        line_items_json=normalized,
        notes=notes,
        metadata_json=metadata or {},
    )
    db.add(invoice)
    db.flush()
    _record_change(db, tenant_id=_tenant_id(account.owner_type, account.owner_id),
                   actor_user_id=actor_user_id, action="commercial.invoice.issued",
                   subject_type="commercial_invoice", subject_id=invoice.id,
                   event_name="commercial.invoice.issued",
                   payload={"account_id": account.id, "total_minor": invoice.total_minor})
    db.commit()
    db.refresh(invoice)
    return invoice


def list_invoices(db: Session, *, account_id: str, limit: int = 100) -> list[CommercialInvoiceModel]:
    return list(db.scalars(select(CommercialInvoiceModel).where(
        CommercialInvoiceModel.account_id == account_id
    ).order_by(CommercialInvoiceModel.issued_at.desc()).limit(limit)))


def record_invoice_payment(
    db: Session,
    *,
    invoice_id: str,
    amount_minor: int,
    provider: str,
    reference: str,
    paid_at: str | datetime | None = None,
    metadata: dict[str, Any] | None = None,
    actor_user_id: str = "system",
) -> CommercialInvoiceModel:
    row = db.scalar(select(CommercialInvoiceModel).where(
        CommercialInvoiceModel.id == invoice_id
    ).with_for_update().execution_options(populate_existing=True))
    if row is None:
        raise LookupError("Commercial invoice was not found.")
    if row.status in {"void", "cancelled"}:
        raise ValueError("A void invoice cannot receive payment.")
    if amount_minor <= 0:
        raise ValueError("Payment amount must be greater than zero.")
    if not provider.strip() or not reference.strip():
        raise ValueError("Payment provider and reference are required.")
    provider, reference = provider.strip(), reference.strip()
    for payment in row.payment_events_json or []:
        if payment["provider"] == provider and payment["reference"] == reference:
            if payment["amountMinor"] != amount_minor or payment.get("metadata", {}) != (metadata or {}):
                raise ValueError("Payment reference is already associated with another payment.")
            return row
    account = db.get(CommercialAccountModel, row.account_id)
    if account is None:
        raise LookupError("Commercial account was not found.")
    remaining = row.total_minor - row.amount_paid_minor
    if amount_minor > remaining:
        raise ValueError("Payment amount exceeds the invoice balance.")
    event_time = _as_datetime(paid_at) or datetime.now(timezone.utc)
    row.amount_paid_minor += amount_minor
    row.payment_events_json = [*(row.payment_events_json or []), {
        "amountMinor": amount_minor,
        "provider": provider,
        "reference": reference,
        "paidAt": event_time.isoformat(),
        "metadata": metadata or {},
    }]
    if row.amount_paid_minor == row.total_minor:
        row.status = "paid"
        row.paid_at = event_time
    else:
        row.status = "partially_paid"
    _record_change(db, tenant_id=_tenant_id(account.owner_type, account.owner_id),
                   actor_user_id=actor_user_id, action="commercial.invoice.payment_recorded",
                   subject_type="commercial_invoice", subject_id=row.id,
                   event_name="commercial.invoice.payment_recorded",
                   payload={"account_id": account.id, "amount_minor": amount_minor,
                            "provider": provider, "reference": reference})
    db.commit()
    db.refresh(row)
    return row


def queue_invoice_reminder(
    db: Session, *, invoice_id: str, channel: str, message: str | None, actor_user_id: str
) -> CommercialInvoiceModel:
    row = db.scalar(select(CommercialInvoiceModel).where(
        CommercialInvoiceModel.id == invoice_id
    ).with_for_update().execution_options(populate_existing=True))
    if row is None:
        raise LookupError("Commercial invoice was not found.")
    if row.status in {"paid", "void", "cancelled"}:
        raise ValueError("A settled or void invoice does not need a reminder.")
    account = db.get(CommercialAccountModel, row.account_id)
    if account is None:
        raise LookupError("Commercial account was not found.")
    now = datetime.now(timezone.utc)
    reminder = {"channel": channel, "message": message, "queuedAt": now.isoformat(), "actorUserId": actor_user_id}
    metadata = dict(row.metadata_json or {})
    metadata["reminders"] = [*(metadata.get("reminders") or []), reminder]
    row.metadata_json = metadata
    _record_change(
        db, tenant_id=_tenant_id(account.owner_type, account.owner_id),
        actor_user_id=actor_user_id, action="commercial.invoice.reminder.requested",
        subject_type="commercial_invoice", subject_id=row.id,
        event_name="commercial.invoice.reminder.requested",
        payload={
            "invoice_id": row.id,
            "invoice_number": row.invoice_number,
            "account_id": row.account_id,
            "recipient": row.recipient_json or {},
            "channel": channel,
            "message": message,
            "due_at": row.due_at.isoformat() if row.due_at else None,
        },
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def _positive(value: int, label: str) -> int:
    if value <= 0:
        raise ValueError(f"{label} must be greater than zero.")
    return value


def _wallet(db: Session, wallet_id: str, *, lock: bool = False) -> CreditWalletModel:
    statement = select(CreditWalletModel).where(CreditWalletModel.id == wallet_id)
    if lock:
        statement = statement.with_for_update()
    row = db.scalar(statement)
    if row is None:
        raise LookupError("Credit wallet was not found.")
    if row.status != "active":
        raise ValueError("Credit wallet is not active.")
    return row


def _next_sequence(db: Session, wallet_id: str) -> int:
    current = db.scalar(
        select(func.max(CreditLedgerEntryModel.sequence)).where(
            CreditLedgerEntryModel.wallet_id == wallet_id
        )
    )
    return int(current or 0) + 1


def _entry(
    db: Session,
    *,
    wallet: CreditWalletModel,
    entry_type: str,
    amount: int,
    idempotency_key: str,
    reference_type: str,
    reference_id: str,
    actor_user_id: str,
    reservation_id: str | None = None,
    capability_code: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> CreditLedgerEntryModel:
    row = CreditLedgerEntryModel(
        wallet_id=wallet.id,
        sequence=_next_sequence(db, wallet.id),
        entry_type=entry_type,
        amount=amount,
        available_after=wallet.available_balance,
        reserved_after=wallet.reserved_balance,
        idempotency_key=idempotency_key,
        reservation_id=reservation_id,
        capability_code=capability_code,
        reference_type=reference_type,
        reference_id=reference_id,
        actor_user_id=actor_user_id,
        metadata_json=metadata or {},
    )
    db.add(row)
    return row


def create_plan(
    db: Session,
    *,
    code: str,
    name: str,
    audience: str,
    billing_interval: str,
    price_minor: int,
    currency: str,
    included_credits: int,
    entitlements: dict[str, Any],
    quotas: dict[str, Any],
    status: str = "draft",
    actor_user_id: str = "system",
) -> CommercialPlanModel:
    if audience not in VALID_OWNER_TYPES:
        raise ValueError("Plan audience must be agency or business.")
    if price_minor < 0 or included_credits < 0:
        raise ValueError("Plan price and included credits cannot be negative.")
    if db.scalar(select(CommercialPlanModel).where(CommercialPlanModel.code == code)):
        raise ValueError("Commercial plan code already exists.")
    row = CommercialPlanModel(
        code=code,
        name=name,
        audience=audience,
        billing_interval=billing_interval,
        price_minor=price_minor,
        currency=currency.upper(),
        included_credits=included_credits,
        entitlements_json=entitlements,
        quotas_json=quotas,
        status=status,
    )
    db.add(row)
    db.flush()
    _record_change(db, tenant_id=None, actor_user_id=actor_user_id,
                   action="commercial.plan.created", subject_type="commercial_plan",
                   subject_id=row.id, event_name="commercial.plan.created",
                   payload={"code": row.code, "audience": row.audience, "status": row.status})
    db.commit()
    db.refresh(row)
    return row


def create_account(
    db: Session,
    *,
    owner_type: str,
    owner_id: str,
    plan_id: str | None,
    currency: str,
    billing_mode: str,
    actor_user_id: str = "system",
) -> CommercialAccountModel:
    if owner_type not in VALID_OWNER_TYPES:
        raise ValueError("Commercial account owner must be agency or business.")
    existing = db.scalar(select(CommercialAccountModel).where(
        CommercialAccountModel.owner_type == owner_type,
        CommercialAccountModel.owner_id == owner_id,
    ))
    if existing:
        return existing
    plan = db.get(CommercialPlanModel, plan_id) if plan_id else None
    if plan_id and (plan is None or plan.audience != owner_type):
        raise ValueError("Selected plan is unavailable for this account owner.")
    account = CommercialAccountModel(
        owner_type=owner_type,
        owner_id=owner_id,
        plan_id=plan_id,
        currency=currency.upper(),
        billing_mode=billing_mode,
    )
    db.add(account)
    db.flush()
    wallet = CreditWalletModel(
        account_id=account.id,
        available_balance=int(plan.included_credits if plan else 0),
        lifetime_granted=int(plan.included_credits if plan else 0),
    )
    db.add(wallet)
    db.flush()
    if wallet.available_balance:
        _entry(
            db,
            wallet=wallet,
            entry_type="plan_grant",
            amount=wallet.available_balance,
            idempotency_key=f"account:{account.id}:initial-plan-grant",
            reference_type="commercial_account",
            reference_id=account.id,
            actor_user_id="system",
            metadata={"plan_id": plan_id},
        )
    _record_change(db, tenant_id=_tenant_id(owner_type, owner_id), actor_user_id=actor_user_id,
                   action="commercial.account.created", subject_type="commercial_account",
                   subject_id=account.id, event_name="commercial.account.created",
                   payload={"owner_type": owner_type, "owner_id": owner_id, "plan_id": plan_id})
    db.commit()
    db.refresh(account)
    return account


def set_service_profile(
    db: Session,
    *,
    account_id: str,
    service_type: str,
    profile_code: str,
    recurring_price_minor: int,
    currency: str,
    included: dict[str, Any],
    overage_rates: dict[str, Any],
    approval_required: bool,
    actor_user_id: str = "system",
) -> CommercialServiceProfileModel:
    if service_type not in VALID_SERVICE_TYPES:
        raise ValueError("Unsupported commercial service type.")
    if recurring_price_minor < 0:
        raise ValueError("Recurring price cannot be negative.")
    if db.get(CommercialAccountModel, account_id) is None:
        raise LookupError("Commercial account was not found.")
    row = db.scalar(select(CommercialServiceProfileModel).where(
        CommercialServiceProfileModel.account_id == account_id,
        CommercialServiceProfileModel.service_type == service_type,
    ))
    if row is None:
        row = CommercialServiceProfileModel(account_id=account_id, service_type=service_type)
    row.profile_code = profile_code
    row.recurring_price_minor = recurring_price_minor
    row.currency = currency.upper()
    row.included_json = included
    row.overage_rates_json = overage_rates
    row.approval_required = approval_required
    db.add(row)
    db.flush()
    account = db.get(CommercialAccountModel, account_id)
    _record_change(db, tenant_id=_tenant_id(account.owner_type, account.owner_id), actor_user_id=actor_user_id,
                   action="commercial.service_profile.updated", subject_type="commercial_service_profile",
                   subject_id=row.id, event_name="commercial.service_profile.updated",
                   payload={"account_id": account_id, "service_type": service_type, "profile_code": profile_code})
    db.commit()
    db.refresh(row)
    return row


def grant_credits(
    db: Session,
    *,
    wallet_id: str,
    amount: int,
    idempotency_key: str,
    reference_type: str,
    reference_id: str,
    actor_user_id: str,
    metadata: dict[str, Any] | None = None,
) -> CreditLedgerEntryModel:
    amount = _positive(amount, "Credit grant")
    existing = db.scalar(select(CreditLedgerEntryModel).where(
        CreditLedgerEntryModel.wallet_id == wallet_id,
        CreditLedgerEntryModel.idempotency_key == idempotency_key,
    ))
    if existing:
        if existing.entry_type != "grant" or existing.amount != amount:
            raise ValueError("Idempotency key is already associated with another ledger operation.")
        return existing
    wallet = _wallet(db, wallet_id, lock=True)
    wallet.available_balance += amount
    wallet.lifetime_granted += amount
    entry = _entry(
        db,
        wallet=wallet,
        entry_type="grant",
        amount=amount,
        idempotency_key=idempotency_key,
        reference_type=reference_type,
        reference_id=reference_id,
        actor_user_id=actor_user_id,
        metadata=metadata,
    )
    tenant_id, account_id = _wallet_scope(db, wallet)
    _record_change(db, tenant_id=tenant_id, actor_user_id=actor_user_id,
                   action="commercial.credits.granted", subject_type="credit_wallet",
                   subject_id=wallet.id, event_name="commercial.credits.granted",
                   payload={"account_id": account_id, "amount": amount, "reference_type": reference_type, "reference_id": reference_id})
    db.commit()
    db.refresh(entry)
    return entry


def reserve_credits(
    db: Session,
    *,
    wallet_id: str,
    amount: int,
    capability_code: str,
    reference_type: str,
    reference_id: str,
    idempotency_key: str,
    requested_by: str,
    metadata: dict[str, Any] | None = None,
    commit: bool = True,
) -> CreditReservationModel:
    amount = _positive(amount, "Credit reservation")
    existing = db.scalar(select(CreditReservationModel).where(
        CreditReservationModel.wallet_id == wallet_id,
        CreditReservationModel.idempotency_key == idempotency_key,
    ))
    if existing:
        if existing.reserved_amount != amount or existing.capability_code != capability_code:
            raise ValueError("Idempotency key is already associated with another reservation.")
        return existing
    wallet = _wallet(db, wallet_id, lock=True)
    if wallet.available_balance < amount:
        raise ValueError("Insufficient available credits.")
    wallet.available_balance -= amount
    wallet.reserved_balance += amount
    reservation = CreditReservationModel(
        wallet_id=wallet.id,
        idempotency_key=idempotency_key,
        capability_code=capability_code,
        reference_type=reference_type,
        reference_id=reference_id,
        reserved_amount=amount,
        requested_by=requested_by,
        metadata_json=metadata or {},
    )
    db.add(reservation)
    db.flush()
    _entry(
        db,
        wallet=wallet,
        entry_type="reserve",
        amount=-amount,
        idempotency_key=f"{idempotency_key}:reserve",
        reservation_id=reservation.id,
        capability_code=capability_code,
        reference_type=reference_type,
        reference_id=reference_id,
        actor_user_id=requested_by,
        metadata=metadata,
    )
    tenant_id, account_id = _wallet_scope(db, wallet)
    _record_change(db, tenant_id=tenant_id, actor_user_id=requested_by,
                   action="commercial.credits.reserved", subject_type="credit_reservation",
                   subject_id=reservation.id, event_name="commercial.credits.reserved",
                   payload={"account_id": account_id, "wallet_id": wallet.id, "amount": amount, "capability_code": capability_code})
    db.flush()
    if commit:
        db.commit()
    db.refresh(reservation)
    return reservation


def settle_reservation(
    db: Session,
    *,
    reservation_id: str,
    actual_amount: int,
    idempotency_key: str,
    actor_user_id: str,
    metadata: dict[str, Any] | None = None,
    commit: bool = True,
) -> CreditReservationModel:
    if actual_amount < 0:
        raise ValueError("Actual credit usage cannot be negative.")
    reservation = db.scalar(select(CreditReservationModel).where(
        CreditReservationModel.id == reservation_id
    ).with_for_update())
    if reservation is None:
        raise LookupError("Credit reservation was not found.")
    if reservation.status == "settled":
        if reservation.consumed_amount != actual_amount:
            raise ValueError("Settled reservation cannot be changed.")
        return reservation
    if reservation.status != "reserved":
        raise ValueError("Only an active reservation can be settled.")
    if actual_amount > reservation.reserved_amount:
        raise ValueError("Actual usage exceeds the approved reservation ceiling.")
    wallet = _wallet(db, reservation.wallet_id, lock=True)
    release_amount = reservation.reserved_amount - actual_amount
    wallet.reserved_balance -= reservation.reserved_amount
    wallet.available_balance += release_amount
    wallet.lifetime_consumed += actual_amount
    reservation.consumed_amount = actual_amount
    reservation.status = "settled"
    _entry(
        db,
        wallet=wallet,
        entry_type="settle",
        amount=-actual_amount,
        idempotency_key=idempotency_key,
        reservation_id=reservation.id,
        capability_code=reservation.capability_code,
        reference_type=reservation.reference_type,
        reference_id=reservation.reference_id,
        actor_user_id=actor_user_id,
        metadata={**(metadata or {}), "released_amount": release_amount},
    )
    tenant_id, account_id = _wallet_scope(db, wallet)
    _record_change(db, tenant_id=tenant_id, actor_user_id=actor_user_id,
                   action="commercial.credits.settled", subject_type="credit_reservation",
                   subject_id=reservation.id, event_name="commercial.credits.settled",
                   payload={"account_id": account_id, "wallet_id": wallet.id, "actual_amount": actual_amount, "released_amount": release_amount})
    db.flush()
    if commit:
        db.commit()
    db.refresh(reservation)
    return reservation


def release_reservation(
    db: Session,
    *,
    reservation_id: str,
    idempotency_key: str,
    actor_user_id: str,
    reason: str,
    commit: bool = True,
) -> CreditReservationModel:
    reservation = db.scalar(select(CreditReservationModel).where(
        CreditReservationModel.id == reservation_id
    ).with_for_update())
    if reservation is None:
        raise LookupError("Credit reservation was not found.")
    if reservation.status == "released":
        return reservation
    if reservation.status != "reserved":
        raise ValueError("Only an active reservation can be released.")
    wallet = _wallet(db, reservation.wallet_id, lock=True)
    wallet.reserved_balance -= reservation.reserved_amount
    wallet.available_balance += reservation.reserved_amount
    reservation.status = "released"
    _entry(
        db,
        wallet=wallet,
        entry_type="release",
        amount=reservation.reserved_amount,
        idempotency_key=idempotency_key,
        reservation_id=reservation.id,
        capability_code=reservation.capability_code,
        reference_type=reservation.reference_type,
        reference_id=reservation.reference_id,
        actor_user_id=actor_user_id,
        metadata={"reason": reason},
    )
    tenant_id, account_id = _wallet_scope(db, wallet)
    _record_change(db, tenant_id=tenant_id, actor_user_id=actor_user_id,
                   action="commercial.credits.released", subject_type="credit_reservation",
                   subject_id=reservation.id, event_name="commercial.credits.released",
                   payload={"account_id": account_id, "wallet_id": wallet.id, "amount": reservation.reserved_amount, "reason": reason})
    db.flush()
    if commit:
        db.commit()
    db.refresh(reservation)
    return reservation


def account_snapshot(db: Session, *, owner_type: str, owner_id: str) -> dict[str, Any] | None:
    account = db.scalar(select(CommercialAccountModel).where(
        CommercialAccountModel.owner_type == owner_type,
        CommercialAccountModel.owner_id == owner_id,
    ))
    if account is None:
        return None
    plan = db.get(CommercialPlanModel, account.plan_id) if account.plan_id else None
    wallet = db.scalar(select(CreditWalletModel).where(CreditWalletModel.account_id == account.id))
    services = list(db.scalars(select(CommercialServiceProfileModel).where(
        CommercialServiceProfileModel.account_id == account.id
    ).order_by(CommercialServiceProfileModel.service_type)))
    return {
        "account": account,
        "plan": plan,
        "wallet": wallet,
        "services": services,
    }


def list_ledger(db: Session, *, wallet_id: str, limit: int = 100) -> list[CreditLedgerEntryModel]:
    return list(db.scalars(select(CreditLedgerEntryModel).where(
        CreditLedgerEntryModel.wallet_id == wallet_id
    ).order_by(CreditLedgerEntryModel.sequence.desc()).limit(min(max(limit, 1), 200))))
