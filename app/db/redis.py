from functools import lru_cache
import logging
import uuid

from redis import Redis

from app.core.config import Settings

logger = logging.getLogger(__name__)

_RELEASE_LOCK_LUA = """
if redis.call("get", KEYS[1]) == ARGV[1] then
    return redis.call("del", KEYS[1])
end
return 0
"""

OPS_CHANNELS = {
    "imports": "kz.imports",
    "publishing": "kz.publishing",
    "notifications": "kz.notifications",
    "rate_limits": "kz.rate_limits",
    "audit_outbox": "kz.audit.outbox",
}


@lru_cache
def get_redis_client(redis_url: str) -> Redis:
    return Redis.from_url(
        redis_url,
        decode_responses=True,
        socket_connect_timeout=2.0,
        socket_timeout=2.0,
        max_connections=50,
        retry_on_timeout=True,
    )


def describe_ops_store(settings: Settings) -> dict[str, object]:
    return {
        "kind": "redis",
        "driver": "redis",
        "configured": bool(settings.ops_redis_url),
        "channels": OPS_CHANNELS,
    }


def clear_redis_cache() -> None:
    get_redis_client.cache_clear()


def acquire_worker_lock(redis_url: str, lock_key: str, *, ttl_seconds: int = 300) -> str | None:
    """Best-effort distributed leader lock via Redis `SET NX EX`.

    Returns a lock token when acquired, `None` when another worker holds the lock.
    When Redis is unavailable/unconfigured, returns a sentinel token so single-node
    development/test environments continue operating.
    """
    if not (redis_url or "").strip():
        return "__local__"
    token = uuid.uuid4().hex
    try:
        client = get_redis_client(redis_url.strip())
        acquired = client.set(lock_key, token, nx=True, ex=max(10, int(ttl_seconds)))
        return token if acquired else None
    except Exception as exc:
        logger.debug("Worker lock unavailable for key=%s: %s", lock_key, exc)
        return "__local__"


def release_worker_lock(redis_url: str, lock_key: str, token: str | None) -> None:
    """Atomically release a Redis leader lock if still owned by `token`."""
    if not token or token == "__local__" or not (redis_url or "").strip():
        return
    try:
        client = get_redis_client(redis_url.strip())
        client.eval(_RELEASE_LOCK_LUA, 1, lock_key, token)
    except Exception as exc:
        logger.debug("Failed to release worker lock for key=%s: %s", lock_key, exc)
