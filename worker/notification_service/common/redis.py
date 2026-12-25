import logging
import redis
from ..config.settings import settings

logger = logging.getLogger(__name__)

# Connection pool setup for Redis client sharing
pool = redis.ConnectionPool.from_url(
    settings.redis_url,
    decode_responses=True,
    max_connections=20
)

def get_redis_client() -> redis.Redis:
    """
    Returns a standard Redis client instance using the shared connection pool.
    """
    return redis.Redis(connection_pool=pool)

# Shared client instance
redis_client = get_redis_client()
