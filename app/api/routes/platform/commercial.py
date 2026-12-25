from __future__ import annotations

from typing import Any
from io import BytesIO

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.authz import require_permission
from app.core.security import SessionContext
from app.db.models import (
    AgencyModel,
    CommercialAccountModel,
    CommercialInvoiceModel,
    CommercialPlanModel,
    CreditReservationModel,
    CreditWalletModel,
    TenantModel,
)
from app.db.session import get_db_session
from app.schemas.commercial import (
    CommercialAccountCreate,
    CommercialInvoiceIssueRequest,
    CommercialInvoicePaymentRequest,
    CommercialInvoiceReminderRequest,
    CommercialPlanCreate,
    CreditGrantRequest,
    CreditReleaseRequest,
    CreditReserveRequest,
    CreditSettleRequest,
    ServiceProfileWrite,
)
from app.services import commercial


router = APIRouter(prefix="/commercial", tags=["platform-commercial"])


def _error(exc: Exception) -> HTTPException:
    if isinstance(exc, LookupError):
        return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    return HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc))


def _plan(row: CommercialPlanModel | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return {
        "id": row.id,
        "code": row.code,
        "name": row.name,
        "audience": row.audience,
        "billingInterval": row.billing_interval,
        "priceMinor": row.price_minor,
        "currency": row.currency,
        "includedCredits": row.included_credits,
        "entitlements": row.entitlements_json or {},
        "quotas": row.quotas_json or {},
        "status": row.status,
        "version": row.version,
    }


def _wallet(row: CreditWalletModel | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return {
        "id": row.id,
        "unit": row.unit,
        "available": row.available_balance,
        "reserved": row.reserved_balance,
        "lifetimeGranted": row.lifetime_granted,
        "lifetimeConsumed": row.lifetime_consumed,
        "status": row.status,
    }


def _snapshot(value: dict[str, Any]) -> dict[str, Any]:
    account = value["account"]
    return {
        "account": {
            "id": account.id,
            "ownerType": account.owner_type,
            "ownerId": account.owner_id,
            "status": account.status,
            "billingMode": account.billing_mode,
            "currency": account.currency,
            "currentPeriodStart": account.current_period_start,
            "currentPeriodEnd": account.current_period_end,
            "nextBillingAt": account.next_billing_at,
            "entitlementOverrides": account.entitlement_overrides_json or {},
            "quotaOverrides": account.quota_overrides_json or {},
        },
        "plan": _plan(value["plan"]),
        "wallet": _wallet(value["wallet"]),
        "services": [
            {
                "id": row.id,
                "serviceType": row.service_type,
                "profileCode": row.profile_code,
                "status": row.status,
                "recurringPriceMinor": row.recurring_price_minor,
                "currency": row.currency,
                "included": row.included_json or {},
                "overageRates": row.overage_rates_json or {},
                "approvalRequired": row.approval_required,
            }
            for row in value["services"]
        ],
    }


def _invoice(row: CommercialInvoiceModel) -> dict[str, Any]:
    return {
        "id": row.id, "accountId": row.account_id, "invoiceNumber": row.invoice_number,
        "status": row.status, "currency": row.currency, "subtotalMinor": row.subtotal_minor,
        "taxMinor": row.tax_minor, "totalMinor": row.total_minor,
        "amountPaidMinor": row.amount_paid_minor, "periodStart": row.period_start,
        "periodEnd": row.period_end, "issuedAt": row.issued_at, "dueAt": row.due_at,
        "paidAt": row.paid_at, "billToType": row.bill_to_type, "billToId": row.bill_to_id,
        "recipient": row.recipient_json or {}, "deliveryPolicy": row.delivery_policy,
        "lineItems": row.line_items_json or [], "paymentEvents": row.payment_events_json or [],
        "notes": row.notes,
    }


def _invoice_pdf(row: CommercialInvoiceModel) -> BytesIO:
    from html import escape
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle

    buffer = BytesIO()
    styles = getSampleStyleSheet()
    document = SimpleDocTemplate(buffer, pagesize=A4, leftMargin=48, rightMargin=48,
                                 topMargin=48, bottomMargin=48)
    story = [Paragraph("Kalp Commercial Invoice", styles["Title"])]
    for label, value in [
        ("Invoice", row.invoice_number), ("Status", row.status.title()),
        ("Issued", row.issued_at.date().isoformat()),
        ("Due", row.due_at.date().isoformat() if row.due_at else "On receipt"),
        ("Bill to", str((row.recipient_json or {}).get("name") or row.bill_to_id)),
    ]:
        story.append(Paragraph(f"<b>{label}:</b> {escape(str(value))}", styles["Normal"]))
    story.append(Spacer(1, 18))
    rows = [["Description", "Qty", "Rate", "Amount"]]
    for item in row.line_items_json or []:
        rows.append([Paragraph(escape(str(item.get("description", "Line item"))), styles["Normal"]),
                     str(item.get("quantity", 1)),
                     f"{int(item.get('unitPriceMinor', 0)) / 100:,.2f}",
                     f"{int(item.get('amountMinor', 0)) / 100:,.2f}"])
    table = Table(rows, colWidths=[document.width - 205, 35, 80, 90], repeatRows=1)
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#eef2f6")),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("ALIGN", (1, 0), (-1, -1), "RIGHT"), ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 8), ("TOPPADDING", (0, 0), (-1, -1), 8),
        ("LINEBELOW", (0, 0), (-1, -1), 0.3, colors.lightgrey),
    ]))
    story.extend([table, Spacer(1, 16)])
    for label, amount in [("Subtotal", row.subtotal_minor), ("Tax", row.tax_minor),
                          ("Total", row.total_minor), ("Paid", row.amount_paid_minor),
                          ("Balance", row.total_minor - row.amount_paid_minor)]:
        story.append(Paragraph(f"<b>{label}: {escape(row.currency)} {amount / 100:,.2f}</b>", styles["Normal"]))
    document.build(story)
    buffer.seek(0)
    return buffer


