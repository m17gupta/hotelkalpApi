import fnmatch
import logging
from typing import Any

from app.core.config import get_settings
from app.db.redis import get_redis_client as get_pooled_redis_client

logger = logging.getLogger(__name__)


class InMemoryRedisClient:
    """Bounded local-only fallback Redis stub for development/tests when no Redis URL is configured.

    Does NOT silently swallow unsupported queue/list operations like `lpush`.
    """

    def __init__(self) -> None:
        self._store: dict[str, str] = {}

    def get(self, key: str) -> Any:
        return self._store.get(str(key))

    def set(self, key: str, value: Any, *args: Any, **kwargs: Any) -> bool:
        self._store[str(key)] = str(value) if value is not None else ""
        return True

    def setex(self, key: str, time: Any, value: Any) -> bool:
        self._store[str(key)] = str(value) if value is not None else ""
        return True

    def delete(self, *keys: str) -> int:
        count = 0
        for k in keys:
            if self._store.pop(str(k), None) is not None:
                count += 1
        return count

    def exists(self, *keys: str) -> int:
        return sum(1 for k in keys if str(k) in self._store)

    def keys(self, pattern: str = "*") -> list[str]:
        return [k for k in self._store if fnmatch.fnmatch(k, pattern)]

    def scan_iter(self, match: str = "*", count: int = 100):
        for k in self.keys(match):
            yield k

    def ping(self) -> bool:
        return True

    def scan(self, cursor: int = 0, match: str = "*", count: int = 10) -> tuple[int, list[str]]:
        return 0, self.keys(match)

    def flushdb(self) -> bool:
        self._store.clear()
        return True

    def flushall(self) -> bool:
        self._store.clear()
        return True

    def lpush(self, key: str, *values: Any) -> int:
        logger.warning(
            "InMemoryRedisClient.lpush called for key=%s; Redis is not configured so queue job is NOT durably enqueued.",
            key,
        )
        return 0

    def publish(self, channel: str, message: Any) -> int:
        logger.warning(
            "InMemoryRedisClient.publish called for channel=%s; Redis is not configured so message is NOT broadcast.",
            channel,
        )
        return 0


_fallback_client = InMemoryRedisClient()


def get_redis_client() -> Any:
    """Return the shared pooled Redis client when configured, otherwise the local fallback stub."""
    try:
        settings = get_settings()
        redis_url = (settings.ops_redis_url or "").strip()
        if redis_url:
            return get_pooled_redis_client(redis_url)
    except Exception as exc:
        logger.warning("Falling back to InMemoryRedisClient because Redis configuration failed: %s", exc)
    return _fallback_client


class _LazyRedisProxy:
    """Delegates attribute access to the lazily resolved pooled Redis client."""

    def __getattr__(self, name: str) -> Any:
        return getattr(get_redis_client(), name)


redis_client: Any = _LazyRedisProxy()


