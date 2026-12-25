from __future__ import annotations

import ipaddress
import smtplib
import socket
import ssl
from dataclasses import dataclass
from typing import Callable


ALLOWED_PORTS = {465, 587, 2525}


@dataclass(frozen=True)
class SMTPVerificationResult:
    outcome: str
    evidence: dict


def _safe_failure(code: str, *, network_contacted: bool = False) -> SMTPVerificationResult:
    return SMTPVerificationResult(
        "failed", {"errorCode": code, "networkContacted": network_contacted}
    )


def validate_smtp_target(
    host: str,
    port: int,
    *,
    private_allowlist: set[str],
    resolver: Callable = socket.getaddrinfo,
) -> list[str]:
    normalized = host.strip().lower().rstrip(".")
    if not normalized or port not in ALLOWED_PORTS:
        raise ValueError("target_blocked")
    try:
        results = resolver(normalized, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise ValueError("dns_failed") from exc
    addresses = sorted({item[4][0] for item in results})
    if not addresses or len(addresses) > 16:
        raise ValueError("dns_failed")
    if normalized not in private_allowlist:
        for value in addresses:
            try:
                address = ipaddress.ip_address(value)
            except ValueError as exc:
                raise ValueError("dns_failed") from exc
            if not address.is_global:
                raise ValueError("target_blocked")
    return addresses


def verify_smtp_connectivity(
    configuration: dict,
    *,
    private_allowlist: set[str],
    timeout_seconds: float = 8.0,
    resolver: Callable = socket.getaddrinfo,
    smtp_factory: Callable = smtplib.SMTP,
    smtp_ssl_factory: Callable = smtplib.SMTP_SSL,
) -> SMTPVerificationResult:
    """Authenticate and negotiate TLS without creating or sending a message."""
    host = str(configuration.get("host") or "")
    port = int(configuration.get("port") or 0)
    encryption = str(configuration.get("encryption") or "").upper()
    try:
        addresses = validate_smtp_target(
            host, port, private_allowlist=private_allowlist, resolver=resolver
        )
    except ValueError as exc:
        return _safe_failure(str(exc))

    client = None
    tls_established = False
    authenticated = False
    try:
        context = ssl.create_default_context()
        if encryption == "SSL":
            client = smtp_ssl_factory(host, port, timeout=timeout_seconds, context=context)
            tls_established = True
        elif encryption == "STARTTLS":
            client = smtp_factory(host, port, timeout=timeout_seconds)
            client.ehlo()
            if not client.has_extn("starttls"):
                return _safe_failure("starttls_unavailable", network_contacted=True)
            client.starttls(context=context)
            tls_established = True
        else:
            return _safe_failure("target_blocked")
        client.ehlo()
        username = configuration.get("username")
        password = configuration.get("password")
        if username:
            if not password:
                return _safe_failure("credential_missing", network_contacted=True)
            client.login(username, password)
            authenticated = True
        capabilities = sorted(str(key).lower() for key in client.esmtp_features)[:32]
        return SMTPVerificationResult(
            "passed",
            {
                "networkContacted": True,
                "resolvedAddressCount": len(addresses),
                "encryption": encryption,
                "port": port,
                "tlsEstablished": tls_established,
                "authenticated": authenticated,
                "capabilities": capabilities,
                "messageSent": False,
            },
        )
    except smtplib.SMTPAuthenticationError:
        return _safe_failure("authentication_failed", network_contacted=True)
    except (ssl.SSLError, smtplib.SMTPNotSupportedError):
        return _safe_failure("tls_failed", network_contacted=True)
    except (OSError, smtplib.SMTPException):
        return _safe_failure("connection_failed", network_contacted=True)
    finally:
        if client is not None:
            try:
                client.quit()
            except (OSError, smtplib.SMTPException):
                pass