def _authorize_owner(db: Session, session: SessionContext, owner_type: str, owner_id: str) -> None:
    if session.role in {"platform_owner", "platform_admin", "super_admin"}:
        return
    agency_scope = session.role in {"agency", "agency_admin", "agency_owner"}
    if agency_scope and owner_type == "agency" and session.agency_id == owner_id:
        return
    if owner_type == "business":
        tenant = db.get(TenantModel, owner_id)
        if tenant and (session.tenant_id == owner_id or (agency_scope and session.agency_id == tenant.agency_id)):
            return
    raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Commercial account is outside the authenticated scope.")


def _authorize_wallet(db: Session, session: SessionContext, wallet_id: str) -> CreditWalletModel:
    wallet = db.get(CreditWalletModel, wallet_id)
    if wallet is None:
        raise HTTPException(status_code=404, detail="Credit wallet was not found.")
    account = db.get(CommercialAccountModel, wallet.account_id)
    if account is None:
        raise HTTPException(status_code=404, detail="Commercial account was not found.")
    _authorize_owner(db, session, account.owner_type, account.owner_id)
    return wallet


def _authorize_account(db: Session, session: SessionContext, account_id: str) -> CommercialAccountModel:
    account = db.get(CommercialAccountModel, account_id)
    if account is None:
        raise HTTPException(status_code=404, detail="Commercial account was not found.")
    _authorize_owner(db, session, account.owner_type, account.owner_id)
    return account


def _authorize_reservation(db: Session, session: SessionContext, reservation_id: str) -> CreditReservationModel:
    reservation = db.get(CreditReservationModel, reservation_id)
    if reservation is None:
        raise HTTPException(status_code=404, detail="Credit reservation was not found.")
    _authorize_wallet(db, session, reservation.wallet_id)
    return reservation


@router.get("/plans")
def list_plans(
    audience: str | None = Query(default=None),
    session: SessionContext = Depends(require_permission("commercial.catalog.read")),
    db: Session = Depends(get_db_session),
):
    del session
    statement = select(CommercialPlanModel).order_by(CommercialPlanModel.audience, CommercialPlanModel.price_minor)
    if audience:
        statement = statement.where(CommercialPlanModel.audience == audience)
    return {"plans": [_plan(row) for row in db.scalars(statement)]}


@router.post("/plans", status_code=status.HTTP_201_CREATED)
def create_plan(
    payload: CommercialPlanCreate,
    session: SessionContext = Depends(require_permission("commercial.catalog.manage")),
    db: Session = Depends(get_db_session),
):
    try:
        return {"plan": _plan(commercial.create_plan(
            db, actor_user_id=str(session.user_id), **payload.model_dump()
        ))}
    except (ValueError, LookupError) as exc:
        raise _error(exc) from exc


