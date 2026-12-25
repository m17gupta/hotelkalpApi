from decimal import Decimal
import hashlib
import hmac
import json
from typing import Any
from uuid import uuid4

import httpx

from app.utils.payment.base import (
    CreateOrderInput,
    CreateOrderResult,
    NormalizedPaymentEvent,
    PaymentEventType,
    PaymentGateway,
    RefundPaymentInput,
    RefundPaymentResult,
    VerifyPaymentInput,
    VerifyPaymentResult,
    WebhookAdapter,
)


def _endpoint(credentials: dict[str, Any]) -> str:
    test_mode = credentials.get("testMode", True)
    if isinstance(test_mode, str):
        test_mode = test_mode.lower() != "live"
    return (
        "https://apitest.authorize.net/xml/v1/request.api"
        if test_mode
        else "https://api.authorize.net/xml/v1/request.api"
    )


class AuthorizeNetGateway(PaymentGateway):
    id = "authorizenet"
    name = "Authorize.Net"

    def __init__(self, credentials: dict[str, Any]):
        self.credentials = credentials
        self.api_login_id = str(
            credentials.get("apiLoginId")
            or credentials.get("loginId")
            or credentials.get("apiKey")
            or credentials.get("clientId")
            or ""
        )
        self.transaction_key = str(
            credentials.get("transactionKey")
            or credentials.get("apiSecret")
            or credentials.get("clientSecret")
            or ""
        )
        self.signature_key = str(
            credentials.get("signatureKey")
            or credentials.get("webhookSecret")
            or ""
        )
        self.is_mock = (
            not self.api_login_id
            or not self.transaction_key
            or self.api_login_id.startswith("anet_test_mock")
            or credentials.get("mock", False)
        )

    async def create_order(self, input: CreateOrderInput) -> CreateOrderResult:
        if self.is_mock:
            mock_id = f"anet_mock_{uuid4().hex[:14]}"
            mock_order = {
                "token": mock_id,
                "amount": input.amount,
                "currency": input.currency or "USD",
                "invoiceNumber": input.internal_order_id,
                "status": "created",
            }
            return CreateOrderResult(gateway_order_id=mock_id, gateway_order_data=mock_order)

        url = _endpoint(self.credentials)
        amount_decimal = f"{Decimal(input.amount) / Decimal(100):.2f}"
        body = {
            "getHostedPaymentPageRequest": {
                "merchantAuthentication": {
                    "name": self.api_login_id,
                    "transactionKey": self.transaction_key,
                },
                "transactionRequest": {
                    "transactionType": "authCaptureTransaction",
                    "amount": amount_decimal,
                    "order": {
                        "invoiceNumber": input.internal_order_id[:20],
                        "description": f"Order {input.internal_order_id}",
                    },
                    "customer": {
                        "email": input.customer_email or "",
                    },
                },
                "hostedPaymentSettings": {
                    "setting": [
                        {
                            "settingName": "hostedPaymentReturnOptions",
                            "settingValue": json.dumps({
                                "showReceipt": True,
                            }),
                        },
                        {
                            "settingName": "hostedPaymentButtonOptions",
                            "settingValue": json.dumps({"text": "Pay Now"}),
                        },
                        {
                            "settingName": "hostedPaymentPaymentOptions",
                            "settingValue": json.dumps({
                                "cardCodeRequired": True,
                                "showCreditCard": True,
                                "showBankAccount": False,
                            }),
                        },
                    ]
                },
            }
        }
        try:
            async with httpx.AsyncClient(timeout=25) as client:
                response = await client.post(url, json=body, headers={"Content-Type": "application/json"})
                response.raise_for_status()
                text = response.text.lstrip("\ufeff")
                data = json.loads(text)

            token = data.get("token") or data.get("getHostedPaymentPageResponse", {}).get("token")
            if not token:
                messages = data.get("messages", {})
                err_text = messages.get("message", [{}])[0].get("text", "Authorize.Net token error")
                raise ValueError(f"Authorize.Net order creation failed: {err_text}")

            test_mode = (
                self.credentials.get("testMode", True)
                if "testMode" in self.credentials
                else str(self.credentials.get("mode") or "test").lower() != "live"
            )
            form_url = (
                "https://test.authorize.net/payment/payment"
                if test_mode
                else "https://accept.authorize.net/payment/payment"
            )
            order_data = dict(data) if isinstance(data, dict) else {}
            order_data["token"] = token
            order_data["formUrl"] = form_url
            order_data["hostedUrl"] = form_url

            return CreateOrderResult(
                gateway_order_id=token,
                gateway_order_data=order_data,
            )
        except Exception as exc:
            # Do NOT fallback to mock; surface real gateway exception
            raise ValueError(f"Authorize.Net order creation failed: {str(exc)}") from exc

    async def verify_payment(self, input: VerifyPaymentInput) -> VerifyPaymentResult:
        is_simulation = (
            self.is_mock
            or str(input.transaction_id).startswith(("authnet_", "mock_", "anet_mock"))
            or str(input.gateway_order_id or "").startswith(("authnet_", "mock_", "anet_mock"))
        )
        if is_simulation:
            return VerifyPaymentResult(
                verified=False,
                transaction_id=input.transaction_id,
                gateway_order_id=input.gateway_order_id,
                failure_reason="Mock Authorize.Net payment is disabled. Live or sandbox Authorize.Net transaction is required.",
            )

        url = _endpoint(self.credentials)

        # 1. Accept.js tokenized payment (opaqueData) -> Charge card via createTransactionRequest
        extra_data = input.extra or {}
        opaque_data = extra_data.get("opaqueData") or extra_data.get("extra", {}).get("opaqueData")
        if not opaque_data and extra_data.get("dataDescriptor") and extra_data.get("dataValue"):
            opaque_data = {
                "dataDescriptor": extra_data.get("dataDescriptor"),
                "dataValue": extra_data.get("dataValue"),
            }

        if opaque_data and isinstance(opaque_data, dict) and opaque_data.get("dataValue"):
            amount_decimal = (
                f"{Decimal(input.expected_amount_minor) / Decimal(100):.2f}"
                if input.expected_amount_minor is not None
                else "0.00"
            )
            charge_body = {
                "createTransactionRequest": {
                    "merchantAuthentication": {
                        "name": self.api_login_id,
                        "transactionKey": self.transaction_key,
                    },
                    "refId": (input.internal_order_id or uuid4().hex)[:20],
                    "transactionRequest": {
                        "transactionType": "authCaptureTransaction",
                        "amount": amount_decimal,
                        "payment": {
                            "opaqueData": {
                                "dataDescriptor": str(opaque_data.get("dataDescriptor") or "COMMON.ACCEPT.INAPP.PAYMENT"),
                                "dataValue": str(opaque_data.get("dataValue")),
                            }
                        },
                        "order": {
                            "invoiceNumber": (input.internal_order_id or "")[:20],
                            "description": f"Order {input.internal_order_id or ''}".strip(),
                        },
                    },
                }
            }
            try:
                async with httpx.AsyncClient(timeout=25) as client:
                    resp = await client.post(url, json=charge_body, headers={"Content-Type": "application/json"})
                    resp.raise_for_status()
                    data = json.loads(resp.text.lstrip("\ufeff"))

                tx_resp = data.get("transactionResponse") or {}
                resp_code = str(tx_resp.get("responseCode") or "")
                if resp_code == "1":
                    trans_id = str(tx_resp.get("transId") or "")
                    return VerifyPaymentResult(
                        verified=True,
                        transaction_id=trans_id,
                        gateway_order_id=input.gateway_order_id,
                        provider_data=tx_resp,
                    )
                else:
                    errors = tx_resp.get("errors") or []
                    err_msg = errors[0].get("errorText") if errors else "Authorize.Net transaction was not approved"
                    return VerifyPaymentResult(
                        verified=False,
                        transaction_id=input.transaction_id,
                        gateway_order_id=input.gateway_order_id,
                        failure_reason=f"Authorize.Net charge declined: {err_msg}",
                        provider_data=tx_resp,
                    )
            except Exception as exc:
                return VerifyPaymentResult(
                    verified=False,
                    transaction_id=input.transaction_id,
                    gateway_order_id=input.gateway_order_id,
                    failure_reason=f"Authorize.Net transaction request failed: {str(exc)}",
                )

        actual_trans_id = str(input.transaction_id or "").strip()

        # If transaction_id is a client-side placeholder reference, resolve the real transId from unsettled list
        if not actual_trans_id.isdigit():
            unsettled_body = {
                "getUnsettledTransactionListRequest": {
                    "merchantAuthentication": {
                        "name": self.api_login_id,
                        "transactionKey": self.transaction_key,
                    },
                    "sorting": {"orderBy": "submitTimeUTC", "orderDescending": True},
                    "paging": {"limit": "10", "offset": "1"},
                }
            }
            try:
                async with httpx.AsyncClient(timeout=15) as client:
                    resp = await client.post(url, json=unsettled_body, headers={"Content-Type": "application/json"})
                    if resp.is_success:
                        unsettled_data = json.loads(resp.text.lstrip("\ufeff"))
                        raw_list = (unsettled_data.get("transactions") or {}).get("transaction") or []
                        tx_list = [raw_list] if isinstance(raw_list, dict) else list(raw_list)
                        matched = None
                        for tx in tx_list:
                            inv = str((tx.get("order") or {}).get("invoiceNumber", "")).strip()
                            if input.internal_order_id and inv and (input.internal_order_id in inv or inv in input.internal_order_id):
                                matched = tx
                                break
                        if not matched and tx_list:
                            matched = tx_list[0]
                        if matched and matched.get("transId"):
                            actual_trans_id = str(matched["transId"]).strip()
            except Exception:
                pass

        body = {
            "getTransactionDetailsRequest": {
                "merchantAuthentication": {
                    "name": self.api_login_id,
                    "transactionKey": self.transaction_key,
                },
                "transId": actual_trans_id,
            }
        }
        try:
            async with httpx.AsyncClient(timeout=20) as client:
                response = await client.post(url, json=body, headers={"Content-Type": "application/json"})
                response.raise_for_status()
                text = response.text.lstrip("\ufeff")
                data = json.loads(text)

            trans = data.get("transaction") or {}
            status = str(trans.get("transactionStatus", "")).lower()
            success_statuses = {
                "settledsuccessfully",
                "capturedpendingsettlement",
                "authorizedpendingcapture",
                "approved",
            }
            if status not in success_statuses:
                return VerifyPaymentResult(
                    verified=False,
                    transaction_id=input.transaction_id,
                    gateway_order_id=input.gateway_order_id,
                    failure_reason=f"Authorize.Net transaction status '{status}' is not settled/captured/authorized.",
                    provider_data=trans,
                )

            # Amount confirmation
            auth_amt = trans.get("authAmount") or trans.get("settleAmount")
            if auth_amt is not None and input.expected_amount_minor is not None:
                try:
                    amt_minor = int(round(Decimal(str(auth_amt)) * 100))
                    if amt_minor != input.expected_amount_minor:
                        return VerifyPaymentResult(
                            verified=False,
                            transaction_id=input.transaction_id,
                            gateway_order_id=input.gateway_order_id,
                            failure_reason=f"Authorize.Net transaction amount ({amt_minor}) does not match order total ({input.expected_amount_minor}).",
                            provider_data=trans,
                        )
                except Exception:
                    pass

            # Order reference confirmation (invoiceNumber or refId)
            order_obj = trans.get("order") or {}
            ref_num = str(order_obj.get("invoiceNumber", "") or trans.get("refId", "") or "").strip()
            if input.internal_order_id and ref_num:
                if (
                    input.internal_order_id.lower() not in ref_num.lower()
                    and ref_num.lower() not in input.internal_order_id.lower()
                ):
                    return VerifyPaymentResult(
                        verified=False,
                        transaction_id=input.transaction_id,
                        gateway_order_id=input.gateway_order_id,
                        failure_reason=f"Authorize.Net reference '{ref_num}' does not match internal order '{input.internal_order_id}'.",
                        provider_data=trans,
                    )

            return VerifyPaymentResult(
                verified=True,
                transaction_id=input.transaction_id,
                gateway_order_id=input.gateway_order_id,
                provider_data=trans,
            )
        except Exception as exc:
            return VerifyPaymentResult(
                verified=False,
                transaction_id=input.transaction_id,
                gateway_order_id=input.gateway_order_id,
                failure_reason=f"Failed to query Authorize.Net transaction details: {exc}",
            )


    async def refund_payment(self, input: RefundPaymentInput) -> RefundPaymentResult:
        if self.is_mock:
            mock_refund_id = f"anet_rfnd_mock_{uuid4().hex[:14]}"
            return RefundPaymentResult(
                provider_refund_id=mock_refund_id,
                status="processed",
                provider_data={"id": mock_refund_id, "amount": input.amount, "status": "processed"},
            )

        url = _endpoint(self.credentials)
        amount_decimal = f"{Decimal(input.amount) / Decimal(100):.2f}"
        body = {
            "createTransactionRequest": {
                "merchantAuthentication": {
                    "name": self.api_login_id,
                    "transactionKey": self.transaction_key,
                },
                "refId": input.internal_order_id[:20],
                "transactionRequest": {
                    "transactionType": "refundTransaction",
                    "amount": amount_decimal,
                    "payment": {
                        "creditCard": {
                            "cardNumber": "XXXX",
                            "expirationDate": "XXXX",
                        }
                    },
                    "refTransId": input.transaction_id,
                },
            }
        }
        async with httpx.AsyncClient(timeout=25) as client:
            response = await client.post(url, json=body, headers={"Content-Type": "application/json"})
            response.raise_for_status()
            text = response.text.lstrip("\ufeff")
            data = json.loads(text)

        trans_response = data.get("transactionResponse") or {}
        ref_trans_id = str(trans_response.get("transId") or input.transaction_id)
        return RefundPaymentResult(
            provider_refund_id=ref_trans_id,
            status="processed" if trans_response.get("responseCode") == "1" else "failed",
            provider_data=data,
        )


