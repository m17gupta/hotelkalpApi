from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Optional


# ---------------------------------------------------------------------------
# Data Models
# ---------------------------------------------------------------------------

@dataclass
class Address:
    name: str
    phone: str
    line1: str
    line2: str = ""
    city: str = ""
    state: str = ""
    pincode: str = ""
    country: str = ""


@dataclass
class ShipmentItem:
    name: str
    sku: str
    quantity: int
    unit_price: int  # in minor currency units (cents / paise)
    weight_grams: int = 0


@dataclass
class PackageInput:
    weight_grams: int
    dimensions_cm: tuple[int, int, int] | None = None  # (l, w, h)
    items: list[ShipmentItem] = field(default_factory=list)


@dataclass
class RateQuoteInput:
    origin: dict[str, Any]
    destination: dict[str, Any]
    packages: list[dict[str, Any]]
    currency: str
    payment_mode: str = "prepaid"  # "prepaid" | "cod"
    cod_amount: int = 0
    pickup_pincode: str = ""
    delivery_pincode: str = ""
    weight_grams: int = 0


# Backwards compatibility alias
ShippingQuoteInput = RateQuoteInput


@dataclass
class RateQuoteResult:
    provider: str
    service_code: str
    service_name: str
    amount_minor: int
    currency: str
    estimated_days: int | None = None
    carrier_id: str | None = None
    rate_id: str | None = None
    raw: dict[str, Any] | None = None

    @property
    def courier_name(self) -> str:
        return self.service_name

    @property
    def rate(self) -> int:
        return self.amount_minor


# Backwards compatibility alias
ShippingRate = RateQuoteResult


@dataclass
class CreateLabelInput:
    order_id: str
    order_number: str
    origin: dict[str, Any]
    destination: dict[str, Any]
    packages: list[dict[str, Any]]
    carrier: str | None = None
    carrier_id: str | None = None
    service_code: str | None = None
    rate_id: str | None = None
    idempotency_key: str | None = None
    test_mode: bool = False
    currency: str = "USD"
    total_minor: int = 0
    items: list[dict[str, Any]] = field(default_factory=list)
    internal_order_id: str = ""
    pickup_address: Address | None = None
    delivery_address: Address | None = None
    weight_grams: int = 0
    dimensions_cm: tuple[int, int, int] | None = None
    payment_mode: str = "prepaid"
    cod_amount: int = 0


@dataclass
class CreateLabelResult:
    provider_shipment_id: str
    carrier: str
    service: str
    tracking_number: str
    label_id: str | None = None
    label_download_url: str | None = None
    cost_minor: int = 0
    currency: str = "USD"
    raw: dict[str, Any] = field(default_factory=dict)

    # Easyship backwards compatibility properties
    @property
    def gateway_shipment_id(self) -> str:
        return self.provider_shipment_id

    @property
    def awb_number(self) -> str | None:
        return self.tracking_number

    @property
    def label_url(self) -> str | None:
        return self.label_download_url

    @property
    def gateway_data(self) -> dict[str, Any]:
        return self.raw


# Backwards compatibility aliases
CreateShipmentInput = CreateLabelInput
CreateShipmentResult = CreateLabelResult


@dataclass
class VoidLabelResult:
    voided: bool
    label_id: str | None = None
    message: str = ""
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def cancelled(self) -> bool:
        return self.voided

    @property
    def gateway_shipment_id(self) -> str:
        return self.label_id or ""


CancelShipmentResult = VoidLabelResult


@dataclass
class PushOrderInput:
    order_id: str
    order_number: str
    customer: dict[str, Any]
    destination: dict[str, Any]
    origin: dict[str, Any]
    items: list[dict[str, Any]]
    service_code: str | None = None
    payment_method: str = "card"
    total_minor: int = 0
    currency: str = "USD"
    test_mode: bool = False


@dataclass
class PushOrderResult:
    provider_order_id: str
    order_number: str
    status: str
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class CancelOrderResult:
    cancelled: bool
    provider_order_id: str
    message: str = ""
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class TrackingEvent:
    status: str
    description: str
    location: str | None = None
    timestamp: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class TrackingResult:
    carrier: str
    tracking_number: str
    status: str
    events: list[TrackingEvent] = field(default_factory=list)
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def awb_number(self) -> str:
        return self.tracking_number

    @property
    def current_status(self) -> str:
        return self.status


TrackShipmentResult = TrackingResult


class ShipmentEventType(str, Enum):
    PICKED_UP = "picked_up"
    IN_TRANSIT = "in_transit"
    OUT_FOR_DELIVERY = "out_for_delivery"
    DELIVERED = "delivered"
    FAILED_DELIVERY = "failed_delivery"
    RTO_INITIATED = "rto_initiated"
    CANCELLED = "cancelled"
    IGNORED = "ignored"


@dataclass
class NormalizedShipmentEvent:
    event_type: ShipmentEventType
    event_id: str | None = None
    awb_number: str | None = None
    gateway_shipment_id: str | None = None
    internal_order_id: str | None = None
    tenant_hint: str | None = None
    status_description: str | None = None
    location: str | None = None
    timestamp: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Provider Interface
# ---------------------------------------------------------------------------

class ShippingProvider(ABC):
    id: str
    name: str = ""
    capabilities: tuple[str, ...] = ("rates", "tracking")

    def __init__(self, credentials: dict[str, Any]):
        self.credentials = credentials

    async def get_rates(self, input: RateQuoteInput) -> list[RateQuoteResult]:
        raise NotImplementedError(f"{self.id} does not support rate quoting")

    async def create_label(self, input: CreateLabelInput) -> CreateLabelResult:
        raise NotImplementedError(f"{self.id} does not support label creation")

    async def void_label(self, label_id: str) -> VoidLabelResult:
        raise NotImplementedError(f"{self.id} does not support label voiding")

    async def get_tracking(self, tracking_number: str, carrier_code: str | None = None) -> TrackingResult:
        raise NotImplementedError(f"{self.id} does not support tracking")

    async def push_order(self, input: PushOrderInput) -> PushOrderResult:
        raise NotImplementedError(f"{self.id} does not support order push")

    async def cancel_order(self, provider_order_id: str) -> CancelOrderResult:
        raise NotImplementedError(f"{self.id} does not support order cancellation")

    def verify_webhook(self, raw_body: bytes, headers: dict[str, str], secret: str) -> bool:
        return True

    def parse_webhook(self, raw_body: bytes, headers: dict[str, str]) -> NormalizedShipmentEvent:
        raise NotImplementedError(f"{self.id} does not support webhook parsing")

    # Compatibility methods
    async def quote(self, request: RateQuoteInput) -> list[RateQuoteResult]:
        return await self.get_rates(request)

    async def track(self, tracking_number: str) -> dict[str, Any]:
        result = await self.get_tracking(tracking_number)
        return result.raw if result.raw else {"status": result.status, "tracking_number": tracking_number}

    async def create_shipment(self, input: CreateLabelInput) -> CreateLabelResult:
        return await self.create_label(input)

    async def track_shipment(self, awb_number: str) -> TrackingResult:
        return await self.get_tracking(awb_number)

    async def cancel_shipment(self, gateway_shipment_id: str) -> VoidLabelResult:
        return await self.void_label(gateway_shipment_id)


ShippingGateway = ShippingProvider


class ShippingWebhookAdapter(ABC):
    @abstractmethod
    def verify_signature(self, raw_body: bytes, headers: dict[str, str], secret: str) -> bool:
        ...

    @abstractmethod
    def parse_event(self, raw_body: bytes) -> NormalizedShipmentEvent:
        ...
