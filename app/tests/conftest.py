import asyncio
import json
import os
from functools import lru_cache
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock
from collections.abc import Generator

import fastapi.dependencies.utils
import fastapi.routing
import httpx
import pytest
import starlette.concurrency
from sqlalchemy import select

from app.core.config import Settings, get_settings
from app.db.mongo import clear_mongo_cache
from app.db.redis import clear_redis_cache
from app.db.models import AgencyModel, TenantModel, RolesList
from app.db.session import clear_db_caches, get_db_session, get_session_factory, init_db
import app.db.redis


@lru_cache(maxsize=1)
def _test_password_hash() -> str:
    """Compute the shared test credential once per pytest process."""
    from app.services.auth import hash_password

    return hash_password("test-password")


@pytest.fixture(autouse=True)
def mock_redis(monkeypatch, tmp_path):
    mock_client = MagicMock()
    # Mock some common methods if needed
    mock_client.publish.return_value = 1
    mock_client.set.return_value = True
    mock_client.get.return_value = None
    mock_client.ping.return_value = True

    def mock_get_redis_client(*args, **kwargs):
        return mock_client

    mock_get_redis_client.cache_clear = lambda: None
    monkeypatch.setattr("app.db.redis.get_redis_client", mock_get_redis_client)
    monkeypatch.setattr("app.core.redis.redis_client", mock_client)
    # MCP has its own Redis constructor; HTTP fixtures must not connect to a
    # real Redis or read an operator's OAuth state while creating the app.
    try:
        monkeypatch.setattr("app.mcp.oauth.get_redis_client", mock_get_redis_client)
    except (ImportError, ModuleNotFoundError):
        pass
    monkeypatch.setenv("MCP_OAUTH_STORE_PATH", str(tmp_path / "mcp-oauth.json"))
    for svc_mod in (
        "app.services.commerce_legacy",
        "app.services.commerce_cart",
        "app.services.cms.pages",
        "app.services.platform",
        "app.services.publishing",
        "app.services.imports",
        "app.api.routes.cache",
    ):
        monkeypatch.setattr(f"{svc_mod}.redis_client", mock_client, raising=False)
    return mock_client


@pytest.fixture(autouse=True)
def mock_wait_for_repo_ready(monkeypatch):
    def fake_wait_for_repo_ready(*, owner, repo, headers, timeout_seconds=90):
        return {
            "id": 101,
            "name": repo,
            "full_name": f"{owner}/{repo}",
            "html_url": f"https://github.com/{owner}/{repo}",
            "default_branch": "master",
            "owner": {"login": owner},
        }
    monkeypatch.setattr("app.services.website_provisioning._wait_for_repo_ready", fake_wait_for_repo_ready)