@router.post("/accounts", status_code=status.HTTP_201_CREATED)
def create_account(
    payload: CommercialAccountCreate,
    session: SessionContext = Depends(require_permission("commercial.accounts.manage")),
    db: Session = Depends(get_db_session),
):
    if payload.owner_type == "agency" and db.get(AgencyModel, payload.owner_id) is None:
        raise HTTPException(status_code=404, detail="Agency was not found.")
    if payload.owner_type == "business" and db.get(TenantModel, payload.owner_id) is None:
        raise HTTPException(status_code=404, detail="Business was not found.")
    _authorize_owner(db, session, payload.owner_type, payload.owner_id)
    try:
        account = commercial.create_account(
            db, actor_user_id=str(session.user_id), **payload.model_dump()
        )
        value = commercial.account_snapshot(db, owner_type=account.owner_type, owner_id=account.owner_id)
        return {"data": _snapshot(value)}
    except (ValueError, LookupError) as exc:
        raise _error(exc) from exc


@router.get("/accounts/{owner_type}/{owner_id}")
def get_account(
    owner_type: str,
    owner_id: str,
    session: SessionContext = Depends(require_permission("commercial.accounts.read")),
    db: Session = Depends(get_db_session),
):
    _authorize_owner(db, session, owner_type, owner_id)
    value = commercial.account_snapshot(db, owner_type=owner_type, owner_id=owner_id)
    if value is None:
        raise HTTPException(status_code=404, detail="Commercial account was not found.")
    return {"data": _snapshot(value)}


@router.get("/current")
def get_current_account(
    owner_id: str | None = Query(default=None),
    session: SessionContext = Depends(require_permission("commercial.accounts.read")),
    db: Session = Depends(get_db_session),
):
    """Return the commercial account selected by the authenticated scope.

    Business context wins when both Agency and Business identifiers are present,
    matching the rest of the tenant-selected Admin experience.
    """
    if owner_id:
        owner_type = "business"
        _authorize_owner(db, session, owner_type, owner_id)
    elif session.tenant_id:
        owner_type, owner_id = "business", session.tenant_id
    elif session.agency_id:
        owner_type, owner_id = "agency", session.agency_id
    else:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Select a Business or Agency before reading a commercial account.",
        )
    value = commercial.account_snapshot(db, owner_type=owner_type, owner_id=owner_id)
    if value is None:
        raise HTTPException(status_code=404, detail="Commercial account was not found.")
    return {"data": _snapshot(value)}


@router.get("/invoices")
def invoices(
    account_id: str = Query(),
    limit: int = Query(default=100, ge=1, le=200),
    session: SessionContext = Depends(require_permission("commercial.accounts.read")),
    db: Session = Depends(get_db_session),
):
    _authorize_account(db, session, account_id)
    return {"invoices": [_invoice(row) for row in commercial.list_invoices(db, account_id=account_id, limit=limit)]}


@router.post("/invoices", status_code=status.HTTP_201_CREATED)
def issue_invoice(
    account_id: str,
    payload: CommercialInvoiceIssueRequest,
    session: SessionContext = Depends(require_permission("commercial.accounts.manage")),
    db: Session = Depends(get_db_session),
):
    _authorize_account(db, session, account_id)
    try:
        row = commercial.issue_invoice(db, account_id=account_id, actor_user_id=str(session.user_id), **payload.model_dump())
        return {"invoice": _invoice(row)}
    except (ValueError, LookupError) as exc:
        raise _error(exc) from exc


