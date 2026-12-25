"""Write-only, tenant-bound credential staging. This does not activate a provider.

The deployment supplies a dedicated Fernet key; there is no development key or
plaintext fallback. Envelopes live with their reference in one blueprint CAS.
"""
import json
import os
from uuid import uuid4

from cryptography.fernet import Fernet, InvalidToken
from fastapi import HTTPException

ADMIN_ROLES = {'tenant_admin', 'business_admin', 'business_owner', 'platform_owner',
               'platform_admin', 'super_admin', 'agency', 'agency_owner', 'agency_admin'}
# Only adapter inputs with a defined meaning are accepted. Arbitrary endpoints
# and carrier-contract adapters need a separate reviewed integration contract.
FIELDS = {
    ('payments', 'stripe'): [('publicKey', 'Publishable key', True), ('apiSecret', 'Secret key', True), ('webhookSecret', 'Webhook signing secret', False)],
    ('payments', 'razorpay'): [('apiKey', 'Key ID', True), ('apiSecret', 'Key secret', True), ('webhookSecret', 'Webhook secret', False)],
    ('payments', 'paypal'): [('clientId', 'Client ID', True), ('clientSecret', 'Client secret', True), ('webhookId', 'Webhook ID', False)],
    ('payments', 'authorizenet'): [('apiLoginId', 'API login ID', True), ('transactionKey', 'Transaction key', True), ('publicKey', 'Public client key', False), ('webhookSecret', 'Signature key', False)],
    ('shipping', 'shipstation'): [('apiKey', 'API key', True), ('apiSecret', 'API secret', True)],
    ('shipping', 'easyship'): [('apiToken', 'API token', True)],
    ('shipping', 'ups'): [('clientId', 'Client ID', True), ('clientSecret', 'Client secret', True), ('accountNumber', 'Account number', True)],
}


def cipher():
    try:
        value = os.environ.get('KALP_COMMERCE_CREDENTIALS_KEY')
        if value is None:
            from app.core.config import get_settings
            configured = get_settings().commerce_credentials_key
            value = configured.get_secret_value() if configured else ''
        if not value:
            raise ValueError('missing')
        return Fernet(value.encode('ascii'))
    except (ValueError, TypeError, UnicodeError):
        raise HTTPException(503, 'Secure credential storage is not configured on this server.') from None


def storage_ready():
    try:
        cipher()
        return True
    except HTTPException:
        return False


def credential_fields(kind, provider):
    return [{'id': key, 'label': label, 'required': required} for key, label, required in FIELDS.get((kind, provider), [])]


def prepare_credentials(tenant_id, kind, provider, mode, values):
    schema = FIELDS.get((kind, provider))
    if not schema:
        raise HTTPException(422, 'Secure credential setup is not supported for this adapter.')
    if not isinstance(values, dict) or set(values) - {row[0] for row in schema}:
        raise HTTPException(422, 'Use only the credential fields shown for this provider.')
    if any(not isinstance(value, str) or not value.strip() or len(value) > 4096 for value in values.values()):
        raise HTTPException(422, 'Credentials must contain non-empty text of at most 4096 characters.')
    if any(required and not values.get(key) for key, _, required in schema):
        raise HTTPException(422, 'Complete the required credential fields.')
    reference = 'commerce-credential-v1:' + uuid4().hex
    binding = {'tenantId': str(tenant_id), 'kind': kind, 'provider': provider, 'mode': mode, 'reference': reference}
    envelope = cipher().encrypt(json.dumps({**binding, 'values': values}, sort_keys=True).encode()).decode()
    return {'credentialRef': reference, 'credentialEnvelope': envelope, 'credentialFields': sorted(values),
            'credentialState': 'staged', 'verification': None, 'enabled': False}


def decrypt_staged_credentials(tenant_id, kind, provider, mode, row):
    """Internal-only boundary for future provider verification; never a reveal API."""
    binding = {'tenantId': str(tenant_id), 'kind': kind, 'provider': provider, 'mode': mode, 'reference': row.get('credentialRef')}
    try:
        payload = json.loads(cipher().decrypt(row['credentialEnvelope'].encode()))
        if any(payload.get(key) != value for key, value in binding.items()):
            raise ValueError('binding')
        return payload['values']
    except (InvalidToken, KeyError, ValueError, TypeError, AttributeError):
        raise HTTPException(503, 'Stored credentials cannot be verified. Reconfigure the connection securely.') from None
