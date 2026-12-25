from typing import Any

from app.utils.shipping.base import ShippingGateway, ShippingProvider, ShippingWebhookAdapter
from app.utils.shipping.easyship import EasyshipProvider, EasyshipWebhookAdapter
from app.utils.shipping.http import IndiaPostShippingGateway, UPSShippingGateway, USPSShippingGateway
from app.utils.shipping.shipstation import ShipStationCustomStoreGateway, ShipStationProvider


_providers: dict[str, type[ShippingProvider]] = {
    "shipstation": ShipStationProvider,
    "easyship": EasyshipProvider,
    "ups": UPSShippingGateway,
    "usps": USPSShippingGateway,
    "indiapost": IndiaPostShippingGateway,
    "india-post": IndiaPostShippingGateway,
}

_webhook_adapters: dict[str, type[ShippingWebhookAdapter]] = {
    "easyship": EasyshipWebhookAdapter,
}


def get_shipping_provider(provider: str, credentials: dict[str, Any]) -> ShippingProvider:
    provider_key = (provider or "").lower().strip()
    cls = _providers.get(provider_key)
    if not cls:
        raise ValueError(f"Unknown shipping provider '{provider}'")
    return cls(credentials)


def get_shipping_gateway(provider: str, credentials: dict[str, Any]) -> ShippingProvider:
    """Legacy gateway API; ShipStation means its Custom Store bridge here."""
    if (provider or "").lower().strip() == "shipstation":
        return ShipStationCustomStoreGateway(credentials)
    return get_shipping_provider(provider, credentials)


def get_shipping_webhook_adapter(provider: str) -> ShippingWebhookAdapter | None:
    provider_key = (provider or "").lower().strip()
    cls = _webhook_adapters.get(provider_key)
    return cls() if cls else None


def supported_shipping_providers() -> dict[str, tuple[str, ...]]:
    result = {
        key: cls.capabilities
        for key, cls in _providers.items()
        if key != "india-post"
    }
    result["shipstation"] = ShipStationCustomStoreGateway.capabilities
    return result
