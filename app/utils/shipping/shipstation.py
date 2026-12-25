import asyncio
import base64
import json
import logging
from urllib.parse import quote
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Optional

import httpx

from app.utils.shipping.base import (
    CancelOrderResult,
    CreateLabelInput,
    CreateLabelResult,
    NormalizedShipmentEvent,
    PushOrderInput,
    PushOrderResult,
    RateQuoteInput,
    RateQuoteResult,
    ShipmentEventType,
    ShippingProvider,
    TrackingEvent,
    TrackingResult,
    VoidLabelResult,
)

logger = logging.getLogger("commerce.shipping.shipstation")


class ShipStationCustomStoreGateway(ShippingProvider):
    """Compatibility adapter for the Custom Store export/ship-notify contract."""
    id = "shipstation"
    capabilities = ("custom_store_export", "ship_notify", "tracking_link")

    async def quote(self, request):
        del request
        raise RuntimeError("Rates are selected in ShipStation, not Kalp")

    async def track(self, tracking_number: str) -> dict[str, Any]:
        carrier = str(self.credentials.get("carrier") or "").lower()
        encoded = quote(tracking_number, safe="")
        if "ups" in carrier:
            url = f"https://www.ups.com/track?tracknum={encoded}"
        elif "fedex" in carrier:
            url = f"https://www.fedex.com/fedextrack/?trknbr={encoded}"
        elif "usps" in carrier:
            url = f"https://tools.usps.com/go/TrackConfirmAction?tLabels={encoded}"
        elif "dhl" in carrier:
            url = f"https://www.dhl.com/global-en/home/tracking.html?tracking-id={encoded}"
        else:
            url = f"https://www.google.com/search?q={quote(f'{carrier} {tracking_number} tracking')}"
        return {"provider": self.id, "trackingNumber": tracking_number, "trackingUrl": url}


# ---------------------------------------------------------------------------
# Typed Exceptions
# ---------------------------------------------------------------------------

class ShipStationError(Exception):
    def __init__(self, message: str, status_code: int | None = None, response_body: Any = None):
        super().__init__(message)
        self.status_code = status_code
        self.response_body = response_body


class ShipStationAuthError(ShipStationError):
    pass


class ShipStationRateLimitError(ShipStationError):
    pass


class ShipStationNotFoundError(ShipStationError):
    pass


class ShipStationValidationError(ShipStationError):
    pass


# ---------------------------------------------------------------------------
# ShipStation Tracking Status Mapping Table
# ---------------------------------------------------------------------------
# Documented ShipStation API status codes -> Internal normalized status
# Reference: https://docs.shipstation.com/reference/getlabeltrackinginformation
SHIPSTATION_TRACKING_STATUS_MAP: dict[str, str] = {
    "NY": "label_created",       # Not Yet In System
    "AC": "in_transit",          # Accepted by carrier
    "IT": "in_transit",          # In Transit (can be refined to out_for_delivery)
    "SP": "delivered",           # Delivered to collection location / service point
    "AT": "delivery_attempted",  # Delivery Attempted
    "EX": "exception",           # Delivery Exception
    "DE": "delivered",           # Delivered
}

# Monotonic status ranks to prevent out-of-order regressions
SHIPMENT_STATUS_RANKS: dict[str, int] = {
    "label_created": 1,
    "in_transit": 2,
    "out_for_delivery": 3,
    "delivery_attempted": 3,
    "exception": 3,
    "delivered": 4,
    "returned_to_sender": 4,
    "voided": 4,
}