@pytest.fixture(autouse=True)
def mock_mongo(monkeypatch):
    from bson import ObjectId
    import pymongo

    class _MockMotorCollection:
        def __init__(self, name: str = ""):
            self.name = name
            self._docs: dict[str, dict[str, Any]] = {}
            self._id_counter = 0

        def _check_commerce_orders_guard(self, update: dict[str, Any]) -> None:
            if self.name != "commerce_orders" or not isinstance(update, dict):
                return
            forbidden = {"status", "paymentStatus", "payment_status", "fulfillmentStatus", "fulfillment_status", "delivered_at"}
            keys: set[str] = set()
            for op, val in update.items():
                if op.startswith("$") and isinstance(val, dict):
                    keys.update(val.keys())
                else:
                    keys.add(op)
            touched = set()
            for k in keys:
                root_key = k.split(".")[0]
                if root_key in forbidden or k in forbidden:
                    touched.add(k)
            if touched:
                import inspect
                stack = inspect.stack()
                is_allowed = False
                app_caller_frame = None
                for frame in stack[1:]:
                    fname = frame.filename.replace("\\", "/")
                    if "commerce_order_state.py" in fname:
                        is_allowed = True
                        break
                    if "/tests/" in fname or "test_" in fname or "/scripts/" in fname or "pytest" in fname:
                        is_allowed = True
                        break
                    if "/app/" in fname and "conftest.py" not in fname and app_caller_frame is None:
                        app_caller_frame = frame
                if not is_allowed:
                    caller_file = app_caller_frame.filename if app_caller_frame else stack[1].filename
                    caller_line = app_caller_frame.lineno if app_caller_frame else stack[1].lineno
                    raise RuntimeError(
                        f"Direct update to protected field(s) {sorted(touched)} on commerce_orders from {caller_file}:{caller_line}. "
                        f"All status mutations must route through app.services.commerce_order_state!"
                    )

        async def _next_id(self) -> str:
            self._id_counter += 1
            return str(ObjectId())

        @staticmethod
        def _get(doc: dict[str, Any], path: str) -> Any:
            value: Any = doc
            parts = path.split(".")
            for index, part in enumerate(parts):
                if isinstance(value, list):
                    return [_MockMotorCollection._get(item, '.'.join(parts[index:])) for item in value if isinstance(item, dict)]
                if not isinstance(value, dict):
                    return None
                value = value.get(part)
            return value

        @staticmethod
        def _set(doc: dict[str, Any], path: str, value: Any) -> None:
            target = doc
            parts = path.split(".")
            for part in parts[:-1]:
                target = target.setdefault(part, {})
            target[parts[-1]] = value

        @staticmethod
        def _unset(doc: dict[str, Any], path: str) -> None:
            target: Any = doc
            parts = path.split(".")
            for part in parts[:-1]:
                if not isinstance(target, dict):
                    return
                target = target.get(part)
            if isinstance(target, dict):
                target.pop(parts[-1], None)

        def _matches(self, doc: dict[str, Any], filter: dict[str, Any]) -> bool:
            for k, v in filter.items():
                if k == "$and":
                    if not all(self._matches(doc, branch) for branch in v): return False
                    continue
                if k == "$or":
                    if not any(self._matches(doc, branch) for branch in v):
                        return False
                    continue
                doc_val = self._get(doc, k)
                # Compare by string value when either side is ObjectId or _id field
                if not isinstance(v, dict) and (k == "_id" or isinstance(v, ObjectId) or isinstance(doc_val, ObjectId)):
                    if str(doc_val) != str(v):
                        return False
                elif isinstance(v, dict):
                    if "$exists" in v:
                        current = doc
                        for part in k.split('.'):
                            if not isinstance(current, dict) or part not in current:
                                exists = False
                                break
                            current = current[part]
                        else:
                            exists = True
                        if exists != v['$exists']: return False
                    if "$regex" in v:
                        import re
                        values = doc_val if isinstance(doc_val, list) else [doc_val]
                        if not any(isinstance(value, str) and re.search(v['$regex'], value, re.I if 'i' in v.get('$options','') else 0) for value in values): return False
                    if "$nin" in v and any(item in v["$nin"] for item in (doc_val if isinstance(doc_val,list) else [doc_val])): return False
                    if "$ne" in v and doc_val == v["$ne"]:
                        return False
                    if "$in" in v and not any(item in v["$in"] for item in (doc_val if isinstance(doc_val,list) else [doc_val])):
                        return False
                    if "$gte" in v and (doc_val is None or doc_val < v["$gte"]):
                        return False
                    if "$gt" in v and (doc_val is None or doc_val <= v["$gt"]):
                        return False
                    if "$lte" in v and (doc_val is None or doc_val > v["$lte"]):
                        return False
                    if "$lt" in v and (doc_val is None or doc_val >= v["$lt"]):
                        return False
                    if "$regex" in v:
                        import re
                        flags = re.IGNORECASE if "i" in str(v.get("$options", "")) else 0
                        if doc_val is None or re.search(str(v["$regex"]), str(doc_val), flags) is None:
                            return False
                elif isinstance(doc_val, list) and v in doc_val:
                    continue
                elif doc_val != v:
                    return False
            return True

        async def find_one(
            self,
            filter: dict[str, Any] | None = None,
            projection: dict[str, Any] | None = None,
            **kwargs,
        ) -> dict[str, Any] | None:
            if filter is None:
                docs = list(self._docs.values())
                return docs[-1] if docs else None
            for doc in self._docs.values():
                if self._matches(doc, filter):
                    return dict(doc)
            return None

        def aggregate(self, pipeline, **kwargs):
            # The historical retry adapter groups provenance without modifying data.
            rows = [dict(row) for row in self._docs.values()]
            for stage in pipeline:
                if '$match' in stage:
                    rows = [row for row in rows if self._matches(row,stage['$match'])]
                elif '$group' in stage and set(stage['$group'])=={'_id'}:
                    field=stage['$group']['_id'].removeprefix('$')
                    rows=[{'_id':value} for value in dict.fromkeys(self._get(row,field) for row in rows)]
                elif '$limit' in stage: rows=rows[:stage['$limit']]
                else: raise NotImplementedError('Unsupported fixture aggregation stage')
            class Cursor:
                async def to_list(self,length=100): return rows[:length]
            return Cursor()

        def find(self, filter: dict[str, Any] | None = None, projection=None, **kwargs):
            class _MockCursor:
                def __aiter__(self):
                    self._iteration = iter(self._docs)
                    return self

                async def __anext__(self):
                    try:
                        return dict(next(self._iteration))
                    except StopIteration:
                        raise StopAsyncIteration

                def __init__(self, docs: list[dict[str, Any]], parent):
                    self._docs = docs
                    self._parent = parent
                    self._sort_args = None
                    self._skip = 0
                    self._limit = 0

                def sort(self, *args, **kwargs):
                    self._sort_args = (args, kwargs)
                    return self

                def skip(self, n: int):
                    self._skip = n
                    return self

                def limit(self, n: int):
                    self._limit = n
                    return self

                async def to_list(self, length: int = 100) -> list[dict[str, Any]]:
                    if self._sort_args:
                        key = self._sort_args[0][0] if self._sort_args[0] else None
                        if isinstance(key, list):
                            for field, direction in reversed(key):
                                self._docs.sort(key=lambda d: d.get(field, 0) or 0, reverse=direction == -1)
                        elif key:
                            reverse = False
                            if len(self._sort_args[0]) > 1 and self._sort_args[0][1] == -1:
                                reverse = True
                            self._docs.sort(key=lambda d: d.get(key, 0) or 0, reverse=reverse)
                    result = list(self._docs)
                    if self._skip:
                        result = result[self._skip:]
                    if self._limit:
                        result = result[:self._limit]
                    return [dict(d) for d in result]

            if filter:
                matched = [dict(d) for d in self._docs.values() if self._matches(d, filter)]
            else:
                matched = [dict(d) for d in self._docs.values()]
            return _MockCursor(matched, self)

        async def insert_one(self, document: dict[str, Any], **kwargs) -> MagicMock:
            # Motor/pymongo insert_one modifies the document in-place by adding _id
            if "_id" not in document:
                document["_id"] = await self._next_id()
            elif not isinstance(document["_id"], ObjectId):
                try:
                    document["_id"] = ObjectId(document["_id"])
                except Exception:
                    pass  # Keep string _id as-is (e.g. UUID strings)
            doc_id = str(document["_id"])
            self._docs[doc_id] = dict(document)
            result = MagicMock()
            result.inserted_id = document["_id"]
            return result

        async def insert_many(self, documents: list[dict[str, Any]], **kwargs) -> MagicMock:
            inserted_ids = []
            for doc in documents:
                result = await self.insert_one(doc, **kwargs)
                inserted_ids.append(result.inserted_id)
            result = MagicMock()
            result.inserted_ids = inserted_ids
            return result

        async def update_one(self, filter: dict[str, Any], update: dict[str, Any], **kwargs) -> MagicMock:
            self._check_commerce_orders_guard(update)
            upsert = kwargs.get("upsert", False)
            for doc in self._docs.values():
                if self._matches(doc, filter):
                    if "$set" in update:
                        for k, v in update["$set"].items():
                            if k.endswith(".$"):
                                array_path = k[:-2]
                                values = self._get(doc, array_path) or []
                                old_value = filter.get(array_path)
                                self._set(doc, array_path, [v if item == old_value else item for item in values])
                            else:
                                self._set(doc, k, v)
                    if "$inc" in update:
                        for k, v in update["$inc"].items():
                            self._set(doc, k, (self._get(doc, k) or 0) + v)
                    if "$push" in update:
                        for k, v in update["$push"].items():
                            values = list(self._get(doc, k) or [])
                            values.extend(v.get("$each", []) if isinstance(v, dict) and "$each" in v else [v])
                            self._set(doc, k, values)
                    if "$addToSet" in update:
                        for k, v in update["$addToSet"].items():
                            values = list(self._get(doc, k) or [])
                            additions = v.get("$each", []) if isinstance(v, dict) and "$each" in v else [v]
                            values.extend(item for item in additions if item not in values)
                            self._set(doc, k, values)
                    if "$pull" in update:
                        for k, v in update["$pull"].items():
                            self._set(doc, k, [item for item in (self._get(doc, k) or []) if not (self._matches(item,v) if isinstance(item,dict) and isinstance(v,dict) else item == v)])
                    if "$unset" in update:
                        for k in update["$unset"]:
                            self._unset(doc, k)
                    result = MagicMock()
                    result.modified_count = 1
                    result.matched_count = 1
                    return result
            if upsert:
                new_doc = dict(filter)
                for k, v in update.get("$setOnInsert", {}).items():
                    self._set(new_doc, k, v)
                for k, v in update.get("$inc", {}).items():
                    self._set(new_doc, k, (self._get(new_doc, k) or 0) + v)
                if "$set" in update:
                    for k, v in update["$set"].items():
                        self._set(new_doc, k, v)
                for k, v in update.get("$addToSet", {}).items():
                    additions = v.get("$each", []) if isinstance(v, dict) and "$each" in v else [v]
                    unique = []
                    for item in additions:
                        if item not in unique:
                            unique.append(item)
                    self._set(new_doc, k, unique)
                for k, v in update.get("$push", {}).items():
                    self._set(new_doc, k, v.get("$each", []) if isinstance(v, dict) and "$each" in v else [v])
                if "_id" not in new_doc:
                    new_doc["_id"] = await self._next_id()
                doc_id = str(new_doc["_id"])
                self._docs[doc_id] = dict(new_doc)
                result = MagicMock()
                result.modified_count = 0
                result.matched_count = 0
                result.upserted_id = new_doc["_id"]
                return result
            result = MagicMock()
            result.modified_count = 0
            result.matched_count = 0
            return result

        async def replace_one(self, filter, document, upsert=False, **kwargs):
            from copy import deepcopy
            from types import SimpleNamespace
            for key, current in list(self._docs.items()):
                if self._matches(current, filter):
                    replacement=deepcopy(document)
                    replacement.setdefault('_id', current['_id'])
                    self._docs[key]=replacement
                    return SimpleNamespace(matched_count=1,modified_count=1,upserted_id=None)
            if upsert:
                inserted=await self.insert_one(deepcopy(document))
                return SimpleNamespace(matched_count=0,modified_count=0,upserted_id=inserted.inserted_id)
            return SimpleNamespace(matched_count=0,modified_count=0,upserted_id=None)

        async def update_many(self, filter: dict[str, Any], update: dict[str, Any], **kwargs) -> MagicMock:
            self._check_commerce_orders_guard(update)
            matched = 0
            modified = 0
            for doc in self._docs.values():
                if not self._matches(doc, filter):
                    continue
                matched += 1
                if "$set" in update:
                    for k, v in update["$set"].items():
                        self._set(doc, k, v)
                if "$inc" in update:
                    for k, v in update["$inc"].items():
                        self._set(doc, k, (self._get(doc, k) or 0) + v)
                for k, v in update.get("$pull", {}).items():
                    self._set(doc, k, [item for item in (self._get(doc, k) or []) if not (self._matches(item,v) if isinstance(item,dict) and isinstance(v,dict) else item == v)])
                modified += 1
            result = MagicMock()
            result.matched_count = matched
            result.modified_count = modified
            return result

        async def find_one_and_update(self, filter: dict[str, Any], update: dict[str, Any], **kwargs) -> dict[str, Any] | None:
            self._check_commerce_orders_guard(update)
            for doc_id, doc in list(self._docs.items()):
                if self._matches(doc, filter):
                    if "$set" in update:
                        for k, v in update["$set"].items():
                            self._set(doc, k, v)
                    if "$inc" in update:
                        for k, v in update["$inc"].items():
                            self._set(doc, k, (self._get(doc, k) or 0) + v)
                    if "$push" in update:
                        for k, v in update["$push"].items():
                            values = list(self._get(doc, k) or [])
                            values.extend(v.get("$each", []) if isinstance(v, dict) and "$each" in v else [v])
                            self._set(doc, k, values)
                    return dict(doc)
            if kwargs.get("upsert"):
                await self.update_one(filter, update, upsert=True)
                return await self.find_one(filter)
            return None

        async def find_one_and_delete(self, filter: dict[str, Any], **kwargs) -> dict[str, Any] | None:
            for doc_id, doc in list(self._docs.items()):
                if self._matches(doc, filter):
                    del self._docs[doc_id]
                    return dict(doc)
            return None

        async def delete_one(self, filter: dict[str, Any], **kwargs) -> MagicMock:
            for doc_id in list(self._docs.keys()):
                doc = self._docs[doc_id]
                if self._matches(doc, filter):
                    del self._docs[doc_id]
                    result = MagicMock()
                    result.deleted_count = 1
                    return result
            result = MagicMock()
            result.deleted_count = 0
            return result

        async def delete_many(self, filter: dict[str, Any]) -> MagicMock:
            ids_to_delete = []
            for doc_id, doc in list(self._docs.items()):
                if self._matches(doc, filter):
                    ids_to_delete.append(doc_id)
            for doc_id in ids_to_delete:
                del self._docs[doc_id]
            result = MagicMock()
            result.deleted_count = len(ids_to_delete)
            return result

        async def count_documents(self, filter: dict[str, Any]) -> int:
            count = 0
            for doc in self._docs.values():
                if self._matches(doc, filter):
                    count += 1
            return count

        async def create_index(self, keys, **kwargs) -> str:
            return "mock_index"

        async def drop(self) -> None:
            self._docs.clear()

        def __getitem__(self, name: str) -> "_MockMotorCollection":
            return self

    class _MockMotorDatabase:
        def __init__(self, name="mock"):
            self.name = name
            self._collections: dict[str, _MockMotorCollection] = {}

        def __getitem__(self, name: str) -> _MockMotorCollection:
            if name not in self._collections:
                self._collections[name] = _MockMotorCollection(name=name)
            return self._collections[name]

        def get_collection(self, name: str, **kwargs) -> _MockMotorCollection:
            return self[name]

        async def list_collection_names(self) -> list[str]:
            return list(self._collections.keys())

        async def create_collection(self, name: str, **kwargs) -> _MockMotorCollection:
            return self[name]

        async def drop(self) -> None:
            self._collections.clear()

    class _MockMotorClient:
        def __init__(self):
            self._databases: dict[str, _MockMotorDatabase] = {}

        def __getitem__(self, name: str) -> _MockMotorDatabase:
            if name not in self._databases:
                self._databases[name] = _MockMotorDatabase(name)
                self._databases[name].client = self
            return self._databases[name]

        def get_database(self, name: str) -> _MockMotorDatabase:
            return self[name]

        async def drop_database(self, name: str) -> None:
            self._databases.pop(name, None)

    mock_client = _MockMotorClient()

    class _MockSyncCursor:
        def __init__(self, docs):
            self.docs = [dict(doc) for doc in docs]

        def sort(self, key, direction=-1):
            import datetime as _dt

            def _sort_key(row):
                v = row.get(key)
                if v is None:
                    return _dt.datetime.min if direction == -1 else _dt.datetime.max
                if isinstance(v, _dt.datetime):
                    # Normalize to offset-naive UTC for comparison
                    if v.tzinfo is not None:
                        v = v.replace(tzinfo=None)
                    return v
                return v

            self.docs.sort(key=_sort_key, reverse=direction == -1)
            return self

        def limit(self, count):
            self.docs = self.docs[:count]
            return self

        def __iter__(self):
            return iter(self.docs)

    class _MockSyncCollection:
        def __init__(self, motor_collection):
            self.source = motor_collection

        @staticmethod
        def _get(doc, path):
            value = doc
            for part in path.split("."):
                if not isinstance(value, dict):
                    return None
                value = value.get(part)
            return value

        @staticmethod
        def _set(doc, path, value):
            target = doc
            parts = path.split(".")
            for part in parts[:-1]:
                target = target.setdefault(part, {})
            target[parts[-1]] = value

        def _matches(self, doc, query):
            for key, value in query.items():
                if key == "$or":
                    if not any(self._matches(doc, branch) for branch in value):
                        return False
                    continue
                if self._get(doc, key) != value:
                    return False
            return True

        def find_one(self, query=None, projection=None):
            for doc in self.source._docs.values():
                if not query or self._matches(doc, query):
                    result = dict(doc)
                    if projection:
                        for field, included in projection.items():
                            if included == 0:
                                result.pop(field, None)
                    return result
            return None

        def find(self, query=None, projection=None):
            return _MockSyncCursor(doc for doc in self.source._docs.values() if not query or self._matches(doc, query))

        def insert_one(self, document):
            doc = dict(document)
            doc.setdefault("_id", ObjectId())
            self.source._docs[str(doc["_id"])] = doc
            result = MagicMock()
            result.inserted_id = doc["_id"]
            return result

        def insert_many(self, documents):
            inserted_ids = [self.insert_one(document).inserted_id for document in documents]
            result = MagicMock()
            result.inserted_ids = inserted_ids
            return result

        def delete_one(self, query):
            for doc_id in list(self.source._docs.keys()):
                doc = self.source._docs[doc_id]
                if self._matches(doc, query):
                    del self.source._docs[doc_id]
                    result = MagicMock()
                    result.deleted_count = 1
                    return result
            result = MagicMock()
            result.deleted_count = 0
            return result

        def delete_many(self, query):
            deleted_count = 0
            for doc_id in list(self.source._docs.keys()):
                if self._matches(self.source._docs[doc_id], query):
                    del self.source._docs[doc_id]
                    deleted_count += 1
            result = MagicMock()
            result.deleted_count = deleted_count
            return result

        def count_documents(self, query):
            return sum(
                1
                for doc in self.source._docs.values()
                if not query or self._matches(doc, query)
            )

        def replace_one(self, query, document, upsert=False):
            existing = next((key for key, doc in self.source._docs.items() if self._matches(doc, query)), None)
            doc = dict(document)
            if existing is None:
                if not upsert:
                    return MagicMock(matched_count=0)
                doc.setdefault("_id", ObjectId())
                existing = str(doc["_id"])
            else:
                doc.setdefault("_id", self.source._docs[existing].get("_id", ObjectId()))
            self.source._docs[existing] = doc
            return MagicMock(matched_count=1)

        def update_one(self, query, update, upsert=False, **kwargs):
            row = self.find_one(query)
            inserted_id = None
            if row is None and upsert:
                row = dict(query)
                row.setdefault("_id", ObjectId())
                inserted_id = row["_id"]
                self.source._docs[str(row["_id"])] = row
            if row is None:
                result = MagicMock()
                result.modified_count = 0
                result.matched_count = 0
                return result
            for path, value in update.get("$setOnInsert", {}).items():
                if inserted_id is not None:
                    self._set(row, path, value)
            for path, value in update.get("$set", {}).items():
                self._set(row, path, value)
            for path, value in update.get("$inc", {}).items():
                self._set(row, path, (self._get(row, path) or 0) + value)
            self.source._docs[str(row["_id"])] = row
            result = MagicMock()
            result.modified_count = 1
            result.matched_count = 1
            result.upserted_id = inserted_id
            return result

        def find_one_and_update(self, query, update, upsert=False, **kwargs):
            from copy import deepcopy
            before = deepcopy(self.find_one(query))
            result = self.update_one(query, update, upsert=upsert)
            if not result.matched_count:
                return None
            if not kwargs.get('return_document', False):
                return before
            # CAS updates can change the version included in the original
            # filter. MongoDB returns the matched row, not a new query result.
            identity = before['_id'] if before is not None else result.upserted_id
            return self.find_one({'_id': identity})

        def create_index(self, *args, **kwargs):
            return kwargs.get("name", "mock_index")

    class _MockSyncDatabase:
        def __init__(self, motor_database, name="mock"):
            self.source = motor_database
            self.name = name

        def __getitem__(self, name):
            return _MockSyncCollection(self.source[name])

        def list_collection_names(self):
            return list(self.source._collections.keys())

        def create_collection(self, name, **kwargs):
            return self[name]

    class _MockSyncClient:
        def __getitem__(self, name):
            return _MockSyncDatabase(mock_client[name], name)

        def list_database_names(self):
            return list(mock_client._databases.keys())

        def drop_database(self, name):
            mock_client._databases.pop(name, None)

    mock_sync_client = _MockSyncClient()

    def mock_get_motor_client(mongo_url: str) -> _MockMotorClient:
        return mock_client

    def mock_get_runtime_motor_database(settings, *, database_name=None):
        resolved_db_name = database_name or settings.runtime_mongo_db
        return mock_client[resolved_db_name]

    def mock_get_runtime_mongo_database(settings, *, database_name=None):
        resolved_db_name = database_name or settings.runtime_mongo_db
        return _MockSyncDatabase(mock_client[resolved_db_name], resolved_db_name)

    mock_get_motor_client.cache_clear = lambda: None

    monkeypatch.setattr("app.db.mongo.get_motor_client", mock_get_motor_client)
    mock_get_mongo_client = lambda url: mock_sync_client
    mock_get_mongo_client.cache_clear = lambda: None
    monkeypatch.setattr("app.db.mongo.get_mongo_client", mock_get_mongo_client)
    monkeypatch.setattr("app.db.mongo.get_runtime_motor_database", mock_get_runtime_motor_database)
    monkeypatch.setattr("app.db.mongo.get_runtime_mongo_database", mock_get_runtime_mongo_database)
    # The Hotel resolver holds its own imported alias. Rebind that underlying
    # resolver too, so repeated/parametrized clients use this test's database
    # and transaction-capable client rather than an earlier fixture's store.
    monkeypatch.setattr("app.db.hotel_scope.raw_database", mock_get_runtime_motor_database)
    # Hotel modules loaded by an earlier test retain imported resolver aliases.
    # Rebind them to this fixture's isolated store on every test invocation.
    import sys
    for name, module in list(sys.modules.items()):
        if name == "app.api.routes.mobile_workspace":
            # Restaurant writes use the Hotel resolver, while shared route
            # context reads use this alias. Keep both on this test's store.
            monkeypatch.setattr(module, "get_runtime_motor_database", mock_get_runtime_motor_database)
        if name == "app.api.routes.auth.customer_auth" and hasattr(module, "get_runtime_mongo_database"):
            # Customer login/register must use the same fresh store as owned
            # Travel routes, even when auth was imported by an earlier test.
            monkeypatch.setattr(module, "get_runtime_mongo_database", mock_get_runtime_mongo_database)
        if name.startswith(("app.repositories.kalp_hotel.", "app.services.kalp_hotel.", "app.api.routes.media.hotel", "app.api.routes.media.routes", "app.api.routes.cms.billing_documents")) and hasattr(module, "get_runtime_motor_database"):
            monkeypatch.setattr(module, "get_runtime_motor_database", mock_get_runtime_motor_database)
    # Modules that import the database resolver directly retain a local alias;
    # patch those aliases so commerce tests never reach a developer/live Mongo.
    for module in (
        "app.repositories.base",
        "app.repositories.commerce.cart",
        "app.repositories.commerce.provider",
        "app.services.commerce.overview",
        "app.services.commerce_cart",
        "app.services.commerce_checkout",
        "app.services.commerce_inventory",
        "app.services.commerce_order_lifecycle",
        "app.services.commerce_payment_events",
        "app.services.commerce_shipping",
        "app.services.cms_features",
        "app.services.media_assets",
    ):
        monkeypatch.setattr(f"{module}.get_runtime_motor_database", mock_get_runtime_motor_database)
    monkeypatch.setattr("app.services.platform.get_runtime_mongo_database", mock_get_runtime_mongo_database)
    monkeypatch.setattr(
        "app.services.capabilities.get_runtime_mongo_database",
        mock_get_runtime_mongo_database,
    )
    monkeypatch.setattr(
        "app.services.publishing.get_runtime_mongo_database",
        mock_get_runtime_mongo_database,
    )
    monkeypatch.setattr(
        "app.services.page_revisions.get_runtime_mongo_database",
        mock_get_runtime_mongo_database,
    )
    monkeypatch.setattr("app.api.routes.publishing.standalone_pages.get_runtime_mongo_database", mock_get_runtime_mongo_database)
    monkeypatch.setattr("app.api.routes.v2.get_runtime_mongo_database", mock_get_runtime_mongo_database)
    monkeypatch.setattr(
        "app.api.routes.kcp.get_runtime_mongo_database",
        mock_get_runtime_mongo_database,
    )
    monkeypatch.setattr("app.db.mongo.get_runtime_motor_client_only", lambda settings: mock_client)

    return mock_client


