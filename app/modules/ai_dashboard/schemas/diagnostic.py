from pydantic import BaseModel
from typing import List, Dict

class SemanticQueryRequest(BaseModel):
    query: str
    chat_history: List[Dict[str, str]] = []

class SemanticQueryResponse(BaseModel):
    message: str
    matched_collections: List[str]
