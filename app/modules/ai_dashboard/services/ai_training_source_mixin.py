from __future__ import annotations

import asyncio
import hashlib
import shutil
from pathlib import Path
from typing import Any

from pymongo import DESCENDING

from app.modules.ai_dashboard.services.helpers.ai_training_utils import _now, _sanitize_segment


class AITrainingSourceMixin:
    async def list_sources(
        self,
        *,
        tenant_id: str,
        q: str | None = None,
        source_type: str | None = None,
        limit: int = 50,
        skip: int = 0,
    ) -> dict[str, Any]:
        query: dict[str, Any] = {"tenant_id": tenant_id}
        if source_type:
            query["source_type"] = source_type
        if q:
            query["$or"] = [
                {"name": {"$regex": q, "$options": "i"}},
                {"source_url": {"$regex": q, "$options": "i"}},
                {"source_id": {"$regex": q, "$options": "i"}},
            ]

        rows = (
            await self._sources.find(query, {"_id": 0})
            .sort("updated_at", DESCENDING)
            .skip(skip)
            .limit(limit)
            .to_list(length=limit)
        )
        total = await self._sources.count_documents(query)
        return {
            "items": rows,
            "count": len(rows),
            "total": int(total),
            "limit": limit,
            "skip": skip,
        }

    async def has_active_runs_for_source(self, *, tenant_id: str, source_id: str) -> bool:
        count = await self._runs.count_documents(
            {
                "tenant_id": tenant_id,
                "source_id": source_id,
                "status": {"$in": ["queued", "running"]},
            },
            limit=1,
        )
        return bool(count)

    async def recover_stale_syncing_sources(
        self,
        *,
        tenant_id: str,
        requested_by: str = "system.auto_recover",
        limit: int = 250,
    ) -> dict[str, int]:
        rows = (
            await self._sources.find(
                {"tenant_id": tenant_id, "status": "syncing"},
                {"_id": 0, "source_id": 1},
            )
            .limit(limit)
            .to_list(length=limit)
        )

        checked = 0
        recovered = 0
        now = _now()
        for row in rows:
            source_id = str(row.get("source_id") or "").strip()
            if not source_id:
                continue
            checked += 1
            if await self.has_active_runs_for_source(tenant_id=tenant_id, source_id=source_id):
                continue
            result = await self._sources.update_one(
                {"tenant_id": tenant_id, "source_id": source_id, "status": "syncing"},
                {
                    "$set": {
                        "status": "idle",
                        "updated_at": now,
                        "updated_by": requested_by,
                        "last_sync_run_id": None,
                        "last_error": None,
                    }
                },
            )
            if int(result.modified_count or 0) > 0:
                recovered += 1

        return {"checked": checked, "recovered": recovered}

    async def get_source(self, *, tenant_id: str, source_id: str) -> dict[str, Any] | None:
        return await self._sources.find_one({"tenant_id": tenant_id, "source_id": source_id}, {"_id": 0})

    async def create_source(
        self,
        *,
        tenant_id: str,
        requested_by: str,
        source_id: str,
        name: str,
        source_type: str,
        source_url: str,
        config: dict[str, Any] | None,
        agent_names: list[str],
    ) -> dict[str, Any]:
        now = _now()
        document = {
            "source_id": source_id,
            "tenant_id": tenant_id,
            "name": name,
            "source_type": source_type,
            "source_url": source_url,
            "config": config or {},
            "agent_names": agent_names,
            "status": "idle",
            "stats": {"documents": 0, "chunks": 0},
            "created_at": now,
            "updated_at": now,
            "created_by": requested_by,
            "updated_by": requested_by,
            "last_sync_at": None,
            "last_sync_run_id": None,
            "last_error": None,
        }
        await self._sources.insert_one(document)
        return await self.get_source(tenant_id=tenant_id, source_id=source_id) or document

    async def update_source(
        self,
        *,
        tenant_id: str,
        source_id: str,
        requested_by: str,
        name: str | None = None,
        source_url: str | None = None,
        config: dict[str, Any] | None = None,
        agent_names: list[str] | None = None,
    ) -> dict[str, Any] | None:
        source = await self.get_source(tenant_id=tenant_id, source_id=source_id)
        if not source:
            return None

        now = _now()
        update_fields: dict[str, Any] = {
            "updated_at": now,
            "updated_by": requested_by,
        }

        if name is not None:
            update_fields["name"] = str(name)
        if source_url is not None:
            update_fields["source_url"] = str(source_url)
        if config is not None:
            update_fields["config"] = config
        if agent_names is not None:
            update_fields["agent_names"] = agent_names

        # If source routing/config changed, reset to idle and clear the last error.
        if source_url is not None or config is not None:
            update_fields["status"] = "idle"
            update_fields["last_error"] = None

        await self._sources.update_one(
            {"tenant_id": tenant_id, "source_id": source_id},
            {"$set": update_fields},
        )
        return await self.get_source(tenant_id=tenant_id, source_id=source_id)

    def _source_upload_dir(self, *, tenant_id: str, source_id: str) -> Path:
        tenant_segment = _sanitize_segment(tenant_id, "tenant")
        source_segment = _sanitize_segment(source_id, "source")
        return self._upload_root / tenant_segment / source_segment

    async def _write_uploaded_documents(
        self,
        *,
        tenant_id: str,
        source_id: str,
        files_meta: list[dict[str, Any]],
    ) -> None:
        now = _now()
        for entry in files_meta:
            checksum = str(entry.get("checksum_sha1") or hashlib.sha1(str(entry).encode("utf-8")).hexdigest())
            doc_id = f"{source_id}_{checksum[:12]}"
            title = str(entry.get("original_name") or entry.get("stored_name") or "Uploaded document")
            source_url = f"file://{entry.get('relative_path')}"
            await self._documents.update_one(
                {"tenant_id": tenant_id, "source_id": source_id, "document_id": doc_id},
                {
                    "$set": {
                        "document_id": doc_id,
                        "tenant_id": tenant_id,
                        "source_id": source_id,
                        "title": title,
                        "source_url": source_url,
                        "status": "uploaded",
                        "chunks": 0,
                        "updated_at": now,
                        "metadata": {
                            "uploaded": True,
                            "size_bytes": int(entry.get("size_bytes") or 0),
                            "content_type": str(entry.get("content_type") or "application/octet-stream"),
                            "storage_path": str(entry.get("relative_path") or ""),
                            "checksum_sha1": checksum,
                        },
                    }
                },
                upsert=True,
            )

    async def save_uploaded_files(
        self,
        *,
        tenant_id: str,
        source_id: str,
        requested_by: str,
        files: list[dict[str, Any]],
    ) -> dict[str, Any]:
        now = _now()
        source = await self.get_source(tenant_id=tenant_id, source_id=source_id)
        if not source:
            raise ValueError("Source not found")

        base_dir = self._source_upload_dir(tenant_id=tenant_id, source_id=source_id)
        originals_dir = base_dir / "originals"
        await asyncio.to_thread(originals_dir.mkdir, parents=True, exist_ok=True)

        saved_files: list[dict[str, Any]] = []
        for idx, payload in enumerate(files):
            original_name = str(payload.get("filename") or "").strip() or f"file_{idx + 1}.bin"
            safe_name = _sanitize_segment(original_name, f"file_{idx + 1}.bin")
            content = payload.get("content") or b""
            if not isinstance(content, (bytes, bytearray)):
                content = bytes(content)
            content_bytes = bytes(content)
            checksum = hashlib.sha1(content_bytes).hexdigest()
            prefix = now.strftime("%Y%m%d_%H%M%S")
            stored_name = f"{prefix}_{checksum[:10]}_{safe_name}"
            target_path = originals_dir / stored_name
            await asyncio.to_thread(target_path.write_bytes, content_bytes)
            relative_path = target_path.relative_to(self._upload_root).as_posix()
            saved_files.append(
                {
                    "original_name": original_name,
                    "stored_name": stored_name,
                    "relative_path": relative_path,
                    "size_bytes": len(content_bytes),
                    "content_type": str(payload.get("content_type") or "application/octet-stream"),
                    "checksum_sha1": checksum,
                    "uploaded_at": now,
                }
            )

        source_config = dict(source.get("config") or {})
        upload_config = dict(source_config.get("upload") or {})
        previous_files = list(upload_config.get("saved_files") or [])
        all_saved = [*previous_files, *saved_files]
        total_bytes = sum(int(item.get("size_bytes") or 0) for item in all_saved)
        upload_config.update(
            {
                "storage_dir": base_dir.as_posix(),
                "saved_files": all_saved,
                "total_files": len(all_saved),
                "total_bytes": total_bytes,
                "last_uploaded_at": now,
            }
        )
        source_config["upload"] = upload_config

        current_stats = dict(source.get("stats") or {})
        current_docs = int(current_stats.get("documents") or 0)
        current_stats["documents"] = max(current_docs, len(all_saved))
        current_stats.setdefault("chunks", int(current_stats.get("chunks") or 0))

        await self._sources.update_one(
            {"tenant_id": tenant_id, "source_id": source_id},
            {
                "$set": {
                    "config": source_config,
                    "stats": current_stats,
                    "updated_at": now,
                    "updated_by": requested_by,
                    "status": "uploaded",
                }
            },
        )
        await self._write_uploaded_documents(tenant_id=tenant_id, source_id=source_id, files_meta=saved_files)
        return {
            "saved_files": saved_files,
            "storage_dir": base_dir.as_posix(),
            "total_files": len(all_saved),
            "total_bytes": total_bytes,
        }

    async def delete_source(
        self,
        *,
        tenant_id: str,
        source_id: str,
        requested_by: str,
        delete_files: bool = True,
    ) -> dict[str, Any]:
        now = _now()
        source = await self.get_source(tenant_id=tenant_id, source_id=source_id)
        if not source:
            return {
                "deleted": False,
                "reason": "not_found",
                "source_id": source_id,
                "tenant_id": tenant_id,
                "documents_deleted": 0,
                "runs_deleted": 0,
                "files_deleted": False,
                "files_path": None,
            }

        docs_result = await self._documents.delete_many({"tenant_id": tenant_id, "source_id": source_id})
        runs_result = await self._runs.delete_many({"tenant_id": tenant_id, "source_id": source_id})
        await self._sources.delete_one({"tenant_id": tenant_id, "source_id": source_id})

        files_deleted = False
        files_path: str | None = None
        if delete_files:
            upload_config = dict((source.get("config") or {}).get("upload") or {})
            configured_path = str(upload_config.get("storage_dir") or "").strip()
            if configured_path:
                candidate = Path(configured_path)
                if not candidate.is_absolute():
                    candidate = Path.cwd() / candidate
            else:
                candidate = self._source_upload_dir(tenant_id=tenant_id, source_id=source_id)
                candidate = Path.cwd() / candidate
            files_path = candidate.as_posix()
            if candidate.exists():
                await asyncio.to_thread(shutil.rmtree, candidate, True)
                files_deleted = True

        return {
            "deleted": True,
            "source_id": source_id,
            "tenant_id": tenant_id,
            "documents_deleted": int(docs_result.deleted_count or 0),
            "runs_deleted": int(runs_result.deleted_count or 0),
            "files_deleted": files_deleted,
            "files_path": files_path,
            "deleted_by": requested_by,
            "deleted_at": now,
        }

    async def list_documents(
        self,
        *,
        tenant_id: str,
        source_id: str,
        limit: int = 100,
        skip: int = 0,
    ) -> dict[str, Any]:
        query = {"tenant_id": tenant_id, "source_id": source_id}
        rows = (
            await self._documents.find(query, {"_id": 0})
            .sort("updated_at", DESCENDING)
            .skip(skip)
            .limit(limit)
            .to_list(length=limit)
        )
        total = await self._documents.count_documents(query)
        return {
            "source_id": source_id,
            "items": rows,
            "count": len(rows),
            "total": int(total),
            "limit": limit,
            "skip": skip,
        }

    async def list_runs(
        self,
        *,
        tenant_id: str,
        status: str | None = None,
        source_id: str | None = None,
        limit: int = 50,
        skip: int = 0,
    ) -> dict[str, Any]:
        query: dict[str, Any] = {"tenant_id": tenant_id}
        if status:
            query["status"] = status
        if source_id:
            query["source_id"] = source_id

        rows = (
            await self._runs.find(query, {"_id": 0})
            .sort("created_at", DESCENDING)
            .skip(skip)
            .limit(limit)
            .to_list(length=limit)
        )
        total = await self._runs.count_documents(query)
        return {
            "items": rows,
            "count": len(rows),
            "total": int(total),
            "limit": limit,
            "skip": skip,
        }

    async def get_run(self, *, tenant_id: str, run_id: str) -> dict[str, Any] | None:
        return await self._runs.find_one({"tenant_id": tenant_id, "run_id": run_id}, {"_id": 0})
