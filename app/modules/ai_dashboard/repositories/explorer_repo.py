from typing import List, Dict, Any
from motor.motor_asyncio import AsyncIOMotorClient
from app.modules.ai_dashboard.repositories.connection_repo import connection_manager
from bson import ObjectId
from bson.errors import InvalidId

class ExplorerRepository:
    """
    Provides isolated database and collection inspection techniques.
    Must be instantiated with a specific MongoDB URI to fetch the correct active client.
    """
    def __init__(self, uri: str):
        self.client: AsyncIOMotorClient = connection_manager.get_client(uri)

    async def list_databases(self) -> List[str]:
        """Fetch list of database names excluding sys/local databases"""
        try:
            databases = await self.client.list_database_names()
            return [db for db in databases if db not in ['admin', 'config', 'local']]
        except Exception:
            try:
                db_name = self.client.get_default_database().name
                if db_name:
                    return [db_name]
            except Exception:
                pass
            raise ValueError("Failed to retrieve databases. Verify connection string permissions.")

    async def list_collections(self, db_name: str) -> List[Dict[str, Any]]:
        """Fetch all collections within a database, including document count and size"""
        db = self.client[db_name]
        collection_names = await db.list_collection_names()
        
        collections_info = []
        for name in collection_names:
            try:
                stats = await db.command("collStats", name)
                count = stats.get("count", 0)
                size = stats.get("size", 0)
            except Exception:
                count = await db[name].estimated_document_count()
                size = 0
            collections_info.append({"name": name, "document_count": count, "count": count, "size": size})
            
        return collections_info

    async def find_documents(self, db_name: str, collection_name: str, skip: int = 0, limit: int = 50) -> List[Dict[str, Any]]:
        """Safely fetch paginated raw documents from a specific collection"""
        collection = self.client[db_name][collection_name]
        cursor = collection.find({}).skip(skip).limit(limit)
        return await cursor.to_list(length=limit)

    async def check_document_exists(self, db_name: str, collection_name: str, doc_id: Any) -> bool:
        """Efficiently check if a document exists by its ID without fetching the whole payload."""
        collection = self.client[db_name][collection_name]
        doc = await collection.find_one({"_id": doc_id}, projection={"_id": 1})
        return doc is not None

    async def get_collection_indexes(self, db_name: str, collection_name: str) -> List[Dict[str, Any]]:
        """Fetch index metadata from a specific collection."""
        collection = self.client[db_name][collection_name]
        return await collection.index_information()

    async def get_db_stats(self, db_name: str) -> Dict[str, Any]:
        """Fetch aggregate database storage and collection sizing details."""
        db = self.client[db_name]
        return await db.command("dbStats")
        
    async def get_collection_stats(self, db_name: str, collection_name: str) -> Dict[str, Any]:
        """Fetch detailed stats like storage size and avg Object counts per collection."""
        db = self.client[db_name]
        return await db.command("collStats", collection_name)

    async def purge_collection(self, db_name: str, collection_name: str) -> int:
        """Deletes all documents from a collection."""
        collection = self.client[db_name][collection_name]
        res = await collection.delete_many({})
        return res.deleted_count
        
    async def find_documents_by_query(self, db_name: str, collection_name: str, query: dict, limit: int = 10) -> List[Dict[str, Any]]:
        """Safe execution interface for dynamically supplied json filters."""
        collection = self.client[db_name][collection_name]
        cursor = collection.find(query).limit(limit)
        return await cursor.to_list(length=limit)

    async def find_document_by_id_anywhere(self, db_name: str, search_id: str) -> Dict[str, Any]:
        """Scans all collections in the DB to find a document that exactly matches the provided ID."""
        db = self.client[db_name]
        try:
            colls = await db.list_collection_names()
        except Exception:
            return {}
        
        # Try both strings and ObjectIds
        queries = [{"_id": search_id}]
        try:
            queries.append({"_id": ObjectId(search_id)})
        except InvalidId:
            pass
            
        for cname in colls:
            if cname in ['system.indexes', 'system.users']:
                continue
            for q in queries:
                doc = await db[cname].find_one(q)
                if doc:
                    return {"collection": cname, "document": doc}
        return {}

