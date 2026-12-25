# app/payment/base.py
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any
from enum import Enum

@dataclass
class CreateOrderInput:
    amount: int              # smallest unit (paise, cents)
    currency: str
    internal_order_id: str
    customer_email: str = ""
    customer_name: str = ""

@dataclass
class CreateOrderResult:
    gateway_order_id: str    # e.g. order_XXXXX from Razorpay
    gateway_order_data: dict[str, Any]

@dataclass
class VerifyPaymentInput:
    gateway_order_id: str
    transaction_id: str
    extra: dict[str, Any]    # gateway-specific fields (signature, etc.)
    expected_amount_minor: int | None = None
    expected_currency: str | None = None
    internal_order_id: str | None = None
    allow_mock: bool = False
    is_production: bool = False

@dataclass
class VerifyPaymentResult:
    verified: bool
    transaction_id: str
    gateway_order_id: str
    failure_reason: str | None = None
    provider_data: dict[str, Any] | None = None



@dataclass
class RefundPaymentInput:
    transaction_id: str
    amount: int
    currency: str
    internal_order_id: str
    reason: str
    idempotency_key: str


@dataclass
class RefundPaymentResult:
    provider_refund_id: str
    status: str
    provider_data: dict[str, Any]

class PaymentGateway(ABC):
    id: str
    name: str

    @abstractmethod
    async def create_order(self, input: CreateOrderInput) -> CreateOrderResult:
        ...

    @abstractmethod
    async def verify_payment(self, input: VerifyPaymentInput) -> VerifyPaymentResult:
        ...

    async def refund_payment(self, input: RefundPaymentInput) -> RefundPaymentResult:
        raise NotImplementedError(f"{self.name} does not support automatic refunds")

# for webhook

class PaymentEventType(str, Enum):
    PAYMENT_SUCCESS = "payment_success"
    PAYMENT_FAILED = "payment_failed"
    REFUND_PROCESSED = "refund_processed"
    IGNORED = "ignored"          # event types we don't act on


@dataclass
class NormalizedPaymentEvent:
    event_type: PaymentEventType
    event_id: str | None          # gateway's unique event/delivery id (dedup)
    transaction_id: str | None    # gateway payment id
    gateway_order_id: str | None  # gateway's order/intent id
    internal_order_id: str | None # YOUR order id (from notes/metadata)
    tenant_hint: str | None       # tenant_id from notes/metadata (cross-check)
    amount: int | None            # smallest unit (paise/cents)
    currency: str | None
    payment_method: str | None
    failure_reason: str | None
    raw: dict[str, Any] 

class WebhookAdapter(ABC):
    @abstractmethod
    async def verify_signature(
        self, raw_body: bytes, headers: dict[str, str], credentials: dict[str, Any]
    ) -> bool: ...

    @abstractmethod
    def parse_event(self, raw_body: bytes) -> NormalizedPaymentEvent: ...
