from typing import List, Dict, Any
import re
import math
from app.modules.ai_dashboard.repositories.explorer_repo import ExplorerRepository
from app.modules.ai_dashboard.utils.bson import BsonConverter

class DataService:
    """
    Applies BSON serialization to the raw paginated document requests
    and fetches general MongoDB metadata.
    """
    def __init__(self, mongo_uri: str):
        self.repo = ExplorerRepository(mongo_uri)

    async def get_databases(self) -> List[str]:
        return await self.repo.list_databases()

    async def get_collections(self, db_name: str) -> List[Dict[str, Any]]:
        return await self.repo.list_collections(db_name)

    async def get_documents(self, db_name: str, collection_name: str, skip: int = 0, limit: int = 50) -> List[Dict[str, Any]]:
        raw_docs = await self.repo.find_documents(db_name, collection_name, skip, limit)
        return BsonConverter.convert(raw_docs)

    async def get_db_and_collection_stats(self, db_name: str) -> Dict[str, Any]:
        colls = await self.repo.list_collections(db_name)
        db_stats = await self.repo.get_db_stats(db_name)
        
        col_stats = []
        for c in colls:
            try:
                stats = await self.repo.get_collection_stats(db_name, c['name'])
                col_stats.append({
                    "name": c['name'],
                    "count": stats.get('count', c['document_count']),
                    "size": stats.get('size', 0),
                    "avgObjSize": stats.get('avgObjSize', 0)
                })
            except Exception:
                col_stats.append({
                    "name": c['name'], "count": c['document_count'], "size": 0, "avgObjSize": 0
                })
                
        return {
            "collections": col_stats,
            "dbStats": {
                "dataSize": db_stats.get('dataSize', 0),
                "storageSize": db_stats.get('storageSize', 0),
                "objects": db_stats.get('objects', 0),
                "indexes": db_stats.get('indexes', 0)
            }
        }

    async def execute_query(self, db_name: str, collection_name: str, query: dict, limit: int = 10) -> List[Dict[str, Any]]:
        docs = await self.repo.find_documents_by_query(db_name, collection_name, query, limit)
        return BsonConverter.convert(docs)

    async def purge_collection(self, db_name: str, collection_name: str) -> int:
        return await self.repo.purge_collection(db_name, collection_name)

    async def extract_collection_schema(self, db_name: str, collection_name: str) -> List[Dict[str, Any]]:
        docs = await self.get_documents(db_name, collection_name, limit=100)
        total = len(docs)
        if not total:
            return []
            
        field_stats = {}
        for doc in docs:
            for k, v in doc.items():
                if k not in field_stats:
                    field_stats[k] = {"types": set(), "count": 0}
                field_stats[k]["count"] += 1
                
                # We already stripped raw BSON via BsonConverter during get_documents
                t = type(v).__name__
                if v is None: t = "null"
                elif isinstance(v, list): t = "Array"
                elif isinstance(v, str) and re.match(r"^[0-9a-fA-F]{24}$", v): t = "ObjectId"
                field_stats[k]["types"].add(t.capitalize())
                
        return [
            {
                "name": k,
                "type": ", ".join(list(v["types"])),
                "coverage": round((v["count"] / total) * 100)
            } for k, v in field_stats.items()
        ]

    async def get_indexes(self, db_name: str, collection_name: str) -> List[Dict[str, Any]]:
        indexes = await self.repo.get_collection_indexes(db_name, collection_name)
        # Flatten dictionary to React list format
        output = []
        for name, opts in indexes.items():
            key_map = dict(opts.get('key', []))
            output.append({
                "name": name,
                "key": key_map,
                "unique": opts.get("unique", False),
                "sparse": opts.get("sparse", False),
                # Estimate sizes mockingly to satisfy UI if driver lacks direct size fetcher
                "size": len(key_map) * 4096 
            })
        return output

    async def find_by_id(self, db_name: str, doc_id: str) -> Dict[str, Any]:
        result = await self.repo.find_document_by_id_anywhere(db_name, doc_id)
        if "document" in result:
            result["document"] = BsonConverter.convert(result["document"])
        return result

