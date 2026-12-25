"""
Knowledge Management API
Provides CRUD operations for managing agent knowledge in ChromaDB.
All routes are protected by JWT authentication.
"""

from fastapi import APIRouter, HTTPException, Depends, Query
from pydantic import BaseModel, Field
from typing import Optional, List, Dict, Any
from langchain_chroma import Chroma
from langchain_openai import ChatOpenAI, OpenAIEmbeddings
from langchain_core.documents import Document
from langchain_core.output_parsers import StrOutputParser
from langchain_core.prompts import ChatPromptTemplate
from app.modules.ai_dashboard.services.kalpa_auth import verify_token_claims
from app.modules.ai_dashboard.core.config import settings
from app.modules.ai_dashboard.core.role_contract import can_write_role
from app.modules.ai_dashboard.repositories.connection_repo import connection_manager
from motor.motor_asyncio import AsyncIOMotorCollection

router = APIRouter()

import json
import os
import re
import asyncio
import time
import math
import hashlib
import secrets
from datetime import datetime, timedelta, timezone

# ── Database ── lazy-initialized so module import doesn't need OPENAI_API_KEY
PERSIST_DIRECTORY = "./data/team_brain"
AGENTS_DIR = "./data/agents"
SUPER_ADMIN_AGENTS_FILE = os.path.join(AGENTS_DIR, "super_admin.json")

DEFAULT_AGENTS = [
    {"name": "kalpa", "display_name": "Kalpa", "role": "Business Analyst", "color": "#6366f1"},
    {"name": "chitra", "display_name": "Chitra", "role": "UI/UX Designer", "color": "#ec4899"},
    {"name": "veda", "display_name": "Veda", "role": "Senior Coder", "color": "#f59e0b"},
    {"name": "drishti", "display_name": "Drishti", "role": "QA Engineer", "color": "#10b981"},
    {"name": "maya", "display_name": "Maya", "role": "Visual Artist", "color": "#8b5cf6"},
    {"name": "db assistant", "display_name": "DB Assistant", "role": "Database Expert", "color": "#0ea5e9"}
]

BUSINESS_DEFAULT_AGENTS = [
    {"name": "business strategist", "display_name": "Business Strategist", "role": "Growth planning and positioning", "color": "#22c55e"},
    {"name": "sales concierge", "display_name": "Sales Concierge", "role": "Leads, FAQs, and conversion", "color": "#0ea5e9"},
    {"name": "operations copilot", "display_name": "Operations Copilot", "role": "SOP and process optimization", "color": "#f59e0b"},
    {"name": "content studio", "display_name": "Content Studio", "role": "Campaign copy and content production", "color": "#a855f7"},
]

HEX_COLOR_RE = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")


def normalize_agent_name(name: str) -> str:
    return " ".join((name or "").strip().lower().split())


def sanitize_agent_payload(raw: Dict[str, Any]) -> Optional[Dict[str, str]]:
    if not isinstance(raw, dict):
        return None
    name = normalize_agent_name(str(raw.get("name", "")))
    if not name:
        return None
    display_name = str(raw.get("display_name", name.title())).strip() or name.title()
    role = str(raw.get("role", "AI Assistant")).strip() or "AI Assistant"
    color = str(raw.get("color", "#6366f1")).strip()
    if not HEX_COLOR_RE.match(color):
        color = "#6366f1"
    return {
        "name": name,
        "display_name": display_name,
        "role": role,
        "color": color,
    }


def _sanitize_tenant_for_path(tenant_id: Optional[str]) -> str:
    raw = (tenant_id or "").strip().lower()
    return re.sub(r"[^a-z0-9_-]+", "_", raw)


def _agent_file_path(tenant_id: Optional[str]) -> str:
    if tenant_id:
        return os.path.join(AGENTS_DIR, f"{_sanitize_tenant_for_path(tenant_id)}.json")
    return SUPER_ADMIN_AGENTS_FILE


def _is_business_context(auth_context: Dict[str, Any]) -> bool:
    return auth_context.get("role") == "business_admin" and bool(auth_context.get("tenant_id"))