def normalize_shipstation_tracking_status(
    status_code: str | None,
    status_description: str | None = None,
    status_detail_code: str | None = None,
) -> str | None:
    """
    Maps ShipStation high-level status_code to our canonical shipment status:
    - NY (not yet in system) -> label_created
    - AC (accepted) -> in_transit
    - IT -> in_transit, or out_for_delivery if status_detail_code or carrier details indicate OFD
    - AT -> delivery_attempted
    - EX -> exception
    - DE -> delivered
    - SP (delivered to collection location / service point) -> delivered
    - UN or anything unknown -> returns None (do not change status; caller logs warning)

    The heuristic looking for 'return' in EX text is removed. Return status is mapped only
    when the documented status_detail_code indicates a return to sender (e.g. 'RTS').
    """
    code = (status_code or "").strip().upper()
    detail = (status_detail_code or "").strip().lower()
    desc = (status_description or "").strip().lower()

    if "VOID" in code or "void" in desc or "cancelled" in desc:
        return "voided"

    if detail in {"rts", "return_to_sender", "returned_to_sender"} or code in {"RTS", "RETURNED_TO_SENDER"}:
        return "returned_to_sender"

    if code == "IT":
        if "out_for_delivery" in detail or "ofd" in detail or "out for delivery" in desc:
            return "out_for_delivery"
        return "in_transit"

    if code == "SP":
        return "delivered"

    if code in SHIPSTATION_TRACKING_STATUS_MAP:
        return SHIPSTATION_TRACKING_STATUS_MAP[code]

    if code == "UN" or code not in SHIPSTATION_TRACKING_STATUS_MAP:
        logger.warning(
            "Unmapped or unknown ShipStation status_code: '%s' (desc: '%s', detail: '%s')",
            status_code, status_description, status_detail_code
        )
        return None

    return None


def get_shipstation_status_detail(status_code: str | None) -> str | None:
    """Returns extra detail note for specific codes like SP (delivered to pickup point)."""
    if (status_code or "").strip().upper() == "SP":
        return "delivered to pickup point"
    return None


