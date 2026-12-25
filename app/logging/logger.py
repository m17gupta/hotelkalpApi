import logging
from logging.handlers import RotatingFileHandler
import os
import time
import uuid

from fastapi import Request

from app.core.config import get_settings
from app.core.security import decode_access_token
from app.logging.audit_queue import audit_batch_queue
from app.services.business_activity import is_business_change, record_business_change


def setup_logger(name: str = "seo_spy") -> logging.Logger:
    logger = logging.getLogger(name)

    if logger.handlers:
        return logger

    logger.setLevel(logging.INFO)
    logger.propagate = True

    console_handler = logging.StreamHandler()
    console_handler.setLevel(logging.INFO)

    formatter = logging.Formatter("%(asctime)s - %(levelname)s - %(message)s")
    console_handler.setFormatter(formatter)

    is_vercel = os.getenv("VERCEL") == "1"

    if not is_vercel:
        try:
            file_handler = RotatingFileHandler(
                "backend_debug.log",
                maxBytes=10 * 1024 * 1024,  # 10 MB
                backupCount=5,
                encoding="utf-8",
            )
            file_handler.setLevel(logging.INFO)
            file_handler.setFormatter(formatter)
            logger.addHandler(file_handler)
        except Exception:
            pass

    root_logger = logging.getLogger()
    root_logger.setLevel(logging.INFO)
    root_has_stream = any(isinstance(h, logging.StreamHandler) for h in root_logger.handlers)
    if not root_has_stream:
        root_logger.addHandler(console_handler)

    if not any(isinstance(h, logging.StreamHandler) for h in logger.handlers) and root_has_stream:
        logger.addHandler(console_handler)

    return logger


logger = setup_logger()


_SENSITIVE_QUERY_KEYS = {
    "token", "access_token", "refresh_token", "id_token", "code", "otp",
    "password", "secret", "api_key", "apikey", "key", "sig", "signature",
    "recover_cart", "email", "phone",
}


def _redacted_query_params(params) -> dict[str, str]:
    return {
        k: ("[REDACTED]" if k.lower() in _SENSITIVE_QUERY_KEYS else v)
        for k, v in params.items()
    }


def should_record_audit_event(method: str, path: str, status_code: int) -> bool:
    """Filter out routine noise, static assets, health checks, and benign reads.

    Only records mutations (POST, PUT, PATCH, DELETE) and server errors (5xx).
    """
    try:
        from app.core.config import get_settings
        if not get_settings().enable_audit_events:
            return False
    except Exception:
        return False

    # Exclude health checks, metrics, and static asset probes
    if path in {"/health", "/healthz", "/metrics", "/ready", "/favicon.ico", "/openapi.json"}:
        return False
    if path.startswith(("/static/", "/public/", "/docs", "/redoc", "/api/docs")):
        return False

    # Server errors (5xx) are always audit-worthy
    if status_code >= 500:
        return True

    # Safe / read-only requests (GET, HEAD, OPTIONS) do not write to audit log
    if method in {"GET", "HEAD", "OPTIONS"}:
        return False

    # State mutations
    if method in {"POST", "PUT", "PATCH", "DELETE"}:
        return True

    return False


