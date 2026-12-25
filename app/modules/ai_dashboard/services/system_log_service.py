from __future__ import annotations

import asyncio
import copy
import json
import logging
import time
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any

from motor.motor_asyncio import AsyncIOMotorCollection
from pymongo import ASCENDING, DESCENDING

from app.modules.ai_dashboard.core.config import settings
from app.modules.ai_dashboard.core.database import db

from app.modules.ai_dashboard.services.helpers.system_log_utils import (
    _as_str,
    _iso,
    _matches_q,
    _module_from_action,
    _module_from_path,
    _parse_dt,
    _regex_contains,
    _sanitize_query,
    _severity_for_status,
    _status_from_code,
)

logger = logging.getLogger(__name__)


class SystemLogService:
    def __init__(self):
        client = db.get_client()
        master = client[settings.MONGODB_DB]
        self._audit_events: AsyncIOMotorCollection = master["audit_events"]
        self._job_store: AsyncIOMotorCollection = master[settings.JOB_STORE_COLLECTION]
        self._request_logs: AsyncIOMotorCollection = master["request_logs"]
        self._list_cache: dict[str, tuple[float, dict[str, Any]]] = {}
        self._cache_ttl_seconds = 4.0

    def _cache_key(self, payload: dict[str, Any]) -> str:
        return json.dumps(payload, ensure_ascii=True, sort_keys=True, separators=(",", ":"))

    def _read_cache(self, key: str) -> dict[str, Any] | None:
        row = self._list_cache.get(key)
        if not row:
            return None
        expires_at, payload = row
        if expires_at < time.monotonic():
            self._list_cache.pop(key, None)
            return None
        return copy.deepcopy(payload)

    def _write_cache(self, key: str, payload: dict[str, Any]) -> None:
        self._list_cache[key] = (time.monotonic() + self._cache_ttl_seconds, copy.deepcopy(payload))
        if len(self._list_cache) > 180:
            # Keep cache bounded for long-lived API workers.
            stale_keys = list(self._list_cache.keys())[:90]
            for stale_key in stale_keys:
                self._list_cache.pop(stale_key, None)

    def _clear_cache(self) -> None:
        self._list_cache.clear()

    async def ensure_indexes(self) -> None:
        await self._audit_events.create_index([("created_at", DESCENDING)])
        await self._audit_events.create_index([("tenant_id", ASCENDING), ("created_at", DESCENDING)])
        await self._audit_events.create_index([("actor", ASCENDING), ("created_at", DESCENDING)])
        await self._audit_events.create_index([("action", ASCENDING), ("created_at", DESCENDING)])

        await self._job_store.create_index([("created_at", DESCENDING)])
        await self._job_store.create_index([("tenant_id", ASCENDING), ("created_at", DESCENDING)])
        await self._job_store.create_index([("tenant_id", ASCENDING), ("status", ASCENDING), ("created_at", DESCENDING)])
        await self._job_store.create_index([("kind", ASCENDING), ("created_at", DESCENDING)])
        await self._job_store.create_index([("status", ASCENDING), ("created_at", DESCENDING)])
        await self._job_store.create_index([("requested_by", ASCENDING), ("created_at", DESCENDING)])

        await self._request_logs.create_index([("created_at", DESCENDING)])
        await self._request_logs.create_index([("tenant_id", ASCENDING), ("created_at", DESCENDING)])
        await self._request_logs.create_index([("module", ASCENDING), ("created_at", DESCENDING)])
        await self._request_logs.create_index([("status", ASCENDING), ("created_at", DESCENDING)])
        await self._request_logs.create_index([("status_code", ASCENDING), ("created_at", DESCENDING)])
        await self._request_logs.create_index([("actor", ASCENDING), ("created_at", DESCENDING)])

    async def write_request_log(self, payload: dict[str, Any]) -> None:
        status_code = int(payload.get("status_code") or 0)
        status = _status_from_code(status_code)
        path = _as_str(payload.get("path"))
        action = f"{_as_str(payload.get('method')).upper()} {path}".strip()
        doc = {
            "created_at": _iso(payload.get("created_at")),
            "request_id": _as_str(payload.get("request_id")),
            "method": _as_str(payload.get("method")).upper() or "GET",
            "path": path,
            "query": _sanitize_query(payload.get("query")),
            "status_code": status_code,
            "status": status,
            "severity": _severity_for_status(status),
            "module": _module_from_path(path),
            "action": action,
            "message": _as_str(payload.get("message")) or action,
            "actor": _as_str(payload.get("actor")) or "anonymous",
            "role": _as_str(payload.get("role")) or "anonymous",
            "tenant_id": _as_str(payload.get("tenant_id")) or None,
            "duration_ms": float(payload.get("duration_ms") or 0.0),
            "metadata": payload.get("metadata") or {},
        }
        await self._request_logs.insert_one(doc)
        self._clear_cache()

    def _map_audit(self, row: dict[str, Any]) -> dict[str, Any]:
        outcome = _as_str(row.get("outcome")).lower() or "success"
        status = "success" if outcome in {"success", "completed", "ok"} else "failed"
        action = _as_str(row.get("action"))
        ts = _iso(row.get("created_at"))
        message = action
        resource_type = _as_str(row.get("resource_type"))
        resource_id = _as_str(row.get("resource_id"))
        if resource_type:
            message = f"{action} · {resource_type}"
            if resource_id:
                message = f"{message} ({resource_id})"
        return {
            "id": f"audit:{str(row.get('_id') or '')}",
            "source": "audit",
            "module": _module_from_action(action),
            "status": status,
            "severity": _severity_for_status(status),
            "timestamp": ts,
            "actor": _as_str(row.get("actor")),
            "role": _as_str(row.get("role")),
            "tenant_id": _as_str(row.get("tenant_id")) or None,
            "action": action,
            "message": message,
            "path": "",
            "method": "",
            "details": row.get("metadata") or {},
        }

    def _map_job(self, row: dict[str, Any]) -> dict[str, Any]:
        raw_status = _as_str(row.get("status")).lower()
        if raw_status in {"queued", "running"}:
            status = "running"
        elif raw_status == "completed":
            status = "success"
        else:
            status = "failed"

        created = _parse_dt(row.get("finished_at")) or _parse_dt(row.get("started_at")) or _parse_dt(row.get("created_at"))
        ts = _iso(created)
        kind = _as_str(row.get("kind"))
        logs = row.get("logs") if isinstance(row.get("logs"), list) else []
        details = {
            "job_id": _as_str(row.get("job_id")),
            "kind": kind,
            "progress": int(row.get("progress") or 0),
            "current_step": _as_str(row.get("current_step")),
            "error": _as_str(row.get("error")),
            "last_logs": logs[-8:],
            "payload": row.get("payload") if isinstance(row.get("payload"), dict) else {},
            "result": row.get("result") if isinstance(row.get("result"), dict) else {},
        }
        message = _as_str(row.get("message")) or kind or "Background job event"
        if raw_status == "failed" and details["error"]:
            message = f"{message} · {details['error']}"
        return {
            "id": f"job:{_as_str(row.get('job_id'))}",
            "source": "job",
            "module": _module_from_action(kind),
            "status": status,
            "severity": _severity_for_status(status),
            "timestamp": ts,
            "actor": _as_str(row.get("requested_by")),
            "role": _as_str((row.get("payload") or {}).get("role")),
            "tenant_id": _as_str(row.get("tenant_id")) or None,
            "action": kind,
            "message": message,
            "path": "",
            "method": "",
            "details": details,
        }

    def _map_request(self, row: dict[str, Any]) -> dict[str, Any]:
        status = _as_str(row.get("status")).lower() or _status_from_code(int(row.get("status_code") or 0))
        action = _as_str(row.get("action")) or f"{_as_str(row.get('method')).upper()} {_as_str(row.get('path'))}".strip()
        return {
            "id": f"request:{str(row.get('_id') or '')}",
            "source": "request",
            "module": _as_str(row.get("module")) or _module_from_path(_as_str(row.get("path"))),
            "status": status,
            "severity": _as_str(row.get("severity")) or _severity_for_status(status),
            "timestamp": _iso(row.get("created_at")),
            "actor": _as_str(row.get("actor")) or "anonymous",
            "role": _as_str(row.get("role")) or "anonymous",
            "tenant_id": _as_str(row.get("tenant_id")) or None,
            "action": action,
            "message": _as_str(row.get("message")) or action,
            "path": _as_str(row.get("path")),
            "method": _as_str(row.get("method")),
            "details": {
                "status_code": int(row.get("status_code") or 0),
                "duration_ms": float(row.get("duration_ms") or 0.0),
                "request_id": _as_str(row.get("request_id")),
                "query": _as_str(row.get("query")),
                "metadata": row.get("metadata") if isinstance(row.get("metadata"), dict) else {},
            },
        }

    async def list_logs(
        self,
        *,
        tenant_id: str | None,
        q: str | None,
        source: str | None,
        module: str | None,
        status: str | None,
        role: str | None,
        actor: str | None,
        from_ts: str | None,
        to_ts: str | None,
        limit: int,
        skip: int,
        include_operations: bool = True,
    ) -> dict[str, Any]:
        total_started = time.perf_counter()
        source_filter = _as_str(source).lower()
        include_audit = source_filter in {"", "all", "audit"}
        include_job = source_filter in {"", "all", "job"}
        include_request = source_filter in {"", "all", "request"}
        perf = {
            "db_ms": 0.0,
            "map_ms": 0.0,
            "filter_ms": 0.0,
            "summary_ms": 0.0,
            "operations_ms": 0.0,
            "operations_db_ms": 0.0,
            "rows_audit": 0,
            "rows_job": 0,
            "rows_request": 0,
            "rows_queue": 0,
            "cache_hit": False,
        }

        tenant_filter = _as_str(tenant_id)
        q_filter = _as_str(q)
        module_filter = _as_str(module).lower()
        status_filter = _as_str(status).lower()
        role_filter = _as_str(role).lower()
        actor_filter = _as_str(actor).lower()
        from_dt = _parse_dt(from_ts)
        to_dt = _parse_dt(to_ts)
        per_source_limit = min(max(limit + skip + 40, 90), 480)

        cache_key = self._cache_key(
            {
                "tenant_id": tenant_filter,
                "q": q_filter,
                "source": source_filter or "all",
                "module": module_filter,
                "status": status_filter,
                "role": role_filter,
                "actor": actor_filter,
                "from_ts": _iso(from_dt) if from_dt else "",
                "to_ts": _iso(to_dt) if to_dt else "",
                "limit": int(limit),
                "skip": int(skip),
                "include_operations": bool(include_operations),
            }
        )
        cached = self._read_cache(cache_key)
        if cached is not None:
            perf["cache_hit"] = True
            total_ms = (time.perf_counter() - total_started) * 1000.0
            cached_response = copy.deepcopy(cached)
            cached_response["perf"] = {
                "total_ms": round(total_ms, 2),
                "db_ms": 0.0,
                "map_ms": 0.0,
                "cache_hit": True,
                "include_operations": bool(include_operations),
                "returned": int(cached_response.get("count") or 0),
                "total": int(cached_response.get("total") or 0),
            }
            logger.info(
                "logs.perf cache_hit=%s include_operations=%s total_ms=%.2f db_ms=%.2f map_ms=%.2f filter_ms=%.2f summary_ms=%.2f operations_ms=%.2f rows(a=%s,j=%s,r=%s,q=%s) returned=%s total=%s",
                perf["cache_hit"],
                include_operations,
                total_ms,
                perf["db_ms"],
                perf["map_ms"],
                perf["filter_ms"],
                perf["summary_ms"],
                perf["operations_ms"],
                perf["rows_audit"],
                perf["rows_job"],
                perf["rows_request"],
                perf["rows_queue"],
                int(cached_response.get("count") or 0),
                int(cached_response.get("total") or 0),
            )
            return cached_response

        time_query: dict[str, Any] = {}
        if from_dt:
            time_query["$gte"] = from_dt.isoformat()
        if to_dt:
            time_query["$lte"] = to_dt.isoformat()

        async def fetch_audit_rows() -> list[dict[str, Any]]:
            query: dict[str, Any] = {}
            if tenant_filter:
                query["tenant_id"] = tenant_filter
            if time_query:
                query["created_at"] = time_query
            if role_filter:
                query["role"] = role_filter
            if actor_filter:
                query["actor"] = _regex_contains(actor_filter)
            if status_filter == "success":
                query["outcome"] = {"$in": ["success", "completed", "ok"]}
            elif status_filter == "failed":
                query["outcome"] = {"$nin": ["success", "completed", "ok"]}
            elif status_filter == "running":
                query["outcome"] = "__never__"
            if module_filter:
                query["action"] = _regex_contains(f"^{module_filter}[.]")
            if q_filter:
                query["$or"] = [
                    {"action": _regex_contains(q_filter)},
                    {"actor": _regex_contains(q_filter)},
                    {"role": _regex_contains(q_filter)},
                    {"tenant_id": _regex_contains(q_filter)},
                    {"resource_type": _regex_contains(q_filter)},
                    {"resource_id": _regex_contains(q_filter)},
                ]
            db_started = time.perf_counter()
            rows = (
                await self._audit_events.find(query)
                .sort("created_at", DESCENDING)
                .limit(per_source_limit)
                .to_list(length=per_source_limit)
            )
            perf["db_ms"] += (time.perf_counter() - db_started) * 1000.0
            perf["rows_audit"] = len(rows)
            map_started = time.perf_counter()
            mapped = [self._map_audit(row) for row in rows]
            perf["map_ms"] += (time.perf_counter() - map_started) * 1000.0
            return mapped

        async def fetch_job_rows() -> list[dict[str, Any]]:
            query: dict[str, Any] = {}
            if tenant_filter:
                query["tenant_id"] = tenant_filter
            if time_query:
                query["created_at"] = time_query
            if actor_filter:
                query["requested_by"] = _regex_contains(actor_filter)
            if role_filter:
                query["payload.role"] = role_filter
            if status_filter == "success":
                query["status"] = "completed"
            elif status_filter == "failed":
                query["status"] = {"$in": ["failed", "cancelled"]}
            elif status_filter == "running":
                query["status"] = {"$in": ["queued", "running"]}
            if module_filter:
                query["kind"] = _regex_contains(f"^{module_filter}[.]")
            if q_filter:
                query["$or"] = [
                    {"kind": _regex_contains(q_filter)},
                    {"message": _regex_contains(q_filter)},
                    {"requested_by": _regex_contains(q_filter)},
                    {"tenant_id": _regex_contains(q_filter)},
                    {"job_id": _regex_contains(q_filter)},
                ]
            db_started = time.perf_counter()
            rows = (
                await self._job_store.find(query)
                .sort("created_at", DESCENDING)
                .limit(per_source_limit)
                .to_list(length=per_source_limit)
            )
            perf["db_ms"] += (time.perf_counter() - db_started) * 1000.0
            perf["rows_job"] = len(rows)
            map_started = time.perf_counter()
            mapped = [self._map_job(row) for row in rows]
            perf["map_ms"] += (time.perf_counter() - map_started) * 1000.0
            return mapped

        async def fetch_request_rows() -> list[dict[str, Any]]:
            query: dict[str, Any] = {}
            if tenant_filter:
                query["tenant_id"] = tenant_filter
            if time_query:
                query["created_at"] = time_query
            if module_filter:
                query["module"] = module_filter
            if status_filter:
                query["status"] = status_filter
            if role_filter:
                query["role"] = role_filter
            if actor_filter:
                query["actor"] = _regex_contains(actor_filter)
            if q_filter:
                query["$or"] = [
                    {"action": _regex_contains(q_filter)},
                    {"message": _regex_contains(q_filter)},
                    {"path": _regex_contains(q_filter)},
                    {"actor": _regex_contains(q_filter)},
                    {"tenant_id": _regex_contains(q_filter)},
                ]
            db_started = time.perf_counter()
            rows = (
                await self._request_logs.find(query)
                .sort("created_at", DESCENDING)
                .limit(per_source_limit)
                .to_list(length=per_source_limit)
            )
            perf["db_ms"] += (time.perf_counter() - db_started) * 1000.0
            perf["rows_request"] = len(rows)
            map_started = time.perf_counter()
            mapped = [self._map_request(row) for row in rows]
            perf["map_ms"] += (time.perf_counter() - map_started) * 1000.0
            return mapped

        query_tasks: list[Any] = []
        if include_audit:
            query_tasks.append(fetch_audit_rows())
        if include_job:
            query_tasks.append(fetch_job_rows())
        if include_request:
            query_tasks.append(fetch_request_rows())

        items: list[dict[str, Any]] = []
        if query_tasks:
            source_rows = await asyncio.gather(*query_tasks)
            for rows in source_rows:
                items.extend(rows)

        filter_started = time.perf_counter()
        filtered: list[dict[str, Any]] = []
        for item in items:
            if module_filter and _as_str(item.get("module")).lower() != module_filter:
                continue
            if status_filter and _as_str(item.get("status")).lower() != status_filter:
                continue
            if role_filter and _as_str(item.get("role")).lower() != role_filter:
                continue
            if actor_filter and actor_filter not in _as_str(item.get("actor")).lower():
                continue
            if not _matches_q(item, q_filter):
                continue
            item_dt = _parse_dt(item.get("timestamp"))
            if from_dt and item_dt and item_dt < from_dt:
                continue
            if to_dt and item_dt and item_dt > to_dt:
                continue
            filtered.append(item)

        filtered.sort(key=lambda item: _parse_dt(item.get("timestamp")) or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
        perf["filter_ms"] = (time.perf_counter() - filter_started) * 1000.0

        total = len(filtered)
        page_items = filtered[skip : skip + limit]
        summary_started = time.perf_counter()
        status_counts = defaultdict(int)
        source_counts = defaultdict(int)
        for item in filtered:
            status_key = _as_str(item.get("status")).lower()
            if not status_key:
                continue
            status_counts[status_key] += 1
            source_key = _as_str(item.get("source")).lower()
            if source_key:
                source_counts[source_key] += 1

        summary = {
            "total": total,
            "success": int(status_counts.get("success", 0)),
            "failed": int(status_counts.get("failed", 0)),
            "running": int(status_counts.get("running", 0)),
            "by_source": {
                "audit": int(source_counts.get("audit", 0)),
                "job": int(source_counts.get("job", 0)),
                "request": int(source_counts.get("request", 0)),
            },
        }

        modules = sorted({m for m in [_as_str(it.get("module")) for it in filtered] if m})
        roles = sorted({m for m in [_as_str(it.get("role")) for it in filtered] if m})
        tenants = sorted({m for m in [_as_str(it.get("tenant_id")) for it in filtered] if m})
        perf["summary_ms"] = (time.perf_counter() - summary_started) * 1000.0

        response: dict[str, Any] = {
            "total": total,
            "count": len(page_items),
            "limit": limit,
            "skip": skip,
            "items": page_items,
            "summary": summary,
            "available_filters": {
                "modules": modules[:120],
                "roles": roles[:120],
                "tenants": tenants[:120],
                "sources": ["audit", "job", "request"],
                "statuses": ["success", "failed", "running"],
            },
        }
        if include_operations:
            operations_started = time.perf_counter()
            tenant_activity_map: dict[str, dict[str, Any]] = {}
            module_activity_map: dict[str, dict[str, Any]] = {}
            for item in filtered:
                status_key = _as_str(item.get("status")).lower()
                if status_key not in {"success", "failed", "running"}:
                    status_key = "success"

                tenant_key = _as_str(item.get("tenant_id")) or "unscoped"
                tenant_bucket = tenant_activity_map.setdefault(
                    tenant_key,
                    {
                        "tenant_id": tenant_key,
                        "total": 0,
                        "success": 0,
                        "failed": 0,
                        "running": 0,
                        "last_event_at": "",
                        "modules": set(),
                        "actors": set(),
                    },
                )
                tenant_bucket["total"] += 1
                tenant_bucket[status_key] += 1
                tenant_bucket["modules"].add(_as_str(item.get("module")) or "system")
                actor_name = _as_str(item.get("actor"))
                if actor_name:
                    tenant_bucket["actors"].add(actor_name)
                if not tenant_bucket["last_event_at"]:
                    tenant_bucket["last_event_at"] = _iso(item.get("timestamp"))

                module_key = _as_str(item.get("module")) or "system"
                module_bucket = module_activity_map.setdefault(
                    module_key,
                    {
                        "module": module_key,
                        "total": 0,
                        "success": 0,
                        "failed": 0,
                        "running": 0,
                        "tenants": set(),
                        "last_event_at": "",
                    },
                )
                module_bucket["total"] += 1
                module_bucket[status_key] += 1
                module_bucket["tenants"].add(tenant_key)
                if not module_bucket["last_event_at"]:
                    module_bucket["last_event_at"] = _iso(item.get("timestamp"))

            tenant_activity = []
            for bucket in tenant_activity_map.values():
                tenant_activity.append(
                    {
                        "tenant_id": bucket["tenant_id"],
                        "total": int(bucket["total"]),
                        "success": int(bucket["success"]),
                        "failed": int(bucket["failed"]),
                        "running": int(bucket["running"]),
                        "last_event_at": bucket["last_event_at"] or None,
                        "active_modules": len(bucket["modules"]),
                        "active_actors": len(bucket["actors"]),
                    }
                )
            tenant_activity.sort(
                key=lambda row: (
                    int(row.get("running") or 0),
                    int(row.get("failed") or 0),
                    int(row.get("total") or 0),
                    _as_str(row.get("tenant_id")),
                ),
                reverse=True,
            )

            module_activity = []
            for bucket in module_activity_map.values():
                module_activity.append(
                    {
                        "module": bucket["module"],
                        "total": int(bucket["total"]),
                        "success": int(bucket["success"]),
                        "failed": int(bucket["failed"]),
                        "running": int(bucket["running"]),
                        "active_tenants": len(bucket["tenants"]),
                        "last_event_at": bucket["last_event_at"] or None,
                    }
                )
            module_activity.sort(
                key=lambda row: (
                    int(row.get("running") or 0),
                    int(row.get("failed") or 0),
                    int(row.get("total") or 0),
                    _as_str(row.get("module")),
                ),
                reverse=True,
            )

            queue_query: dict[str, Any] = {"status": {"$in": ["queued", "running"]}}
            if tenant_filter:
                queue_query["tenant_id"] = tenant_filter
            queue_db_started = time.perf_counter()
            queue_rows = (
                await self._job_store.find(queue_query)
                .sort("created_at", DESCENDING)
                .limit(400)
                .to_list(length=400)
            )
            perf["operations_db_ms"] = (time.perf_counter() - queue_db_started) * 1000.0
            perf["rows_queue"] = len(queue_rows)
            now_utc = datetime.now(timezone.utc)
            queue_totals = {"total": 0, "queued": 0, "running": 0}
            queue_by_tenant: dict[str, dict[str, Any]] = {}
            queue_by_kind: dict[str, dict[str, Any]] = {}
            queue_items_map: dict[str, dict[str, Any]] = {}
            for row in queue_rows:
                raw_status = _as_str(row.get("status")).lower()
                status_key = "running" if raw_status == "running" else "queued"
                queue_totals["total"] += 1
                queue_totals[status_key] += 1

                tenant_key = _as_str(row.get("tenant_id")) or "unscoped"
                kind_key = _as_str(row.get("kind")) or "unknown"
                created_at = _parse_dt(row.get("created_at"))
                created_iso = _iso(created_at)
                age_seconds = None
                if created_at:
                    age_seconds = max(0, int((now_utc - created_at).total_seconds()))

                tenant_bucket = queue_by_tenant.setdefault(
                    tenant_key,
                    {"tenant_id": tenant_key, "total": 0, "queued": 0, "running": 0, "kinds": set(), "last_seen_at": ""},
                )
                tenant_bucket["total"] += 1
                tenant_bucket[status_key] += 1
                tenant_bucket["kinds"].add(kind_key)
                if not tenant_bucket["last_seen_at"]:
                    tenant_bucket["last_seen_at"] = created_iso

                kind_bucket = queue_by_kind.setdefault(
                    kind_key,
                    {"kind": kind_key, "total": 0, "queued": 0, "running": 0, "tenants": set(), "last_seen_at": ""},
                )
                kind_bucket["total"] += 1
                kind_bucket[status_key] += 1
                kind_bucket["tenants"].add(tenant_key)
                if not kind_bucket["last_seen_at"]:
                    kind_bucket["last_seen_at"] = created_iso

                pair_key = f"{tenant_key}::{kind_key}"
                pair_bucket = queue_items_map.setdefault(
                    pair_key,
                    {
                        "tenant_id": tenant_key,
                        "kind": kind_key,
                        "total": 0,
                        "queued": 0,
                        "running": 0,
                        "last_seen_at": "",
                        "max_age_seconds": 0,
                    },
                )
                pair_bucket["total"] += 1
                pair_bucket[status_key] += 1
                if not pair_bucket["last_seen_at"]:
                    pair_bucket["last_seen_at"] = created_iso
                if age_seconds is not None:
                    pair_bucket["max_age_seconds"] = max(int(pair_bucket["max_age_seconds"] or 0), age_seconds)

            queue_tenants = []
            for bucket in queue_by_tenant.values():
                queue_tenants.append(
                    {
                        "tenant_id": bucket["tenant_id"],
                        "total": int(bucket["total"]),
                        "queued": int(bucket["queued"]),
                        "running": int(bucket["running"]),
                        "active_kinds": len(bucket["kinds"]),
                        "last_seen_at": bucket["last_seen_at"] or None,
                    }
                )
            queue_tenants.sort(
                key=lambda row: (
                    int(row.get("running") or 0),
                    int(row.get("queued") or 0),
                    int(row.get("total") or 0),
                    _as_str(row.get("tenant_id")),
                ),
                reverse=True,
            )

            queue_kinds = []
            for bucket in queue_by_kind.values():
                queue_kinds.append(
                    {
                        "kind": bucket["kind"],
                        "total": int(bucket["total"]),
                        "queued": int(bucket["queued"]),
                        "running": int(bucket["running"]),
                        "active_tenants": len(bucket["tenants"]),
                        "last_seen_at": bucket["last_seen_at"] or None,
                    }
                )
            queue_kinds.sort(
                key=lambda row: (
                    int(row.get("running") or 0),
                    int(row.get("queued") or 0),
                    int(row.get("total") or 0),
                    _as_str(row.get("kind")),
                ),
                reverse=True,
            )

            queue_items = list(queue_items_map.values())
            queue_items.sort(
                key=lambda row: (
                    int(row.get("running") or 0),
                    int(row.get("queued") or 0),
                    int(row.get("max_age_seconds") or 0),
                    _as_str(row.get("tenant_id")),
                    _as_str(row.get("kind")),
                ),
                reverse=True,
            )

            recent_failures = []
            for item in filtered:
                if _as_str(item.get("status")).lower() != "failed":
                    continue
                recent_failures.append(
                    {
                        "id": _as_str(item.get("id")),
                        "timestamp": _iso(item.get("timestamp")),
                        "source": _as_str(item.get("source")),
                        "module": _as_str(item.get("module")),
                        "tenant_id": _as_str(item.get("tenant_id")) or None,
                        "actor": _as_str(item.get("actor")),
                        "message": _as_str(item.get("message")),
                        "action": _as_str(item.get("action")),
                    }
                )
                if len(recent_failures) >= 40:
                    break

            summary["by_tenant"] = tenant_activity[:20]
            summary["by_module"] = module_activity[:20]
            response["operations"] = {
                "generated_at": datetime.now(timezone.utc).isoformat(),
                "queue": {
                    "total": int(queue_totals["total"]),
                    "queued": int(queue_totals["queued"]),
                    "running": int(queue_totals["running"]),
                    "by_tenant": queue_tenants[:40],
                    "by_kind": queue_kinds[:40],
                    "items": queue_items[:160],
                },
                "business_activity": tenant_activity[:60],
                "module_activity": module_activity[:60],
                "recent_failures": recent_failures,
            }
            perf["operations_ms"] = (time.perf_counter() - operations_started) * 1000.0

        total_ms = (time.perf_counter() - total_started) * 1000.0
        mapping_total_ms = (
            float(perf["map_ms"])
            + float(perf["filter_ms"])
            + float(perf["summary_ms"])
            + max(0.0, float(perf["operations_ms"]) - float(perf["operations_db_ms"]))
        )
        db_total_ms = float(perf["db_ms"]) + float(perf["operations_db_ms"])
        response["perf"] = {
            "total_ms": round(total_ms, 2),
            "db_ms": round(db_total_ms, 2),
            "map_ms": round(mapping_total_ms, 2),
            "cache_hit": bool(perf["cache_hit"]),
            "include_operations": bool(include_operations),
            "returned": len(page_items),
            "total": total,
        }
        logger.info(
            "logs.perf cache_hit=%s include_operations=%s total_ms=%.2f db_ms=%.2f map_ms=%.2f (fetch_map=%.2f filter=%.2f summary=%.2f ops=%.2f ops_db=%.2f) rows(a=%s,j=%s,r=%s,q=%s) returned=%s total=%s",
            perf["cache_hit"],
            include_operations,
            total_ms,
            db_total_ms,
            mapping_total_ms,
            float(perf["map_ms"]),
            float(perf["filter_ms"]),
            float(perf["summary_ms"]),
            float(perf["operations_ms"]),
            float(perf["operations_db_ms"]),
            int(perf["rows_audit"]),
            int(perf["rows_job"]),
            int(perf["rows_request"]),
            int(perf["rows_queue"]),
            len(page_items),
            total,
        )
        if total_ms >= 1800:
            logger.warning(
                "logs.perf.slow include_operations=%s total_ms=%.2f db_ms=%.2f map_ms=%.2f filters(q=%s,module=%s,status=%s,role=%s,actor=%s,tenant=%s,limit=%s,skip=%s)",
                include_operations,
                total_ms,
                db_total_ms,
                mapping_total_ms,
                bool(q_filter),
                module_filter or "-",
                status_filter or "-",
                role_filter or "-",
                bool(actor_filter),
                tenant_filter or "all",
                int(limit),
                int(skip),
            )

        self._write_cache(cache_key, response)
        return response


_system_log_service: SystemLogService | None = None


def get_system_log_service() -> SystemLogService:
    global _system_log_service
    if _system_log_service is None:
        _system_log_service = SystemLogService()
    return _system_log_service
