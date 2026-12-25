from app.utils.payment.base import PaymentGateway, WebhookAdapter
from app.utils.payment.razorpay import RazorpayGateway, RazorPayAdapter
from app.utils.payment.stripe import StripeGateway, StripeWebhookAdapter
from app.utils.payment.paypal import PayPalGateway, PayPalWebhookAdapter
from app.utils.payment.authorizenet import AuthorizeNetGateway, AuthorizeNetWebhookAdapter
from typing import Dict, Any


_gateway_classes: dict[str, type[PaymentGateway]] = {
    "razorpay": RazorpayGateway,
    "stripe": StripeGateway,
    "paypal": PayPalGateway,
    "authorizenet": AuthorizeNetGateway,
    "authorize_net": AuthorizeNetGateway,
    "authorize.net": AuthorizeNetGateway,
}


def get_gateway(gateway_id: str, credentials: dict[str, Any]) -> PaymentGateway:
    cls = _gateway_classes.get(gateway_id.lower())
    if not cls:
        raise ValueError(f'Unknown payment gateway: "{gateway_id}"')
    return cls(credentials) 

_webhook_classes: dict[str, type[WebhookAdapter]] = {
    "razorpay": RazorPayAdapter,
    "stripe": StripeWebhookAdapter,
    "paypal": PayPalWebhookAdapter,
    "authorizenet": AuthorizeNetWebhookAdapter,
    "authorize_net": AuthorizeNetWebhookAdapter,
    "authorize.net": AuthorizeNetWebhookAdapter,
}


def get_webhook_adapter(provider: str) -> WebhookAdapter | None:
    cls = _webhook_classes.get(provider.lower())
    if not cls:
        return None
    return cls()