class ShipStationProvider(ShippingProvider):
    id = "shipstation"
    name = "ShipStation"
    capabilities = ("rates", "labels", "void", "tracking", "push_order", "cancel_order")
    V2_BASE_URL = "https://api.shipstation.com/v2"
    V1_BASE_URL = "https://ssapi.shipstation.com"

    def __init__(self, credentials: dict[str, Any]):
        super().__init__(credentials)
        self.api_key = str(
            credentials.get("apiKey")
            or credentials.get("api_key")
            or credentials.get("apiToken")
            or credentials.get("username")
            or ""
        ).strip()
        self.api_secret = str(
            credentials.get("apiSecret")
            or credentials.get("api_secret")
            or credentials.get("password")
            or credentials.get("clientSecret")
            or ""
        ).strip()
        self.webhook_secret = str(
            credentials.get("webhookSecret")
            or credentials.get("webhook_secret")
            or credentials.get("secret")
            or ""
        ).strip()
        self.test_mode = bool(credentials.get("testMode", False))
        # Mode flag: 'mode_a' (labels in kalp-admin) or 'mode_b' (order sync to ShipStation)
        self.mode = str(credentials.get("mode") or "").strip().lower()

    def _headers_v2(self) -> dict[str, str]:
        if not self.api_key:
            raise ShipStationAuthError("ShipStation not configured for this tenant: missing API key")
        return {
            "api-key": self.api_key,
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    def _headers_v1(self) -> dict[str, str]:
        if not self.api_key or not self.api_secret:
            raise ShipStationAuthError("ShipStation not configured for this tenant: missing API key or secret for v1")
        token = base64.b64encode(f"{self.api_key}:{self.api_secret}".encode("utf-8")).decode("ascii")
        return {
            "Authorization": f"Basic {token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    async def _v2_request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_data: dict[str, Any] | None = None,
        max_retries: int = 3,
    ) -> dict[str, Any]:
        """HTTP client wrapper for ShipStation API v2."""
        url = path if path.startswith("http") else f"{self.V2_BASE_URL}{path}"
        headers = self._headers_v2()
        return await self._request(method, url, headers=headers, params=params, json_data=json_data, max_retries=max_retries)

    async def _v1_request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_data: dict[str, Any] | None = None,
        max_retries: int = 3,
    ) -> dict[str, Any]:
        """HTTP client wrapper for ShipStation API v1 (Basic Auth)."""
        url = path if path.startswith("http") else f"{self.V1_BASE_URL}{path}"
        headers = self._headers_v1()
        return await self._request(method, url, headers=headers, params=params, json_data=json_data, max_retries=max_retries)

    async def _request(
        self,
        method: str,
        path: str,
        *,
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
        json_data: dict[str, Any] | None = None,
        max_retries: int = 3,
    ) -> dict[str, Any]:
        """Backward compatible request method pointing to v2 and executing via HTTP client."""
        url = path if path.startswith("http") else f"{self.V2_BASE_URL}{path}"
        req_headers = headers if headers is not None else self._headers_v2()
        return await self._execute_request(method, url, req_headers, params=params, json_data=json_data, max_retries=max_retries)

    async def _execute_request(
        self,
        method: str,
        url: str,
        headers: dict[str, str],
        *,
        params: dict[str, Any] | None = None,
        json_data: dict[str, Any] | None = None,
        max_retries: int = 3,
    ) -> dict[str, Any]:
        backoff_seconds = 1.0

        for attempt in range(1, max_retries + 1):
            async with httpx.AsyncClient(timeout=20.0) as client:
                try:
                    response = await client.request(
                        method=method,
                        url=url,
                        headers=headers,
                        params=params,
                        json=json_data,
                    )
                except httpx.TimeoutException as exc:
                    if attempt == max_retries:
                        raise ShipStationError(f"ShipStation API request timed out: {exc}")
                    await asyncio.sleep(backoff_seconds)
                    backoff_seconds *= 2
                    continue
                except httpx.RequestError as exc:
                    if attempt == max_retries:
                        raise ShipStationError(f"ShipStation API network error: {exc}")
                    await asyncio.sleep(backoff_seconds)
                    backoff_seconds *= 2
                    continue

                if response.status_code == 429 or response.status_code >= 500:
                    if attempt < max_retries:
                        retry_after = response.headers.get("Retry-After")
                        wait_time = float(retry_after) if retry_after and retry_after.isdigit() else backoff_seconds
                        await asyncio.sleep(wait_time)
                        backoff_seconds *= 2
                        continue
                    if response.status_code == 429:
                        raise ShipStationRateLimitError(
                            "ShipStation rate limit exceeded (429)",
                            status_code=429,
                            response_body=response.text,
                        )
                    raise ShipStationError(
                        f"ShipStation upstream server error ({response.status_code})",
                        status_code=response.status_code,
                        response_body=response.text,
                    )

                if response.status_code == 401 or response.status_code == 403:
                    raise ShipStationAuthError(
                        "ShipStation authentication failed (check API credentials)",
                        status_code=response.status_code,
                        response_body=response.text,
                    )

                if response.status_code == 404:
                    raise ShipStationNotFoundError(
                        "ShipStation resource not found (404)",
                        status_code=404,
                        response_body=response.text,
                    )

                if response.status_code >= 400:
                    err_msg = "ShipStation API error"
                    try:
                        err_json = response.json()
                        errors = err_json.get("errors") or err_json.get("message")
                        if errors:
                            err_msg = f"ShipStation error: {errors}"
                    except Exception:
                        err_msg = f"ShipStation error: {response.text[:200]}"
                    raise ShipStationValidationError(
                        err_msg,
                        status_code=response.status_code,
                        response_body=response.text,
                    )

                if response.status_code == 204:
                    return {}

                try:
                    return response.json()
                except Exception:
                    return {"raw": response.text}

        raise ShipStationError("ShipStation request failed after retries")

    # -----------------------------------------------------------------------
    # Harmless Health / Carrier Check
    # -----------------------------------------------------------------------
    async def test_connection(self) -> dict[str, Any]:
        """
        Harmless read endpoint to test credentials.
        Detects API version based on credentials and mode configuration:
        - Mode B (or apiSecret present with no v2 key): queries v1 GET /carriers
        - Mode A (v2 api-key): queries v2 GET /v2/carriers
        """
        if self.mode == "mode_b" or (self.api_secret and not self.api_key):
            # v1 test
            data = await self._v1_request("GET", "/carriers")
            carriers = data if isinstance(data, list) else (data.get("carriers") or [])
            return {
                "connected": True,
                "api_version": "v1",
                "carrier_count": len(carriers),
                "carriers": [
                    {
                        "carrier_code": c.get("code") or c.get("carrier_code"),
                        "name": c.get("name") or c.get("friendly_name") or c.get("code"),
                    }
                    for c in carriers
                ],
            }
        else:
            # v2 test: GET /v2/carriers
            data = await self._v2_request("GET", "/carriers")
            carriers = data.get("carriers") or []
            return {
                "connected": True,
                "api_version": "v2",
                "carrier_count": len(carriers),
                "carriers": [
                    {
                        "carrier_id": c.get("carrier_id"),
                        "carrier_code": c.get("carrier_code"),
                        "name": c.get("friendly_name") or c.get("carrier_code"),
                    }
                    for c in carriers
                ],
            }

    # -----------------------------------------------------------------------
    # Mode A: Rate Quoting (POST /v2/rates)
    # -----------------------------------------------------------------------
    async def get_rates(self, input: RateQuoteInput) -> list[RateQuoteResult]:
        """Calculates live shipping rates via POST /v2/rates."""
        if self.mode == "mode_b":
            raise ShipStationValidationError("Mode A (rate quoting) is disabled for this tenant. Tenant is configured for Mode B.")

        carrier_id = getattr(input, "carrier_id", None)
        carrier_ids = [carrier_id] if carrier_id else []
        if not carrier_ids:
            try:
                carriers_resp = await self._v2_request("GET", "/carriers")
                carrier_ids = [c["carrier_id"] for c in (carriers_resp.get("carriers") or []) if c.get("carrier_id")]
            except Exception:
                pass

        def _clean_country(c: Any) -> str:
            val = str(c or "").strip().upper()
            if val in {"INDIA", "IN"}: return "IN"
            if val in {"UNITED STATES", "USA", "US"}: return "US"
            return val[:2] if len(val) >= 2 else "US"

        dest_addr = input.destination.get("address1") or input.destination.get("addressLine1") or input.destination.get("line1") or ""
        dest_city = input.destination.get("city") or input.destination.get("city_locality") or ""
        dest_state = input.destination.get("state") or input.destination.get("state_province") or ""
        dest_zip = input.destination.get("postalCode") or input.destination.get("pincode") or input.destination.get("postal_code") or input.destination.get("zipCode") or getattr(input, "pickup_pincode", "") or ""
        dest_country = _clean_country(input.destination.get("countryCode") or input.destination.get("country"))

        orig_addr = input.origin.get("address1") or input.origin.get("addressLine1") or input.origin.get("line1") or "100 Main St"
        orig_city = input.origin.get("city") or input.origin.get("city_locality") or "Austin"
        orig_state = input.origin.get("state") or input.origin.get("state_province") or "TX"
        orig_zip = input.origin.get("postalCode") or input.origin.get("pincode") or input.origin.get("postal_code") or input.origin.get("zipCode") or getattr(input, "delivery_pincode", "") or "78701"
        orig_country = _clean_country(input.origin.get("countryCode") or input.origin.get("country"))

        ship_to = {
            "name": input.destination.get("name") or f"{input.destination.get('firstName', '')} {input.destination.get('lastName', '')}".strip() or "Customer",
            "phone": input.destination.get("phone") or "5555555555",
            "address_line1": dest_addr,
            "city_locality": dest_city,
            "state_province": dest_state,
            "postal_code": dest_zip,
            "country_code": dest_country,
        }
        ship_from = {
            "name": input.origin.get("name") or "Warehouse",
            "phone": input.origin.get("phone") or "5555555555",
            "address_line1": orig_addr,
            "city_locality": orig_city,
            "state_province": orig_state,
            "postal_code": orig_zip,
            "country_code": orig_country,
        }

        packages = []
        for pkg in input.packages:
            weight_g = max(1, int(pkg.get("weightGrams") or input.weight_grams or 100))
            weight_oz = round(Decimal(weight_g) * Decimal("0.035274"), 2)
            packages.append({
                "weight": {"value": float(weight_oz), "unit": "ounce"},
                "dimensions": {
                    "unit": "inch",
                    "length": 10,
                    "width": 6,
                    "height": 4,
                },
            })

        if not packages:
            packages = [{"weight": {"value": 16.0, "unit": "ounce"}, "dimensions": {"unit": "inch", "length": 10, "width": 6, "height": 4}}]

        payload = {
            "rate_options": {
                "carrier_ids": carrier_ids,
            },
            "shipment": {
                "ship_to": ship_to,
                "ship_from": ship_from,
                "packages": packages,
            }
        }

        data = await self._v2_request("POST", "/rates", json_data=payload)
        rates_list = data.get("rate_response", {}).get("rates") or data.get("rates") or []

        results: list[RateQuoteResult] = []
        for r in rates_list:
            cost = r.get("shipping_amount") or {}
            amount_val = cost.get("amount") or r.get("amount") or 0
            amount_minor = int(Decimal(str(amount_val)) * 100)
            curr = str(cost.get("currency") or r.get("currency") or input.currency).upper()
            svc_code = str(r.get("service_code") or r.get("service_type") or "standard")
            svc_name = str(r.get("service_type") or r.get("service_name") or svc_code)
            results.append(RateQuoteResult(
                provider=self.id,
                service_code=svc_code,
                service_name=svc_name,
                amount_minor=amount_minor,
                currency=curr,
                estimated_days=r.get("delivery_days"),
                carrier_id=r.get("carrier_id") or r.get("carrier_code"),
                rate_id=r.get("rate_id"),
                raw=r,
            ))
        return results

    # -----------------------------------------------------------------------
    # Mode A: Buy Label (POST /v2/labels or POST /v2/labels/rates/{rate_id})
    # -----------------------------------------------------------------------
    async def create_label(self, input: CreateLabelInput) -> CreateLabelResult:
        """Purchases a shipping label via POST /v2/labels/rates/{rate_id} or POST /v2/labels."""
        if self.mode == "mode_b":
            raise ShipStationValidationError("Mode A (buying labels) is disabled for this tenant. Tenant is configured for Mode B.")

        if input.rate_id:
            use_test_label = True if input.test_mode is not False else False
            payload = {
                "test_label": use_test_label,
            }
            data = await self._v2_request("POST", f"/labels/rates/{input.rate_id}", json_data=payload)
        else:
            dest_addr = input.destination.get("address1") or input.destination.get("addressLine1") or input.destination.get("line1") or ""
            dest_city = input.destination.get("city") or input.destination.get("city_locality") or ""
            dest_state = input.destination.get("state") or input.destination.get("state_province") or ""
            dest_zip = input.destination.get("postalCode") or input.destination.get("pincode") or input.destination.get("postal_code") or input.destination.get("zipCode") or ""
            dest_country = input.destination.get("countryCode") or input.destination.get("country") or "US"

            orig_addr = input.origin.get("address1") or input.origin.get("addressLine1") or input.origin.get("line1") or "100 Main St"
            orig_city = input.origin.get("city") or input.origin.get("city_locality") or "Austin"
            orig_state = input.origin.get("state") or input.origin.get("state_province") or "TX"
            orig_zip = input.origin.get("postalCode") or input.origin.get("pincode") or input.origin.get("postal_code") or input.origin.get("zipCode") or "78701"
            orig_country = input.origin.get("countryCode") or input.origin.get("country") or "US"

            ship_to = {
                "name": input.destination.get("name") or f"{input.destination.get('firstName', '')} {input.destination.get('lastName', '')}".strip() or "Customer",
                "phone": input.destination.get("phone") or "5555555555",
                "address_line1": dest_addr,
                "city_locality": dest_city,
                "state_province": dest_state,
                "postal_code": dest_zip,
                "country_code": dest_country,
            }
            ship_from = {
                "name": input.origin.get("name") or "Warehouse",
                "phone": input.origin.get("phone") or "5555555555",
                "address_line1": orig_addr,
                "city_locality": orig_city,
                "state_province": orig_state,
                "postal_code": orig_zip,
                "country_code": orig_country,
            }
            weight_g = max(1, int(input.weight_grams or 100))
            weight_oz = round(Decimal(weight_g) * Decimal("0.035274"), 2)
            packages = [{
                "weight": {"value": float(weight_oz), "unit": "ounce"},
                "dimensions": {
                    "unit": "inch",
                    "length": input.dimensions_cm[0] if input.dimensions_cm else 10,
                    "width": input.dimensions_cm[1] if input.dimensions_cm else 6,
                    "height": input.dimensions_cm[2] if input.dimensions_cm else 4,
                },
            }]
            payload = {
                "shipment": {
                    "carrier_id": input.carrier_id or input.carrier,
                    "service_code": input.service_code or "usps_priority_mail",
                    "ship_to": ship_to,
                    "ship_from": ship_from,
                    "packages": packages,
                    "external_order_id": input.order_id,
                    "external_shipment_id": input.order_id,
                    "shipment_number": input.order_number,
                },
                "test_label": input.test_mode or self.test_mode,
            }
            data = await self._v2_request("POST", "/labels", json_data=payload)

        label_id = str(data.get("label_id") or "")
        tracking_num = str(data.get("tracking_number") or "")
        carrier = str(data.get("carrier_code") or data.get("carrier_id") or input.carrier or "ShipStation")
        service = str(data.get("service_code") or input.service_code or "Standard")
        download_info = data.get("label_download") or {}
        download_url = download_info.get("pdf") or download_info.get("href") or data.get("label_url")

        shipment_cost = data.get("shipment_cost") or {}
        cost_val = shipment_cost.get("amount") or data.get("cost") or 0
        cost_minor = int(Decimal(str(cost_val)) * 100)
        currency = str(shipment_cost.get("currency") or input.currency or "USD").upper()

        return CreateLabelResult(
            provider_shipment_id=str(data.get("shipment_id") or label_id),
            carrier=carrier,
            service=service,
            tracking_number=tracking_num,
            label_id=label_id,
            label_download_url=download_url,
            cost_minor=cost_minor,
            currency=currency,
            raw=data,
        )

    # -----------------------------------------------------------------------
    # Mode A: Void Label (PUT /v2/labels/{label_id}/void)
    # -----------------------------------------------------------------------
    async def void_label(self, label_id: str) -> VoidLabelResult:
        """Voids an unmanifested label via PUT /v2/labels/{label_id}/void."""
        if self.mode == "mode_b":
            raise ShipStationValidationError("Mode A (voiding labels) is disabled for this tenant. Tenant is configured for Mode B.")

        data = await self._v2_request("PUT", f"/labels/{label_id}/void")
        approved = bool(data.get("approved", True))
        message = str(data.get("message") or ("Label voided successfully" if approved else "Void request rejected"))
        return VoidLabelResult(
            voided=approved,
            label_id=label_id,
            message=message,
            raw=data,
        )

    # -----------------------------------------------------------------------
    # Mode B: Push Order via API v1 (POST https://ssapi.shipstation.com/orders/createorder)
    # -----------------------------------------------------------------------
    async def push_order(self, input: PushOrderInput) -> PushOrderResult:
        """
        Idempotently pushes an order to ShipStation via API v1 POST /orders/createorder.
        Uses orderKey = input.order_id to guarantee idempotency in ShipStation.
        """
        if self.mode == "mode_a":
            raise ShipStationValidationError("Mode B (order sync) is disabled for this tenant. Tenant is configured for Mode A.")

        ship_to = {
            "name": input.destination.get("name") or f"{input.destination.get('firstName', '')} {input.destination.get('lastName', '')}".strip() or "Customer",
            "phone": input.destination.get("phone") or "5555555555",
            "street1": input.destination.get("address1") or input.destination.get("line1") or "",
            "street2": input.destination.get("address2") or input.destination.get("line2") or "",
            "city": input.destination.get("city") or "",
            "state": input.destination.get("state") or input.destination.get("state_province") or "",
            "postalCode": input.destination.get("postalCode") or input.destination.get("pincode") or input.destination.get("postal_code") or "",
            "country": input.destination.get("countryCode") or input.destination.get("country") or "US",
        }

        order_items = []
        for item in input.items:
            qty = int(item.get("quantity") or 1)
            unit_price = Decimal(str(item.get("unitPriceMinor") or item.get("price") or 0)) / 100
            order_items.append({
                "name": item.get("name") or "Product",
                "sku": item.get("sku") or "SKU",
                "quantity": qty,
                "unitPrice": float(unit_price),
            })

        amount_paid = float(Decimal(input.total_minor) / 100) if input.total_minor else 0.0

        payload = {
            "orderNumber": str(input.order_number),
            "orderKey": str(input.order_id),  # Authoritative idempotency key
            "orderDate": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.0000000"),
            "orderStatus": "awaiting_shipment",
            "customerEmail": (input.customer or {}).get("email") or "",
            "billTo": ship_to,
            "shipTo": ship_to,
            "items": order_items,
            "amountPaid": amount_paid,
            "paymentMethod": input.payment_method or "card",
        }

        data = await self._v1_request("POST", "/orders/createorder", json_data=payload)
        provider_order_id = str(data.get("orderId") or data.get("orderKey") or input.order_id)
        status = str(data.get("orderStatus") or "awaiting_shipment")

        return PushOrderResult(
            provider_order_id=provider_order_id,
            order_number=input.order_number,
            status=status,
            raw=data,
        )

    # -----------------------------------------------------------------------
    # Mode B: Hold / Cancel Order via API v1 (POST https://ssapi.shipstation.com/orders/holduntil)
    # -----------------------------------------------------------------------
    async def cancel_order(self, provider_order_id: str) -> CancelOrderResult:
        """
        Places order on hold via API v1 POST /orders/holduntil to prevent fulfillment.
        """
        if self.mode == "mode_a":
            raise ShipStationValidationError("Mode B (order hold/cancel) is disabled for this tenant. Tenant is configured for Mode A.")

        try:
            order_id_val: Any = int(provider_order_id) if provider_order_id.isdigit() else provider_order_id
            payload = {
                "orderId": order_id_val,
                "holdUntilDate": "2099-12-31",
            }
            data = await self._v1_request("POST", "/orders/holduntil", json_data=payload)
            return CancelOrderResult(
                cancelled=bool(data.get("success", True)),
                provider_order_id=provider_order_id,
                message="Order placed on hold in ShipStation",
                raw=data,
            )
        except ShipStationValidationError as exc:
            body = str(exc.response_body or "").lower()
            if "shipped" in body:
                return CancelOrderResult(
                    cancelled=False,
                    provider_order_id=provider_order_id,
                    message="Order is already marked as shipped in ShipStation",
                    raw={"error": str(exc)},
                )
            raise

    # -----------------------------------------------------------------------
    # Tracking (Documented GET /v2/labels/{label_id}/track in Mode A, v1 GET /shipments in Mode B)
    # -----------------------------------------------------------------------
    async def get_tracking(
        self,
        tracking_number: str,
        carrier_code: str | None = None,
        label_id: str | None = None,
    ) -> TrackingResult:
        """
        Queries tracking information.
        - In Mode A: calls documented GET /v2/labels/{label_id}/track.
        - In Mode B: queries shipments via v1 GET /shipments?trackingNumber=...
        """
        data: dict[str, Any] = {}
        target_label_id = label_id

        if target_label_id:
            # Documented v2 endpoint: GET /v2/labels/{label_id}/track
            data = await self._v2_request("GET", f"/labels/{target_label_id}/track")
        else:
            # Lookup tracking by tracking_number across v2/v1
            resp = await self._request("GET", f"/labels?tracking_number={tracking_number}")
            if resp.get("status_code"):
                data = resp
            elif resp.get("labels"):
                target_label_id = str(resp["labels"][0].get("label_id") or "")
                data = await self._v2_request("GET", f"/labels/{target_label_id}/track")
            elif self.api_key and self.api_secret:
                v1_resp = await self._v1_request("GET", "/shipments", params={"trackingNumber": tracking_number})
                shipments = v1_resp.get("shipments") or []
                data = shipments[0] if shipments else (v1_resp if v1_resp.get("status_code") else {"tracking_number": tracking_number, "status_code": "UN"})
            else:
                data = resp if resp.get("status_code") else {"tracking_number": tracking_number, "status_code": "UN"}

        carrier = str(data.get("carrier_code") or carrier_code or "ShipStation")
        status_code = data.get("status_code")
        status_detail_code = data.get("status_detail_code") or data.get("carrier_detail_code")
        status_desc = data.get("status_description")
        normalized_status = normalize_shipstation_tracking_status(
            status_code, status_desc, status_detail_code=status_detail_code
        )

        raw_events = data.get("events") or []
        events: list[TrackingEvent] = []
        for e in raw_events:
            ev_code = e.get("status_code")
            ev_detail = e.get("status_detail_code") or e.get("carrier_detail_code")
            ev_desc = e.get("description") or e.get("status_description") or ""
            loc_parts = [
                e.get("city_locality") or e.get("city"),
                e.get("state_province") or e.get("state"),
                e.get("postal_code"),
                e.get("country_code") or e.get("country"),
            ]
            location = ", ".join(filter(None, loc_parts)) or None
            ts = e.get("occurred_at") or e.get("carrier_occurred_at") or e.get("timestamp")
            ev_status = normalize_shipstation_tracking_status(ev_code, ev_desc, status_detail_code=ev_detail)
            events.append(TrackingEvent(
                status=ev_status or "in_transit",
                description=ev_desc,
                location=location,
                timestamp=ts,
                raw=e,
            ))

        return TrackingResult(
            carrier=carrier,
            tracking_number=tracking_number,
            status=normalized_status or "in_transit",
            events=events,
            raw=data,
        )

    # -----------------------------------------------------------------------
    # Webhooks & Zero-Trust Resource Fetch
    # -----------------------------------------------------------------------
    def verify_webhook(self, raw_body: bytes, headers: dict[str, str], secret: str) -> bool:
        """Authenticates incoming webhook via secret token query or header."""
        expected = (secret or self.webhook_secret).strip()
        if not expected:
            return False

        header_token = headers.get("x-shipstation-token") or headers.get("authorization") or ""
        if header_token.startswith("Bearer "):
            header_token = header_token[7:].strip()

        return header_token == expected

    async def fetch_v1_resource(self, resource_url: str) -> dict[str, Any]:
        """
        Zero-trust resource fetch for v1 webhooks (such as SHIP_NOTIFY).
        Validates the URL host begins with https://ssapi.shipstation.com/ to prevent SSRF.
        Queries the endpoint with our credentials (Basic Auth).
        """
        if not resource_url.startswith("https://ssapi.shipstation.com/"):
            raise ShipStationValidationError(f"Invalid resource_url host: {resource_url}. Must point to ssapi.shipstation.com.")
        return await self._v1_request("GET", resource_url)

    def parse_webhook(self, raw_body: bytes, headers: dict[str, str]) -> NormalizedShipmentEvent:
        """
        Parses incoming webhook payload for either:
        - v1 SHIP_NOTIFY: payload has resource_url and resource_type
        - v2 TRACK_EVENT_V2 / SHIPMENT_CREATED_V2: payload has data object
        """
        data = json.loads(raw_body.decode("utf-8")) if raw_body else {}
        event_type_str = (data.get("event_type") or data.get("resource_type") or "").upper()
        event_id = str(data.get("event_id") or data.get("resource_url") or "")

        data_obj = data.get("data") or data

        tracking_num = str(data_obj.get("tracking_number") or data_obj.get("trackingNumber") or "")
        status_code = data_obj.get("status_code")
        status_detail_code = data_obj.get("status_detail_code")
        status_desc = data_obj.get("status_description")
        timestamp = data_obj.get("occurred_at") or data.get("timestamp") or data_obj.get("shipDate")

        if event_type_str in {"TRACK_EVENT_V2", "TRACKING"}:
            ev_status = normalize_shipstation_tracking_status(status_code, status_desc, status_detail_code)
            if ev_status == "delivered":
                ev_type = ShipmentEventType.DELIVERED
            elif ev_status == "out_for_delivery":
                ev_type = ShipmentEventType.OUT_FOR_DELIVERY
            elif ev_status == "delivery_attempted":
                ev_type = ShipmentEventType.FAILED_DELIVERY
            else:
                ev_type = ShipmentEventType.IN_TRANSIT
        elif event_type_str in {"SHIPMENT_CREATED_V2", "SHIP_NOTIFY"}:
            ev_type = ShipmentEventType.PICKED_UP
        else:
            ev_type = ShipmentEventType.IN_TRANSIT

        return NormalizedShipmentEvent(
            event_type=ev_type,
            event_id=event_id,
            awb_number=tracking_num,
            gateway_shipment_id=str(data_obj.get("shipment_id") or data_obj.get("shipmentId") or ""),
            internal_order_id=str(data_obj.get("external_order_id") or data_obj.get("orderKey") or ""),
            status_description=status_desc,
            timestamp=timestamp,
            raw=data,
        )