@pytest.fixture
def transactional_mongo(mock_mongo, monkeypatch):
    """Opt-in transaction fixture; production topology guards remain unchanged."""
    from copy import deepcopy
    from types import SimpleNamespace

    async def command(value, **kwargs):
        if value == "hello":
            return {"ok": 1, "setName": "fixture", "maxWireVersion": 21,
                    "logicalSessionTimeoutMinutes": 30, "isWritablePrimary": True}
        return {"featureCompatibilityVersion": {"version": "7.0"}}

    class Transaction:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        def start_transaction(self):
            class Atomic:
                async def __aenter__(self):
                    self.snapshot = {(name, collection): deepcopy(store._docs)
                                     for name, database in mock_mongo._databases.items()
                                     for collection, store in database._collections.items()}
                    return self

                async def __aexit__(self, error_type, error, traceback):
                    if error_type:
                        for name, database in mock_mongo._databases.items():
                            for collection, store in database._collections.items():
                                store._docs = self.snapshot.get((name, collection), {})
                    return False
            return Atomic()

        async def with_transaction(self, callback):
            snapshot = {(name, collection): deepcopy(store._docs)
                        for name, database in mock_mongo._databases.items()
                        for collection, store in database._collections.items()}
            try:
                return await callback(self)
            except Exception:
                for name, database in mock_mongo._databases.items():
                    for collection, store in database._collections.items():
                        store._docs = snapshot.get((name, collection), {})
                raise

    async def start_session():
        return Transaction()

    monkeypatch.setattr(mock_mongo, "admin", SimpleNamespace(command=command), raising=False)
    monkeypatch.setattr(mock_mongo, "start_session", start_session, raising=False)
    return mock_mongo


