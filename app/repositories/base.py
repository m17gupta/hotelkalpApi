"""
Base repository classes for MongoDB document access.

Provides MongoRepository as a generic CRUD wrapper around Motor (async MongoDB driver),
used by vertical-specific repository modules (commerce, hotel, etc.).
"""
from typing import Any, TypeVar
from datetime import datetime, UTC
from bson import ObjectId
from pydantic import BaseModel

from app.core.config import get_settings
from app.db.mongo import get_runtime_motor_database

T = TypeVar("T", bound=BaseModel)


class MongoRepository[T: BaseModel]:
    """Generic MongoDB repository with CRUD operations.

    Expects the model class to have a ``Settings`` inner class with a ``name``
    attribute specifying the MongoDB collection name.

    Methods return model instances so callers can chain ``.model_dump(by_alias=True)``.
    """

    def __init__(self, db_name: str, model_cls: type[T]) -> None:
        self.db_name = db_name
        self.model_cls = model_cls
        self._collection_name: str = model_cls.Settings.name  # type: ignore[union-attr]

    # ── internal helpers ───────────────────────────────────────────────

    def _db(self):
        return get_runtime_motor_database(get_settings(), database_name=self.db_name)

    def _col(self):
        return self._db()[self._collection_name]

    @staticmethod
    def _to_object_id(id_str: str):
        """Convert a string to ObjectId when possible, falling back to raw string."""
        try:
            return ObjectId(id_str)
        except Exception:
            return id_str

    @staticmethod
    def _insert_id(doc: dict) -> dict:
        """Normalise ``_id`` into ``id`` and return a shallow copy."""
        doc["id"] = str(doc.pop("_id"))
        return doc

    @staticmethod
    def _ensure_timestamps(data: dict) -> dict:
        """Add createdAt / updatedAt if absent."""
        now = datetime.now(UTC)
        result = dict(data)
        result.setdefault("createdAt", now)
        result["updatedAt"] = now
        return result

    # ── CRUD ───────────────────────────────────────────────────────────

    async def list(self, query: dict[str, Any]) -> list[T]:
        cursor = self._col().find(query)
        docs = await cursor.to_list(length=None)
        return [self.model_cls(**self._insert_id(d)) for d in docs]

    async def get(self, id_: str) -> T | None:
        oid = self._to_object_id(id_)
        doc = await self._col().find_one({"_id": oid})
        if doc is None:
            return None
        return self.model_cls(**self._insert_id(doc))

    async def find_one(self, query: dict[str, Any]) -> T | None:
        doc = await self._col().find_one(query)
        if doc is None:
            return None
        return self.model_cls(**self._insert_id(doc))

    async def create(self, data: dict[str, Any]) -> T:
        payload = self._ensure_timestamps(data)
        payload["_id"] = ObjectId()          # native BSON ObjectId (not UUID string)
        await self._col().insert_one(payload)
        payload["id"] = str(payload.pop("_id"))
        return self.model_cls(**payload)


    async def update(self, id_: str, data: dict[str, Any]) -> T | None:
        oid = self._to_object_id(id_)
        data["updatedAt"] = datetime.now(UTC)
        await self._col().update_one({"_id": oid}, {"$set": data})
        return await self.get(id_)

    async def delete(self, id_: str) -> bool:
        oid = self._to_object_id(id_)
        result = await self._col().delete_one({"_id": oid})
        return result.deleted_count > 0

    async def delete_many(self, query: dict[str, Any]) -> int:
        result = await self._col().delete_many(query)
        return result.deleted_count
