import json
from typing import Any

import httpx

try:
    from jose import jwt, JWTError
except ImportError:
    try:
        import jwt  # type: ignore
        from jwt import PyJWTError as JWTError  # type: ignore
    except ImportError:
        jwt = None  # type: ignore
        JWTError = Exception  # type: ignore

from app.utils.shipping.base import (
    CancelShipmentResult,
    CreateShipmentInput,
    CreateShipmentResult,
    NormalizedShipmentEvent,
    RateQuoteInput,
    RateQuoteResult,
    ShipmentEventType,
    ShippingProvider,
    ShippingWebhookAdapter,
    TrackingEvent,
    TrackShipmentResult,
)


class EasyshipProvider(ShippingProvider):
    id = "easyship"
    name = "Easyship"
    capabilities = ("rates", "shipments", "tracking", "cancel")
    BASE_URL = "https://public-api.easyship.com/2024-09"

    def __init__(self, credentials: dict[str, Any]):
        super().__init__(credentials)

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self.BASE_URL,
            headers={
                "Authorization": f"Bearer {self.credentials.get('apiToken') or self.credentials.get('apiKey') or ''}",
                "Content-Type": "application/json",
            },
            timeout=20.0,
        )

    @staticmethod
    def _address_payload(addr) -> dict[str, Any]:
        if not addr:
            return {}
        if isinstance(addr, dict):
            return {
                "line_1": addr.get("line1") or addr.get("address1") or "",
                "line_2": addr.get("line2") or addr.get("address2") or None,
                "city": addr.get("city") or "",
                "state": addr.get("state") or "",
                "postal_code": addr.get("pincode") or addr.get("postalCode") or "",
                "country_alpha2": addr.get("country") or addr.get("countryCode") or "US",
                "contact_name": addr.get("name") or "",
                "contact_phone": addr.get("phone") or "",
            }
        return {
            "line_1": addr.line1,
            "line_2": addr.line2 or None,
            "city": addr.city,
            "state": addr.state,
            "postal_code": addr.pincode,
            "country_alpha2": addr.country,
            "contact_name": addr.name,
            "contact_phone": addr.phone,
        }

    async def create_shipment(self, input: CreateShipmentInput) -> CreateShipmentResult:
        items = [
            {
                "description": getattr(item, "name", str(item.get("name") if isinstance(item, dict) else "")),
                "sku": getattr(item, "sku", str(item.get("sku") if isinstance(item, dict) else "")),
                "quantity": getattr(item, "quantity", int(item.get("quantity") if isinstance(item, dict) else 1)),
                "declared_currency": "USD",
                "declared_customs_value": (
                    (getattr(item, "unit_price", int(item.get("unit_price", 0) if isinstance(item, dict) else 0)))
                    * (getattr(item, "quantity", int(item.get("quantity", 1) if isinstance(item, dict) else 1)))
                ) / 100,
            }
            for item in (input.items or [])
        ]

        parcel: dict[str, Any] = {
            "total_actual_weight": round(input.weight_grams / 1000, 3) if input.weight_grams else 0.5,
            "items": items,
        }
        if input.dimensions_cm:
            l, w, h = input.dimensions_cm
            parcel["box"] = {
                "outer_dimensions": {"length": l, "width": w, "height": h}
            }

        pickup = input.pickup_address or input.origin
        delivery = input.delivery_address or input.destination

        body: dict[str, Any] = {
            "origin_address": self._address_payload(pickup),
            "destination_address": self._address_payload(delivery),
            "parcels": [parcel],
            "shipping_settings": {
                "buy_label": True,
                "buy_label_synchronous": True,
                "printing_options": {"format": "url"},
            },
            "metadata": {"internal_order_id": input.internal_order_id or input.order_id},
        }

        async with self._client() as client:
            resp = await client.post("/shipments", json=body)
            resp.raise_for_status()
            data = resp.json()

        shipment = data.get("shipment", {})
        trackings = shipment.get("trackings") or []
        primary_tracking = trackings[0] if trackings else {}

        label_url = None
        for doc in shipment.get("shipping_documents", []):
            if doc.get("category") == "label" and doc.get("url"):
                label_url = doc["url"]

        return CreateShipmentResult(
            provider_shipment_id=shipment.get("easyship_shipment_id", ""),
            carrier="Easyship",
            service="Standard",
            tracking_number=primary_tracking.get("tracking_number") or "",
            label_id=shipment.get("easyship_shipment_id"),
            label_download_url=label_url,
            cost_minor=0,
            currency="USD",
            raw=data,
        )

    async def create_label(self, input: CreateShipmentInput) -> CreateShipmentResult:
        return await self.create_shipment(input)

    async def track_shipment(self, awb_number: str) -> TrackShipmentResult:
        async with self._client() as client:
            resp = await client.get("/shipments", params={"tracking_number": awb_number})
            resp.raise_for_status()
            shipments = resp.json().get("shipments", [])

        if not shipments:
            return TrackShipmentResult(
                carrier="Easyship", tracking_number=awb_number, status="unknown", events=[]
            )

        shipment_id = shipments[0]["easyship_shipment_id"]

        async with self._client() as client:
            resp = await client.get(f"/shipments/{shipment_id}/trackings")
            resp.raise_for_status()
            data = resp.json()

        checkpoints = data.get("checkpoints", [])
        events = [
            TrackingEvent(
                status=c.get("status", ""),
                description=c.get("message", ""),
                location=c.get("location"),
                timestamp=c.get("event_time"),
            )
            for c in checkpoints
        ]
        current_status = checkpoints[-1]["status"] if checkpoints else "unknown"

        return TrackShipmentResult(
            carrier="Easyship",
            tracking_number=awb_number,
            status=current_status,
            events=events,
            raw=data,
        )

    async def get_tracking(self, tracking_number: str, carrier_code: str | None = None) -> TrackShipmentResult:
        return await self.track_shipment(tracking_number)

    async def cancel_shipment(self, gateway_shipment_id: str) -> CancelShipmentResult:
        async with self._client() as client:
            resp = await client.post(f"/shipments/{gateway_shipment_id}/cancel")
            resp.raise_for_status()
            data = resp.json()

        cancelled = data.get("shipment", {}).get("delivery_state") in ("cancelled",)
        return CancelShipmentResult(
            voided=cancelled,
            label_id=gateway_shipment_id,
            message="Easyship cancellation requested",
            raw=data,
        )

    async def void_label(self, label_id: str) -> CancelShipmentResult:
        return await self.cancel_shipment(label_id)

    async def get_rates(self, input: RateQuoteInput) -> list[RateQuoteResult]:
        body = {
            "origin_country_alpha2": "US",
            "destination_country_alpha2": "US",
            "origin_postal_code": input.pickup_pincode or (input.origin or {}).get("postalCode", ""),
            "destination_postal_code": input.delivery_pincode or (input.destination or {}).get("postalCode", ""),
            "taxes_duties_paid_by": "sender",
            "parcels": [{"total_actual_weight": round((input.weight_grams or 1000) / 1000, 3)}],
        }
        async with self._client() as client:
            resp = await client.post("/rates", json=body)
            resp.raise_for_status()
            data = resp.json()

        rates = (data.get("rates") or {}).get("available_services", [])
        return [
            RateQuoteResult(
                provider=self.id,
                service_code=r.get("courier_service", {}).get("id") or "standard",
                service_name=r.get("courier_service", {}).get("name", "Easyship"),
                amount_minor=int(r.get("total_charge", 0) * 100),
                currency=r.get("currency") or "USD",
                estimated_days=r.get("max_delivery_time"),
                raw=r,
            )
            for r in rates
        ]