async def _run_sync_inline(func, *args, **kwargs):
    return func(*args, **kwargs)


class ApiTestClient:
    def __init__(self, app) -> None:
        self.app = app
        self._runner = asyncio.Runner()
        self._client = self._runner.run(self._create_client())

    async def _create_client(self) -> httpx.AsyncClient:
        transport = httpx.ASGITransport(app=self.app)
        return httpx.AsyncClient(
            transport=transport,
            base_url="http://testserver",
            cookies=httpx.Cookies(),
        )

    async def _request_async(self, method: str, url: str, **kwargs) -> httpx.Response:
        response = await self._client.request(method, url, **kwargs)
        await response.aread()
        return response

    def request(self, method: str, url: str, *args, **kwargs) -> httpx.Response:
        return self._runner.run(self._request_async(method, url, **kwargs))

    def get(self, url: str, *args, **kwargs) -> httpx.Response:
        return self.request("GET", url, *args, **kwargs)

    def post(self, url: str, *args, **kwargs) -> httpx.Response:
        return self.request("POST", url, *args, **kwargs)

    def put(self, url: str, *args, **kwargs) -> httpx.Response:
        return self.request("PUT", url, *args, **kwargs)

    def patch(self, url: str, *args, **kwargs) -> httpx.Response:
        return self.request("PATCH", url, *args, **kwargs)

    def delete(self, url: str, *args, **kwargs) -> httpx.Response:
        return self.request("DELETE", url, *args, **kwargs)

    def close(self) -> None:
        self._runner.run(self._client.aclose())
        self._runner.close()


