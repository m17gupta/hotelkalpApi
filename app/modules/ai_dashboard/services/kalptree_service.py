from typing import List, Dict, Any, Optional
from fastapi import Depends
from app.modules.ai_dashboard.repositories.kalptree_repo import KalptreeRepository
from bson import ObjectId

class KalptreeService:
    def __init__(self, repository: KalptreeRepository = Depends()):
        self.repository = repository

    async def get_all_items(self, skip: int = 0, limit: int = 100) -> List[Dict[str, Any]]:
        return await self.repository.get_all(skip=skip, limit=limit)

    async def get_item_by_id(self, item_id: str) -> Optional[Dict[str, Any]]:
        if not ObjectId.is_valid(item_id):
            return None
        return await self.repository.get_by_id(ObjectId(item_id))
