"""Shared utilities for route packages to avoid duplication and circular imports.

Centralizes:
- _raise_http_error: Standard error raising for service-domain failures
- _require_permission: Lazy import of require_permission to avoid circular imports
"""

from fastapi import HTTPException, status


def _raise_http_error(exc: Exception) -> None:
    """Raise HTTPException for known error types, otherwise re-raise."""
    from app.services.errors import ConflictError, NotFoundError, ValidationError
    if isinstance(exc, NotFoundError):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    if isinstance(exc, ConflictError):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    if isinstance(exc, ValidationError):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from exc
    raise exc


def _require_permission(permission: str):
    """Lazy import of require_permission to avoid circular imports when route
    packages are loaded before app.core.authz has finished initializing."""
    from app.core.authz import require_permission as _rp
    return _rp(permission)