def _resolve_test_mongo_url() -> str:
    # First, check if explicitly provided in environment
    direct_env = (
        os.environ.get("KALP_MONGO_URL")
        or os.environ.get("KALPZERO_RUNTIME_MONGO_URL")
        or os.environ.get("KALPZERO_MONGO_URL")
    )
    if direct_env:
        return direct_env
    
    # Otherwise, default to localhost for tests to ensure hermeticity and drop permissions.
    # We do NOT use Settings() here because it might load a remote production/staging URL from .env
    return "mongodb://localhost:27017"


def _set_default_env(db_path: Path) -> None:
    os.environ["KALP_ENV"] = "test"
    # Audit contract tests inspect persisted events, independent of developer defaults.
    os.environ["KALPZERO_ENABLE_AUDIT_EVENTS"] = "true"
    os.environ["KALP_PROVISIONING_PROFILE"] = "non-production"
    os.environ["KALP_ENVIRONMENT_ID"] = "checkpoint-c-test"
    os.environ["KALPZERO_ALLOW_MAGIC_LOGIN"] = "false"
    os.environ["KALPZERO_APP_NAME"] = "KalpZero Enterprise API Test"
    os.environ["KALPZERO_REGION"] = "in"
    os.environ["KALP_JWT_SECRET"] = "test-secret-value-with-32-characters!!"
    os.environ["KALP_ENCRYPTION_KEY"] = "test-encryption-key-with-32-chars!"
    # Each client fixture clears SQLAlchemy's engine caches, so a StaticPool
    # in-memory database preserves isolation without rebuilding the complete
    # schema on a filesystem-backed SQLite database for every test.
    os.environ["KALP_CONTROL_DATABASE_URL"] = "sqlite:///:memory:"
    # Never inherit a developer/staging/production Mongo target in tests. The
    # autouse Mongo fixture replaces all clients, and localhost is a second
    # fail-safe if a new import path is missed.
    os.environ["KALP_MONGO_URL"] = "mongodb://localhost:27017"
    # Exercise the same runtime-document adapter used in production. The test
    # Mongo fixture supplies isolated sync and async in-memory implementations.
    os.environ["KALPZERO_RUNTIME_DOC_STORE_MODE"] = "mongo"
    os.environ["KALPZERO_RUNTIME_MONGO_DB"] = "kalpzero_runtime_test"
    os.environ["KALPZERO_AI_MONGO_DB"] = "kalpzero_ai_test"
    os.environ["KALP_REDIS_URL"] = "redis://localhost:6379/0"
    os.environ["KALPZERO_PUBLIC_WEB_URL"] = "http://localhost:3000"
    os.environ["KALPZERO_PUBLIC_API_URL"] = "http://localhost:8000"
    os.environ["KALPZERO_SWAGGER_AUTH_ENABLED"] = "false"
    # Override repo-root automation secrets so tests stay hermetic unless a
    # specific test opts back in with monkeypatch.
    os.environ["KALPZERO_GITHUB_TOKEN"] = ""
    os.environ["KALPZERO_GITHUB_REPO_OWNER"] = ""
    os.environ["KALPZERO_GITHUB_TEMPLATE_OWNER"] = ""
    os.environ["KALPZERO_GITHUB_TEMPLATE_REPO"] = ""
    os.environ["KALPZERO_GITHUB_REPO_PREFIX"] = "kalp-biz"
    os.environ["KALPZERO_GITHUB_DEFAULT_BRANCH"] = "main"
    os.environ["KALPZERO_WEBSITE_REPO_PRIVATE"] = "true"
    os.environ["KALPZERO_VERCEL_TOKEN"] = ""
    os.environ["KALPZERO_VERCEL_TEAM_ID"] = ""
    os.environ["KALPZERO_VERCEL_TEAM_SLUG"] = ""
    os.environ["KALPZERO_VERCEL_PROJECT_PREFIX"] = "kalp-biz"
    os.environ["KALPZERO_VERCEL_ROOT_DIRECTORY"] = ""
    os.environ["KALPZERO_VERCEL_INSTALL_COMMAND"] = ""
    os.environ["KALPZERO_VERCEL_BUILD_COMMAND"] = ""
    os.environ["KALPZERO_VERCEL_OUTPUT_DIRECTORY"] = ""


