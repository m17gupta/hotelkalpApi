"""Payment provider credential resolution for the commerce domain.

Extracted from repositories/commerce_legacy.py to break the dependency on the
legacy monolith so that file can eventually be removed.
"""
from typing import Any

from cryptography.fernet import Fernet
from app.core.config import get_settings
from app.db.mongo import get_runtime_motor_database


def _decrypt(value: object) -> object:
    if not isinstance(value, str) or not value:
        return value
    try:
        return Fernet("z0lI1j4f2G5A4uXzM8x2nJ6V9kQ0cR7wYp3Fh8sTgUQ=").decrypt(value.encode()).decode()
    except Exception:
        return value


def _db(db_name: str):
    return get_runtime_motor_database(get_settings(), database_name=db_name)


def _present(value: Any) -> bool:
    return value not in (None, "", [], {})


def _first_present(*values: Any) -> Any:
    for value in values:
        if _present(value):
            return value
    return None


def _provider_key(row: dict[str, Any]) -> str:
    key = str(row.get("provider") or row.get("id") or "").strip().lower()
    return {'authorize_net':'authorizenet', 'authorize.net':'authorizenet'}.get(key, key)


def _normalize_provider_row(row: dict[str, Any]) -> dict[str, Any] | None:
    provider_id = _provider_key(row)
    if not provider_id:
        return None
    return {
        "id": provider_id,
        "name": _first_present(row.get("name"), row.get("label"), "Authorize.Net" if provider_id in {"authorizenet", "authorize_net", "authorize.net"} else provider_id.title()),
        "enabled": bool(row.get("enabled", False)),
        "testMode": bool(row.get("testMode", True))
        if "testMode" in row
        else str(row.get("mode") or "test").lower() != "live",
        "credentialRef": row.get("credentialRef"),
        "credentialState": row.get("credentialState"),
        "credentialFields": row.get("credentialFields"),
        "credentialEnvelope": row.get("credentialEnvelope"),
        "verification": row.get("verification"),
        "publicKey": _first_present(
            row.get("publicKey"),
            row.get("publicClientKey"),
            row.get("clientKey"),
            row.get("apiLoginId"),
            row.get("loginId"),
            row.get("clientId"),
            row.get("clientID"),
            row.get("apiKey"),
        ),
        "apiKey": _first_present(
            row.get("apiKey"),
            row.get("publicKey"),
            row.get("clientId"),
            row.get("clientID"),
        ),
        "apiSecret": _first_present(
            row.get("apiSecret"),
            row.get("transactionKey"),
            row.get("clientSecret"),
            row.get("secretKey"),
        ),
        "transactionKey": _first_present(
            row.get("transactionKey"),
            row.get("apiSecret"),
            row.get("clientSecret"),
        ),
        "apiLoginId": _first_present(
            row.get("apiLoginId"),
            row.get("loginId"),
            row.get("publicKey"),
            row.get("apiKey"),
        ),
        "clientId": _first_present(
            row.get("clientId"),
            row.get("clientID"),
            row.get("publicKey"),
            row.get("apiKey"),
        ),
        "clientSecret": _first_present(
            row.get("clientSecret"),
            row.get("apiSecret"),
            row.get("secretKey"),
        ),
        "webhookSecret": _first_present(
            row.get("webhookSecret"),
            row.get("webhook_secret"),
        ),
        "webhookId": _first_present(row.get("webhookId"), row.get("webhookID")),
        "merchandid": _first_present(
            row.get("merchandid"),
            row.get("merchantId"),
            row.get("merchantID"),
        ),
    }


def _merge_provider_row(
    preferred: dict[str, Any],
    fallback: dict[str, Any] | None,
) -> dict[str, Any]:
    if fallback is None:
        return dict(preferred)
    merged = dict(fallback)
    for key, value in preferred.items():
        if key in {"enabled", "testMode"}:
            merged[key] = value
        elif key == "verification" and value is not None:
            merged[key] = value
        elif _present(value):
            merged[key] = value
    return merged


async def _legacy_payment_config(db_name: str) -> dict[str, Any]:
    document = await _v2_blueprint(db_name)
    commerce = (((document.get("verticals") or {}).get("commerce") or {}).get("configuration") or {})
    payments = commerce.get("payments") if isinstance(commerce.get("payments"), dict) else {}
    return payments