@router.get("/invoices/{invoice_id}/pdf")
def invoice_pdf(
    invoice_id: str,
    session: SessionContext = Depends(require_permission("commercial.accounts.read")),
    db: Session = Depends(get_db_session),
):
    row = db.get(CommercialInvoiceModel, invoice_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Commercial invoice was not found.")
    _authorize_account(db, session, row.account_id)
    return StreamingResponse(
        _invoice_pdf(row), media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{row.invoice_number}.pdf"'},
    )


@router.post("/invoices/{invoice_id}/payments")
def record_invoice_payment(
    invoice_id: str,
    payload: CommercialInvoicePaymentRequest,
    session: SessionContext = Depends(require_permission("commercial.accounts.manage")),
    db: Session = Depends(get_db_session),
):
    row = db.get(CommercialInvoiceModel, invoice_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Commercial invoice was not found.")
    _authorize_account(db, session, row.account_id)
    try:
        return {"invoice": _invoice(commercial.record_invoice_payment(db, invoice_id=invoice_id, actor_user_id=str(session.user_id), **payload.model_dump()))}
    except (ValueError, LookupError) as exc:
        raise _error(exc) from exc


@router.post("/invoices/{invoice_id}/reminders", status_code=status.HTTP_202_ACCEPTED)
def queue_invoice_reminder(
    invoice_id: str,
    payload: CommercialInvoiceReminderRequest,
    session: SessionContext = Depends(require_permission("commercial.accounts.manage")),
    db: Session = Depends(get_db_session),
):
    row = db.get(CommercialInvoiceModel, invoice_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Commercial invoice was not found.")
    _authorize_account(db, session, row.account_id)
    try:
        updated = commercial.queue_invoice_reminder(
            db, invoice_id=invoice_id, actor_user_id=str(session.user_id), **payload.model_dump()
        )
        return {"invoice": _invoice(updated), "queued": True}
    except (ValueError, LookupError) as exc:
        raise _error(exc) from exc


@router.put("/accounts/{account_id}/services/{service_type}")
def set_service(
    account_id: str,
    service_type: str,
    payload: ServiceProfileWrite,
    session: SessionContext = Depends(require_permission("commercial.accounts.manage")),
    db: Session = Depends(get_db_session),
):
    _authorize_account(db, session, account_id)
    if service_type != payload.service_type:
        raise HTTPException(status_code=409, detail="Service type does not match the request path.")
    try:
        row = commercial.set_service_profile(
            db, account_id=account_id, actor_user_id=str(session.user_id), **payload.model_dump()
        )
        return {"service": {"id": row.id, "serviceType": row.service_type, "profileCode": row.profile_code}}
    except (ValueError, LookupError) as exc:
        raise _error(exc) from exc


@router.post("/wallets/{wallet_id}/grants")
def grant(
    wallet_id: str,
    payload: CreditGrantRequest,
    session: SessionContext = Depends(require_permission("commercial.wallets.manage")),
    db: Session = Depends(get_db_session),
):
    _authorize_wallet(db, session, wallet_id)
    try:
        row = commercial.grant_credits(db, wallet_id=wallet_id, actor_user_id=str(session.user_id), **payload.model_dump())
        return {"entryId": row.id, "available": row.available_after, "reserved": row.reserved_after}
    except (ValueError, LookupError) as exc:
        raise _error(exc) from exc


@router.post("/wallets/{wallet_id}/reservations", status_code=status.HTTP_201_CREATED)
def reserve(
    wallet_id: str,
    payload: CreditReserveRequest,
    session: SessionContext = Depends(require_permission("commercial.usage.execute")),
    db: Session = Depends(get_db_session),
):
    _authorize_wallet(db, session, wallet_id)
    try:
        row = commercial.reserve_credits(db, wallet_id=wallet_id, requested_by=str(session.user_id), **payload.model_dump())
        return {"reservationId": row.id, "status": row.status, "reservedAmount": row.reserved_amount}
    except (ValueError, LookupError) as exc:
        raise _error(exc) from exc


@router.post("/reservations/{reservation_id}/settle")
def settle(
    reservation_id: str,
    payload: CreditSettleRequest,
    session: SessionContext = Depends(require_permission("commercial.usage.execute")),
    db: Session = Depends(get_db_session),
):
    _authorize_reservation(db, session, reservation_id)
    try:
        row = commercial.settle_reservation(db, reservation_id=reservation_id, actor_user_id=str(session.user_id), **payload.model_dump())
        return {"reservationId": row.id, "status": row.status, "consumedAmount": row.consumed_amount}
    except (ValueError, LookupError) as exc:
        raise _error(exc) from exc


@router.post("/reservations/{reservation_id}/release")
def release(
    reservation_id: str,
    payload: CreditReleaseRequest,
    session: SessionContext = Depends(require_permission("commercial.usage.execute")),
    db: Session = Depends(get_db_session),
):
    _authorize_reservation(db, session, reservation_id)
    try:
        row = commercial.release_reservation(db, reservation_id=reservation_id, actor_user_id=str(session.user_id), **payload.model_dump())
        return {"reservationId": row.id, "status": row.status}
    except (ValueError, LookupError) as exc:
        raise _error(exc) from exc


@router.get("/wallets/{wallet_id}/ledger")
def ledger(
    wallet_id: str,
    limit: int = Query(default=100, ge=1, le=200),
    session: SessionContext = Depends(require_permission("commercial.accounts.read")),
    db: Session = Depends(get_db_session),
):
    _authorize_wallet(db, session, wallet_id)
    return {"entries": [
        {
            "id": row.id,
            "sequence": row.sequence,
            "type": row.entry_type,
            "amount": row.amount,
            "availableAfter": row.available_after,
            "reservedAfter": row.reserved_after,
            "capabilityCode": row.capability_code,
            "referenceType": row.reference_type,
            "referenceId": row.reference_id,
            "createdAt": row.created_at,
        }
        for row in commercial.list_ledger(db, wallet_id=wallet_id, limit=limit)
    ]}
