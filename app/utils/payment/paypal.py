import base64
import json
from decimal import Decimal
from typing import Any

import httpx

from app.utils.payment.base import (
    CreateOrderInput, CreateOrderResult, NormalizedPaymentEvent,
    PaymentEventType, PaymentGateway, RefundPaymentInput, RefundPaymentResult,
    VerifyPaymentInput, VerifyPaymentResult,
    WebhookAdapter,
)


def _base(credentials: dict[str, Any]) -> str:
    return "https://api-m.sandbox.paypal.com" if credentials.get("testMode", True) else "https://api-m.paypal.com"


async def _token(credentials: dict[str, Any]) -> str:
    auth = base64.b64encode(f"{credentials['apiKey']}:{credentials['apiSecret']}".encode()).decode()
    async with httpx.AsyncClient(timeout=20) as client:
        response = await client.post(f"{_base(credentials)}/v1/oauth2/token", headers={"Authorization": f"Basic {auth}"}, data={"grant_type": "client_credentials"})
        response.raise_for_status()
        return str(response.json()["access_token"])


class PayPalGateway(PaymentGateway):
    id = "paypal"
    name = "PayPal"

    def __init__(self, credentials: dict[str, Any]):
        self.credentials = credentials

    async def create_order(self, input: CreateOrderInput) -> CreateOrderResult:
        token = await _token(self.credentials)
        body = {
            "intent": "CAPTURE",
            "purchase_units": [{
                "reference_id": input.internal_order_id,
                "custom_id": input.internal_order_id,
                "amount": {"currency_code": input.currency.upper(), "value": f"{Decimal(input.amount) / Decimal(100):.2f}"},
            }],
        }
        async with httpx.AsyncClient(timeout=20) as client:
            response = await client.post(
                f"{_base(self.credentials)}/v2/checkout/orders",
                headers={"Authorization": f"Bearer {token}", "PayPal-Request-Id": input.internal_order_id, "Content-Type": "application/json"},
                json=body,
            )
            response.raise_for_status()
            order = response.json()
        return CreateOrderResult(gateway_order_id=order["id"], gateway_order_data=order)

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
            failure_reason="PayPal payment capture requires server-side integration; mock capture is disabled.",
        )


    async def refund_payment(self, input: RefundPaymentInput) -> RefundPaymentResult:
        token = await _token(self.credentials)
        body = {
            "amount": {
                "value": f"{Decimal(input.amount) / Decimal(100):.2f}",
                "currency_code": input.currency.upper(),
            },
            "note_to_payer": input.reason[:255],
        }
        async with httpx.AsyncClient(timeout=20) as client:
            response = await client.post(
                f"{_base(self.credentials)}/v2/payments/captures/{input.transaction_id}/refund",
                headers={
                    "Authorization": f"Bearer {token}",
                    "PayPal-Request-Id": input.idempotency_key,
                    "Content-Type": "application/json",
                },
                json=body,
            )
            response.raise_for_status()
            refund = response.json()
        return RefundPaymentResult(
            provider_refund_id=str(refund["id"]),
            status=str(refund.get("status") or "PENDING").lower(),
            provider_data=refund,
        )


class PayPalWebhookAdapter(WebhookAdapter):
    async def verify_signature(self, raw_body: bytes, headers: dict[str, str], credentials: dict[str, Any]) -> bool:
        webhook_id = credentials.get("webhookId")
        required = ("paypal-auth-algo", "paypal-cert-url", "paypal-transmission-id", "paypal-transmission-sig", "paypal-transmission-time")
        if not webhook_id or any(not headers.get(key) for key in required):
            return False
        token = await _token(credentials)
        body = {
            "auth_algo": headers["paypal-auth-algo"], "cert_url": headers["paypal-cert-url"],
            "transmission_id": headers["paypal-transmission-id"], "transmission_sig": headers["paypal-transmission-sig"],
            "transmission_time": headers["paypal-transmission-time"], "webhook_id": webhook_id,
            "webhook_event": json.loads(raw_body),
        }
        async with httpx.AsyncClient(timeout=20) as client:
            response = await client.post(
                f"{_base(credentials)}/v1/notifications/verify-webhook-signature",
                headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"}, json=body,
            )
            response.raise_for_status()
            return response.json().get("verification_status") == "SUCCESS"

    def parse_event(self, raw_body: bytes) -> NormalizedPaymentEvent:
        event = json.loads(raw_body)
        kind = event.get("event_type", "")
        entity = event.get("resource", {}) or {}
        units = entity.get("purchase_units") or []
        unit = units[0] if units else {}
        capture = ((entity.get("supplementary_data") or {}).get("related_ids") or {})
        amount_obj = entity.get("amount") or unit.get("amount") or {}
        mapping = {
            "PAYMENT.CAPTURE.COMPLETED": PaymentEventType.PAYMENT_SUCCESS,
            "PAYMENT.CAPTURE.DENIED": PaymentEventType.PAYMENT_FAILED,
            "PAYMENT.CAPTURE.REFUNDED": PaymentEventType.REFUND_PROCESSED,
        }
        value = amount_obj.get("value")
        amount = int(Decimal(str(value)) * 100) if value is not None else None
        return NormalizedPaymentEvent(
            event_type=mapping.get(kind, PaymentEventType.IGNORED), event_id=event.get("id"),
            transaction_id=entity.get("id"), gateway_order_id=capture.get("order_id") or entity.get("id"),
            internal_order_id=entity.get("custom_id") or unit.get("custom_id") or unit.get("reference_id"),
            tenant_hint=None, amount=amount,
            currency=str(amount_obj.get("currency_code") or "").upper() or None,
            payment_method="paypal", failure_reason=None, raw=event,
        )