async def _legacy_typed_payment_rows(db_name: str) -> list[dict[str, Any]]:
    return await _v2_payment_rows(db_name)


async def _v2_blueprint(db_name: str) -> dict[str, Any]:
    return (
        await _db(db_name)["business_blueprints_v2"].find_one(
            {"document_key": "blueprint"}
        )
        or await _db(db_name)["business_blueprints_v2"].find_one({})
        or {}
    )


async def _v2_payment_rows(db_name: str) -> list[dict[str, Any]]:
    document = await _v2_blueprint(db_name)
    commerce = (
        ((document.get("verticals") or {}).get("commerce") or {}).get("configuration")
        or {}
    )
    payments = commerce.get("payments") if isinstance(commerce.get("payments"), dict) else {}
    rows = payments.get("providers") if isinstance(payments.get("providers"), list) else []
    return [row for row in rows if isinstance(row, dict)]


async def _v2_primary_payment(db_name: str) -> dict[str, Any] | None:
    document = await _v2_blueprint(db_name)
    payments = (document.get("integrations") or {}).get("payments")
    return payments if isinstance(payments, dict) else None


async def _gateways(db_name: str) -> list[dict[str, object]]:
    merged: dict[str, dict[str, Any]] = {}
    for source in (
        (await _legacy_payment_config(db_name)).get("gateways", []),
        await _legacy_typed_payment_rows(db_name),
        await _v2_payment_rows(db_name),
    ):
        for raw_row in source:
            if not isinstance(raw_row, dict):
                continue
            row = _normalize_provider_row(raw_row)
            if row is None:
                continue
            merged[row["id"]] = _merge_provider_row(row, merged.get(row["id"]))
    primary_payment = await _v2_primary_payment(db_name)
    if isinstance(primary_payment, dict):
        row = _normalize_provider_row(primary_payment)
        if row is not None:
            canonical = merged.get(row["id"])
            # A secure replacement owns its environment, status and binding.
            # An older primary-provider mirror must not overwrite it.
            merged[row["id"]] = (
                _merge_provider_row(canonical, row)
                if canonical and canonical.get('credentialEnvelope')
                else _merge_provider_row(row, canonical)
            )
    return list(merged.values())


async def list_public_payment_providers(db_name: str) -> list[dict[str, object]]:
    """Return enabled checkout choices without exposing server credentials."""
    from app.core.config import get_settings
    settings = get_settings()
    is_production = settings.env.lower() in {"production", "prod"}
    allow_mock = bool(settings.allow_mock_payments) and not is_production

    result: list[dict[str, object]] = []
    gateways = await _gateways(db_name)
    has_online = False
    for provider in gateways:
        p_id = str(provider.get("id") or "").lower()
        if provider.get('credentialEnvelope'):
            provider = await _verified_envelope_provider(db_name, provider)
        public_key = provider.get("publicKey") or provider.get("clientId")
        if provider.get('credentialState')=='staged' or not provider.get("enabled", False) or not public_key:
            continue

        result.append({
            "id": provider.get("id"),
            "name": provider.get("name") or str(provider.get("id", "")).title(),
            "publicKey": public_key,
            "testMode": provider.get("testMode", True),
        })
        has_online = True

    # If no online gateway is configured with a key, provide the Razorpay test/mock gateway ONLY IF razorpay is not explicitly disabled
    razorpay_row = next((p for p in gateways if str(p.get("id") or "").lower() == "razorpay"), None)
    razorpay_disabled = razorpay_row is not None and not razorpay_row.get("enabled", False)

    if allow_mock and not has_online and not razorpay_disabled:
        result.append({
            "id": "razorpay",
            "name": "Razorpay (Cards / UPI / NetBanking)",
            "publicKey": "rzp_test_mock_peekeeper",
            "testMode": True,
        })

    has_cod = False
    for method in await manual_payment_methods(db_name):
        if isinstance(method, dict) and method.get("enabled", False):
            m_id = str(method.get("id", "")).lower()
            if m_id in {"cod", "cash_on_delivery"}:
                has_cod = True
            result.append({
                "id": method.get("id"), "name": method.get("label") or "Manual payment",
                "testMode": False, "manual": True,
            })

    return result