async def log_request_middleware(request: Request, call_next):
    request_id = str(uuid.uuid4())
    start_time = time.time()

    user_id = None
    user_email = None
    tenant_id = None
    token = None

    auth_header = request.headers.get("Authorization")
    if auth_header and auth_header.startswith("Bearer "):
        token = auth_header[7:]
    if not token:
        token = request.cookies.get("auth_token")

    if token:
        try:
            settings = get_settings()
            payload = decode_access_token(token, settings)
            # Share decoded payload with downstream auth dependency to avoid double JWT verification.
            request.state._decoded_token_payload = (token, payload)
            user_id = payload.id
            user_email = getattr(payload, "email", None)
            tenant_id = payload.tenant_id
        except Exception:
            pass

    response = await call_next(request)
    process_time = time.time() - start_time

    authorized_business = getattr(request.state, 'authorized_business_id', None)
    if authorized_business and authorized_business != 'platform_control' and is_business_change(request.method, request.url.path, response.status_code):
        try:
            from starlette.concurrency import run_in_threadpool
            actor = getattr(request.state, 'business_activity_actor', {})
            route = request.scope.get('route')
            await run_in_threadpool(
                record_business_change, authorized_business, actor.get('id'),
                actor=actor, method=request.method, route=getattr(route, 'path', None),
                handler=getattr(route, 'name', None), status_code=response.status_code,
                user_agent=request.headers.get('user-agent'), request_id=request_id,
                duration_ms=round(process_time * 1000),
            )
        except Exception:
            logger.exception('Could not update business directory activity')

    ip = request.headers.get(
        "X-Forwarded-For",
        request.client.host if request.client else "unknown",
    )

    logger.info(
        "[%s] %s %s %d (%.2fs) | ip=%s user=%s",
        request_id,
        request.method,
        request.url.path,
        response.status_code,
        process_time,
        ip,
        user_id or "-",
    )

    if should_record_audit_event(request.method, request.url.path, response.status_code):
        action = "api.request.error" if response.status_code >= 500 else "api.request.mutation"
        # The resolved session is authoritative when a platform/agency operator
        # switches businesses; the token's original tenant is not the target.
        authorized_business = getattr(request.state, 'authorized_business_id', None)
        if authorized_business:
            tenant_id = authorized_business
        audit_batch_queue.enqueue({
            "tenant_id": tenant_id,
            "actor_user_id": user_id or "anonymous",
            "actor_email": user_email,
            "action": action,
            "subject_type": "api_endpoint",
            "subject_id": request.url.path,
            "request_path": request.url.path[:255] if request.url.path else None,
            "request_method": request.method[:10] if request.method else None,
            "status_code": response.status_code,
            "ip_address": ip[:45] if ip else None,
            "user_agent": request.headers.get("user-agent")[:500] if request.headers.get("user-agent") else None,
            "description": f"{request.method} {request.url.path} -> {response.status_code}"[:255],
            "metadata_json": {
                "method": request.method,
                "status_code": response.status_code,
                "duration_ms": round(process_time * 1000),
                "ip": ip,
                "request_id": request_id,
                "user_agent": request.headers.get("user-agent"),
                "query_params": _redacted_query_params(request.query_params),
            },
        })
    # if request.method in ("POST", "PUT", "PATCH", "DELETE") and not request.url.path.startswith(("/public", "/static", "/docs", "/openapi", "/health")):
    #     import asyncio
    #     def _write_audit_in_background():
    #         try:
    #             settings = get_settings()
    #             factory = get_session_factory(settings.database_url)
    #             with factory() as db:
    #                 create_audit_event(
    #                     db,
    #                     tenant_id=tenant_id,
    #                     actor_user_id=user_id or "anonymous",
    #                     action="api.request.important",
    #                     subject_type="api_endpoint",
    #                     subject_id=request.url.path,
    #                     request_path=request.url.path,
    #                     request_method=request.method,
    #                     status_code=response.status_code,
    #                     ip_address=ip,
    #                     user_agent=request.headers.get("user-agent"),
    #                     description=f"{request.method} {request.url.path} -> {response.status_code}",
    #                     metadata_json={
    #                         "method": request.method,
    #                         "status_code": response.status_code,
    #                         "duration_ms": round(process_time * 1000),
    #                         "ip": ip,
    #                         "request_id": request_id,
    #                         "user_agent": request.headers.get("user-agent"),
    #                         "query_params": _redacted_query_params(request.query_params),
    #                     },
    #                 )
    #                 db.commit()
    #         except Exception:
    #             pass

    #     try:
    #         loop = asyncio.get_running_loop()
    #         loop.run_in_executor(None, _write_audit_in_background)
    #     except RuntimeError:
    #         pass

    return response
