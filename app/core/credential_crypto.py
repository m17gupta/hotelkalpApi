"""Existing email credential encryption format, shared without a fallback key."""
import base64
import hashlib
from cryptography.fernet import Fernet


def credential_cipher(settings) -> Fernet:
    # Settings validates this required deployment secret (>=32 characters).
    value = settings.encryption_key
    if not value or len(value) < 32:
        raise ValueError("Secure credential storage is unavailable.")
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(value.encode()).digest()))
