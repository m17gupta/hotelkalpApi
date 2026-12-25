"""Provider-backed connection checks. Never create a charge, order or label.

Verification is bound to the saved provider credentials and environment. An
authentication check is not proof of a payment, settlement or carrier service.
"""
from datetime import UTC, datetime
import hashlib
import hmac
import json

import httpx
from fastapi import HTTPException

PAYMENT_PROVIDERS = frozenset({'stripe', 'razorpay', 'paypal', 'authorizenet'})
SUPPORTED = frozenset({('payments', key) for key in PAYMENT_PROVIDERS} | {('shipping', 'shipstation')})
SECRET_FIELDS = ('apiKey', 'apiSecret', 'publicKey', 'clientId', 'clientSecret', 'apiLoginId',
                 'transactionKey', 'webhookSecret', 'webhookId', 'apiToken', 'accountNumber',
                 'username', 'password')


def fingerprint(kind, provider, mode, row):
    """A one-way binding, never returned to the client."""
    from app.core.config import get_settings
    settings = get_settings()
    key = settings.jwt_secret
    key = key.get_secret_value() if hasattr(key, 'get_secret_value') else str(key)
    values = {field: row.get(field) for field in SECRET_FIELDS if row.get(field)}
    if row.get('credentialEnvelope'):
        values = {'credentialRef': row['credentialRef'], 'credentialEnvelope': row.get('credentialEnvelope')}
    elif row.get('credentialRef'):
        values['credentialRef'] = row['credentialRef']
    payload = json.dumps([kind, provider, mode, values], sort_keys=True, default=str).encode()
    return hmac.new(key.encode(), payload, hashlib.sha256).hexdigest()


def current_verification(kind, provider, mode, row):
    value = row.get('verification')
    if not isinstance(value, dict) or value.get('mode') != mode or value.get('provider') != provider:
        return None
    signature = value.get('credentialFingerprint')
    if not isinstance(signature, str) or not hmac.compare_digest(signature, fingerprint(kind, provider, mode, row)):
        return None
    return {key: value.get(key) for key in ('status', 'checkedAt', 'mode', 'message', 'check')}


def _result(status, message, check='authentication'):
    return {'status': status, 'message': message, 'check': check}


async def check_connection(kind, provider, mode, credentials):
    if (kind, provider) not in SUPPORTED:
        raise HTTPException(422, 'Connection verification is not supported for this provider yet.')
    if mode not in {'test', 'live'}:
        raise HTTPException(422, 'Choose test or live mode.')
    try:
        if kind == 'shipping':
            from app.utils.shipping.registry import get_shipping_provider
            connection = get_shipping_provider('shipstation', {**credentials, 'testMode': mode == 'test'})
            result = await connection.test_connection()
            if result.get('connected') is not True:
                return _result('failed', 'The carrier connection could not be verified.', 'carrier-list')
            return _result('verified', 'Connection verified. Available services and rates depend on the shipment.', 'carrier-list')
        async with httpx.AsyncClient(timeout=15, follow_redirects=False) as client:
            if provider == 'stripe':
                secret = credentials.get('apiSecret') or ''
                public = credentials.get('publicKey') or ''
                if not secret.startswith(('sk_' + mode + '_', 'rk_' + mode + '_')) or (public and not public.startswith('pk_' + mode + '_')):
                    return _result('failed', 'The saved Stripe keys do not match the selected environment.')
                response = await client.get('https://api.stripe.com/v1/balance', auth=(secret, ''))
                response.raise_for_status()
                result = response.json()
                if result.get('object') != 'balance' or result.get('livemode') is not (mode == 'live'):
                    return _result('failed', 'The provider response did not confirm the selected environment.')
            elif provider == 'razorpay':
                key = credentials.get('apiKey') or ''
                if not key.startswith('rzp_' + mode + '_') or 'mock' in key:
                    return _result('failed', 'The saved Razorpay key does not match the selected environment.')
                response = await client.get('https://api.razorpay.com/v1/orders', params={'count': 1}, auth=(key, credentials['apiSecret']))
                response.raise_for_status()
                result = response.json()
                if result.get('entity') != 'collection' or not isinstance(result.get('items'), list):
                    return _result('failed', 'The provider returned an unexpected connection response.')
            elif provider == 'paypal':
                host = 'https://api-m.sandbox.paypal.com' if mode == 'test' else 'https://api-m.paypal.com'
                response = await client.post(host + '/v1/oauth2/token',
                    auth=(credentials.get('clientId') or credentials['apiKey'], credentials.get('clientSecret') or credentials['apiSecret']),
                    data={'grant_type': 'client_credentials'})
                response.raise_for_status()
                result = response.json()
                if not result.get('access_token') or str(result.get('token_type', '')).lower() != 'bearer':
                    return _result('failed', 'The provider did not confirm API authentication.')
            else:
                from app.utils.payment.authorizenet import _endpoint
                response = await client.post(_endpoint({'testMode': mode == 'test'}), json={
                    'authenticateTestRequest': {'merchantAuthentication': {
                        'name': credentials.get('apiLoginId') or credentials['apiKey'],
                        'transactionKey': credentials.get('transactionKey') or credentials['apiSecret']}}})
                response.raise_for_status()
                result = json.loads(response.text.lstrip('\ufeff'))
                if (result.get('messages') or {}).get('resultCode') != 'Ok':
                    return _result('failed', 'Authorize.Net did not accept the saved account credentials.')
        return _result('verified', 'API connection verified. No payment was collected.')
    except httpx.HTTPStatusError as error:
        message = 'The provider rejected the credentials or required API permission.' if error.response.status_code in {401, 403} else 'The provider could not verify this connection. Try again.'
        return _result('failed', message)
    except (httpx.TimeoutException, httpx.RequestError):
        return _result('unavailable', 'The provider could not be reached. Retry verification.')
    except (KeyError, ValueError, TypeError):
        return _result('failed', 'Complete the saved credentials before verifying this connection.')
    except Exception:
        # Provider SDK errors can include credentials, URLs and response bodies.
        return _result('unavailable', 'The provider could not verify this connection. Check configuration and retry.')


def verification_record(kind, provider, mode, row, result, actor):
    return {**result, 'provider': provider, 'mode': mode, 'checkedAt': datetime.now(UTC),
            'checkedBy': str(actor), 'credentialFingerprint': fingerprint(kind, provider, mode, row)}