def pytest_sessionstart(session) -> None:
    """Force hermetic stores before any test fixture can resolve Settings."""
    _set_default_env(Path("kalp-business-api-pytest-isolated.db"))
    get_settings.cache_clear()
    clear_db_caches()
    clear_mongo_cache()
    clear_redis_cache()
    settings = get_settings()
    if settings.database_url != "sqlite:///:memory:":
        raise RuntimeError("Pytest refused a non-isolated Kalp control database")
    init_db(settings)


def _redact_headers(headers: dict[str, object] | None) -> dict[str, object]:
    if not headers:
        return {}

    redacted: dict[str, object] = {}
    for key, value in headers.items():
        if key.lower() == "authorization" and isinstance(value, str) and len(value) > 20:
            redacted[key] = f"{value[:16]}..."
        else:
            redacted[key] = value
    return redacted


def _attach_verbose_http_logging(test_client: ApiTestClient) -> None:
    if os.environ.get("KALPZERO_TEST_VERBOSE_HTTP") != "1":
        return

    original_request = test_client.request

    def verbose_request(method: str, url: str, *args, **kwargs):
        print(f"\n>>> {method.upper()} {url}")
        if kwargs.get("params"):
            print("params:", json.dumps(kwargs["params"], indent=2, default=str))
        if kwargs.get("headers"):
            print("headers:", json.dumps(_redact_headers(kwargs["headers"]), indent=2, default=str))
        if "json" in kwargs and kwargs["json"] is not None:
            print("json:", json.dumps(kwargs["json"], indent=2, default=str))

        response = original_request(method, url, *args, **kwargs)

        print(f"<<< {response.status_code} {url}")
        content_type = response.headers.get("content-type", "")
        if "application/json" in content_type:
            try:
                print(json.dumps(response.json(), indent=2, default=str))
            except ValueError:
                print(response.text)
        else:
            body = response.text
            if len(body) > 1200:
                body = f"{body[:1200]}... [truncated]"
            print(body)

        return response

    test_client.request = verbose_request  # type: ignore[method-assign]


