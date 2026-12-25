from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections import defaultdict, deque
from datetime import datetime, timezone
from typing import Deque, Dict

from fastapi import Request
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse, Response

from app.modules.ai_dashboard.core.metrics import metrics_registry
from app.modules.ai_dashboard.core.role_contract import normalize_app_role
from app.modules.ai_dashboard.core.request_context import set_request_id
from app.modules.ai_dashboard.core.security import decode_access_token
from app.modules.ai_dashboard.services.system_log_service import get_system_log_service

logger = logging.getLogger(__name__)


class RequestContextMiddleware(BaseHTTPMiddleware):
    _log_skip_prefixes = (
        "/docs",
        "/openapi.json",
        "/redoc",
        "/favicon.ico",
        "/metrics",
        "/api/logs",
    )

    def _extract_auth_snapshot(self, request: Request) -> dict:
        header = str(request.headers.get("authorization") or "").strip()
        if not header.lower().startswith("bearer "):
            return {}
        token = header[7:].strip()
        if not token:
            return {}
        try:
            payload = decode_access_token(token)
        except Exception:
            return {}
        tenant_id = str(payload.get("tenant_id") or "").strip() or None
        role = normalize_app_role(payload.get("role"), tenant_id)
        return {
            "actor": str(payload.get("username") or payload.get("sub") or "").strip() or "anonymous",
            "role": role,
            "tenant_id": tenant_id,
        }

    def _should_log_request(self, path: str) -> bool:
        return not any(path.startswith(prefix) for prefix in self._log_skip_prefixes)

    async def _enqueue_request_log(self, payload: dict) -> None:
        try:
            await get_system_log_service().write_request_log(payload)
        except Exception as exc:
            logger.debug("request log write failed: %s", exc)

    async def dispatch(self, request: Request, call_next):
        request_id = request.headers.get("x-request-id") or str(uuid.uuid4())
        set_request_id(request_id)

        started = time.perf_counter()
        path = request.url.path
        auth_snapshot = self._extract_auth_snapshot(request)
        response: Response | None = None
        error_text = ""
        status_code = 500

        try:
            response = await call_next(request)
            status_code = int(response.status_code)
        except Exception as exc:
            error_text = str(exc)
            duration_ms = (time.perf_counter() - started) * 1000
            logger.exception(
                "request failed method=%s path=%s duration_ms=%.2f error=%s",
                request.method,
                path,
                duration_ms,
                error_text,
            )
            metrics_registry.record_http(
                method=request.method,
                path=path,
                status_code=status_code,
                duration_ms=duration_ms,
            )
            if self._should_log_request(path):
                asyncio.create_task(
                    self._enqueue_request_log(
                        {
                            "created_at": datetime.now(timezone.utc),
                            "request_id": request_id,
                            "method": request.method,
                            "path": path,
                            "query": request.url.query,
                            "status_code": status_code,
                            "duration_ms": duration_ms,
                            "message": error_text or f"{request.method} {path} failed",
                            "actor": auth_snapshot.get("actor"),
                            "role": auth_snapshot.get("role"),
                            "tenant_id": auth_snapshot.get("tenant_id"),
                            "metadata": {
                                "ip_address": request.client.host if request.client else None,
                                "user_agent": request.headers.get("user-agent"),
                            },
                        }
                    )
                )
            raise

        duration_ms = (time.perf_counter() - started) * 1000

        response.headers["X-Request-ID"] = request_id
        response.headers["X-Response-Time-MS"] = f"{duration_ms:.2f}"
        logger.info(
            "request completed method=%s path=%s status=%s duration_ms=%.2f",
            request.method,
            path,
            status_code,
            duration_ms,
        )
        metrics_registry.record_http(
            method=request.method,
            path=path,
            status_code=status_code,
            duration_ms=duration_ms,
        )
        if self._should_log_request(path):
            asyncio.create_task(
                self._enqueue_request_log(
                    {
                        "created_at": datetime.now(timezone.utc),
                        "request_id": request_id,
                        "method": request.method,
                        "path": path,
                        "query": request.url.query,
                        "status_code": status_code,
                        "duration_ms": duration_ms,
                        "message": f"{request.method} {path} -> {status_code}",
                        "actor": auth_snapshot.get("actor"),
                        "role": auth_snapshot.get("role"),
                        "tenant_id": auth_snapshot.get("tenant_id"),
                        "metadata": {
                            "ip_address": request.client.host if request.client else None,
                            "user_agent": request.headers.get("user-agent"),
                        },
                    }
                )
            )
        return response


class RateLimitMiddleware(BaseHTTPMiddleware):
    def __init__(self, app, limit_per_minute: int = 240, window_seconds: int = 60):
        super().__init__(app)
        self.limit_per_minute = max(1, int(limit_per_minute))
        self.window_seconds = max(1, int(window_seconds))
        self._hits: Dict[str, Deque[float]] = defaultdict(deque)
        self._lock = asyncio.Lock()
        self._skip_prefixes = (
            "/docs",
            "/openapi.json",
            "/redoc",
            "/favicon.ico",
        )

    async def dispatch(self, request: Request, call_next):
        path = request.url.path
        if any(path.startswith(prefix) for prefix in self._skip_prefixes):
            return await call_next(request)

        client = request.client.host if request.client else "unknown"
        # Bucket by client + method + path so one noisy endpoint does not starve all GET routes.
        key = f"{client}:{request.method}:{path}"
        now = time.monotonic()

        async with self._lock:
            bucket = self._hits[key]
            cutoff = now - self.window_seconds
            while bucket and bucket[0] < cutoff:
                bucket.popleft()

            if len(bucket) >= self.limit_per_minute:
                retry_after = max(1, int(self.window_seconds - (now - bucket[0])))
                return JSONResponse(
                    status_code=429,
                    content={
                        "detail": "Rate limit exceeded. Please retry shortly.",
                        "limit_per_minute": self.limit_per_minute,
                        "retry_after_seconds": retry_after,
                    },
                    headers={"Retry-After": str(retry_after)},
                )

            bucket.append(now)

        return await call_next(request)
