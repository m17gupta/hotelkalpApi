import hashlib
import hmac
import json
import time
from typing import Any

import httpx

from app.utils.payment.base import (
    CreateOrderInput, CreateOrderResult, NormalizedPaymentEvent,
    PaymentEventType, PaymentGateway, RefundPaymentInput, RefundPaymentResult,
    VerifyPaymentInput, VerifyPaymentResult,
    WebhookAdapter,
)


class StripeGateway(PaymentGateway):
    id = "stripe"
    name = "Stripe"

    def __init__(self, credentials: dict[str, Any]):
        self.credentials = credentials

    async def create_order(self, input: CreateOrderInput) -> CreateOrderResult:
        headers = {
            "Authorization": f"Bearer {self.credentials['apiSecret']}",
            "Idempotency-Key": input.internal_order_id,
        }
        data = {
            "amount": str(input.amount),
            "currency": input.currency.lower(),
            "automatic_payment_methods[enabled]": "true",
            "receipt_email": input.customer_email,
            "metadata[order_id]": input.internal_order_id,
            "metadata[tenant_db]": str(self.credentials.get("tenantDb", "")),
        }
        async with httpx.AsyncClient(timeout=20) as client:
            response = await client.post("https://api.stripe.com/v1/payment_intents", headers=headers, data=data)
            response.raise_for_status()
            intent = response.json()
        return CreateOrderResult(gateway_order_id=intent["id"], gateway_order_data=intent)

    async def verify_payment(self, input: VerifyPaymentInput) -> VerifyPaymentResult:
        if input.allow_mock and not input.is_production:
            return VerifyPaymentResult(
                verified=True,
                transaction_id=input.transaction_id,
                gateway_order_id=input.gateway_order_id,
                provider_data={"mock": True},
            )
        return VerifyPaymentResult(
            verified=False,
            transaction_id=input.transaction_id,
            gateway_order_id=input.gateway_order_id,
            failure_reason="Stripe payment capture requires server-side integration; mock capture is disabled.",
        )


    async def refund_payment(self, input: RefundPaymentInput) -> RefundPaymentResult:
        headers = {
            "Authorization": f"Bearer {self.credentials['apiSecret']}",
            "Idempotency-Key": input.idempotency_key,
        }
        data = {
            "charge": input.transaction_id,
            "amount": str(input.amount),
            "metadata[order_id]": input.internal_order_id,
            "metadata[reason]": input.reason,
        }
        async with httpx.AsyncClient(timeout=20) as client:
            response = await client.post(
                "https://api.stripe.com/v1/refunds", headers=headers, data=data
            )
            response.raise_for_status()
            refund = response.json()
        return RefundPaymentResult(
            provider_refund_id=str(refund["id"]),
            status=str(refund.get("status") or "pending"),
            provider_data=refund,
        )


class StripeWebhookAdapter(WebhookAdapter):
    async def verify_signature(self, raw_body: bytes, headers: dict[str, str], credentials: dict[str, Any]) -> bool:
        secret = str(credentials.get("webhookSecret") or "")
        signature = headers.get("stripe-signature", "")
        values: dict[str, list[str]] = {}
        for part in signature.split(","):
            key, _, value = part.partition("=")
            values.setdefault(key, []).append(value)
        try:
            timestamp = int(values["t"][0])
        except (KeyError, ValueError):
            return False
        if not secret or abs(int(time.time()) - timestamp) > 300:
            return False
        expected = hmac.new(secret.encode(), f"{timestamp}.".encode() + raw_body, hashlib.sha256).hexdigest()
        return any(hmac.compare_digest(expected, candidate) for candidate in values.get("v1", []))

    def parse_event(self, raw_body: bytes) -> NormalizedPaymentEvent:
        event = json.loads(raw_body)
        kind = event.get("type", "")
        entity = event.get("data", {}).get("object", {}) or {}
        metadata = entity.get("metadata") or {}
        mapping = {
            "payment_intent.succeeded": PaymentEventType.PAYMENT_SUCCESS,
            "payment_intent.payment_failed": PaymentEventType.PAYMENT_FAILED,
            "charge.refunded": PaymentEventType.REFUND_PROCESSED,
            "refund.updated": PaymentEventType.REFUND_PROCESSED if entity.get("status") == "succeeded" else PaymentEventType.IGNORED,
        }
        amount = entity.get("amount_received") or entity.get("amount_refunded") or entity.get("amount")
        return NormalizedPaymentEvent(
            event_type=mapping.get(kind, PaymentEventType.IGNORED),
            event_id=event.get("id"),
            transaction_id=entity.get("latest_charge") or entity.get("charge") or entity.get("id"),
            gateway_order_id=entity.get("payment_intent") or entity.get("id"),
            internal_order_id=metadata.get("order_id"),
            tenant_hint=metadata.get("tenant_db") or metadata.get("tenant_id"),
            amount=int(amount) if amount is not None else None,
            currency=str(entity.get("currency") or "").upper() or None,
            payment_method=None,
            failure_reason=(entity.get("last_payment_error") or {}).get("message"),
            raw=event,
        )