@pytest.fixture
def client(tmp_path: Path, monkeypatch) -> ApiTestClient:
    db_path = tmp_path / "kalp-business-api-test.db"
    _set_default_env(db_path)
    get_settings.cache_clear()
    clear_db_caches()
    clear_mongo_cache()
    clear_redis_cache()

    # Python 3.13 currently deadlocks on FastAPI's in-process threadpool path
    # when sync route handlers are exercised via the test transport.
    fastapi.routing.run_in_threadpool = _run_sync_inline
    fastapi.dependencies.utils.run_in_threadpool = _run_sync_inline
    starlette.concurrency.run_in_threadpool = _run_sync_inline

    from app.main import create_app
    from app.logging.audit_queue import AuditBatchQueue

    # Each test owns its event loop and database; never reuse a prior loop's queue.
    audit_queue = AuditBatchQueue()
    # StaticPool shares one SQLite connection across sessions. Queue HTTP audit
    # events until teardown instead of committing from a second thread during
    # an API transaction. Domain audit writes still run in each request.
    monkeypatch.setattr(audit_queue, "start", lambda: None)
    monkeypatch.setattr("app.logging.audit_queue.audit_batch_queue", audit_queue)
    monkeypatch.setattr("app.logging.logger.audit_batch_queue", audit_queue)

    settings = get_settings()
    app = create_app()
    init_db(settings)

    # The production catalog is migration-owned. Include its lookup tables
    # only in the guarded in-memory client so permission checks reach the route.
    if settings.database_url == "sqlite:///:memory:" and os.environ.get("KALP_ENV") == "test":
        from app.db.models import CatalogVerticalModel, CatalogModuleModel
        from app.services.catalog_cache import invalidate_db_catalog_cache
        with get_session_factory(settings.database_url)() as catalog_db:
            for model in (CatalogVerticalModel, CatalogModuleModel):
                model.__table__.create(catalog_db.get_bind(), checkfirst=True)
        invalidate_db_catalog_cache()

    # Seed platform_control and default agency for tests
    session_factory = get_session_factory(settings.database_url)
    with session_factory() as session:
        agency = session.get(AgencyModel, "kalpzero-agency")
        if not agency:
            agency = AgencyModel(
                id="kalpzero-agency",
                slug="kalpzero-agency",
                name="KalpZero Agency",
                region="in",
                owner_user_id="founder@kalpzero.com",
                hashed_password=_test_password_hash(),
            )
            session.add(agency)
        
        platform_tenant = session.get(TenantModel, "platform_control")
        if not platform_tenant:
            platform_tenant = TenantModel(
                id="platform_control",
                agency_id="kalpzero-agency",
                slug="platform-control",
                display_name="Platform Control",
                infra_mode="shared",
                vertical_packs="platform",
            )
            session.add(platform_tenant)

        role_names = ["platform_admin", "tenant_admin", "customer", "agency", "agency_admin"]
        for role_name in role_names:
            existing = session.scalar(
                select(RolesList).where(RolesList.role_name == role_name)
            )
            if not existing:
                session.add(RolesList(role_name=role_name))
        session.commit()

    session_factory = get_session_factory(settings.database_url)

    async def override_get_db_session():
        session = session_factory()
        try:
            yield session
        finally:
            session.close()

    async def override_get_settings():
        return get_settings()

    app.dependency_overrides[get_db_session] = override_get_db_session
    app.dependency_overrides[get_settings] = override_get_settings

    test_client = ApiTestClient(app)
    _attach_verbose_http_logging(test_client)
    yield test_client
    test_client._runner.run(audit_queue.stop())
    test_client.close()

    # Newer FastAPI versions cache dependency callables, including each app's
    # documentation closures. Those closures retain the complete finished app.
    # Clear only test-process classification caches after this fixture closes.
    import fastapi.dependencies.models as dependency_models
    for name in ('_is_gen_callable_cached', '_is_async_gen_callable_cached', '_is_coroutine_callable_cached'):
        clear = getattr(getattr(dependency_models, name, None), 'cache_clear', None)
        if clear is not None:
            clear()

    get_settings.cache_clear()
    clear_db_caches()
    clear_mongo_cache()
    clear_redis_cache()


@pytest.fixture
def db_session() -> Generator:
    settings = get_settings()
    if settings.database_url != "sqlite:///:memory:" or os.environ.get("KALP_ENV") != "test":
        raise RuntimeError(
            "Refusing to run db_session tests outside the isolated in-memory test database"
        )
    session_factory = get_session_factory(settings.database_url)
    session = session_factory()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture(autouse=True)
def mock_openai_client_none(monkeypatch):
    import app.core.openai_client
    monkeypatch.setattr("app.core.openai_client.get_openai_client", lambda: None)
    monkeypatch.setattr("app.services.website_workspace.get_openai_client", lambda: None)