class EasyshipWebhookAdapter(ShippingWebhookAdapter):
    def verify_signature(self, raw_body: bytes, headers: dict[str, str], secret: str) -> bool:
        token = headers.get("x-easyship-signature", "")
        if not token or not jwt:
            return False
        try:
            jwt.decode(token, secret, algorithms=["HS256"])
            return True
        except (JWTError, Exception):
            return False

    def parse_event(self, raw_body: bytes) -> NormalizedShipmentEvent:
        event = json.loads(raw_body)
        event_type = event.get("event_type", "") or event.get("type", "")
        data = event.get("data", {}) or event.get("shipment", {})

        status_map = {
            "shipment.tracking.statuschanged": None,
            "shipment.cancelled": ShipmentEventType.CANCELLED,
            "shipment.label.created": ShipmentEventType.IGNORED,
        }
        mapped = status_map.get(event_type)
        if mapped is None:
            sub_status = (data.get("status") or "").lower()
            sub_map = {
                "in_transit": ShipmentEventType.IN_TRANSIT,
                "out_for_delivery": ShipmentEventType.OUT_FOR_DELIVERY,
                "delivered": ShipmentEventType.DELIVERED,
                "exception": ShipmentEventType.FAILED_DELIVERY,
            }
            mapped = sub_map.get(sub_status, ShipmentEventType.IGNORED)

        return NormalizedShipmentEvent(
            event_type=mapped,
            event_id=event.get("id"),
            awb_number=data.get("tracking_number"),
            gateway_shipment_id=data.get("easyship_shipment_id"),
            internal_order_id=(data.get("metadata") or {}).get("internal_order_id"),
            tenant_hint=data.get("easyship_company_id"),
            status_description=data.get("status"),
            location=data.get("location"),
            timestamp=data.get("event_time"),
            raw=event,
        )
