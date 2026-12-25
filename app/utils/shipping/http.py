import base64
from decimal import Decimal
from typing import Any

import httpx

from app.utils.shipping.base import ShippingGateway, ShippingQuoteInput, ShippingRate


class UPSShippingGateway(ShippingGateway):
    id = "ups"
    capabilities = ("rates", "labels", "tracking", "time_in_transit", "address_validation")

    async def _token(self) -> str:
        base = self.credentials.get("baseUrl") or ("https://wwwcie.ups.com" if self.credentials.get("testMode", True) else "https://onlinetools.ups.com")
        auth = base64.b64encode(f"{self.credentials['clientId']}:{self.credentials['clientSecret']}".encode()).decode()
        async with httpx.AsyncClient(timeout=20) as client:
            response = await client.post(f"{base}/security/v1/oauth/token", headers={"Authorization": f"Basic {auth}"}, data={"grant_type": "client_credentials"})
            response.raise_for_status()
            return str(response.json()["access_token"])

    async def quote(self, request: ShippingQuoteInput) -> list[ShippingRate]:
        token = await self._token()
        base = self.credentials.get("baseUrl") or ("https://wwwcie.ups.com" if self.credentials.get("testMode", True) else "https://onlinetools.ups.com")
        package = request.packages[0]
        body = {"RateRequest": {"Request": {"TransactionReference": {"CustomerContext": "Kalp checkout"}}, "Shipment": {
            "Shipper": {"ShipperNumber": self.credentials.get("accountNumber"), "Address": request.origin},
            "ShipTo": {"Address": request.destination}, "ShipFrom": {"Address": request.origin},
            "Package": [{"PackagingType": {"Code": "02"}, "PackageWeight": {"UnitOfMeasurement": {"Code": "KGS"}, "Weight": str(Decimal(package.get("weightGrams", 0)) / Decimal(1000))}}],
        }}}
        async with httpx.AsyncClient(timeout=25) as client:
            response = await client.post(f"{base}{self.credentials.get('ratePath', '/api/rating/v2403/Shop')}", headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"}, json=body)
            response.raise_for_status()
            payload = response.json()
        rated = payload.get("RateResponse", {}).get("RatedShipment", [])
        if isinstance(rated, dict): rated = [rated]
        return [ShippingRate(provider=self.id, service_code=str(row.get("Service", {}).get("Code", "")), service_name=str(row.get("Service", {}).get("Description") or row.get("Service", {}).get("Code", "UPS")), amount_minor=int(Decimal(str(row.get("TotalCharges", {}).get("MonetaryValue", "0"))) * 100), currency=str(row.get("TotalCharges", {}).get("CurrencyCode") or request.currency), raw=row) for row in rated]

    async def track(self, tracking_number: str) -> dict[str, Any]:
        token = await self._token(); base = self.credentials.get("baseUrl") or ("https://wwwcie.ups.com" if self.credentials.get("testMode", True) else "https://onlinetools.ups.com")
        async with httpx.AsyncClient(timeout=20) as client:
            response = await client.get(f"{base}{self.credentials.get('trackPath', '/api/track/v1/details')}/{tracking_number}", headers={"Authorization": f"Bearer {token}"})
            response.raise_for_status(); return response.json()


class ContractShippingGateway(ShippingGateway):
    """OAuth/API-key carrier adapter for USPS and India Post contract endpoints."""
    async def _token(self) -> str | None:
        if self.credentials.get("accessToken"): return str(self.credentials["accessToken"])
        oauth_url = self.credentials.get("oauthUrl")
        if not oauth_url: return None
        async with httpx.AsyncClient(timeout=20) as client:
            response = await client.post(oauth_url, json={"client_id": self.credentials.get("clientId"), "client_secret": self.credentials.get("clientSecret"), "grant_type": "client_credentials"})
            response.raise_for_status(); return str(response.json()["access_token"])

    async def _headers(self) -> dict[str, str]:
        token = await self._token()
        headers = {"Content-Type": "application/json"}
        if token: headers["Authorization"] = f"Bearer {token}"
        if self.credentials.get("apiKey"): headers[str(self.credentials.get("apiKeyHeader", "x-api-key"))] = str(self.credentials["apiKey"])
        return headers

    async def quote(self, request: ShippingQuoteInput) -> list[ShippingRate]:
        url = self.credentials.get("rateUrl")
        if not url: raise ValueError(f"{self.id} rateUrl is not configured for this tenant contract")
        body = {"origin": request.origin, "destination": request.destination, "packages": request.packages, "currency": request.currency}
        async with httpx.AsyncClient(timeout=25) as client:
            response = await client.post(url, headers=await self._headers(), json=body); response.raise_for_status(); payload = response.json()
        rows = payload.get("rates") or payload.get("services") or []
        return [ShippingRate(provider=self.id, service_code=str(row.get("serviceCode") or row.get("service") or row.get("mailClass") or "standard"), service_name=str(row.get("serviceName") or row.get("name") or row.get("service") or self.id.upper()), amount_minor=int(row.get("amountMinor") or Decimal(str(row.get("amount") or row.get("price") or 0)) * 100), currency=str(row.get("currency") or request.currency), estimated_days=int(row["estimatedDays"]) if row.get("estimatedDays") is not None else None, raw=row) for row in rows]

    async def track(self, tracking_number: str) -> dict[str, Any]:
        url = self.credentials.get("trackingUrl")
        if not url: raise ValueError(f"{self.id} trackingUrl is not configured for this tenant contract")
        async with httpx.AsyncClient(timeout=20) as client:
            response = await client.get(f"{url.rstrip('/')}/{tracking_number}", headers=await self._headers()); response.raise_for_status(); return response.json()


class USPSShippingGateway(ContractShippingGateway):
    id = "usps"
    capabilities = ("rates", "labels", "tracking", "address_validation", "pickup")


class IndiaPostShippingGateway(ContractShippingGateway):
    id = "indiapost"
    capabilities = ("rates", "shipments", "tracking", "cod")
