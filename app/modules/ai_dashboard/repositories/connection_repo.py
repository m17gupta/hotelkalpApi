from typing import Dict
from motor.motor_asyncio import AsyncIOMotorClient
import certifi
from app.modules.ai_dashboard.core.config import settings

class ConnectionManager:
    """
    Manages and caches `AsyncIOMotorClient` singletons per unique MongoDB URI
    to ensure efficient connection pooling instead of instantiating new clients per request.
    """
    _clients: Dict[str, AsyncIOMotorClient] = {}

    @staticmethod
    def _client_options() -> dict:
        return {
            "serverSelectionTimeoutMS": settings.MONGODB_SERVER_SELECTION_TIMEOUT_MS,
            "connectTimeoutMS": settings.MONGODB_CONNECT_TIMEOUT_MS,
            "socketTimeoutMS": settings.MONGODB_SOCKET_TIMEOUT_MS,
            "retryWrites": True,
            "retryReads": True,
            "tlsCAFile": certifi.where(),
        }

    @classmethod
    def get_client(cls, uri: str) -> AsyncIOMotorClient:
        if uri not in cls._clients:
            cls._clients[uri] = AsyncIOMotorClient(uri, **cls._client_options())
        return cls._clients[uri]

    @classmethod
    def remove_client(cls, uri: str):
        if uri in cls._clients:
            cls._clients[uri].close()
            del cls._clients[uri]

connection_manager = ConnectionManager()
