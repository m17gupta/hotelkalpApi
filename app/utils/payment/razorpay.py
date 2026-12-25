# app/payment/gateways/razorpay.py
import hmac
import hashlib
import razorpay
from app.utils.payment.base import (
    PaymentGateway,
    CreateOrderInput, CreateOrderResult,
    RefundPaymentInput, RefundPaymentResult,
    VerifyPaymentInput, VerifyPaymentResult,
    WebhookAdapter, PaymentEventType, NormalizedPaymentEvent
)
from typing import Any
import json


class RazorpayGateway(PaymentGateway):
    id = "razorpay"
    name = "Razorpay"

    def __init__(self, credentials: dict[str, Any]):
        self.credentials = credentials
        api_key = str(credentials.get("apiKey", ""))
        api_secret = str(credentials.get("apiSecret", ""))
        self.is_mock = api_key.startswith("rzp_test_mock") or credentials.get("mock", False)
        if not self.is_mock:
            try:
                self.client = razorpay.Client(auth=(api_key, api_secret))
            except Exception:
                self.is_mock = True
        else:
            self.client = None

    async def create_order(self, input: CreateOrderInput) -> CreateOrderResult:
        if self.is_mock:
            from uuid import uuid4
            mock_id = f"order_mock_{uuid4().hex[:14]}"
            mock_order = {
                "id": mock_id,
                "entity": "order",
                "amount": input.amount,
                "amount_paid": 0,
                "amount_due": input.amount,
                "currency": input.currency or "INR",
                "receipt": input.internal_order_id,
                "status": "created",
                "attempts": 0,
                "notes": {},
                "created_at": 1727700000,
            }
            return CreateOrderResult(
                gateway_order_id=mock_id,
                gateway_order_data=mock_order,
            )

        order = self.client.order.create({
            # CreateOrderInput is already expressed in the currency's smallest unit.
            "amount": input.amount,
            "currency": input.currency or "INR",
            "receipt": input.internal_order_id,   # your ORD-xxx goes here
            "payment_capture": True
        })

        return CreateOrderResult(
            gateway_order_id=order["id"],          # order_XXXXXXXXX ✅
            gateway_order_data=order,
        )

    async def verify_payment(self, input: VerifyPaymentInput) -> VerifyPaymentResult:
        if self.is_mock:
            if not input.allow_mock or input.is_production:
                return VerifyPaymentResult(
                    verified=False,
                    transaction_id=input.transaction_id,
                    gateway_order_id=input.gateway_order_id,
                    failure_reason="Mock Razorpay payment is not permitted in this environment.",
                )
            return VerifyPaymentResult(
                verified=True,
                transaction_id=input.transaction_id,
                gateway_order_id=input.gateway_order_id,
                provider_data={"mock": True},
            )

        # 1. Verify HMAC-SHA256 signature
        signature = (
            input.extra.get("razorpay_signature")
            or input.extra.get("razorpaySignature")
            or ""
        )
        api_secret = str(self.credentials.get("apiSecret", ""))
        body = f"{input.gateway_order_id}|{input.transaction_id}"
        expected_sig = hmac.new(
            api_secret.encode(),
            body.encode(),
            hashlib.sha256,
        ).hexdigest()

        if not signature or not hmac.compare_digest(expected_sig, signature):
            return VerifyPaymentResult(
                verified=False,
                transaction_id=input.transaction_id,
                gateway_order_id=input.gateway_order_id,
                failure_reason="Razorpay payment signature mismatch.",
            )

        # 2. Fetch payment from Razorpay API
        if not self.client:
            return VerifyPaymentResult(
                verified=False,
                transaction_id=input.transaction_id,
                gateway_order_id=input.gateway_order_id,
                failure_reason="Razorpay API client not configured.",
            )

        try:
            payment = self.client.payment.fetch(input.transaction_id)
        except Exception as exc:
            return VerifyPaymentResult(
                verified=False,
                transaction_id=input.transaction_id,
                gateway_order_id=input.gateway_order_id,
                failure_reason=f"Failed to fetch payment details from Razorpay: {exc}",
            )

        # Authorization alone can expire/refund; only captured funds settle an order.
        payment_status = str(payment.get("status") or "").lower()
        if payment_status != "captured":
            return VerifyPaymentResult(
                verified=False,
                transaction_id=input.transaction_id,
                gateway_order_id=input.gateway_order_id,
                failure_reason="Razorpay payment has not been captured yet. Wait for capture before confirming the order.",
                provider_data=payment,
            )

        # 4. Confirm amount matches order total_minor
        payment_amount = int(payment.get("amount") or 0)
        if input.expected_amount_minor is not None and payment_amount != input.expected_amount_minor:
            return VerifyPaymentResult(
                verified=False,
                transaction_id=input.transaction_id,
                gateway_order_id=input.gateway_order_id,
                failure_reason=f"Razorpay payment amount ({payment_amount}) does not match order total ({input.expected_amount_minor}).",
                provider_data=payment,
            )

        # 5. Confirm currency matches
        payment_currency = str(payment.get("currency") or "").upper()
        if input.expected_currency and payment_currency != input.expected_currency.upper():
            return VerifyPaymentResult(
                verified=False,
                transaction_id=input.transaction_id,
                gateway_order_id=input.gateway_order_id,
                failure_reason=f"Razorpay payment currency '{payment_currency}' does not match order currency '{input.expected_currency}'.",
                provider_data=payment,
            )

        # 6. Confirm Razorpay order id matches stored payment intent gatewayOrderId
        payment_order_id = str(payment.get("order_id") or "")
        if not input.gateway_order_id or payment_order_id != input.gateway_order_id:
            return VerifyPaymentResult(
                verified=False,
                transaction_id=input.transaction_id,
                gateway_order_id=input.gateway_order_id,
                failure_reason=f"Razorpay order ID '{payment_order_id}' does not match intent order ID '{input.gateway_order_id}'.",
                provider_data=payment,
            )

        return VerifyPaymentResult(
            verified=True,
            transaction_id=input.transaction_id,
            gateway_order_id=input.gateway_order_id,
            provider_data=payment,
        )


    async def refund_payment(self, input: RefundPaymentInput) -> RefundPaymentResult:
        if self.is_mock:
            from uuid import uuid4
            mock_refund_id = f"rfnd_mock_{uuid4().hex[:14]}"
            return RefundPaymentResult(
                provider_refund_id=mock_refund_id,
                status="processed",
                provider_data={"id": mock_refund_id, "amount": input.amount, "status": "processed"},
            )

        refund = self.client.payment.refund(
            input.transaction_id,
            {
                "amount": input.amount,
                "notes": {
                    "order_id": input.internal_order_id,
                    "reason": input.reason,
                    "idempotency_key": input.idempotency_key,
                },
            },
        )
        return RefundPaymentResult(
            provider_refund_id=str(refund["id"]),
            status=str(refund.get("status") or "processing"),
            provider_data=refund,
        )
    
