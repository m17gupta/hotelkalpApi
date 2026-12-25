from typing import List, Optional, Dict, Any
from motor.motor_asyncio import AsyncIOMotorDatabase, AsyncIOMotorCollection

class BaseRepository:
    def __init__(self, db: AsyncIOMotorDatabase, collection_name: str):
        self.db = db
        self.collection: AsyncIOMotorCollection = self.db.get_collection(collection_name)

    async def get_all(self, skip: int = 0, limit: int = 100) -> List[Dict[str, Any]]:
        cursor = self.collection.find({}).skip(skip).limit(limit)
        return await cursor.to_list(length=limit)

    async def get_by_id(self, id: Any) -> Optional[Dict[str, Any]]:
        return await self.collection.find_one({"_id": id})
    
    async def get_by_query(self, query: Dict[str, Any], skip: int = 0, limit: int = 100) -> List[Dict[str, Any]]:
        cursor = self.collection.find(query).skip(skip).limit(limit)
        return await cursor.to_list(length=limit)