class AuthorizeNetWebhookAdapter(WebhookAdapter):
    async def verify_signature(
        self, raw_body: bytes, headers: dict[str, str], credentials: dict[str, Any]
    ) -> bool:
        signature_key = str(
            credentials.get("signatureKey")
            or credentials.get("webhookSecret")
            or credentials.get("apiSecret")
            or ""
        )
        if not signature_key:
            return True if credentials.get("testMode") else False

        header_sig = (
            headers.get("x-anet-signature")
            or headers.get("X-ANET-Signature")
            or headers.get("X-Anet-Signature")
            or ""
        )
        if not header_sig:
            return False

        prefix = "sha512="
        if header_sig.lower().startswith(prefix):
            provided_hash = header_sig[len(prefix):].strip().lower()
        else:
            provided_hash = header_sig.strip().lower()

        computed = hmac.new(signature_key.encode("utf-8"), raw_body, hashlib.sha512).hexdigest().lower()
        return hmac.compare_digest(computed, provided_hash)

    def parse_event(self, raw_body: bytes) -> NormalizedPaymentEvent:
        data = json.loads(raw_body.decode("utf-8"))
        event_type_str = str(data.get("eventType") or data.get("type") or "").lower()
        payload = data.get("payload") or data.get("data") or {}

        raw_amt = payload.get("authAmount") or payload.get("amount")
        amount = None
        if raw_amt is not None:
            try:
                amount = int(Decimal(str(raw_amt)) * 100)
            except Exception:
                amount = None

        transaction_id = str(payload.get("id") or payload.get("transId") or "")
        internal_order_id = str(payload.get("invoiceNumber") or payload.get("orderNumber") or "") or None

        success_types = {
            "net.authorize.payment.authcapture.created",
            "net.authorize.payment.capture.created",
            "net.authorize.payment.priorauthcapture.created",
            "payment_success",
        }
        failed_types = {
            "net.authorize.payment.fraud.declined",
            "net.authorize.payment.fraud.held",
            "payment_failed",
        }
        refund_types = {
            "net.authorize.payment.refund.created",
            "refund_processed",
        }

        if any(event_type_str.startswith(s) for s in success_types):
            event_type = PaymentEventType.PAYMENT_SUCCESS
        elif any(event_type_str.startswith(f) for f in failed_types):
            event_type = PaymentEventType.PAYMENT_FAILED
        elif any(event_type_str.startswith(r) for r in refund_types):
            event_type = PaymentEventType.REFUND_PROCESSED
        else:
            event_type = PaymentEventType.IGNORED

        return NormalizedPaymentEvent(
            event_type=event_type,
            event_id=str(data.get("notificationId") or data.get("id") or ""),
            transaction_id=transaction_id or None,
            gateway_order_id=str(payload.get("id") or payload.get("token") or "") or None,
            internal_order_id=internal_order_id,
            tenant_hint=None,
            amount=amount,
            currency=str(payload.get("currency") or "USD").upper(),
            payment_method="credit_card",
            failure_reason=payload.get("responseReasonDescription"),
            raw=data,
        )
