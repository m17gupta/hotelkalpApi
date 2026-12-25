"""
repositories/config_repo.py
----------------------------
ConfigRepository — reads category data from kalpdee_master MongoDB.

Collections (kalpdee_master):
    industry_type      : top-level industry documents
    business_type      : business types, each with a `parent_id` → industry_type._id
    product_category   : product categories, each with a `parent_id` → business_type._id
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional
from motor.motor_asyncio import AsyncIOMotorDatabase


class ConfigRepository:
    """
    Data-access layer for hierarchical configuration data stored in
    kalpdee_master.

    Usage (via DI in config_service.py):
        repo = ConfigRepository(db)
        industries = await repo.get_by_type("industry_type")
        biz_types  = await repo.get_by_type("business_type", parent_id="ecommerce")
    """

    # Maps the public 'type' param to the actual MongoDB collection name
    _COLLECTION_MAP: Dict[str, str] = {
        "industry":         "industry_type",
        "business_type":    "business_type",
        "product_category": "product_category",
    }

    def __init__(self, db: AsyncIOMotorDatabase):
        self._db = db

    async def get_by_type(
        self,
        category_type: str,
        parent_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """
        Fetches documents from the appropriate collection.

        Args:
            category_type : one of 'industry' | 'business_type' | 'product_category'
            parent_id     : filter by parent_id field (for levels 2 and 3)

        Returns:
            List of raw MongoDB documents (ObjectId converted to str).
        """
        collection_name = self._COLLECTION_MAP.get(category_type)
        if not collection_name:
            return []

        query: Dict[str, Any] = {}
        if parent_id:
            from bson import ObjectId
            from bson.errors import InvalidId
            
            # Support multiple key names (different collections use different schema)
            or_clauses: List[Dict[str, Any]] = [
                {"parent_id": parent_id},
                {"industry_id": parent_id},
                {"business_type_id": parent_id},
                {"categoryId": parent_id},
            ]
            
            # If parent_id is a valid ObjectId, also search by raw ObjectId
            try:
                oid = ObjectId(parent_id)
                or_clauses.extend([
                    {"parent_id": oid},
                    {"industry_id": oid},
                    {"business_type_id": oid},
                    {"categoryId": oid},
                ])
            except InvalidId:
                pass
                
            query = {"$or": or_clauses}

        cursor = self._db[collection_name].find(query)
        docs = []
        async for doc in cursor:
            doc["_id"] = str(doc["_id"])   # make ObjectId JSON-serialisable
            docs.append(doc)

        return docs

    # Backward-compatible alias used by old config_service.get_industries()
    async def get_all_industries(self) -> List[Dict[str, Any]]:
        return await self.get_by_type("industry")