class RazorPayAdapter(WebhookAdapter):
    async def verify_signature(self, raw_body, headers, credentials):
        if str(credentials.get("apiKey", "")).startswith("rzp_test_mock") or credentials.get("mock"):
            return True
        sig = headers.get("x-razorpay-signature")
        secret = credentials.get("webhookSecret")
        if not sig or not secret:
            return False
        expected = hmac.new(secret.encode(), raw_body, hashlib.sha256).hexdigest()
        return hmac.compare_digest(expected,sig)
    
    def parse_event(self, raw_body):
        event = json.loads(raw_body)
        etype = event.get("event","")
        payload = event.get("payload", {})
        payment_entity = (payload.get("payment", {}).get("entity", {})) or {}
        order_entity = (payload.get("order", {}).get("entity", {})) or {}
        refund_entity = (payload.get("refund", {}).get("entity", {})) or {}
        entity = refund_entity or payment_entity or order_entity
        notes = entity.get("notes") or {}

        if etype in ("payment.captured", "order.paid"):
            mapped = PaymentEventType.PAYMENT_SUCCESS
        elif etype == "payment.failed":
            mapped = PaymentEventType.PAYMENT_FAILED
        elif etype.startswith("refund."):
            mapped = PaymentEventType.REFUND_PROCESSED
        else:
            mapped = PaymentEventType.IGNORED

        return NormalizedPaymentEvent(
            event_type=mapped,
            event_id=event.get("id") or event.get("x_event_id") or f"{etype}:{entity.get('id')}",
            transaction_id=entity.get("payment_id") or payment_entity.get("id") or entity.get("id"),
            gateway_order_id=entity.get("order_id") or order_entity.get("id"),
            internal_order_id=notes.get("order_id"),
            tenant_hint=notes.get("tenant_db") or notes.get("tenant_id"),
            amount=entity.get("amount"),
            currency=entity.get("currency"),
            payment_method=entity.get("method"),
            failure_reason=entity.get("error_description"),
            raw=event,
        )
