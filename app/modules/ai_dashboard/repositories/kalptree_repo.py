from motor.motor_asyncio import AsyncIOMotorDatabase
from fastapi import Depends
from app.modules.ai_dashboard.core.database import get_database
from app.modules.ai_dashboard.repositories.base_repo import BaseRepository

class KalptreeRepository(BaseRepository):
    def __init__(self, db: AsyncIOMotorDatabase = Depends(get_database)):
        # Defaulting to 'kalptree_data' collection
        super().__init__(db, "kalptree_data")
