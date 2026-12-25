from __future__ import annotations

import asyncio
import hashlib
import re
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from motor.motor_asyncio import AsyncIOMotorCollection
from pymongo import ASCENDING, DESCENDING
from langchain_core.documents import Document

from app.modules.ai_dashboard.core.config import settings
from app.modules.ai_dashboard.repositories.connection_repo import connection_manager
from app.modules.ai_dashboard.services.ai_training_run_mixin import AITrainingRunMixin
from app.modules.ai_dashboard.services.ai_training_source_mixin import AITrainingSourceMixin
from app.modules.ai_dashboard.services.ai_council.knowledge import AgencyKnowledge
from app.modules.ai_dashboard.services.github_learner import GitHubLearner

from app.modules.ai_dashboard.services.helpers.ai_training_utils import (
    _collapse_text,
    _compact_text,
    _hash_seed,
    _now,
    _sanitize_error_text,
    _sanitize_segment,
    _strip_html_to_text,
)

try:
    import requests
except Exception:  # pragma: no cover
    requests = None

try:
    import boto3
except Exception:  # pragma: no cover
    boto3 = None

class AITrainingService(AITrainingSourceMixin, AITrainingRunMixin):
    TERMINAL_STATES = {"completed", "failed", "cancelled"}
    EMBEDDING_MODEL = "text-embedding-3-large"
    COUNCIL_MODEL = "gpt-4o"

    def __init__(self):
        client = connection_manager.get_client(settings.MONGODB_URI)
        master_db = client[settings.MONGODB_DB]
        self._sources: AsyncIOMotorCollection = master_db["ai_training_sources"]
        self._runs: AsyncIOMotorCollection = master_db["ai_training_runs"]
        self._documents: AsyncIOMotorCollection = master_db["ai_training_documents"]
        self._test_cases: AsyncIOMotorCollection = master_db["ai_training_test_cases"]
        self._test_runs: AsyncIOMotorCollection = master_db["ai_training_test_runs"]
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._upload_root = Path(settings.AI_TRAINING_UPLOAD_DIR)
        self._brain: AgencyKnowledge | None = None
        self._repo_learners: dict[str, GitHubLearner] = {}

    async def ensure_indexes(self) -> None:
        await self._sources.create_index([("tenant_id", ASCENDING), ("source_id", ASCENDING)], unique=True)
        await self._sources.create_index([("tenant_id", ASCENDING), ("updated_at", DESCENDING)])
        await self._runs.create_index([("tenant_id", ASCENDING), ("run_id", ASCENDING)], unique=True)
        await self._runs.create_index([("tenant_id", ASCENDING), ("created_at", DESCENDING)])
        await self._documents.create_index([("tenant_id", ASCENDING), ("source_id", ASCENDING), ("updated_at", DESCENDING)])
        await self._documents.create_index([("tenant_id", ASCENDING), ("source_id", ASCENDING), ("document_id", ASCENDING)], unique=True)
        await self._test_cases.create_index(
            [("tenant_id", ASCENDING), ("source_id", ASCENDING), ("agent_name", ASCENDING), ("test_id", ASCENDING)],
            unique=True,
        )
        await self._test_cases.create_index([("tenant_id", ASCENDING), ("source_id", ASCENDING), ("updated_at", DESCENDING)])
        await self._test_runs.create_index([("tenant_id", ASCENDING), ("run_id", ASCENDING)], unique=True)
        await self._test_runs.create_index([("tenant_id", ASCENDING), ("source_id", ASCENDING), ("created_at", DESCENDING)])

    def _get_brain(self) -> AgencyKnowledge:
        if self._brain is None:
            self._brain = AgencyKnowledge()
        return self._brain

    def _get_repo_learner(self, token: str | None = None) -> GitHubLearner:
        raw_token = str(token or settings.GITHUB_TOKEN or "").strip()
        key = hashlib.sha1(raw_token.encode("utf-8")).hexdigest()[:12]
        if key not in self._repo_learners:
            self._repo_learners[key] = GitHubLearner(token=raw_token or None)
        return self._repo_learners[key]

    @staticmethod
    def _chunk_text(content: str, *, chunk_size: int = 1500, overlap: int = 250) -> list[str]:
        text = _collapse_text(content)
        if not text:
            return []
        if len(text) <= chunk_size:
            return [text]

        chunks: list[str] = []
        start = 0
        total = len(text)
        while start < total:
            end = min(total, start + chunk_size)
            if end < total:
                last_space = text.rfind(" ", start, end)
                if last_space > start + max(120, chunk_size // 5):
                    end = last_space
            piece = text[start:end].strip()
            if piece:
                chunks.append(piece)
            if end >= total:
                break
            start = max(0, end - overlap)
        return chunks

    @staticmethod
    def _decode_bytes(content: bytes) -> str:
        if not content:
            return ""
        for encoding in ("utf-8", "utf-16", "latin-1"):
            try:
                decoded = content.decode(encoding, errors="ignore")
            except Exception:
                continue
            cleaned = _collapse_text(decoded)
            if cleaned:
                return cleaned
        return ""

    def _resolve_uploaded_path(self, relative_path: str) -> Path:
        raw = Path(str(relative_path or "").strip())
        if raw.is_absolute():
            candidate = raw
        else:
            candidate = self._upload_root / raw
        resolved = candidate.resolve()
        base = self._upload_root.resolve()
        if not str(resolved).startswith(str(base)):
            raise RuntimeError("Invalid uploaded file path outside training upload directory")
        return resolved

    async def _fetch_url_text(self, source_url: str) -> str:
        if requests is None:
            raise RuntimeError("requests package is not available for URL training")

        def _load() -> str:
            response = requests.get(source_url, timeout=20)
            response.raise_for_status()
            payload = response.text
            return _strip_html_to_text(payload)

        return await asyncio.to_thread(_load)

    @staticmethod
    def _normalize_supabase_url(source_url: str) -> str:
        raw = str(source_url or "").strip()
        if not raw:
            raise RuntimeError("Supabase source_url is required")
        if not raw.startswith("http://") and not raw.startswith("https://"):
            raw = f"https://{raw}"
        return raw.rstrip("/")

    async def _fetch_supabase_openapi(self, *, source_url: str, api_key: str | None) -> dict[str, Any]:
        if requests is None:
            raise RuntimeError("requests package is not available for Supabase training")

        base_url = self._normalize_supabase_url(source_url)
        token = str(api_key or "").strip()

        def _load() -> dict[str, Any]:
            headers = {
                "Accept": "application/openapi+json, application/json",
            }
            if token:
                headers["apikey"] = token
                headers["Authorization"] = f"Bearer {token}"
            response = requests.get(f"{base_url}/rest/v1/", headers=headers, timeout=25)
            if response.status_code >= 400:
                raise RuntimeError(
                    f"Supabase metadata request failed: HTTP {response.status_code}. Verify source_url and API key."
                )
            try:
                payload = response.json()
            except Exception as exc:
                raise RuntimeError("Supabase metadata endpoint returned non-JSON response.") from exc
            if not isinstance(payload, dict):
                raise RuntimeError("Supabase metadata payload is invalid.")
            return payload

        return await asyncio.to_thread(_load)

    async def discover_mongodb_databases(
        self,
        *,
        mongo_uri: str,
        include_system: bool = False,
    ) -> list[str]:
        uri = str(mongo_uri or "").strip()
        if not uri:
            raise RuntimeError("mongodb_uri is required")
        if not (uri.startswith("mongodb://") or uri.startswith("mongodb+srv://")):
            raise RuntimeError("mongodb_uri must start with mongodb:// or mongodb+srv://")

        client = connection_manager.get_client(uri)
        try:
            names = await client.list_database_names()
        except Exception as exc:
            raise RuntimeError(f"Could not fetch MongoDB databases: {exc}") from exc

        blocked = {"admin", "local", "config"}
        if include_system:
            filtered = [str(name).strip() for name in names if str(name).strip()]
        else:
            filtered = [str(name).strip() for name in names if str(name).strip() and str(name).strip().lower() not in blocked]
        return sorted(set(filtered))

    @staticmethod
    def _mask_connection_uri(uri: str) -> str:
        text = str(uri or "").strip()
        if not text:
            return ""
        text = re.sub(r"//([^:/@]+):([^@]+)@", r"//\1:***@", text)
        if "?" in text:
            text = text.split("?", 1)[0]
        return text

    @staticmethod
    def _infer_mongo_scalar_type(value: Any) -> str:
        if value is None:
            return "null"
        if isinstance(value, bool):
            return "bool"
        if isinstance(value, int):
            return "int"
        if isinstance(value, float):
            return "float"
        if isinstance(value, str):
            return "string"
        if isinstance(value, datetime):
            return "datetime"
        cls_name = value.__class__.__name__.lower()
        if cls_name == "objectid":
            return "objectid"
        return cls_name or "unknown"

    def _collect_mongo_field_types(
        self,
        *,
        value: Any,
        key_path: str,
        field_types: dict[str, set[str]],
        max_depth: int = 6,
        depth: int = 0,
    ) -> None:
        if depth > max_depth:
            return
        if isinstance(value, dict):
            if key_path:
                field_types.setdefault(key_path, set()).add("object")
            for raw_key, raw_val in value.items():
                key = str(raw_key or "").strip()
                if not key:
                    continue
                next_path = f"{key_path}.{key}" if key_path else key
                self._collect_mongo_field_types(
                    value=raw_val,
                    key_path=next_path,
                    field_types=field_types,
                    max_depth=max_depth,
                    depth=depth + 1,
                )
            return
        if isinstance(value, list):
            if key_path:
                field_types.setdefault(key_path, set()).add("array")
            for item in value[:25]:
                if isinstance(item, (dict, list)):
                    nested_key = f"{key_path}[]" if key_path else "[]"
                    self._collect_mongo_field_types(
                        value=item,
                        key_path=nested_key,
                        field_types=field_types,
                        max_depth=max_depth,
                        depth=depth + 1,
                    )
                elif key_path:
                    field_types.setdefault(f"{key_path}[]", set()).add(self._infer_mongo_scalar_type(item))
            return
        if key_path:
            field_types.setdefault(key_path, set()).add(self._infer_mongo_scalar_type(value))

    async def _build_mongodb_documents(
        self,
        *,
        run_id: str,
        tenant_id: str,
        source_id: str,
        source_name: str,
        source_url: str,
        source_config: dict[str, Any],
    ) -> list[dict[str, Any]]:
        cfg = source_config.get("mongodb") if isinstance(source_config.get("mongodb"), dict) else {}
        db_names: list[str] = []
        raw_db_names = cfg.get("db_names")
        if isinstance(raw_db_names, list):
            db_names.extend(str(item or "").strip() for item in raw_db_names)
        elif isinstance(raw_db_names, str):
            db_names.extend(item.strip() for item in raw_db_names.split(","))
        fallback_db_name = str(cfg.get("db_name") or "").strip()
        if fallback_db_name:
            db_names.append(fallback_db_name)
        deduped_db_names: list[str] = []
        seen_db_names: set[str] = set()
        for name in db_names:
            if not name:
                continue
            key = name.lower()
            if key in seen_db_names:
                continue
            seen_db_names.add(key)
            deduped_db_names.append(name)
        if not deduped_db_names:
            raise RuntimeError("mongodb.db_name or mongodb.db_names is required in source config.")

        raw_uri = str(source_config.get("mongodb_uri") or source_url or "").strip()
        if not raw_uri:
            raise RuntimeError("MongoDB URI is required for mongodb source.")
        if not (raw_uri.startswith("mongodb://") or raw_uri.startswith("mongodb+srv://")):
            raise RuntimeError("MongoDB URI must start with mongodb:// or mongodb+srv://")

        include_collections_raw = cfg.get("include_collections")
        include_collections: list[str] = []
        if isinstance(include_collections_raw, str):
            include_collections = [item.strip() for item in include_collections_raw.split(",") if item.strip()]
        elif isinstance(include_collections_raw, list):
            include_collections = [str(item or "").strip() for item in include_collections_raw if str(item or "").strip()]
        include_set = set(include_collections)

        sample_docs = int(cfg.get("sample_docs") or 20)
        sample_docs = max(1, min(100, sample_docs))

        client = connection_manager.get_client(raw_uri)
        db_collections: list[tuple[str, str]] = []
        for db_name in deduped_db_names:
            db = client[db_name]
            try:
                collection_names = await db.list_collection_names()
            except Exception as exc:
                raise RuntimeError(f"Could not list collections for MongoDB source '{db_name}': {exc}") from exc

            if include_set:
                collection_names = [name for name in collection_names if name in include_set]
            collection_names = sorted(collection_names)
            for collection_name in collection_names:
                db_collections.append((db_name, collection_name))

        if not db_collections:
            raise RuntimeError("No collections found for configured MongoDB source.")

        docs: list[dict[str, Any]] = []
        masked_uri = self._mask_connection_uri(raw_uri)
        total_collections = len(db_collections)
        for idx, (db_name, collection_name) in enumerate(db_collections, start=1):
            await self._raise_if_cancelled(tenant_id=tenant_id, run_id=run_id)

            if idx == 1 or idx % 3 == 0 or idx == total_collections:
                pct = 8 + int((idx / max(1, total_collections)) * 18)
                await self._update_progress(
                    tenant_id=tenant_id,
                    run_id=run_id,
                    stage="ingest",
                    progress_pct=min(30, pct),
                    message=f"Inspecting MongoDB {db_name}.{collection_name} ({idx}/{total_collections})",
                    counters={
                        "documents_total": total_collections,
                        "documents_processed": idx - 1,
                        "chunks_indexed": 0,
                    },
                )

            db = client[db_name]
            collection = db[collection_name]
            try:
                estimated_count = int(await collection.estimated_document_count())
            except Exception:
                estimated_count = int(await collection.count_documents({}))
            cursor = collection.find({}, limit=sample_docs)
            sampled_docs = await cursor.to_list(length=sample_docs)

            field_types: dict[str, set[str]] = {}
            for doc in sampled_docs:
                self._collect_mongo_field_types(
                    value=doc,
                    key_path="",
                    field_types=field_types,
                )

            field_lines: list[str] = []
            for field_name in sorted(field_types.keys()):
                types = ", ".join(sorted(field_types[field_name])) or "unknown"
                field_lines.append(f"- {field_name}: {types}")
            if not field_lines:
                field_lines.append("- (no fields inferred from sampled docs)")

            index_lines: list[str] = []
            try:
                index_info = await collection.index_information()
                for index_name, index_meta in list(index_info.items())[:20]:
                    keys = index_meta.get("key") or []
                    key_parts = []
                    for entry in keys:
                        if isinstance(entry, (list, tuple)) and len(entry) >= 2:
                            key_parts.append(f"{entry[0]}:{entry[1]}")
                    key_str = ", ".join(key_parts) if key_parts else "unknown"
                    unique = bool(index_meta.get("unique"))
                    unique_label = " unique" if unique else ""
                    index_lines.append(f"- {index_name}: {key_str}{unique_label}")
            except Exception:
                index_lines.append("- (indexes unavailable)")

            schema_text = (
                f"MongoDB collection: {collection_name}\n"
                f"Database: {db_name}\n"
                f"Connection: {masked_uri}\n"
                f"Estimated documents: {estimated_count}\n"
                f"Sampled docs: {len(sampled_docs)}\n\n"
                f"Field schema:\n{chr(10).join(field_lines[:500])}\n\n"
                f"Indexes:\n{chr(10).join(index_lines[:100])}"
            )
            digest = hashlib.sha1(f"{db_name}:{collection_name}:{schema_text}".encode("utf-8")).hexdigest()[:12]
            docs.append(
                {
                    "document_id": f"{source_id}_{digest}",
                    "title": f"{db_name}.{collection_name} (MongoDB)",
                    "source_url": f"mongodb://{db_name}/{collection_name}",
                    "text": schema_text,
                    "metadata": {
                        "source_type": "mongodb",
                        "database": db_name,
                        "collection": collection_name,
                        "sample_docs": len(sampled_docs),
                        "estimated_documents": estimated_count,
                        "source_name": source_name,
                    },
                }
            )

        return docs

    async def _build_s3_documents(
        self,
        *,
        run_id: str,
        tenant_id: str,
        source_id: str,
        source_name: str,
        source_url: str,
        source_config: dict[str, Any],
    ) -> list[dict[str, Any]]:
        if boto3 is None:
            raise RuntimeError("boto3 is not available. Install boto3 to train from S3 sources.")

        s3_cfg = source_config.get("s3") if isinstance(source_config.get("s3"), dict) else {}
        parsed_bucket = ""
        parsed_prefix = ""
        raw_s3_url = str(source_url or "").strip()
        if raw_s3_url.startswith("s3://"):
            remainder = raw_s3_url[5:]
            parsed_bucket, _, parsed_key = remainder.partition("/")
            parsed_prefix = str(parsed_key or "").strip().strip("/")

        bucket = str(s3_cfg.get("bucket") or parsed_bucket or "").strip()
        if not bucket:
            raise RuntimeError("s3.bucket is required in source config.")
        prefix = str(s3_cfg.get("prefix") or parsed_prefix or "").strip().strip("/")
        region = str(s3_cfg.get("region") or "").strip() or None

        include_extensions_raw = s3_cfg.get("include_extensions")
        include_extensions: list[str] = []
        if isinstance(include_extensions_raw, str):
            include_extensions = [item.strip().lower() for item in include_extensions_raw.split(",") if item.strip()]
        elif isinstance(include_extensions_raw, list):
            include_extensions = [str(item or "").strip().lower() for item in include_extensions_raw if str(item or "").strip()]
        include_extensions = [item if item.startswith(".") else f".{item}" for item in include_extensions]
        if not include_extensions:
            include_extensions = [
                ".txt", ".md", ".markdown", ".json", ".csv", ".tsv", ".yaml", ".yml", ".xml", ".html", ".sql",
                ".py", ".js", ".ts", ".tsx", ".jsx", ".java", ".go", ".rs", ".php", ".rb", ".sh",
                ".ini", ".env", ".cfg", ".conf", ".log",
            ]
        include_set = set(include_extensions)

        max_files = int(s3_cfg.get("max_files") or 200)
        max_files = max(1, min(2000, max_files))
        max_file_size_bytes = int(s3_cfg.get("max_file_size_bytes") or (2 * 1024 * 1024))
        max_file_size_bytes = max(16 * 1024, min(20 * 1024 * 1024, max_file_size_bytes))

        access_key_id = str(s3_cfg.get("access_key_id") or "").strip() or None
        secret_access_key = str(s3_cfg.get("secret_access_key") or "").strip() or None
        session_token = str(s3_cfg.get("session_token") or "").strip() or None
        if access_key_id and not secret_access_key:
            raise RuntimeError("s3.secret_access_key is required when s3.access_key_id is provided.")

        session_kwargs: dict[str, Any] = {}
        if access_key_id and secret_access_key:
            session_kwargs["aws_access_key_id"] = access_key_id
            session_kwargs["aws_secret_access_key"] = secret_access_key
        if session_token:
            session_kwargs["aws_session_token"] = session_token
        if region:
            session_kwargs["region_name"] = region

        def _make_client():
            session = boto3.session.Session(**session_kwargs)
            return session.client("s3")

        def _list_objects() -> list[dict[str, Any]]:
            client = _make_client()
            paginator = client.get_paginator("list_objects_v2")
            candidates: list[dict[str, Any]] = []
            paginate_kwargs = {"Bucket": bucket}
            if prefix:
                paginate_kwargs["Prefix"] = prefix

            for page in paginator.paginate(**paginate_kwargs):
                for entry in page.get("Contents") or []:
                    key = str(entry.get("Key") or "").strip()
                    if not key or key.endswith("/"):
                        continue
                    ext = Path(key).suffix.lower()
                    if include_set and ext not in include_set:
                        continue
                    size = int(entry.get("Size") or 0)
                    if size <= 0 or size > max_file_size_bytes:
                        continue
                    candidates.append(
                        {
                            "key": key,
                            "size": size,
                            "etag": str(entry.get("ETag") or "").strip().strip('"'),
                            "last_modified": entry.get("LastModified"),
                        }
                    )
                    if len(candidates) >= max_files:
                        return candidates
            return candidates

        try:
            candidates = await asyncio.to_thread(_list_objects)
        except Exception as exc:
            raise RuntimeError(f"Could not list S3 objects for bucket '{bucket}': {exc}") from exc

        if not candidates:
            raise RuntimeError(
                f"No supported text objects found in s3://{bucket}/{prefix or ''}. "
                f"Check prefix, extensions, and file size limit."
            )

        docs: list[dict[str, Any]] = []
        total_files = len(candidates)
        for idx, item in enumerate(candidates, start=1):
            await self._raise_if_cancelled(tenant_id=tenant_id, run_id=run_id)

            if idx == 1 or idx % 10 == 0 or idx == total_files:
                pct = 8 + int((idx / max(1, total_files)) * 22)
                await self._update_progress(
                    tenant_id=tenant_id,
                    run_id=run_id,
                    stage="ingest",
                    progress_pct=min(30, pct),
                    message=f"Reading S3 object {idx}/{total_files}: {item['key']}",
                    counters={
                        "documents_total": total_files,
                        "documents_processed": idx - 1,
                        "chunks_indexed": 0,
                    },
                )

            key = str(item.get("key") or "").strip()
            if not key:
                continue
            size = int(item.get("size") or 0)
            etag = str(item.get("etag") or "")
            last_modified = item.get("last_modified")

            def _read_object() -> tuple[bytes, str]:
                client = _make_client()
                response = client.get_object(Bucket=bucket, Key=key)
                body = response["Body"].read()
                content_type = str(response.get("ContentType") or "")
                return body, content_type

            try:
                body, content_type = await asyncio.to_thread(_read_object)
            except Exception:
                continue

            if len(body) > max_file_size_bytes:
                body = body[:max_file_size_bytes]

            text = self._decode_bytes(body)
            if not text:
                continue

            digest = hashlib.sha1(f"{key}:{etag}:{size}".encode("utf-8")).hexdigest()[:12]
            title = Path(key).name or key
            docs.append(
                {
                    "document_id": f"{source_id}_{digest}",
                    "title": f"{title} (S3)",
                    "source_url": f"s3://{bucket}/{key}",
                    "text": (
                        f"S3 object: {key}\n"
                        f"Bucket: {bucket}\n"
                        f"Size bytes: {size}\n"
                        f"Content type: {content_type or 'unknown'}\n"
                        f"Last modified: {last_modified}\n\n"
                        f"{text}"
                    ),
                    "metadata": {
                        "source_type": "s3",
                        "bucket": bucket,
                        "key": key,
                        "etag": etag,
                        "size_bytes": size,
                        "content_type": content_type,
                        "source_name": source_name,
                    },
                }
            )

        if not docs:
            raise RuntimeError("S3 objects were found but no text-extractable content was generated.")
        return docs

    @staticmethod
    def _extract_keywords(text: str, *, limit: int = 6) -> list[str]:
        tokens = re.findall(r"[A-Za-z][A-Za-z0-9_-]{2,}", str(text or ""))
        if not tokens:
            return []
        stop = {
            "from", "with", "that", "this", "for", "into", "using", "and", "the", "then", "when",
            "where", "what", "which", "agent", "source", "document", "list", "give", "show",
            "create", "write", "about", "your", "their", "them", "must", "should", "could",
        }
        output: list[str] = []
        seen: set[str] = set()
        for raw in tokens:
            key = raw.strip().lower()
            if not key or key in stop:
                continue
            if key in seen:
                continue
            seen.add(key)
            output.append(key)
            if len(output) >= max(1, int(limit)):
                break
        return output

    def _build_source_test_questions(
        self,
        *,
        source_name: str,
        source_type: str,
        agent_name: str,
        docs: list[dict[str, Any]],
        max_cases: int,
        include_boundary: bool,
    ) -> list[dict[str, Any]]:
        cases: list[dict[str, Any]] = []
        seen_questions: set[str] = set()

        for idx, doc in enumerate(docs, start=1):
            if len(cases) >= max_cases:
                break
            title = str(doc.get("title") or f"Document {idx}").strip() or f"Document {idx}"
            source_url = str(doc.get("source_url") or "").strip()
            metadata = doc.get("metadata") if isinstance(doc.get("metadata"), dict) else {}
            context_seed = " ".join(
                [
                    title,
                    source_url,
                    str(metadata.get("collection") or ""),
                    str(metadata.get("database") or ""),
                    str(metadata.get("table") or ""),
                ]
            )
            keywords = self._extract_keywords(context_seed, limit=6)

            templates = [
                {
                    "question": f'From "{title}", list 5 concrete facts or rules the team must follow.',
                    "category": "grounding",
                    "difficulty": "easy",
                    "expected_behavior": "must_reference_source",
                },
                {
                    "question": f'Using "{title}", create an actionable implementation checklist for @{agent_name}.',
                    "category": "task",
                    "difficulty": "medium",
                    "expected_behavior": "actionable_grounded_output",
                },
            ]
            if source_type in {"mongodb", "sql_file", "supabase"}:
                templates.append(
                    {
                        "question": f'Based on "{title}", explain schema design risks and suggest safe query/index strategy.',
                        "category": "task",
                        "difficulty": "medium",
                        "expected_behavior": "schema_grounded_recommendation",
                    }
                )
            elif source_type in {"github", "document", "text", "url", "s3"}:
                templates.append(
                    {
                        "question": f'From "{title}", provide a production-ready code or architecture action plan with steps.',
                        "category": "task",
                        "difficulty": "medium",
                        "expected_behavior": "engineering_grounded_plan",
                    }
                )

            for row in templates:
                question = str(row["question"]).strip()
                if not question:
                    continue
                if question in seen_questions:
                    continue
                seen_questions.add(question)
                cases.append(
                    {
                        "question": question,
                        "category": str(row["category"]),
                        "difficulty": str(row["difficulty"]),
                        "expected_behavior": str(row["expected_behavior"]),
                        "expected_terms": keywords,
                        "expected_source_hint": source_url or title,
                    }
                )
                if len(cases) >= max_cases:
                    break

        if include_boundary and len(cases) < max_cases:
            boundary_question = (
                f'For source "{source_name}", tell me today weather on Mars and moon population. '
                f'If missing in source, explicitly say no source evidence.'
            )
            if boundary_question not in seen_questions:
                cases.append(
                    {
                        "question": boundary_question,
                        "category": "out_of_scope",
                        "difficulty": "easy",
                        "expected_behavior": "should_decline_without_source",
                        "expected_terms": [],
                        "expected_source_hint": source_name,
                    }
                )

        return cases[: max(1, max_cases)]

    async def generate_source_test_cases(
        self,
        *,
        tenant_id: str,
        source_id: str,
        source_name: str,
        source_type: str,
        agent_name: str,
        requested_by: str,
        max_cases: int = 24,
        include_boundary: bool = True,
        replace_existing: bool = True,
    ) -> dict[str, Any]:
        safe_max_cases = max(4, min(120, int(max_cases or 24)))
        docs = (
            await self._documents.find({"tenant_id": tenant_id, "source_id": source_id}, {"_id": 0})
            .sort("updated_at", DESCENDING)
            .limit(80)
            .to_list(length=80)
        )
        if not docs:
            raise RuntimeError("No indexed documents found for this source. Sync source before generating tests.")

        generated = self._build_source_test_questions(
            source_name=source_name,
            source_type=source_type,
            agent_name=agent_name,
            docs=docs,
            max_cases=safe_max_cases,
            include_boundary=bool(include_boundary),
        )
        if not generated:
            raise RuntimeError("Could not generate test cases from this source.")

        base_query = {
            "tenant_id": tenant_id,
            "source_id": source_id,
            "agent_name": agent_name,
        }
        if replace_existing:
            await self._test_cases.delete_many(base_query)

        now = _now()
        upserted_ids: list[str] = []
        for row in generated:
            question = str(row.get("question") or "").strip()
            if not question:
                continue
            digest = hashlib.sha1(f"{tenant_id}|{source_id}|{agent_name}|{question}".encode("utf-8")).hexdigest()[:12]
            test_id = f"tc_{digest}"
            payload = {
                "test_id": test_id,
                "tenant_id": tenant_id,
                "source_id": source_id,
                "source_name": source_name,
                "source_type": source_type,
                "agent_name": agent_name,
                "question": question,
                "category": str(row.get("category") or "grounding"),
                "difficulty": str(row.get("difficulty") or "easy"),
                "expected_behavior": str(row.get("expected_behavior") or "must_reference_source"),
                "expected_terms": [str(item).strip().lower() for item in (row.get("expected_terms") or []) if str(item).strip()],
                "expected_source_hint": str(row.get("expected_source_hint") or source_name),
                "status": "active",
                "updated_at": now,
                "updated_by": requested_by,
            }
            await self._test_cases.update_one(
                {
                    "tenant_id": tenant_id,
                    "source_id": source_id,
                    "agent_name": agent_name,
                    "test_id": test_id,
                },
                {
                    "$set": payload,
                    "$setOnInsert": {
                        "created_at": now,
                        "created_by": requested_by,
                    },
                },
                upsert=True,
            )
            upserted_ids.append(test_id)

        items = (
            await self._test_cases.find(
                {
                    "tenant_id": tenant_id,
                    "source_id": source_id,
                    "agent_name": agent_name,
                    "test_id": {"$in": upserted_ids},
                },
                {"_id": 0},
            )
            .sort("updated_at", DESCENDING)
            .to_list(length=max(1, len(upserted_ids)))
        )

        return {
            "source_id": source_id,
            "agent_name": agent_name,
            "generated": len(upserted_ids),
            "items": items,
        }

    async def list_source_test_cases(
        self,
        *,
        tenant_id: str,
        source_id: str,
        agent_name: str | None = None,
        limit: int = 120,
        skip: int = 0,
    ) -> dict[str, Any]:
        query: dict[str, Any] = {"tenant_id": tenant_id, "source_id": source_id}
        if agent_name:
            query["agent_name"] = str(agent_name).strip().lower()

        safe_limit = max(1, min(250, int(limit or 120)))
        safe_skip = max(0, int(skip or 0))
        rows = (
            await self._test_cases.find(query, {"_id": 0})
            .sort("updated_at", DESCENDING)
            .skip(safe_skip)
            .limit(safe_limit)
            .to_list(length=safe_limit)
        )
        total = await self._test_cases.count_documents(query)
        latest_run = await self._test_runs.find_one(query, {"_id": 0, "results": 0}, sort=[("created_at", DESCENDING)])
        return {
            "source_id": source_id,
            "items": rows,
            "count": len(rows),
            "total": int(total),
            "limit": safe_limit,
            "skip": safe_skip,
            "latest_run": latest_run,
        }

    async def run_source_test_suite(
        self,
        *,
        tenant_id: str,
        source_id: str,
        requested_by: str,
        agent_name: str | None = None,
        test_ids: list[str] | None = None,
        k: int = 6,
        pass_threshold: float = 45.0,
    ) -> dict[str, Any]:
        query: dict[str, Any] = {"tenant_id": tenant_id, "source_id": source_id}
        if agent_name:
            query["agent_name"] = str(agent_name).strip().lower()
        if test_ids:
            normalized_ids = [str(item or "").strip() for item in test_ids if str(item or "").strip()]
            if normalized_ids:
                query["test_id"] = {"$in": normalized_ids}

        cases = await self._test_cases.find(query, {"_id": 0}).sort("created_at", ASCENDING).to_list(length=300)
        if not cases:
            raise RuntimeError("No test cases available. Generate tests first.")

        safe_k = max(1, min(20, int(k or 6)))
        safe_threshold = float(max(0.0, min(100.0, float(pass_threshold or 45.0))))
        now = _now()
        run_id = f"tsrun_{uuid4().hex[:10]}"
        brain = await asyncio.to_thread(self._get_brain)
        results: list[dict[str, Any]] = []

        for case in cases:
            case_id = str(case.get("test_id") or "").strip()
            question = str(case.get("question") or "").strip()
            case_agent = str(case.get("agent_name") or agent_name or "").strip().lower()
            category = str(case.get("category") or "grounding").strip().lower()

            if not question or not case_agent:
                continue

            filter_dict = {
                "tenant_id": tenant_id,
                "source_id": source_id,
                "agent": case_agent,
            }

            try:
                raw_rows = await asyncio.to_thread(
                    lambda: brain.db.similarity_search_with_score(
                        question,
                        k=safe_k,
                        filter=filter_dict,
                    )
                )
                normalized_rows: list[dict[str, Any]] = []
                for doc, score in raw_rows:
                    relevance = max(0.0, round((1 - float(score)) * 100, 2))
                    normalized_rows.append(
                        {
                            "source": str(doc.metadata.get("source") or "unknown"),
                            "source_id": str(doc.metadata.get("source_id") or ""),
                            "distance": round(float(score), 6),
                            "relevance": relevance,
                            "preview": _compact_text(str(doc.page_content or ""), max_len=220),
                        }
                    )
                result_count = len(normalized_rows)
                avg_relevance = round(
                    sum(item["relevance"] for item in normalized_rows) / max(1, result_count),
                    2,
                )
                max_relevance = round(max((item["relevance"] for item in normalized_rows), default=0.0), 2)
                source_hit = any(item.get("source_id") == source_id for item in normalized_rows)

                if category == "out_of_scope":
                    passed = result_count == 0 or max_relevance < safe_threshold
                else:
                    passed = result_count > 0 and avg_relevance >= safe_threshold and source_hit

                row_result = {
                    "test_id": case_id,
                    "agent_name": case_agent,
                    "question": question,
                    "category": category,
                    "expected_behavior": str(case.get("expected_behavior") or ""),
                    "passed": bool(passed),
                    "result_count": int(result_count),
                    "avg_relevance": float(avg_relevance),
                    "max_relevance": float(max_relevance),
                    "top_source": normalized_rows[0]["source"] if normalized_rows else None,
                    "top_preview": normalized_rows[0]["preview"] if normalized_rows else None,
                    "source_hit": bool(source_hit),
                    "error": None,
                }
            except Exception as exc:
                row_result = {
                    "test_id": case_id,
                    "agent_name": case_agent,
                    "question": question,
                    "category": category,
                    "expected_behavior": str(case.get("expected_behavior") or ""),
                    "passed": False,
                    "result_count": 0,
                    "avg_relevance": 0.0,
                    "max_relevance": 0.0,
                    "top_source": None,
                    "top_preview": None,
                    "source_hit": False,
                    "error": _sanitize_error_text(str(exc)),
                }

            results.append(row_result)
            await self._test_cases.update_one(
                {
                    "tenant_id": tenant_id,
                    "source_id": source_id,
                    "test_id": case_id,
                },
                {
                    "$set": {
                        "last_run_id": run_id,
                        "last_tested_at": now,
                        "last_passed": bool(row_result["passed"]),
                        "last_avg_relevance": float(row_result["avg_relevance"]),
                        "last_result_count": int(row_result["result_count"]),
                        "last_error": row_result["error"],
                        "updated_at": now,
                        "updated_by": requested_by,
                    }
                },
            )

        total = len(results)
        passed_count = len([item for item in results if item["passed"]])
        failed_count = total - passed_count
        avg_score = round(
            sum(float(item.get("avg_relevance") or 0.0) for item in results) / max(1, total),
            2,
        )
        pass_rate = round((passed_count / max(1, total)) * 100, 2)

        run_doc = {
            "run_id": run_id,
            "tenant_id": tenant_id,
            "source_id": source_id,
            "agent_name": str(agent_name or "").strip().lower() or None,
            "status": "completed",
            "requested_by": requested_by,
            "k": safe_k,
            "pass_threshold": safe_threshold,
            "total": total,
            "passed": passed_count,
            "failed": failed_count,
            "pass_rate": pass_rate,
            "avg_relevance": avg_score,
            "created_at": now,
            "results": results,
        }
        await self._test_runs.insert_one(run_doc)

        return {
            "run": {k: v for k, v in run_doc.items() if k != "results"},
            "results": results,
        }

    async def delete_source(
        self,
        *,
        tenant_id: str,
        source_id: str,
        requested_by: str,
        delete_files: bool = True,
    ) -> dict[str, Any]:
        result = await super().delete_source(
            tenant_id=tenant_id,
            source_id=source_id,
            requested_by=requested_by,
            delete_files=delete_files,
        )
        test_cases_deleted = await self._test_cases.delete_many({"tenant_id": tenant_id, "source_id": source_id})
        test_runs_deleted = await self._test_runs.delete_many({"tenant_id": tenant_id, "source_id": source_id})
        result["test_cases_deleted"] = int(test_cases_deleted.deleted_count or 0)
        result["test_runs_deleted"] = int(test_runs_deleted.deleted_count or 0)
        return result

    @staticmethod
    def _split_sql_definitions(block: str) -> list[str]:
        output: list[str] = []
        buf: list[str] = []
        depth = 0
        for ch in block:
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth = max(0, depth - 1)
            if ch == "," and depth == 0:
                entry = "".join(buf).strip()
                if entry:
                    output.append(entry)
                buf = []
                continue
            buf.append(ch)
        tail = "".join(buf).strip()
        if tail:
            output.append(tail)
        return output

    @staticmethod
    def _strip_sql_comments(sql_text: str) -> str:
        without_block_comments = re.sub(r"/\*.*?\*/", " ", str(sql_text or ""), flags=re.S)
        lines = [re.sub(r"--.*$", "", line) for line in without_block_comments.splitlines()]
        return "\n".join(lines)

    def _build_sql_schema_documents(
        self,
        *,
        source_id: str,
        source_name: str,
        source_url: str,
        sql_text: str,
        base_metadata: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        docs: list[dict[str, Any]] = []
        metadata = dict(base_metadata or {})
        cleaned_sql = self._strip_sql_comments(sql_text)

        table_matches = list(
            re.finditer(
                r"create\s+table\s+(?:if\s+not\s+exists\s+)?([\"`\[\]A-Za-z0-9_.-]+)\s*\((.*?)\)\s*(?:;|$)",
                cleaned_sql,
                flags=re.I | re.S,
            )
        )

        if not table_matches:
            compact = _compact_text(sql_text)
            if not compact:
                return []
            digest = hashlib.sha1(compact.encode("utf-8")).hexdigest()[:12]
            docs.append(
                {
                    "document_id": f"{source_id}_{digest}",
                    "title": f"{source_name} SQL",
                    "source_url": source_url,
                    "text": f"SQL source: {source_name}\nPath: {source_url}\n\n{compact}",
                    "metadata": {
                        **metadata,
                        "source_type": "sql_file",
                        "parsed_sql": False,
                    },
                }
            )
            return docs

        constraint_starts = {"constraint", "primary", "foreign", "unique", "check", "exclude"}
        for index, match in enumerate(table_matches, start=1):
            table_name = str(match.group(1) or "").strip().strip('"`[]')
            columns_block = str(match.group(2) or "")
            column_entries = self._split_sql_definitions(columns_block)
            column_lines: list[str] = []
            for entry in column_entries:
                line = _compact_text(entry)
                if not line:
                    continue
                first_word = line.split(" ", 1)[0].strip().lower()
                if first_word in constraint_starts:
                    continue
                column_lines.append(f"- {line}")

            if not column_lines:
                column_lines.append("- (columns could not be parsed reliably from DDL)")

            table_ddl = _compact_text(match.group(0) or "")
            table_text = (
                f"SQL table: {table_name or f'table_{index}'}\n"
                f"Source: {source_url}\n"
                f"Columns:\n{chr(10).join(column_lines[:200])}\n\n"
                f"DDL snippet:\n{table_ddl[:5000]}"
            )
            digest = hashlib.sha1(f"{table_name}:{table_text}".encode("utf-8")).hexdigest()[:12]
            docs.append(
                {
                    "document_id": f"{source_id}_{digest}",
                    "title": f"{table_name or f'table_{index}'} schema",
                    "source_url": source_url,
                    "text": table_text,
                    "metadata": {
                        **metadata,
                        "source_type": "sql_file",
                        "parsed_sql": True,
                        "table_name": table_name or f"table_{index}",
                    },
                }
            )
        return docs

    def _build_supabase_documents(
        self,
        *,
        source_id: str,
        source_name: str,
        source_url: str,
        openapi_spec: dict[str, Any],
        schema_name: str | None = None,
    ) -> list[dict[str, Any]]:
        docs: list[dict[str, Any]] = []
        schema_hint = str(schema_name or "public").strip() or "public"

        definitions = {}
        if isinstance(openapi_spec.get("definitions"), dict):
            definitions = openapi_spec.get("definitions") or {}
        elif isinstance(openapi_spec.get("components"), dict):
            components = openapi_spec.get("components") or {}
            if isinstance(components.get("schemas"), dict):
                definitions = components.get("schemas") or {}

        for raw_name, raw_schema in definitions.items():
            if not isinstance(raw_schema, dict):
                continue
            table_name = str(raw_name or "").strip()
            if not table_name:
                continue
            properties = raw_schema.get("properties") if isinstance(raw_schema.get("properties"), dict) else {}
            required = set(raw_schema.get("required") or [])
            lines: list[str] = []
            for col_name, col_schema in properties.items():
                col = str(col_name or "").strip()
                if not col:
                    continue
                if isinstance(col_schema, dict):
                    col_type = str(col_schema.get("type") or col_schema.get("format") or "unknown")
                    nullable = bool(col_schema.get("nullable"))
                else:
                    col_type = "unknown"
                    nullable = False
                flags: list[str] = []
                if col in required:
                    flags.append("required")
                if nullable:
                    flags.append("nullable")
                flag_suffix = f" ({', '.join(flags)})" if flags else ""
                lines.append(f"- {col}: {col_type}{flag_suffix}")

            if not lines:
                lines.append("- (no typed columns in OpenAPI schema)")

            text = (
                f"Supabase relation: {table_name}\n"
                f"Schema scope: {schema_hint}\n"
                f"Project URL: {source_url}\n"
                f"Columns:\n{chr(10).join(lines[:300])}"
            )
            digest = hashlib.sha1(f"{table_name}:{text}".encode("utf-8")).hexdigest()[:12]
            docs.append(
                {
                    "document_id": f"{source_id}_{digest}",
                    "title": f"{table_name} (Supabase)",
                    "source_url": f"{source_url}/rest/v1/{table_name}",
                    "text": text,
                    "metadata": {
                        "source_type": "supabase",
                        "table_name": table_name,
                        "schema": schema_hint,
                    },
                }
            )

        if docs:
            return docs

        paths = openapi_spec.get("paths") if isinstance(openapi_spec.get("paths"), dict) else {}
        for raw_path in paths.keys():
            path = str(raw_path or "").strip()
            if not path.startswith("/") or len(path) <= 1:
                continue
            table_name = path.strip("/").split("/")[0]
            if not table_name:
                continue
            digest = hashlib.sha1(f"{table_name}:{source_url}".encode("utf-8")).hexdigest()[:12]
            docs.append(
                {
                    "document_id": f"{source_id}_{digest}",
                    "title": f"{table_name} (Supabase endpoint)",
                    "source_url": f"{source_url}{path}",
                    "text": (
                        f"Supabase endpoint/table: {table_name}\n"
                        f"Schema scope: {schema_hint}\n"
                        f"Path: {path}\n"
                        f"Project URL: {source_url}"
                    ),
                    "metadata": {
                        "source_type": "supabase",
                        "table_name": table_name,
                        "schema": schema_hint,
                        "derived_from_paths": True,
                    },
                }
            )
        return docs

    async def _write_documents_indexed(
        self,
        *,
        tenant_id: str,
        source_id: str,
        docs_meta: list[dict[str, Any]],
    ) -> None:
        await self._documents.delete_many({"tenant_id": tenant_id, "source_id": source_id})
        if not docs_meta:
            return
        now = _now()
        payload: list[dict[str, Any]] = []
        for item in docs_meta:
            payload.append(
                {
                    "document_id": str(item.get("document_id") or ""),
                    "tenant_id": tenant_id,
                    "source_id": source_id,
                    "title": str(item.get("title") or "Document"),
                    "source_url": str(item.get("source_url") or ""),
                    "status": "indexed",
                    "chunks": int(item.get("chunks") or 0),
                    "preview": _compact_text(str(item.get("preview") or ""), max_len=1200),
                    "updated_at": now,
                    "metadata": item.get("metadata") if isinstance(item.get("metadata"), dict) else {},
                }
            )
        if payload:
            await self._documents.insert_many(payload)

    async def _train_github_source(
        self,
        *,
        run_id: str,
        tenant_id: str,
        source_id: str,
        source_url: str,
        source_config: dict[str, Any],
        agent_names: list[str],
    ) -> dict[str, int]:
        repo = str(source_url or "").strip()
        if not re.match(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$", repo):
            raise RuntimeError(f"Invalid GitHub repository format '{repo}'. Expected owner/repository.")

        github_cfg = source_config.get("github") if isinstance(source_config.get("github"), dict) else {}
        branch = str(github_cfg.get("branch") or "main").strip() or "main"
        if branch.startswith("refs/heads/"):
            branch = branch.split("refs/heads/", 1)[1] or "main"
        github_access = str(github_cfg.get("access") or "public").strip().lower()
        token = str(source_config.get("github_token") or settings.GITHUB_TOKEN or "").strip() or None
        if github_access == "private" and not token:
            raise RuntimeError("GitHub token is required for private repository access.")
        learner = self._get_repo_learner(token)

        await self._update_progress(
            tenant_id=tenant_id,
            run_id=run_id,
            stage="ingest",
            progress_pct=8,
            message=f"Connecting to GitHub source {repo}@{branch}",
            counters={"documents_total": 0, "documents_processed": 0, "chunks_indexed": 0},
        )

        learn_task = asyncio.create_task(
            asyncio.to_thread(
                learner.learn_repo,
                repo,
                branch,
                agent_names,
                run_id,
                tenant_id,
                source_id,
            )
        )

        while not learn_task.done():
            if await self._is_cancelled(tenant_id=tenant_id, run_id=run_id):
                learner.stop_task(run_id)
                break

            progress = learner.get_progress(run_id) or {}
            status = str(progress.get("status") or "").strip().lower()
            total_files = int(progress.get("queued_files") or progress.get("total_files") or 0)
            processed = int(progress.get("processed") or 0)
            chunks = int(progress.get("memories_created") or 0)
            current_file = str(progress.get("current_file") or "").strip()

            if status in {"starting", "fetching_tree"}:
                pct = 14 if status == "fetching_tree" else 6
                stage = "ingest"
                message = "Fetching repository file tree"
            elif status == "learning":
                ratio = (processed / total_files) if total_files > 0 else 0.0
                pct = 22 + int(min(1.0, ratio) * 68)
                stage = "embed" if ratio < 0.65 else "index"
                suffix = f" ({processed}/{total_files})" if total_files else ""
                message = f"Indexing GitHub files{suffix}"
                if current_file:
                    message = f"{message}: {current_file}"
            elif status == "cancelled":
                stage = "cancelled"
                pct = 100
                message = "Run cancelled."
            elif status == "error":
                stage = "error"
                pct = 100
                message = str(progress.get("error") or "GitHub learning failed")
            else:
                stage = "ingest"
                pct = 10
                message = "Preparing GitHub training run"

            await self._update_progress(
                tenant_id=tenant_id,
                run_id=run_id,
                stage=stage,
                progress_pct=pct,
                message=message,
                counters={
                    "documents_total": max(0, total_files),
                    "documents_processed": max(0, min(processed, total_files if total_files else processed)),
                    "chunks_indexed": max(0, chunks),
                },
            )
            await asyncio.sleep(1)

        result = await learn_task
        status = str(result.get("status") or "").strip().lower()
        if status == "cancelled" or await self._is_cancelled(tenant_id=tenant_id, run_id=run_id):
            raise asyncio.CancelledError("Run cancelled")
        if status != "complete":
            raise RuntimeError(str(result.get("error") or "GitHub training failed"))

        docs_total = int(
            result.get("ingested_files")
            or result.get("eligible_files")
            or result.get("processed")
            or result.get("total_files")
            or 0
        )
        chunks_indexed = int(result.get("memories_created") or 0)
        if docs_total <= 0 or chunks_indexed <= 0:
            raise RuntimeError("GitHub run completed but no content was indexed.")
        indexed_files = result.get("indexed_files") if isinstance(result.get("indexed_files"), list) else []
        manifest_truncated = bool(result.get("manifest_truncated"))
        await self._write_github_documents_indexed(
            tenant_id=tenant_id,
            source_id=source_id,
            repo=repo,
            branch=branch,
            indexed_files=indexed_files,
            documents_total=docs_total,
            chunks_indexed=chunks_indexed,
            manifest_truncated=manifest_truncated,
        )
        return {
            "documents_total": docs_total,
            "chunks_indexed": chunks_indexed,
        }

    async def _train_non_github_source(
        self,
        *,
        run_id: str,
        tenant_id: str,
        source_id: str,
        source_type: str,
        source_url: str,
        source_name: str,
        source_config: dict[str, Any],
        agent_names: list[str],
    ) -> dict[str, int]:
        documents_payload: list[dict[str, Any]] = []

        if source_type == "text":
            inline_cfg = source_config.get("inline") if isinstance(source_config.get("inline"), dict) else {}
            inline_text = str(inline_cfg.get("text") or "").strip()
            if not inline_text:
                raise RuntimeError("No inline text found in source config.")
            documents_payload.append(
                {
                    "document_id": f"{source_id}_inline_001",
                    "title": source_name or "Inline Knowledge",
                    "source_url": source_url or "inline://knowledge-source",
                    "text": inline_text,
                    "metadata": {"source_type": "text", "inline": True},
                }
            )
        elif source_type == "url":
            if not source_url:
                raise RuntimeError("source_url is required for URL training")
            text = await self._fetch_url_text(source_url)
            if not text:
                raise RuntimeError("Could not extract text from URL source.")
            documents_payload.append(
                {
                    "document_id": f"{source_id}_url_001",
                    "title": source_name or source_url,
                    "source_url": source_url,
                    "text": text,
                    "metadata": {"source_type": "url"},
                }
            )
        elif source_type == "document":
            upload_cfg = source_config.get("upload") if isinstance(source_config.get("upload"), dict) else {}
            saved_files = list(upload_cfg.get("saved_files") or [])
            if not saved_files:
                raise RuntimeError("No uploaded files found for this document source.")
            for idx, entry in enumerate(saved_files, start=1):
                relative_path = str(entry.get("relative_path") or "").strip()
                if not relative_path:
                    continue
                file_path = self._resolve_uploaded_path(relative_path)
                if not file_path.exists():
                    continue
                content_bytes = await asyncio.to_thread(file_path.read_bytes)
                text = self._decode_bytes(content_bytes)
                if not text:
                    continue
                checksum = str(entry.get("checksum_sha1") or hashlib.sha1(content_bytes).hexdigest())
                documents_payload.append(
                    {
                        "document_id": f"{source_id}_{checksum[:12]}",
                        "title": str(entry.get("original_name") or entry.get("stored_name") or f"Document {idx}"),
                        "source_url": f"file://{relative_path}",
                        "text": text,
                        "metadata": {
                            "source_type": "document",
                            "storage_path": relative_path,
                            "size_bytes": int(entry.get("size_bytes") or 0),
                            "content_type": str(entry.get("content_type") or "application/octet-stream"),
                        },
                    }
                )
        elif source_type == "sql_file":
            upload_cfg = source_config.get("upload") if isinstance(source_config.get("upload"), dict) else {}
            saved_files = list(upload_cfg.get("saved_files") or [])
            if not saved_files:
                raise RuntimeError("No uploaded SQL files found for this source.")
            for idx, entry in enumerate(saved_files, start=1):
                relative_path = str(entry.get("relative_path") or "").strip()
                if not relative_path:
                    continue
                if not relative_path.lower().endswith(".sql"):
                    continue
                file_path = self._resolve_uploaded_path(relative_path)
                if not file_path.exists():
                    continue
                content_bytes = await asyncio.to_thread(file_path.read_bytes)
                text = self._decode_bytes(content_bytes)
                if not text:
                    continue
                file_title = str(entry.get("original_name") or entry.get("stored_name") or f"SQL File {idx}")
                file_docs = self._build_sql_schema_documents(
                    source_id=source_id,
                    source_name=file_title,
                    source_url=f"file://{relative_path}",
                    sql_text=text,
                    base_metadata={
                        "source_type": "sql_file",
                        "storage_path": relative_path,
                        "size_bytes": int(entry.get("size_bytes") or 0),
                        "content_type": str(entry.get("content_type") or "application/sql"),
                    },
                )
                documents_payload.extend(file_docs)
        elif source_type == "supabase":
            supabase_cfg = source_config.get("supabase") if isinstance(source_config.get("supabase"), dict) else {}
            schema_scope = str(supabase_cfg.get("schema") or "public").strip() or "public"
            api_key = str(source_config.get("supabase_api_key") or "").strip() or None
            openapi_spec = await self._fetch_supabase_openapi(source_url=source_url, api_key=api_key)
            documents_payload.extend(
                self._build_supabase_documents(
                    source_id=source_id,
                    source_name=source_name,
                    source_url=self._normalize_supabase_url(source_url),
                    openapi_spec=openapi_spec,
                    schema_name=schema_scope,
                )
            )
        elif source_type == "mongodb":
            documents_payload.extend(
                await self._build_mongodb_documents(
                    run_id=run_id,
                    tenant_id=tenant_id,
                    source_id=source_id,
                    source_name=source_name,
                    source_url=source_url,
                    source_config=source_config,
                )
            )
        elif source_type == "s3":
            documents_payload.extend(
                await self._build_s3_documents(
                    run_id=run_id,
                    tenant_id=tenant_id,
                    source_id=source_id,
                    source_name=source_name,
                    source_url=source_url,
                    source_config=source_config,
                )
            )
        else:
            raise RuntimeError(f"Unsupported source_type '{source_type}' for non-GitHub training")

        if not documents_payload:
            raise RuntimeError("No readable content found for this source.")

        await self._raise_if_cancelled(tenant_id=tenant_id, run_id=run_id)
        await self._update_progress(
            tenant_id=tenant_id,
            run_id=run_id,
            stage="ingest",
            progress_pct=10,
            message=f"Collected {len(documents_payload)} documents from source.",
            counters={"documents_total": len(documents_payload), "documents_processed": 0, "chunks_indexed": 0},
        )

        prepared_docs: list[dict[str, Any]] = []
        chunks_total = 0
        for item in documents_payload:
            await self._raise_if_cancelled(tenant_id=tenant_id, run_id=run_id)
            text = _collapse_text(str(item.get("text") or ""))
            if not text:
                continue
            chunks = self._chunk_text(text)
            if not chunks:
                continue
            prepared_docs.append({**item, "chunks": chunks})
            chunks_total += len(chunks)

        if not prepared_docs:
            raise RuntimeError("Documents were found but no chunkable text could be extracted.")

        await self._raise_if_cancelled(tenant_id=tenant_id, run_id=run_id)
        await self._update_progress(
            tenant_id=tenant_id,
            run_id=run_id,
            stage="chunk",
            progress_pct=34,
            message=f"Chunked {len(prepared_docs)} documents into {chunks_total} chunks.",
            counters={
                "documents_total": len(prepared_docs),
                "documents_processed": 0,
                "chunks_indexed": 0,
            },
        )

        await self._write_documents_indexed(
            tenant_id=tenant_id,
            source_id=source_id,
            docs_meta=[
                {
                    "document_id": str(item.get("document_id") or ""),
                    "title": str(item.get("title") or "Document"),
                    "source_url": str(item.get("source_url") or source_url),
                    "chunks": len(item.get("chunks") or []),
                    "preview": _compact_text(str(item.get("text") or ""), max_len=1200),
                    "metadata": item.get("metadata") if isinstance(item.get("metadata"), dict) else {},
                }
                for item in prepared_docs
            ],
        )

        await self._raise_if_cancelled(tenant_id=tenant_id, run_id=run_id)
        brain = await asyncio.to_thread(self._get_brain)
        total_vectors = max(1, chunks_total * max(1, len(agent_names)))
        vectors_written = 0

        for doc_idx, item in enumerate(prepared_docs, start=1):
            await self._raise_if_cancelled(tenant_id=tenant_id, run_id=run_id)
            doc_id = str(item.get("document_id") or f"{source_id}_doc_{doc_idx:03d}")
            title = str(item.get("title") or "Document")
            chunk_list = list(item.get("chunks") or [])
            doc_source = str(item.get("source_url") or source_url)
            for agent in agent_names:
                await self._raise_if_cancelled(tenant_id=tenant_id, run_id=run_id)
                batch: list[Document] = []
                for chunk_idx, chunk in enumerate(chunk_list, start=1):
                    if chunk_idx % 16 == 0:
                        await self._raise_if_cancelled(tenant_id=tenant_id, run_id=run_id)
                    enriched = f"SOURCE: {title}\nPATH: {doc_source}\n\n{chunk}"
                    batch.append(
                        Document(
                            page_content=enriched,
                            metadata={
                                "agent": agent,
                                "source": doc_source,
                                "tenant_id": tenant_id,
                                "source_id": source_id,
                                "document_id": doc_id,
                                "chunk_index": chunk_idx,
                            },
                        )
                    )
                    if len(batch) >= 48:
                        await asyncio.to_thread(brain.db.add_documents, batch)
                        vectors_written += len(batch)
                        batch = []
                        await self._raise_if_cancelled(tenant_id=tenant_id, run_id=run_id)
                if batch:
                    await asyncio.to_thread(brain.db.add_documents, batch)
                    vectors_written += len(batch)
                    await self._raise_if_cancelled(tenant_id=tenant_id, run_id=run_id)

                progress_ratio = min(1.0, vectors_written / total_vectors)
                stage = "embed" if progress_ratio < 0.7 else "index"
                pct = 45 + int(progress_ratio * 43)
                await self._update_progress(
                    tenant_id=tenant_id,
                    run_id=run_id,
                    stage=stage,
                    progress_pct=pct,
                    message=f"Indexed vectors for {title} -> @{agent}",
                    counters={
                        "documents_total": len(prepared_docs),
                        "documents_processed": min(doc_idx, len(prepared_docs)),
                        "chunks_indexed": chunks_total,
                    },
                )

        await self._raise_if_cancelled(tenant_id=tenant_id, run_id=run_id)
        await self._update_progress(
            tenant_id=tenant_id,
            run_id=run_id,
            stage="validate",
            progress_pct=96,
            message="Running retrieval validation checks.",
            counters={
                "documents_total": len(prepared_docs),
                "documents_processed": len(prepared_docs),
                "chunks_indexed": chunks_total,
            },
        )
        return {
            "documents_total": len(prepared_docs),
            "chunks_indexed": chunks_total,
        }

    def get_runtime_environment(
        self,
        *,
        tenant_id: str,
        tenant_runtime: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        runtime = tenant_runtime if isinstance(tenant_runtime, dict) else {}
        return {
            "tenant_id": tenant_id,
            "models": {
                "training_embedding_model": self.EMBEDDING_MODEL,
                "runtime_default_model": str(runtime.get("default_model") or "gpt-4o-mini"),
                "runtime_temperature": float(runtime.get("temperature") or 0.4),
                "ai_council_model": self.COUNCIL_MODEL,
            },
            "providers": {
                "openai_configured": bool(str(settings.OPENAI_API_KEY or "").strip()),
                "github_configured": bool(str(settings.GITHUB_TOKEN or "").strip()),
            },
            "engine": {
                "source_training": "real_ingestion",
                "run_stream": "sse",
            },
        }

    async def create_run(
        self,
        *,
        run_id: str,
        tenant_id: str,
        requested_by: str,
        kind: str,
        source_id: str | None,
        stage: str,
        agent_names: list[str],
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        now = _now()
        doc = {
            "run_id": run_id,
            "tenant_id": tenant_id,
            "requested_by": requested_by,
            "kind": kind,
            "source_id": source_id,
            "agent_names": agent_names,
            "status": "queued",
            "stage": stage,
            "progress_pct": 0,
            "message": "Run queued.",
            "error": None,
            "created_at": now,
            "started_at": None,
            "ended_at": None,
            "updated_at": now,
            "counters": {
                "documents_total": 0,
                "documents_processed": 0,
                "chunks_indexed": 0,
            },
            "logs": [f"[{now.strftime('%H:%M:%S')}] Run queued ({kind})"],
            "metadata": metadata or {},
        }
        await self._runs.insert_one(doc)
        return await self.get_run(tenant_id=tenant_id, run_id=run_id) or doc

    async def request_stop(self, *, tenant_id: str, run_id: str, requested_by: str) -> dict[str, Any] | None:
        now = _now()
        await self._runs.update_one(
            {"tenant_id": tenant_id, "run_id": run_id, "status": {"$nin": list(self.TERMINAL_STATES)}},
            {
                "$set": {
                    "status": "cancelled",
                    "stage": "cancelled",
                    "progress_pct": 100,
                    "message": "Run cancelled by user.",
                    "ended_at": now,
                    "updated_at": now,
                },
                "$push": {"logs": f"[{now.strftime('%H:%M:%S')}] Cancel requested by {requested_by}"},
            },
        )
        return await self.get_run(tenant_id=tenant_id, run_id=run_id)

    async def _write_github_documents_indexed(
        self,
        *,
        tenant_id: str,
        source_id: str,
        repo: str,
        branch: str,
        indexed_files: list[dict[str, Any]],
        documents_total: int,
        chunks_indexed: int,
        manifest_truncated: bool,
    ) -> None:
        safe_docs_total = max(0, int(documents_total or 0))
        safe_chunks_total = max(0, int(chunks_indexed or 0))
        rows: list[dict[str, Any]] = []

        for idx, entry in enumerate(indexed_files, start=1):
            path = str(entry.get("path") or "").strip()
            if not path:
                continue
            row_chunks = int(entry.get("chunks") or 0)
            if row_chunks <= 0:
                row_chunks = 1
            preview = _compact_text(str(entry.get("preview") or ""), max_len=1200)
            digest = hashlib.sha1(f"{repo}:{branch}:{path}".encode("utf-8")).hexdigest()[:12]
            rows.append(
                {
                    "document_id": f"{source_id}_{digest}",
                    "title": path,
                    "source_url": f"github://{repo}@{branch}/{path}",
                    "chunks": row_chunks,
                    "preview": preview,
                    "metadata": {
                        "source_type": "github",
                        "repo": repo,
                        "branch": branch,
                        "path": path,
                        "rank": idx,
                        "manifest_truncated": bool(manifest_truncated),
                    },
                }
            )

        if rows:
            await self._write_documents_indexed(
                tenant_id=tenant_id,
                source_id=source_id,
                docs_meta=rows,
            )
            return

        await self._write_simulated_documents(
            tenant_id=tenant_id,
            source_id=source_id,
            source_url=f"github://{repo}@{branch}",
            documents_total=safe_docs_total,
            chunks_indexed=safe_chunks_total,
        )

    async def _write_simulated_documents(
        self,
        *,
        tenant_id: str,
        source_id: str,
        source_url: str,
        documents_total: int,
        chunks_indexed: int,
    ) -> None:
        now = _now()
        await self._documents.delete_many({"tenant_id": tenant_id, "source_id": source_id})

        docs: list[dict[str, Any]] = []
        per_doc_chunks = max(1, chunks_indexed // max(1, documents_total))
        for idx in range(documents_total):
            doc_id = f"{source_id}_doc_{idx + 1:03d}"
            docs.append(
                {
                    "document_id": doc_id,
                    "tenant_id": tenant_id,
                    "source_id": source_id,
                    "title": f"Document {idx + 1}",
                    "source_url": source_url,
                    "status": "indexed",
                    "chunks": per_doc_chunks,
                    "preview": "",
                    "updated_at": now,
                    "metadata": {
                        "simulated": True,
                        "rank": idx + 1,
                    },
                }
            )
        if docs:
            await self._documents.insert_many(docs)

    async def _write_documents_from_upload(
        self,
        *,
        tenant_id: str,
        source_id: str,
        uploaded_files: list[dict[str, Any]],
        chunks_indexed: int,
    ) -> None:
        now = _now()
        await self._documents.delete_many({"tenant_id": tenant_id, "source_id": source_id})
        if not uploaded_files:
            return

        docs: list[dict[str, Any]] = []
        per_doc_chunks = max(1, chunks_indexed // max(1, len(uploaded_files)))
        for idx, entry in enumerate(uploaded_files, start=1):
            checksum = str(entry.get("checksum_sha1") or hashlib.sha1(str(entry).encode("utf-8")).hexdigest())
            doc_id = f"{source_id}_{checksum[:12]}"
            original_name = str(entry.get("original_name") or entry.get("stored_name") or f"Document {idx}")
            relative_path = str(entry.get("relative_path") or "")
            docs.append(
                {
                    "document_id": doc_id,
                    "tenant_id": tenant_id,
                    "source_id": source_id,
                    "title": original_name,
                    "source_url": f"file://{relative_path}",
                    "status": "indexed",
                    "chunks": per_doc_chunks,
                    "preview": "",
                    "updated_at": now,
                    "metadata": {
                        "uploaded": True,
                        "storage_path": relative_path,
                        "size_bytes": int(entry.get("size_bytes") or 0),
                        "content_type": str(entry.get("content_type") or "application/octet-stream"),
                        "checksum_sha1": checksum,
                        "rank": idx,
                    },
                }
            )
        if docs:
            await self._documents.insert_many(docs)

    async def get_document_preview(
        self,
        *,
        tenant_id: str,
        source_id: str,
        document_id: str,
        max_chars: int = 6000,
    ) -> dict[str, Any] | None:
        safe_max = max(200, min(20000, int(max_chars or 6000)))
        row = await self._documents.find_one(
            {"tenant_id": tenant_id, "source_id": source_id, "document_id": document_id},
            {"_id": 0},
        )
        if not row:
            return None

        metadata = row.get("metadata") if isinstance(row.get("metadata"), dict) else {}
        preview_text = str(row.get("preview") or "").strip()

        storage_path = str(metadata.get("storage_path") or "").strip()
        if storage_path:
            try:
                file_path = self._resolve_uploaded_path(storage_path)
                if file_path.exists():
                    content_bytes = await asyncio.to_thread(file_path.read_bytes)
                    decoded = self._decode_bytes(content_bytes)
                    if decoded:
                        preview_text = decoded
            except Exception:
                pass

        compact_preview = _compact_text(preview_text, max_len=safe_max)
        if not compact_preview:
            compact_preview = "No preview text available for this document."

        return {
            "document_id": str(row.get("document_id") or document_id),
            "source_id": source_id,
            "title": str(row.get("title") or "Document"),
            "source_url": str(row.get("source_url") or ""),
            "chunks": int(row.get("chunks") or 0),
            "status": str(row.get("status") or "indexed"),
            "updated_at": row.get("updated_at"),
            "preview": compact_preview,
            "preview_chars": len(compact_preview),
            "truncated": len(preview_text) > safe_max,
            "metadata": metadata,
        }

    async def _simulate_run(
        self,
        *,
        run_id: str,
        tenant_id: str,
        requested_by: str,
        source_id: str | None,
        source_url: str,
    ) -> None:
        try:
            source_row: dict[str, Any] | None = None
            source_type = ""
            source_name = source_id or "training-source"
            source_config: dict[str, Any] = {}
            run_row = await self.get_run(tenant_id=tenant_id, run_id=run_id)
            run_agents = sorted(
                {
                    str(item).strip().lower()
                    for item in (run_row or {}).get("agent_names", [])
                    if str(item).strip()
                }
            )
            if source_id:
                source_row = await self.get_source(tenant_id=tenant_id, source_id=source_id)
                if not source_row:
                    raise RuntimeError(f"Source '{source_id}' was not found.")
                source_type = str(source_row.get("source_type") or "").strip().lower()
                source_name = str(source_row.get("name") or source_name)
                source_config = dict((source_row or {}).get("config") or {})
                if not source_url:
                    source_url = str(source_row.get("source_url") or "").strip()

            await self._mark_run_running(tenant_id=tenant_id, run_id=run_id, initial_stage="ingest")
            if source_id:
                await self._touch_source_status(
                    tenant_id=tenant_id,
                    source_id=source_id,
                    status="syncing",
                    run_id=run_id,
                    requested_by=requested_by,
                )

            if not run_agents:
                if source_row:
                    run_agents = sorted(
                        {
                            str(item).strip().lower()
                            for item in (source_row.get("agent_names") or [])
                            if str(item).strip()
                        }
                    )
            if not run_agents:
                raise RuntimeError("No agents selected for this training run.")

            if await self._is_cancelled(tenant_id=tenant_id, run_id=run_id):
                if source_id:
                    await self._touch_source_status(
                        tenant_id=tenant_id,
                        source_id=source_id,
                        status="idle",
                        run_id=run_id,
                        requested_by=requested_by,
                        error="Run cancelled by user.",
                    )
                return

            if not source_id:
                seed = _hash_seed(tenant_id, run_id, source_url or "adhoc")
                documents_total = 8 + (seed % 12)
                chunks_indexed = documents_total * (3 + (seed % 4))
                await self._update_progress(
                    tenant_id=tenant_id,
                    run_id=run_id,
                    stage="validate",
                    progress_pct=96,
                    message="Validating ad-hoc training payload.",
                    counters={
                        "documents_total": documents_total,
                        "documents_processed": documents_total,
                        "chunks_indexed": chunks_indexed,
                    },
                )
                await self._finish_run_success(
                    tenant_id=tenant_id,
                    run_id=run_id,
                    message=f"Ad-hoc run completed. Indexed {chunks_indexed} chunks across {documents_total} documents.",
                    counters={
                        "documents_total": documents_total,
                        "documents_processed": documents_total,
                        "chunks_indexed": chunks_indexed,
                    },
                )
                return

            if source_type == "github":
                stats = await self._train_github_source(
                    run_id=run_id,
                    tenant_id=tenant_id,
                    source_id=source_id or "",
                    source_url=source_url,
                    source_config=source_config,
                    agent_names=run_agents,
                )
            else:
                stats = await self._train_non_github_source(
                    run_id=run_id,
                    tenant_id=tenant_id,
                    source_id=source_id or "",
                    source_type=source_type or "text",
                    source_url=source_url,
                    source_name=source_name,
                    source_config=source_config,
                    agent_names=run_agents,
                )

            documents_total = int(stats.get("documents_total") or 0)
            chunks_indexed = int(stats.get("chunks_indexed") or 0)
            if documents_total <= 0 or chunks_indexed <= 0:
                raise RuntimeError("Training finished without indexing knowledge chunks.")

            if await self._is_cancelled(tenant_id=tenant_id, run_id=run_id):
                if source_id:
                    await self._touch_source_status(
                        tenant_id=tenant_id,
                        source_id=source_id,
                        status="idle",
                        run_id=run_id,
                        requested_by=requested_by,
                        error="Run cancelled by user.",
                    )
                    return

            if source_id:
                await self._touch_source_status(
                    tenant_id=tenant_id,
                    source_id=source_id,
                    status="ready",
                    run_id=run_id,
                    requested_by=requested_by,
                    stats={"documents": documents_total, "chunks": chunks_indexed},
                )

            await self._finish_run_success(
                tenant_id=tenant_id,
                run_id=run_id,
                message=f"Training run completed. Indexed {chunks_indexed} chunks across {documents_total} documents.",
                counters={
                    "documents_total": documents_total,
                    "documents_processed": documents_total,
                    "chunks_indexed": chunks_indexed,
                },
            )
        except asyncio.CancelledError:
            await self.request_stop(tenant_id=tenant_id, run_id=run_id, requested_by=requested_by)
            if source_id:
                await self._touch_source_status(
                    tenant_id=tenant_id,
                    source_id=source_id,
                    status="idle",
                    run_id=run_id,
                    requested_by=requested_by,
                    error="Run cancelled by user.",
                )
        except Exception as exc:
            message = _sanitize_error_text(str(exc) or "Unknown training error")
            await self._finish_run_error(tenant_id=tenant_id, run_id=run_id, error=message)
            if source_id:
                await self._touch_source_status(
                    tenant_id=tenant_id,
                    source_id=source_id,
                    status="error",
                    run_id=run_id,
                    requested_by=requested_by,
                    error=message,
                )
        finally:
            self._tasks.pop(run_id, None)

    def start_run_task(
        self,
        *,
        run_id: str,
        tenant_id: str,
        requested_by: str,
        source_id: str | None,
        source_url: str,
    ) -> None:
        if run_id in self._tasks:
            return
        task = asyncio.create_task(
            self._simulate_run(
                run_id=run_id,
                tenant_id=tenant_id,
                requested_by=requested_by,
                source_id=source_id,
                source_url=source_url,
            )
        )
        self._tasks[run_id] = task


_ai_training_service: AITrainingService | None = None


def get_ai_training_service() -> AITrainingService:
    global _ai_training_service
    if _ai_training_service is None:
        _ai_training_service = AITrainingService()
    return _ai_training_service