def _tenant_filter(auth_context: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    if _is_business_context(auth_context):
        return {"tenant_id": auth_context.get("tenant_id")}
    return None


def _merge_filters(agent: Optional[str], auth_context: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    clauses: List[Dict[str, Any]] = []
    tenant_filter = _tenant_filter(auth_context)
    if tenant_filter:
        clauses.append(tenant_filter)
    if agent:
        clauses.append({"agent": agent})

    if not clauses:
        return None

    merged: Dict[str, Any] = {}
    for clause in clauses:
        merged.update(clause)
    return merged


def _normalize_source_ids(source_ids: Optional[List[str]]) -> List[str]:
    if not source_ids:
        return []
    seen: set[str] = set()
    normalized: List[str] = []
    for raw in source_ids:
        source_id = str(raw or "").strip()
        if not source_id or source_id in seen:
            continue
        seen.add(source_id)
        normalized.append(source_id)
        if len(normalized) >= 50:
            break
    return normalized


def _compose_where_filter(
    base_filter: Optional[Dict[str, Any]],
    extra_filter: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    clauses: List[Dict[str, Any]] = []
    for candidate in (base_filter or {}, extra_filter or {}):
        for key, value in candidate.items():
            clauses.append({str(key): value})
    if not clauses:
        return None
    if len(clauses) == 1:
        return clauses[0]
    return {"$and": clauses}


def _search_with_optional_sources(
    *,
    db: Chroma,
    query: str,
    k: int,
    agent_name: str,
    auth_context: Dict[str, Any],
    source_ids: Optional[List[str]] = None,
) -> List[tuple[Document, float]]:
    safe_k = max(1, min(20, int(k or 6)))
    base_filter = _merge_filters(agent_name, auth_context)
    scoped_source_ids = _normalize_source_ids(source_ids)

    if not scoped_source_ids:
        where_filter = _compose_where_filter(base_filter)
        return db.similarity_search_with_score(
            query,
            k=safe_k,
            filter=where_filter,
        )

    if len(scoped_source_ids) == 1:
        scoped_filter = _compose_where_filter(base_filter, {"source_id": scoped_source_ids[0]})
        return db.similarity_search_with_score(
            query,
            k=safe_k,
            filter=scoped_filter,
        )

    per_source_k = max(2, min(20, math.ceil(safe_k / len(scoped_source_ids)) + 2))
    merged_rows: List[tuple[Document, float]] = []
    seen_rows: set[tuple[str, str, str]] = set()

    for source_id in scoped_source_ids:
        scoped_filter = _compose_where_filter(base_filter, {"source_id": source_id})
        rows = db.similarity_search_with_score(
            query,
            k=max(safe_k, per_source_k),
            filter=scoped_filter,
        )
        for doc, score in rows:
            doc_id = str(doc.metadata.get("document_id") or "")
            source = str(doc.metadata.get("source") or "")
            fingerprint = (doc_id, source, str(doc.page_content or "")[:180])
            if fingerprint in seen_rows:
                continue
            seen_rows.add(fingerprint)
            merged_rows.append((doc, float(score)))

    merged_rows.sort(key=lambda item: float(item[1]))
    return merged_rows[:safe_k]


def load_custom_agents(tenant_id: Optional[str]) -> List[Dict[str, str]]:
    path = _agent_file_path(tenant_id)
    if not os.path.exists(path):
        return []
    try:
        with open(path, "r") as f:
            data = json.load(f)
    except Exception:
        return []

    if not isinstance(data, list):
        return []

    sanitized = []
    for raw in data:
        agent = sanitize_agent_payload(raw)
        if agent:
            sanitized.append(agent)
    return sanitized


def save_custom_agents(agents: List[Dict[str, str]], tenant_id: Optional[str]) -> None:
    path = _agent_file_path(tenant_id)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        json.dump(agents, f, indent=2)


def get_all_agents(auth_context: Dict[str, Any]):
    tenant_id = auth_context.get("tenant_id") if _is_business_context(auth_context) else None
    default_agents = BUSINESS_DEFAULT_AGENTS if tenant_id else DEFAULT_AGENTS
    all_agents = []
    seen = set()
    for raw in default_agents + load_custom_agents(tenant_id):
        agent = sanitize_agent_payload(raw)
        if not agent:
            continue
        if agent["name"] in seen:
            continue
        seen.add(agent["name"])
        all_agents.append(agent)
    return all_agents

def get_agent_names(auth_context: Dict[str, Any]):
    return [a["name"] for a in get_all_agents(auth_context)]

_embedding_fn = None
_db = None
_AGENTS_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_ANALYTICS_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_SHARE_COLLECTION: AsyncIOMotorCollection | None = None
_SHARE_INDEX_READY = False

def get_embedding_fn():
    global _embedding_fn
    if _embedding_fn is None:
        _embedding_fn = OpenAIEmbeddings(model="text-embedding-3-large")
    return _embedding_fn

def get_db():
    global _db
    if _db is None:
        _db = Chroma(persist_directory=PERSIST_DIRECTORY, embedding_function=get_embedding_fn())
    return _db


def _get_share_collection() -> AsyncIOMotorCollection:
    global _SHARE_COLLECTION
    if _SHARE_COLLECTION is None:
        client = connection_manager.get_client(settings.MONGODB_URI)
        master_db = client[settings.MONGODB_DB]
        _SHARE_COLLECTION = master_db["agent_shares"]
    return _SHARE_COLLECTION


async def _ensure_share_indexes() -> None:
    global _SHARE_INDEX_READY
    if _SHARE_INDEX_READY:
        return
    col = _get_share_collection()
    await col.create_index([("share_id", 1)], unique=True)
    await col.create_index([("token_hash", 1)], unique=True)
    await col.create_index([("owner_tenant_id", 1), ("agent", 1), ("status", 1), ("updated_at", -1)])
    await col.create_index([("owner_username", 1), ("agent", 1), ("updated_at", -1)])
    _SHARE_INDEX_READY = True


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _utc_now_iso() -> str:
    return _utc_now().isoformat()


def _parse_iso_datetime(value: str | None) -> datetime | None:
    raw = str(value or "").strip()
    if not raw:
        return None
    normalized = raw.replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(normalized)
    except Exception:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _hash_share_token(token: str) -> str:
    return hashlib.sha256(str(token or "").encode("utf-8")).hexdigest()


def _issue_share_token() -> str:
    return f"kshare_{secrets.token_urlsafe(24)}"


def _is_share_expired(share_doc: Dict[str, Any]) -> bool:
    expires_at = _parse_iso_datetime(str(share_doc.get("expires_at") or ""))
    if not expires_at:
        return False
    return _utc_now() >= expires_at


def _normalize_share_source_ids(source_ids: Optional[List[str]]) -> List[str]:
    return _normalize_source_ids(source_ids)


def _serialize_share_doc(doc: Dict[str, Any]) -> Dict[str, Any]:
    status = str(doc.get("status") or "active").strip().lower() or "active"
    if status == "active" and _is_share_expired(doc):
        status = "expired"

    return {
        "share_id": str(doc.get("share_id") or ""),
        "agent": normalize_agent_name(str(doc.get("agent") or "")),
        "recipient": str(doc.get("recipient") or "").strip(),
        "owner_username": str(doc.get("owner_username") or "").strip(),
        "owner_tenant_id": str(doc.get("owner_tenant_id") or "").strip() or None,
        "status": status,
        "permissions": {
            "can_ask": bool(doc.get("permissions", {}).get("can_ask", True)),
            "can_test": bool(doc.get("permissions", {}).get("can_test", False)),
        },
        "source_ids": _normalize_share_source_ids(doc.get("source_ids")),
        "created_at": str(doc.get("created_at") or ""),
        "updated_at": str(doc.get("updated_at") or ""),
        "expires_at": str(doc.get("expires_at") or "").strip() or None,
        "last_used_at": str(doc.get("last_used_at") or "").strip() or None,
        "usage_count": int(doc.get("usage_count") or 0),
        "token_prefix": str(doc.get("token_prefix") or "").strip(),
        "notes": str(doc.get("notes") or "").strip() or None,
    }


def _share_scope_auth_context(share_doc: Dict[str, Any]) -> Dict[str, Any]:
    owner_tenant_id = str(share_doc.get("owner_tenant_id") or "").strip() or None
    owner_username = str(share_doc.get("owner_username") or "").strip() or "shared-user"
    if owner_tenant_id:
        return {
            "username": owner_username,
            "role": "business_admin",
            "role_profile": "tenant_owner",
            "tenant_id": owner_tenant_id,
        }
    return {
        "username": owner_username,
        "role": "super_admin",
        "role_profile": "platform_owner",
        "tenant_id": None,
    }


def _validate_can_manage_shares(auth_context: Dict[str, Any]) -> None:
    role = str(auth_context.get("role") or "").strip()
    tenant_id = str(auth_context.get("tenant_id") or "").strip() or None
    if not can_write_role(role, tenant_id):
        raise HTTPException(status_code=403, detail="Current role cannot create/revoke agent shares")


def _scope_cache_key(auth_context: Dict[str, Any], suffix: str = "") -> str:
    role = str(auth_context.get("role") or "").strip().lower()
    tenant = str(auth_context.get("tenant_id") or "").strip().lower() or "*"
    if suffix:
        return f"{role}:{tenant}:{suffix}"
    return f"{role}:{tenant}"


def _cache_get(cache: dict[str, tuple[float, dict[str, Any]]], key: str) -> dict[str, Any] | None:
    row = cache.get(key)
    if not row:
        return None
    expires_at, payload = row
    if expires_at <= time.monotonic():
        cache.pop(key, None)
        return None
    return payload


def _cache_set(
    cache: dict[str, tuple[float, dict[str, Any]]],
    key: str,
    payload: dict[str, Any],
    ttl_seconds: int,
) -> None:
    cache[key] = (time.monotonic() + max(1, int(ttl_seconds)), payload)


# ── Schemas ──
class AddKnowledgeRequest(BaseModel):
    agent: str
    content: str
    source: Optional[str] = "dashboard"

class CreateAgentRequest(BaseModel):
    name: str
    role: str
    color: str


class SearchRequest(BaseModel):
    query: str
    agent: Optional[str] = None
    k: int = 10


class TestRequest(BaseModel):
    query: str
    agent: str
    k: int = 5
    source_ids: Optional[List[str]] = None


class AskRequest(BaseModel):
    query: str
    agent: str
    k: int = 6
    source_ids: Optional[List[str]] = None


class CreateAgentShareRequest(BaseModel):
    recipient: str = Field(..., min_length=1, max_length=200)
    can_ask: bool = True
    can_test: bool = False
    source_ids: Optional[List[str]] = None
    expires_in_days: Optional[int] = Field(default=30, ge=0, le=3650)
    notes: Optional[str] = Field(default=None, max_length=600)


class SharedAskRequest(BaseModel):
    share_token: str = Field(..., min_length=8, max_length=240)
    query: str = Field(..., min_length=1, max_length=4000)
    k: int = Field(default=6, ge=1, le=12)
    source_ids: Optional[List[str]] = None


class SharedTestRequest(BaseModel):
    share_token: str = Field(..., min_length=8, max_length=240)
    query: str = Field(..., min_length=1, max_length=4000)
    k: int = Field(default=6, ge=1, le=20)
    source_ids: Optional[List[str]] = None


class ResetMemoriesRequest(BaseModel):
    agent: Optional[str] = None
    scope: str = "agent"  # agent | all


# ══════════════════════════════════════════════
# CORE ENDPOINTS (Protected)
# ══════════════════════════════════════════════

@router.get("/agents")
async def list_agents(auth_context: dict = Depends(verify_token_claims)):
    """List all agents with their memory counts."""
    cache_key = _scope_cache_key(auth_context, "agents")
    cached = _cache_get(_AGENTS_CACHE, cache_key)
    if cached is not None:
        return cached

    db = get_db()
    collection = db._collection
    
    all_agents = get_all_agents(auth_context)
    agents_data = []
    tenant_id = auth_context.get("tenant_id")
    for agent_obj in all_agents:
        agent_name = agent_obj["name"]
        where_filter = _merge_filters(agent_name, auth_context)
        results = await asyncio.to_thread(
            collection.get,
            where=where_filter,
            include=[],
        )
        ids = results.get("ids") if isinstance(results, dict) else []
        count = len(ids) if ids else 0
        agents_data.append({
            "name": agent_name,
            "display_name": agent_obj.get("display_name", agent_name.capitalize()),
            "role": agent_obj.get("role", "AI Assistant"),
            "color": agent_obj.get("color", "#6366f1"),
            "memory_count": count
        })
    
    total = sum(a["memory_count"] for a in agents_data)
    payload = {"agents": agents_data, "total_memories": total, "tenant_id": tenant_id}
    _cache_set(_AGENTS_CACHE, cache_key, payload, ttl_seconds=8)
    return payload

@router.post("/agents")
async def create_agent(request: CreateAgentRequest, auth_context: dict = Depends(verify_token_claims)):
    """Create a custom agent to be saved in agents.json"""
    display_name = request.name.strip()
    role = request.role.strip()
    color = request.color.strip() or "#6366f1"
    new_agent_name = normalize_agent_name(display_name)

    if not new_agent_name:
        raise HTTPException(status_code=400, detail="Agent name cannot be empty")
    if not role:
        raise HTTPException(status_code=400, detail="Agent role cannot be empty")
    if not HEX_COLOR_RE.match(color):
        raise HTTPException(status_code=400, detail="Color must be a valid HEX value like #6366f1")

    if new_agent_name in get_agent_names(auth_context):
        raise HTTPException(status_code=400, detail="Agent with this name already exists")

    new_agent = {
        "name": new_agent_name,
        "display_name": display_name,
        "role": role,
        "color": color,
    }

    tenant_id = auth_context.get("tenant_id") if _is_business_context(auth_context) else None
    custom_agents = load_custom_agents(tenant_id)
    custom_agents.append(new_agent)
    save_custom_agents(custom_agents, tenant_id)

    return {"status": "success", "agent": new_agent, "tenant_id": tenant_id}


@router.get("/memories/{agent}")
async def get_agent_memories(
    agent: str,
    search: Optional[str] = None,
    limit: int = 50,
    offset: int = 0,
    auth_context: dict = Depends(verify_token_claims),
):
    """Get all memories for a specific agent, with optional text search."""
    agent = normalize_agent_name(agent)
    valid_agents = get_agent_names(auth_context)
    if agent not in valid_agents:
        raise HTTPException(status_code=404, detail=f"Agent '{agent}' not found. Valid agents: {valid_agents}")

    db = get_db()
    collection = db._collection
    where_filter = _merge_filters(agent, auth_context)

    if search:
        results = db.similarity_search(search, k=limit, filter=where_filter)
        memories = []
        for i, doc in enumerate(results):
            memories.append({
                "id": f"search-{i}",
                "content": doc.page_content,
                "source": doc.metadata.get("source", "unknown"),
                "agent": agent,
                "tenant_id": doc.metadata.get("tenant_id"),
                "preview": doc.page_content[:200] + "..." if len(doc.page_content) > 200 else doc.page_content
            })
        return {"agent": agent, "memories": memories, "total": len(memories), "search": search}
    else:
        results = collection.get(where=where_filter, limit=limit, offset=offset)
        memories = []
        if results and results["ids"]:
            for i, doc_id in enumerate(results["ids"]):
                content = results["documents"][i] if results["documents"] else ""
                metadata = results["metadatas"][i] if results["metadatas"] else {}
                memories.append({
                    "id": doc_id,
                    "content": content,
                    "source": metadata.get("source", "unknown"),
                    "agent": metadata.get("agent", agent),
                    "tenant_id": metadata.get("tenant_id"),
                    "preview": content[:200] + "..." if len(content) > 200 else content
                })
        
        all_results = collection.get(where=where_filter)
        total = len(all_results["ids"]) if all_results["ids"] else 0
        
        return {"agent": agent, "memories": memories, "total": total, "showing": len(memories)}


@router.post("/memories")
async def add_knowledge(request: AddKnowledgeRequest, auth_context: dict = Depends(verify_token_claims)):
    """Add new knowledge to an agent's brain."""
    agent_name = normalize_agent_name(request.agent)
    if not agent_name:
        raise HTTPException(status_code=400, detail="Agent is required")

    valid_agents = get_agent_names(auth_context)
    if agent_name not in valid_agents:
        raise HTTPException(status_code=400, detail=f"Invalid agent. Choose from: {valid_agents}")

    if not request.content.strip():
        raise HTTPException(status_code=400, detail="Content cannot be empty")

    tenant_id = auth_context.get("tenant_id") if _is_business_context(auth_context) else None
    db = get_db()
    doc = Document(
        page_content=request.content.strip(),
        metadata={
            "agent": agent_name,
            "source": request.source or "dashboard",
            **({"tenant_id": tenant_id} if tenant_id else {}),
        }
    )
    db.add_documents([doc])

    return {
        "success": True,
        "message": f"Knowledge added to {agent_name.upper()}'s brain!",
        "agent": agent_name,
        "content_length": len(request.content),
        "tenant_id": tenant_id,
    }


@router.delete("/memories/{memory_id}")
async def delete_memory(memory_id: str, auth_context: dict = Depends(verify_token_claims)):
    """Delete a specific memory by its ID."""
    db = get_db()
    collection = db._collection
    
    try:
        existing = collection.get(ids=[memory_id])
        if not existing or not existing["ids"]:
            raise HTTPException(status_code=404, detail="Memory not found")

        if _is_business_context(auth_context):
            tenant_id = auth_context.get("tenant_id")
            metadatas = existing.get("metadatas") or []
            metadata = metadatas[0] if metadatas else {}
            if metadata.get("tenant_id") != tenant_id:
                raise HTTPException(status_code=404, detail="Memory not found")
        
        collection.delete(ids=[memory_id])
        return {"success": True, "message": f"Memory {memory_id} deleted."}
    except Exception as e:
        if "not found" in str(e).lower() or "404" in str(e):
            raise HTTPException(status_code=404, detail="Memory not found")
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/memories/reset")
async def reset_memories(request: ResetMemoriesRequest, auth_context: dict = Depends(verify_token_claims)):
    """Reset memories for one agent or all agents in the current auth scope."""
    scope = str(request.scope or "agent").strip().lower()
    if scope not in {"agent", "all"}:
        raise HTTPException(status_code=400, detail="scope must be 'agent' or 'all'")

    db = get_db()
    collection = db._collection

    where_filter: Optional[Dict[str, Any]] = _tenant_filter(auth_context)
    target_agent: Optional[str] = None
    if scope == "agent":
        target_agent = normalize_agent_name(request.agent or "")
        if not target_agent:
            raise HTTPException(status_code=400, detail="agent is required when scope='agent'")
        valid_agents = get_agent_names(auth_context)
        if target_agent not in valid_agents:
            raise HTTPException(status_code=400, detail=f"Invalid agent. Choose from: {valid_agents}")
        where_filter = _merge_filters(target_agent, auth_context)

    results = collection.get(where=where_filter)
    ids = results.get("ids") if results else []
    ids = ids or []
    if ids:
        collection.delete(ids=ids)

    return {
        "success": True,
        "scope": scope,
        "agent": target_agent,
        "deleted_memories": len(ids),
        "tenant_id": auth_context.get("tenant_id"),
    }


@router.get("/stats")
async def get_stats(auth_context: dict = Depends(verify_token_claims)):
    """Get overall knowledge base statistics."""
    db = get_db()
    collection = db._collection
    
    stats = {"agents": {}, "total_memories": 0, "sources": set()}
    
    for agent in get_agent_names(auth_context):
        results = collection.get(where=_merge_filters(agent, auth_context))
        count = len(results["ids"]) if results["ids"] else 0
        stats["agents"][agent] = count
        stats["total_memories"] += count
        
        if results["metadatas"]:
            for m in results["metadatas"]:
                if m.get("source"):
                    stats["sources"].add(m["source"])
    
    stats["sources"] = list(stats["sources"])[:20]
    stats["unique_sources"] = len(stats["sources"])
    
    return stats


@router.post("/search")
async def search_knowledge(request: SearchRequest, auth_context: dict = Depends(verify_token_claims)):
    """Semantic search across all or one agent's knowledge."""
    db = get_db()

    filter_dict = _tenant_filter(auth_context)
    if request.agent:
        agent_name = normalize_agent_name(request.agent)
        valid_agents = get_agent_names(auth_context)
        if agent_name not in valid_agents:
            raise HTTPException(status_code=400, detail=f"Invalid agent. Choose from: {valid_agents}")
        filter_dict = _merge_filters(agent_name, auth_context)

    results = db.similarity_search(request.query, k=request.k, filter=filter_dict)
    
    memories = []
    for doc in results:
        memories.append({
            "content": doc.page_content,
            "source": doc.metadata.get("source", "unknown"),
            "agent": doc.metadata.get("agent", "unknown"),
            "tenant_id": doc.metadata.get("tenant_id"),
            "preview": doc.page_content[:200] + "..." if len(doc.page_content) > 200 else doc.page_content
        })
    
    return {"query": request.query, "results": memories, "count": len(memories)}


# ══════════════════════════════════════════════
# ANALYTICS ENDPOINT
# ══════════════════════════════════════════════

COVERAGE_TEST_QUERIES = {
    "kalpa": [
        "hotel industry analysis",
        "restaurant business model",
        "e-commerce target audience",
        "healthcare website pages",
        "SaaS pricing strategy"
    ],
    "chitra": [
        "dark mode design system",
        "color palette for hotel",
        "glassmorphism UI style",
        "typography pairing suggestions",
        "responsive design breakpoints"
    ],
    "veda": [
        "booking form with date picker",
        "product card with add to cart",
        "tabs and accordion components",
        "GrapesJS data-gjs attributes",
        "hero section with gradient overlay"
    ],
    "drishti": [
        "QA validation checklist",
        "accessibility audit",
        "performance optimization",
        "SEO meta tags check",
        "responsive testing"
    ],
    "maya": [
        "professional product photography",
        "hotel lobby ambient lighting",
        "food photography styling",
        "portrait professional headshot",
        "landscape architecture photo"
    ]
}


@router.get("/analytics")
async def get_analytics(
    deep: bool = Query(False),
    auth_context: dict = Depends(verify_token_claims),
):
    """Comprehensive analytics: per-agent stats, source breakdown, coverage scores."""
    cache_key = _scope_cache_key(auth_context, f"analytics:{'deep' if deep else 'fast'}")
    cached = _cache_get(_ANALYTICS_CACHE, cache_key)
    if cached is not None:
        return cached

    db = get_db()
    collection = db._collection
    
    analytics = {
        "agents": {},
        "total_memories": 0,
        "source_breakdown": {},
        "coverage_scores": {},
    }
    
    for agent in get_agent_names(auth_context):
        results = await asyncio.to_thread(
            collection.get,
            where=_merge_filters(agent, auth_context),
            include=["metadatas"],
        )
        ids = results.get("ids") if isinstance(results, dict) else []
        metadatas = results.get("metadatas") if isinstance(results, dict) else []
        count = len(ids) if ids else 0
        analytics["agents"][agent] = count
        analytics["total_memories"] += count
        
        # Source breakdown per agent
        source_counts = {}
        if metadatas:
            for m in metadatas:
                src = m.get("source", "unknown")
                # Extract just the filename
                filename = src.split("/")[-1] if "/" in src else src
                source_counts[filename] = source_counts.get(filename, 0) + 1
        analytics["source_breakdown"][agent] = source_counts
    
    # Coverage scoring:
    # - fast mode (default): deterministic estimate, no embedding calls
    # - deep mode: retrieval checks per test query (heavier)
    for agent in get_agent_names(auth_context):
        queries = COVERAGE_TEST_QUERIES.get(agent, [])
        if not queries:
            analytics["coverage_scores"][agent] = {"score": 0, "tested": 0, "passed": 0, "details": []}
            continue

        if not deep:
            has_memory = int(analytics["agents"].get(agent, 0)) > 0
            passed = len(queries) if has_memory else 0
            score = 100 if has_memory else 0
            analytics["coverage_scores"][agent] = {
                "score": score,
                "tested": len(queries),
                "passed": passed,
                "details": [],
                "mode": "fast",
            }
            continue

        passed = 0
        details = []
        for query in queries:
            try:
                results = await asyncio.to_thread(
                    db.similarity_search,
                    query,
                    3,
                    _merge_filters(agent, auth_context),
                )
                has_relevant = len(results) > 0
                if has_relevant:
                    passed += 1
                details.append({
                    "query": query,
                    "found": has_relevant,
                    "count": len(results),
                    "top_preview": results[0].page_content[:100] + "..." if results else None
                })
            except Exception:
                details.append({"query": query, "found": False, "count": 0, "top_preview": None})
        
        score = round((passed / len(queries)) * 100) if queries else 0
        analytics["coverage_scores"][agent] = {
            "score": score,
            "tested": len(queries),
            "passed": passed,
            "details": details,
            "mode": "deep",
        }

    _cache_set(_ANALYTICS_CACHE, cache_key, analytics, ttl_seconds=12 if not deep else 20)
    return analytics


# ══════════════════════════════════════════════
# AGENT TESTING ENDPOINT
# ══════════════════════════════════════════════

@router.post("/test")
async def test_agent(request: TestRequest, auth_context: dict = Depends(verify_token_claims)):
    """Test an agent's knowledge retrieval with similarity scores."""
    agent_name = normalize_agent_name(request.agent)
    valid_agents = get_agent_names(auth_context)
    if agent_name not in valid_agents:
        raise HTTPException(status_code=400, detail=f"Invalid agent. Choose from: {valid_agents}")

    db = get_db()

    source_ids = _normalize_source_ids(request.source_ids)
    results = _search_with_optional_sources(
        db=db,
        query=request.query,
        k=request.k,
        agent_name=agent_name,
        auth_context=auth_context,
        source_ids=source_ids,
    )

    scored_results = []
    for doc, score in results:
        # ChromaDB returns distance (lower = more similar), convert to 0-100 relevance
        relevance = max(0, round((1 - score) * 100, 1))
        scored_results.append({
            "content": doc.page_content,
            "source": doc.metadata.get("source", "unknown"),
            "source_id": doc.metadata.get("source_id", ""),
            "agent": doc.metadata.get("agent", agent_name),
            "tenant_id": doc.metadata.get("tenant_id"),
            "preview": doc.page_content[:300] + "..." if len(doc.page_content) > 300 else doc.page_content,
            "distance": round(score, 4),
            "relevance_score": relevance,
        })
    
    return {
        "query": request.query,
        "agent": agent_name,
        "selected_source_ids": source_ids,
        "results": scored_results,
        "count": len(scored_results)
    }


def _is_count_question(query: str) -> bool:
    text = str(query or "").strip().lower()
    if not text:
        return False
    keywords = ["how many", "total number", "total", "count", "number of"]
    return any(word in text for word in keywords)


def _extract_first_estimated_count(text: str) -> int | None:
    patterns = [
        re.compile(r"estimated\s+documents?\s*[:=]\s*([0-9][0-9,]*)", re.IGNORECASE),
        re.compile(r"documents?\s*count\s*[:=]\s*([0-9][0-9,]*)", re.IGNORECASE),
        re.compile(r"total\s+documents?\s*[:=]\s*([0-9][0-9,]*)", re.IGNORECASE),
    ]
    raw = str(text or "")
    for pattern in patterns:
        match = pattern.search(raw)
        if not match:
            continue
        number = re.sub(r"[^0-9]", "", str(match.group(1) or ""))
        if number.isdigit():
            return int(number)
    return None


def _effective_source_scope(
    requested_source_ids: Optional[List[str]],
    allowed_source_ids: Optional[List[str]],
) -> List[str]:
    requested = _normalize_source_ids(requested_source_ids)
    allowed = _normalize_source_ids(allowed_source_ids)
    if not allowed:
        return requested
    if not requested:
        return allowed
    allowed_set = set(allowed)
    return [item for item in requested if item in allowed_set]


@router.post("/ask")
async def ask_agent(request: AskRequest, auth_context: dict = Depends(verify_token_claims)):
    """Ask an agent and get a synthesized answer from retrieved source context."""
    agent_name = normalize_agent_name(request.agent)
    valid_agents = get_agent_names(auth_context)
    if agent_name not in valid_agents:
        raise HTTPException(status_code=400, detail=f"Invalid agent. Choose from: {valid_agents}")

    query = str(request.query or "").strip()
    if not query:
        raise HTTPException(status_code=400, detail="query is required")

    safe_k = max(1, min(12, int(request.k or 6)))
    source_ids = _normalize_source_ids(request.source_ids)
    db = get_db()
    rows = _search_with_optional_sources(
        db=db,
        query=query,
        k=safe_k,
        agent_name=agent_name,
        auth_context=auth_context,
        source_ids=source_ids,
    )

    citations: list[dict[str, Any]] = []
    context_blocks: list[str] = []
    for idx, (doc, score) in enumerate(rows, start=1):
        source = str(doc.metadata.get("source", "unknown"))
        relevance = max(0, round((1 - float(score)) * 100, 1))
        preview = doc.page_content[:420] + ("..." if len(doc.page_content) > 420 else "")
        citations.append(
            {
                "index": idx,
                "source": source,
                "source_id": str(doc.metadata.get("source_id") or ""),
                "relevance_score": relevance,
                "preview": preview,
            }
        )
        context_blocks.append(
            f"[{idx}] SOURCE={source} | RELEVANCE={relevance}%\n{doc.page_content[:1200]}"
        )

    if not citations:
        scoped_message = (
            " for the selected sources"
            if source_ids
            else ""
        )
        return {
            "query": query,
            "agent": agent_name,
            "answer": f"I could not find source evidence{scoped_message} in the trained knowledge.",
            "mode": "no_evidence",
            "citations": [],
            "count": 0,
        }

    if _is_count_question(query):
        for item in citations:
            count = _extract_first_estimated_count(str(item.get("preview") or ""))
            if count is not None:
                return {
                    "query": query,
                    "agent": agent_name,
                    "selected_source_ids": source_ids,
                    "answer": (
                        f"Estimated total is {count:,} records based on indexed source evidence. "
                        "This is an estimated count from the training snapshot."
                    ),
                    "mode": "extractive_count",
                    "citations": citations[:3],
                    "count": len(citations),
                }

    context = "\n\n".join(context_blocks[:6])[:9000]
    prompt = ChatPromptTemplate.from_template(
        """
You are a strict source-grounded assistant.
Use ONLY the provided context blocks.

QUESTION:
{question}

CONTEXT:
{context}

Rules:
- Give a direct final answer first.
- If question asks for count/total, return numeric value only when clearly present in context.
- If count is only estimated in context, explicitly say "estimated".
- If answer is not in context, say you cannot determine from current source evidence.
- Do not dump file paths/chunk text unless explicitly asked.
- Keep answer concise (2-4 lines).
- End with: "Source: [index numbers]".
"""
    )
    chain = prompt | ChatOpenAI(model="gpt-4o-mini", temperature=0.1) | StrOutputParser()
    try:
        answer_text = await asyncio.to_thread(
            chain.invoke,
            {"question": query, "context": context},
        )
    except Exception as exc:
        answer_text = f"Could not synthesize final answer from context: {exc}"

    return {
        "query": query,
        "agent": agent_name,
        "selected_source_ids": source_ids,
        "answer": str(answer_text or "").strip(),
        "mode": "synthesized",
        "citations": citations[:5],
        "count": len(citations),
    }


async def _resolve_share_by_token(
    *,
    share_token: str,
    required_permission: Optional[str] = None,
) -> Dict[str, Any]:
    await _ensure_share_indexes()
    token = str(share_token or "").strip()
    if not token:
        raise HTTPException(status_code=400, detail="share_token is required")

    col = _get_share_collection()
    token_hash = _hash_share_token(token)
    share_doc = await col.find_one({"token_hash": token_hash})
    if not share_doc:
        raise HTTPException(status_code=404, detail="Invalid share token")

    status = str(share_doc.get("status") or "").strip().lower()
    if status != "active":
        raise HTTPException(status_code=403, detail="Share token is inactive")

    if _is_share_expired(share_doc):
        await col.update_one(
            {"share_id": share_doc.get("share_id")},
            {
                "$set": {
                    "status": "expired",
                    "updated_at": _utc_now_iso(),
                }
            },
        )
        raise HTTPException(status_code=403, detail="Share token has expired")

    permissions = share_doc.get("permissions") if isinstance(share_doc.get("permissions"), dict) else {}
    if required_permission and not bool(permissions.get(required_permission)):
        raise HTTPException(status_code=403, detail=f"Share token does not allow '{required_permission}'")

    return share_doc


def _build_scoped_ask_response(
    *,
    query: str,
    agent_name: str,
    source_ids: List[str],
    rows: List[tuple[Document, float]],
) -> Dict[str, Any]:
    citations: list[dict[str, Any]] = []
    context_blocks: list[str] = []
    for idx, (doc, score) in enumerate(rows, start=1):
        source = str(doc.metadata.get("source", "unknown"))
        relevance = max(0, round((1 - float(score)) * 100, 1))
        preview = doc.page_content[:420] + ("..." if len(doc.page_content) > 420 else "")
        citations.append(
            {
                "index": idx,
                "source": source,
                "source_id": str(doc.metadata.get("source_id") or ""),
                "relevance_score": relevance,
                "preview": preview,
            }
        )
        context_blocks.append(
            f"[{idx}] SOURCE={source} | RELEVANCE={relevance}%\n{doc.page_content[:1200]}"
        )

    if not citations:
        scoped_message = " for the selected sources" if source_ids else ""
        return {
            "query": query,
            "agent": agent_name,
            "answer": f"I could not find source evidence{scoped_message} in the trained knowledge.",
            "mode": "no_evidence",
            "citations": [],
            "count": 0,
        }

    if _is_count_question(query):
        for item in citations:
            count = _extract_first_estimated_count(str(item.get("preview") or ""))
            if count is not None:
                return {
                    "query": query,
                    "agent": agent_name,
                    "selected_source_ids": source_ids,
                    "answer": (
                        f"Estimated total is {count:,} records based on indexed source evidence. "
                        "This is an estimated count from the training snapshot."
                    ),
                    "mode": "extractive_count",
                    "citations": citations[:3],
                    "count": len(citations),
                }

    context = "\n\n".join(context_blocks[:6])[:9000]
    prompt = ChatPromptTemplate.from_template(
        """
You are a strict source-grounded assistant.
Use ONLY the provided context blocks.

QUESTION:
{question}

CONTEXT:
{context}

Rules:
- Give a direct final answer first.
- If question asks for count/total, return numeric value only when clearly present in context.
- If count is only estimated in context, explicitly say "estimated".
- If answer is not in context, say you cannot determine from current source evidence.
- Do not dump file paths/chunk text unless explicitly asked.
- Keep answer concise (2-4 lines).
- End with: "Source: [index numbers]".
"""
    )
    chain = prompt | ChatOpenAI(model="gpt-4o-mini", temperature=0.1) | StrOutputParser()
    try:
        answer_text = chain.invoke({"question": query, "context": context})
    except Exception as exc:
        answer_text = f"Could not synthesize final answer from context: {exc}"

    return {
        "query": query,
        "agent": agent_name,
        "selected_source_ids": source_ids,
        "answer": str(answer_text or "").strip(),
        "mode": "synthesized",
        "citations": citations[:5],
        "count": len(citations),
    }


@router.get("/agents/{agent}/shares")
async def list_agent_shares(
    agent: str,
    auth_context: Dict[str, Any] = Depends(verify_token_claims),
):
    _validate_can_manage_shares(auth_context)
    agent_name = normalize_agent_name(agent)
    valid_agents = get_agent_names(auth_context)
    if agent_name not in valid_agents:
        raise HTTPException(status_code=404, detail=f"Agent '{agent_name}' not found.")

    await _ensure_share_indexes()
    col = _get_share_collection()
    owner_username = str(auth_context.get("username") or "").strip()
    owner_tenant_id = str(auth_context.get("tenant_id") or "").strip() or None
    cursor = col.find(
        {
            "agent": agent_name,
            "owner_username": owner_username,
            "owner_tenant_id": owner_tenant_id,
        },
        {"token_hash": 0},
    ).sort("updated_at", -1)
    items = await cursor.to_list(length=300)
    return {
        "agent": agent_name,
        "owner_username": owner_username,
        "owner_tenant_id": owner_tenant_id,
        "items": [_serialize_share_doc(item) for item in items],
    }


@router.get("/shares")
async def list_owned_agent_shares(
    agent: Optional[str] = Query(default=None),
    status: Optional[str] = Query(default=None),
    auth_context: Dict[str, Any] = Depends(verify_token_claims),
):
    _validate_can_manage_shares(auth_context)

    owner_username = str(auth_context.get("username") or "").strip()
    owner_tenant_id = str(auth_context.get("tenant_id") or "").strip() or None
    filters: Dict[str, Any] = {
        "owner_username": owner_username,
        "owner_tenant_id": owner_tenant_id,
    }

    normalized_agent = normalize_agent_name(str(agent or ""))
    if normalized_agent:
        valid_agents = get_agent_names(auth_context)
        if normalized_agent not in valid_agents:
            raise HTTPException(status_code=404, detail=f"Agent '{normalized_agent}' not found.")
        filters["agent"] = normalized_agent

    await _ensure_share_indexes()
    col = _get_share_collection()
    cursor = col.find(filters, {"token_hash": 0}).sort("updated_at", -1)
    rows = await cursor.to_list(length=500)

    items = [_serialize_share_doc(item) for item in rows]
    normalized_status = str(status or "").strip().lower()
    if normalized_status:
        items = [item for item in items if str(item.get("status") or "").strip().lower() == normalized_status]

    total_usage = sum(int(item.get("usage_count") or 0) for item in items)
    active_count = sum(1 for item in items if item.get("status") == "active")
    revoked_count = sum(1 for item in items if item.get("status") == "revoked")
    expired_count = sum(1 for item in items if item.get("status") == "expired")

    return {
        "owner_username": owner_username,
        "owner_tenant_id": owner_tenant_id,
        "items": items,
        "summary": {
            "total_shares": len(items),
            "active_shares": active_count,
            "revoked_shares": revoked_count,
            "expired_shares": expired_count,
            "total_usage": total_usage,
        },
    }


@router.post("/agents/{agent}/shares")
async def create_agent_share(
    agent: str,
    request: CreateAgentShareRequest,
    auth_context: Dict[str, Any] = Depends(verify_token_claims),
):
    _validate_can_manage_shares(auth_context)
    agent_name = normalize_agent_name(agent)
    valid_agents = get_agent_names(auth_context)
    if agent_name not in valid_agents:
        raise HTTPException(status_code=404, detail=f"Agent '{agent_name}' not found.")

    recipient = str(request.recipient or "").strip()
    if not recipient:
        raise HTTPException(status_code=422, detail="recipient is required")

    allowed_source_ids = _normalize_share_source_ids(request.source_ids)
    expires_in_days = 30 if request.expires_in_days is None else int(request.expires_in_days)
    expires_at: str | None = None
    if expires_in_days > 0:
        expires_at = (_utc_now() + timedelta(days=expires_in_days)).isoformat()

    await _ensure_share_indexes()
    col = _get_share_collection()
    share_id = f"share_{secrets.token_hex(8)}"
    token = _issue_share_token()
    now_iso = _utc_now_iso()
    owner_username = str(auth_context.get("username") or "").strip()
    owner_tenant_id = str(auth_context.get("tenant_id") or "").strip() or None

    share_doc = {
        "share_id": share_id,
        "agent": agent_name,
        "recipient": recipient,
        "owner_username": owner_username,
        "owner_tenant_id": owner_tenant_id,
        "status": "active",
        "permissions": {
            "can_ask": bool(request.can_ask),
            "can_test": bool(request.can_test),
        },
        "source_ids": allowed_source_ids,
        "token_hash": _hash_share_token(token),
        "token_prefix": token[:14],
        "created_at": now_iso,
        "updated_at": now_iso,
        "expires_at": expires_at,
        "last_used_at": None,
        "usage_count": 0,
        "notes": str(request.notes or "").strip() or None,
    }
    await col.insert_one(share_doc)
    serialized = _serialize_share_doc(share_doc)
    return {
        "agent": agent_name,
        "share": serialized,
        "share_token": token,
        "owner_tenant_id": owner_tenant_id,
    }


@router.delete("/agents/{agent}/shares/{share_id}")
async def revoke_agent_share(
    agent: str,
    share_id: str,
    auth_context: Dict[str, Any] = Depends(verify_token_claims),
):
    _validate_can_manage_shares(auth_context)
    agent_name = normalize_agent_name(agent)
    valid_agents = get_agent_names(auth_context)
    if agent_name not in valid_agents:
        raise HTTPException(status_code=404, detail=f"Agent '{agent_name}' not found.")

    owner_username = str(auth_context.get("username") or "").strip()
    owner_tenant_id = str(auth_context.get("tenant_id") or "").strip() or None
    await _ensure_share_indexes()
    col = _get_share_collection()
    result = await col.update_one(
        {
            "share_id": str(share_id or "").strip(),
            "agent": agent_name,
            "owner_username": owner_username,
            "owner_tenant_id": owner_tenant_id,
        },
        {
            "$set": {
                "status": "revoked",
                "updated_at": _utc_now_iso(),
            }
        },
    )
    if result.matched_count == 0:
        raise HTTPException(status_code=404, detail="Share not found")
    return {
        "status": "revoked",
        "share_id": str(share_id or "").strip(),
        "agent": agent_name,
    }


@router.post("/shared/test")
async def test_agent_with_share_token(request: SharedTestRequest):
    share_doc = await _resolve_share_by_token(share_token=request.share_token, required_permission="can_test")
    agent_name = normalize_agent_name(str(share_doc.get("agent") or ""))
    source_ids = _effective_source_scope(request.source_ids, share_doc.get("source_ids"))
    if request.source_ids and not source_ids:
        raise HTTPException(status_code=403, detail="Requested source scope is not allowed for this share")

    db = get_db()
    scope_context = _share_scope_auth_context(share_doc)
    rows = _search_with_optional_sources(
        db=db,
        query=request.query,
        k=request.k,
        agent_name=agent_name,
        auth_context=scope_context,
        source_ids=source_ids,
    )

    scored_results = []
    for doc, score in rows:
        relevance = max(0, round((1 - float(score)) * 100, 1))
        scored_results.append(
            {
                "content": doc.page_content,
                "source": doc.metadata.get("source", "unknown"),
                "source_id": doc.metadata.get("source_id", ""),
                "agent": doc.metadata.get("agent", agent_name),
                "tenant_id": doc.metadata.get("tenant_id"),
                "preview": doc.page_content[:300] + "..." if len(doc.page_content) > 300 else doc.page_content,
                "distance": round(float(score), 4),
                "relevance_score": relevance,
            }
        )

    await _get_share_collection().update_one(
        {"share_id": share_doc.get("share_id")},
        {"$set": {"last_used_at": _utc_now_iso(), "updated_at": _utc_now_iso()}, "$inc": {"usage_count": 1}},
    )

    return {
        "query": request.query,
        "agent": agent_name,
        "selected_source_ids": source_ids,
        "results": scored_results,
        "count": len(scored_results),
        "shared": True,
    }


@router.get("/shared/inspect")
async def inspect_shared_agent(share_token: str = Query(..., min_length=8, max_length=240)):
    share_doc = await _resolve_share_by_token(share_token=share_token)
    scope_context = _share_scope_auth_context(share_doc)
    agent_name = normalize_agent_name(str(share_doc.get("agent") or ""))
    agent_meta = next((item for item in get_all_agents(scope_context) if item.get("name") == agent_name), None)
    source_ids = _normalize_share_source_ids(share_doc.get("source_ids"))

    return {
        "share": {
            "share_id": str(share_doc.get("share_id") or ""),
            "agent": agent_name,
            "agent_display_name": str((agent_meta or {}).get("display_name") or agent_name.title()),
            "agent_role": str((agent_meta or {}).get("role") or "AI Assistant"),
            "agent_color": str((agent_meta or {}).get("color") or "#6366f1"),
            "recipient": str(share_doc.get("recipient") or "").strip(),
            "status": "active",
            "permissions": {
                "can_ask": bool(share_doc.get("permissions", {}).get("can_ask", True)),
                "can_test": bool(share_doc.get("permissions", {}).get("can_test", False)),
            },
            "source_ids": source_ids,
            "source_scope_limited": len(source_ids) > 0,
            "created_at": str(share_doc.get("created_at") or ""),
            "expires_at": str(share_doc.get("expires_at") or "").strip() or None,
            "last_used_at": str(share_doc.get("last_used_at") or "").strip() or None,
            "usage_count": int(share_doc.get("usage_count") or 0),
            "notes": str(share_doc.get("notes") or "").strip() or None,
        }
    }


@router.post("/shared/ask")
async def ask_agent_with_share_token(request: SharedAskRequest):
    share_doc = await _resolve_share_by_token(share_token=request.share_token, required_permission="can_ask")
    agent_name = normalize_agent_name(str(share_doc.get("agent") or ""))
    source_ids = _effective_source_scope(request.source_ids, share_doc.get("source_ids"))
    if request.source_ids and not source_ids:
        raise HTTPException(status_code=403, detail="Requested source scope is not allowed for this share")

    db = get_db()
    scope_context = _share_scope_auth_context(share_doc)
    rows = _search_with_optional_sources(
        db=db,
        query=request.query,
        k=request.k,
        agent_name=agent_name,
        auth_context=scope_context,
        source_ids=source_ids,
    )

    response = await asyncio.to_thread(
        _build_scoped_ask_response,
        query=request.query,
        agent_name=agent_name,
        source_ids=source_ids,
        rows=rows,
    )
    response["shared"] = True
    response["share_id"] = str(share_doc.get("share_id") or "")

    await _get_share_collection().update_one(
        {"share_id": share_doc.get("share_id")},
        {"$set": {"last_used_at": _utc_now_iso(), "updated_at": _utc_now_iso()}, "$inc": {"usage_count": 1}},
    )

    return response
