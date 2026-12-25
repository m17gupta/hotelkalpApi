from motor.motor_asyncio import AsyncIOMotorClient, AsyncIOMotorDatabase
from app.modules.ai_dashboard.core.config import settings

try:
    import certifi
except ImportError:
    certifi = None


class Database:
    client: AsyncIOMotorClient | None = None

    @staticmethod
    def _client_options() -> dict:
        opts = {
            "serverSelectionTimeoutMS": settings.MONGODB_SERVER_SELECTION_TIMEOUT_MS,
            "connectTimeoutMS": settings.MONGODB_CONNECT_TIMEOUT_MS,
            "socketTimeoutMS": settings.MONGODB_SOCKET_TIMEOUT_MS,
            "retryWrites": True,
            "retryReads": True,
        }
        uri = (settings.MONGODB_URI or "").lower()
        if certifi is not None and ("mongodb+srv://" in uri or "tls=true" in uri or "ssl=true" in uri):
            opts["tlsCAFile"] = certifi.where()
        return opts

    @classmethod
    def get_db(cls) -> AsyncIOMotorDatabase:
        if cls.client is None:
            cls.client = AsyncIOMotorClient(settings.MONGODB_URI, **cls._client_options())
        # Using the database name from settings
        return cls.client[settings.MONGODB_DB]

    @classmethod
    def get_client(cls) -> AsyncIOMotorClient:
        """Returns the raw motor client for multi-tenant DB operations."""
        if cls.client is None:
            cls.client = AsyncIOMotorClient(settings.MONGODB_URI, **cls._client_options())
        return cls.client

db = Database()

def get_database() -> AsyncIOMotorDatabase:
    """Dependency to get the master database instance."""
    return db.get_db()

def get_motor_client() -> AsyncIOMotorClient:
    """Dependency to get the raw motor client for tenant provisioning."""
    return db.get_client()
