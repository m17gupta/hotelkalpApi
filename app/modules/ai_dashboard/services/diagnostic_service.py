import re
from typing import Dict, List, Any, Set
from bson import ObjectId
from app.modules.ai_dashboard.repositories.explorer_repo import ExplorerRepository

class SchemaAnalysisService:
    """
    Complex diagnostic logic for mapping relationships, checking broken links, and detecting orphans.
    """
    def __init__(self, mongo_uri: str):
        self.repo = ExplorerRepository(mongo_uri)
        # BSON ObjectId strict hexadecimal validation
        self.objectid_pattern = re.compile(r"^[0-9a-fA-F]{24}$")

    def _is_object_id_string(self, value: Any) -> bool:
        if isinstance(value, str) and self.objectid_pattern.match(value):
            return True
        return False

    def _find_object_ids_in_doc(self, doc: Dict[str, Any], prefix: str = "") -> List[Dict[str, str]]:
        edges = []
        for key, value in doc.items():
            current_path = f"{prefix}.{key}" if prefix else key
            
            # _id represents the document itself natively
            if current_path == "_id":
                continue
                
            if isinstance(value, dict):
                edges.extend(self._find_object_ids_in_doc(value, current_path))
            elif isinstance(value, list):
                for item in value:
                    if isinstance(item, dict):
                        edges.extend(self._find_object_ids_in_doc(item, current_path))
                    elif self._is_object_id_string(str(item)):
                        edges.append({"inferred_key": current_path, "target_id": str(item)})
            else:
                if self._is_object_id_string(str(value)):
                    edges.append({"inferred_key": current_path, "target_id": str(value)})
                    
        return edges

    async def analyze_schema(self, db_name: str) -> Dict[str, List[Dict[str, Any]]]:
        collections = await self.repo.list_collections(db_name)
        
        all_edges = []
        edge_set = set() # To track unique links and prevent duplicate wires
        
        id_to_collection_map = {}
        collection_samples = {}
        
        # Track active relations to spot orphans
        collections_with_relations: Set[str] = set()
        
        # Step A (Inference Phase 1): Scan samples and map the absolute location of ObjectIds
        for coll_info in collections:
            coll_name = coll_info["name"]
            docs = await self.repo.find_documents(db_name, coll_name, limit=5)
            collection_samples[coll_name] = docs
            
            for doc in docs:
                doc_id = str(doc.get('_id', ''))
                if doc_id:
                    id_to_collection_map[doc_id] = coll_name

        # Step A (Inference Phase 2): Check inferred target paths
        for coll_name, docs in collection_samples.items():
            for doc in docs:
                inferred_rels = self._find_object_ids_in_doc(doc)
                for rel in inferred_rels:
                    target_id_str = rel["target_id"]
                    target_col = id_to_collection_map.get(target_id_str)
                    
                    # Heuristic Fallback
                    if not target_col:
                        key = rel["inferred_key"].lower().replace('_id', '').replace('id', '')
                        for c in collections:
                            if key in c['name'].lower() or c['name'].lower() in key:
                                target_col = c['name']
                                break
                                
                    if target_col:
                        # Step B (Orphan / Broken Link Detection)
                        # Hit the physical database to see if the relation is actually intact
                        try:
                            # Safely cast string back to ObjectId for Mongo projection
                            target_bson_id = ObjectId(target_id_str)
                        except Exception:
                            target_bson_id = target_id_str

                        is_intact = await self.repo.check_document_exists(db_name, target_col, target_bson_id)

                        edge_signature = f"{coll_name}->{target_col}:{rel['inferred_key']}"
                        if edge_signature not in edge_set:
                            edge_set.add(edge_signature)
                            all_edges.append({
                                "id": f"edge_{coll_name}_{target_col}",
                                "source": coll_name,
                                "target": target_col,
                                "inferred_key": rel["inferred_key"],
                                "is_broken_link": not is_intact
                            })
                            
                        # Mark collections as not orphaned
                        collections_with_relations.add(coll_name)
                        collections_with_relations.add(target_col)

        # Assemble Nodes checking the Orphan status tracking
        nodes = []
        for coll_info in collections:
            coll_name = coll_info["name"]
            is_orphaned = coll_name not in collections_with_relations
            nodes.append({
                "id": coll_name,
                "data": {
                    "label": coll_name,
                    "orphaned": is_orphaned,
                    "count": coll_info.get("count", 0),
                    "size": coll_info.get("size", 0)
                }
            })

        return {
            "nodes": nodes,
            "edges": all_edges
        }