async def is_enabled_manual_payment_method(db_name: str, method_id: str) -> bool:
    requested = 'cod' if str(method_id or '').lower() in {'cod','cash_on_delivery'} else str(method_id or '').lower()
    return any(
        isinstance(method, dict) and ('cod' if str(method.get('id','')).lower() in {'cod','cash_on_delivery'} else str(method.get('id','')).lower()) == requested and method.get("enabled", False)
        for method in await manual_payment_methods(db_name)
    )


async def manual_payment_methods(db_name: str, *, session=None):
    canonical = await _db(db_name)['business_blueprints_v2'].find_one({}, session=session) or {}
    payments = (((canonical.get('verticals') or {}).get('commerce') or {}).get('configuration') or {}).get('payments') or {}
    from app.services.commerce_offline import effective_manual_methods
    return effective_manual_methods(payments, {})


async def get_provider_details(db_name: str, gateway: str) -> dict[str, object] | None:
    """Resolve encrypted payment provider credentials from the business blueprint."""
    settings = get_settings()
    allow_mock = bool(settings.allow_mock_payments) and settings.env.lower() not in {"production", "prod"}
    for provider in await _gateways(db_name):
        if _provider_key(provider) == _provider_key({'id':gateway}):
            if provider.get('credentialEnvelope'):
                provider = await _verified_envelope_provider(db_name, provider)
            api_login_id = _decrypt(provider.get("apiLoginId") or provider.get("loginId"))
            transaction_key = _decrypt(provider.get("transactionKey") or provider.get("apiSecret"))
            api_key = _decrypt(provider.get("apiKey") or provider.get("publicKey")) or api_login_id
            api_secret = _decrypt(provider.get("apiSecret") or provider.get("clientSecret")) or transaction_key
            # If credentials are missing in peekeeper seed, fallback gracefully
            if allow_mock and provider.get("enabled") and provider.get("testMode") and "peekeeper" in str(db_name).lower():
                if not api_key and gateway.lower() == "razorpay":
                    api_key = "rzp_test_mock_peekeeper"
                if not api_secret and gateway.lower() == "razorpay":
                    api_secret = "mock_secret_peekeeper"
            return {
                "apiKey": api_key,
                "apiSecret": api_secret,
                "apiLoginId": api_login_id or api_key,
                "transactionKey": transaction_key or api_secret,
                "clientId": api_key,
                "clientSecret": api_secret,
                "publicKey": _decrypt(provider.get("publicKey")),
                "webhookSecret": _decrypt(provider.get("webhookSecret")),
                "enabled": bool(provider.get("enabled", False)) and provider.get('credentialState')!='staged',
                "testMode": bool(provider.get("testMode", True)),
                "webhookId": _decrypt(provider.get("webhookId")),
                "merchandid": provider.get("merchandid"),
                "credentialRef": provider.get("credentialRef"),
                "tenantDb": db_name,
            }

    if allow_mock and gateway.lower() == "razorpay":
        return {
            "apiKey": "rzp_test_mock_peekeeper",
            "apiSecret": "mock_secret_peekeeper",
            "clientId": "rzp_test_mock_peekeeper",
            "clientSecret": "mock_secret_peekeeper",
            "webhookSecret": "mock_webhook_secret_peekeeper",
            "enabled": True,
            "testMode": True,
            "tenantDb": db_name,
        }

    return None


async def _verified_envelope_provider(db_name, provider):
    from app.services.commerce_connection_verification import SECRET_FIELDS, current_verification
    from app.services.commerce_gateway_credentials import decrypt_staged_credentials
    from app.services.commerce_store_settings import provider_key
    key=provider_key(provider.get('id') or provider.get('provider'))
    mode='test' if provider.get('testMode',True) else 'live'
    check=current_verification('payments',key,mode,provider)
    clean={field:value for field,value in provider.items() if field not in SECRET_FIELDS}
    if provider.get('credentialState')!='verified':
        return {**clean,'enabled':False}
    document=await _v2_blueprint(db_name)
    tenant_id=(document.get('tenant') or {}).get('id')
    if not tenant_id:
        return {**clean,'enabled':False}
    values=decrypt_staged_credentials(tenant_id,'payments',key,mode,provider)
    # Preserve credential resolution for signed callbacks on existing payments
    # after disablement; only new checkout availability depends on enablement.
    return _normalize_provider_row({**clean,**values,'enabled':bool(provider.get('enabled') and check and check['status']=='verified')})
