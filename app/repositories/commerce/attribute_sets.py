from typing import Any
from sqlalchemy.orm import Session

from app.repositories.base import MongoRepository
from app.models.commerce.attribute_sets import CommerceAttributeSet
from app.core.config import get_settings
from app.db import mongo as mongo_db
from fastapi import HTTPException
from bson import ObjectId
import re


def validate_declarations(attributes, previous=()):
    old={item['key']:item for item in previous}
    seen=set();result=[]
    for item in attributes:
        key=item['key']
        if key in seen or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,119}',key): raise HTTPException(422,'Attribute codes must be unique stable keys with letters, numbers, dots, underscores or hyphens.')
        seen.add(key)
        prior=old.get(key)
        options=item.get('options') or []
        if len(options)>200 or len(options)!=len(set(options)) or any(not value.strip() or len(value)>255 for value in options): raise HTTPException(422,'Use up to 200 distinct, non-empty attribute values.')
        if prior and (item['type']!=prior['type'] or not set(prior.get('options') or [])<=set(options)): raise HTTPException(409,'Existing attribute types and values are preserved. Add values or disable an attribute instead.')
        result.append({**(prior or {}),**item,'id':(prior or {}).get('id') or str(ObjectId())})
    if set(old)-seen: raise HTTPException(409,'Existing attribute codes cannot be removed. Disable the attribute to retain product history.')
    return result


DEFAULT_PRODUCT_TYPES = [
    {
        "id": "standard-simple",
        "key": "simple",
        "label": "Simple product",
        "description": "One product with one SKU, price and stock record.",
        "behavior": "simple",
    },
    {
        "id": "standard-variant",
        "key": "variant",
        "label": "Configurable product",
        "description": "One product with options such as size or colour and multiple SKUs.",
        "behavior": "variant",
    },
    {
        "id": "standard-catalog",
        "key": "catalog",
        "label": "Catalog-only product",
        "description": "A visible product or service without authoritative stock or checkout pricing.",
        "behavior": "catalog",
    },
]


def _attribute_id(value: Any) -> str:
    if isinstance(value, dict):
        return str(value.get("attributeId") or value.get("attribute_id") or value.get("id") or "")
    return str(value or "")


async def attribute_authoring_context(*, db_name: str) -> dict[str, Any]:
    import asyncio

    database = mongo_db.get_runtime_motor_database(get_settings(), database_name=db_name)
    raw_sets, raw_attributes, raw_product_types = await asyncio.gather(
        database["commerce_attribute_sets"].find({}).to_list(length=1000),
        database["commerce_attributes"].find({}).to_list(length=1000),
        database["commerce_product_types"]
        .find({"status": {"$ne": "inactive"}})
        .sort("displayOrder", 1)
        .to_list(length=500),
    )
    product_types = [
        {
            "id": str(item["_id"]),
            "key": item.get("key"),
            "label": item.get("label") or item.get("name") or item.get("key"),
            "description": item.get("description"),
            "behavior": item.get("behavior") or item.get("key"),
        }
        for item in raw_product_types
        if item.get("key")
    ] or DEFAULT_PRODUCT_TYPES
    attribute_lookup = {str(item["_id"]): item for item in raw_attributes}
    incompatible_set_ids: list[str] = []
    hydrated_sets: list[dict[str, Any]] = []
    for raw_set in raw_sets:
        declarations = raw_set.get("attributes") or raw_set.get("attribute_ids") or []
        hydrated_attributes = []
        for declaration in declarations:
            identifier = _attribute_id(declaration)
            definition = attribute_lookup.get(identifier)
            if definition is None and isinstance(declaration, dict) and (
                declaration.get("key") or declaration.get("label")
            ):
                definition = declaration
            if definition is None:
                continue
            hydrated_attributes.append({
                "id": str(definition.get("_id") or definition.get("id") or identifier),
                "key": definition.get("key") or definition.get("name"),
                "label": definition.get("label") or definition.get("name") or definition.get("key"),
                "type": definition.get("type") or "text",
                "options": list(definition.get("options") or []),
                "enabled": definition.get("enabled", True),
                "required": (
                    declaration.get("required", definition.get("required", False))
                    if isinstance(declaration, dict)
                    else definition.get("required", False)
                ),
                "filterable": definition.get("filterable", False),
                "variantAxis": definition.get("variantAxis", False),
                "position": declaration.get("position", 0) if isinstance(declaration, dict) else 0,
            })
        if declarations and len(hydrated_attributes) != len(declarations):
            incompatible_set_ids.append(str(raw_set["_id"]))
        hydrated_sets.append({
            "id": str(raw_set["_id"]),
            "_id": str(raw_set["_id"]),
            "key": raw_set.get("key") or raw_set.get("slug") or str(raw_set["_id"]),
            "name": raw_set.get("name") or "Unnamed attribute set",
            "appliesTo": raw_set.get("appliesTo") or "product",
            "description": raw_set.get("description"),
            "attributes": sorted(hydrated_attributes, key=lambda item: item["position"]),
            "vertical_bindings": list(raw_set.get("vertical_bindings") or []),
            "status": raw_set.get("status") or "active",
            "locked": raw_set.get("locked") is not False,
            "createdAt": raw_set.get("createdAt"),
            "updatedAt": raw_set.get("updatedAt"),
        })
    state = (
        "empty"
        if not raw_sets and not raw_attributes
        else "structurally_incompatible"
        if incompatible_set_ids
        else "ready"
    )
    return {
        "attributeSets": hydrated_sets,
        "productTypes": product_types,
        "diagnostics": {
            "state": state,
            "database": db_name,
            "collections": {
                "commerce_attribute_sets": len(raw_sets),
                "commerce_attributes": len(raw_attributes),
                "commerce_product_types": len(raw_product_types),
            },
            "productTypeSource": "database" if raw_product_types else "platform_defaults",
            "incompatibleAttributeSetIds": incompatible_set_ids,
        },
    }


async def list_attribute_sets(db: Session, *, tenant_slug: str, db_name: str) -> list[dict[str, Any]]:
    return (await attribute_authoring_context(db_name=db_name))["attributeSets"]


async def create_attribute_set(db: Session, *, tenant_slug: str, db_name: str, **data: Any) -> dict[str, Any]:
    repo = MongoRepository(db_name, CommerceAttributeSet)
    if await repo._col().find_one({'key':data.get('key')}): raise HTTPException(409,'This attribute-set code is already in use.')
    data['attributes']=validate_declarations(data.get('attributes') or [])
    item = await repo.create(data)
    return item.model_dump(by_alias=True)


async def update_attribute_set(
    db: Session, *, db_name: str, tenant_slug: str, actor_user_id: str, attribute_set_id: str, **data: Any
) -> dict[str, Any] | None:
    repo = MongoRepository(db_name, CommerceAttributeSet)
    current=next((row for row in (await attribute_authoring_context(db_name=db_name))['attributeSets'] if row['id']==attribute_set_id),None)
    if not current: raise HTTPException(404,'Attribute set not found in this business.')
    administrator = data.pop("administrator", False)
    if not administrator and (current['locked'] or 'locked' in data):
        raise HTTPException(403, 'An administrator has locked these attributes.')
    if not administrator and any(not row.get('enabled', True) for row in data.get('attributes') or []):
        raise HTTPException(403, 'Only an administrator may disable attributes.')
    if data.get('key',current['key'])!=current['key']: raise HTTPException(409,'The attribute-set code is stable and cannot be changed.')
    if data.get('attributes') is not None: data['attributes']=validate_declarations(data['attributes'],current['attributes'])
    # Protect the lock and preserve values added concurrently.
    raw = await repo._col().find_one({'_id': repo._to_object_id(attribute_set_id)})
    if not raw or raw.get('updatedAt') != current.get('updatedAt'):
        raise HTTPException(409, 'Refresh this attribute set before saving.')
    from datetime import UTC, datetime
    changed = await repo._col().update_one(
        {'_id': raw['_id'], 'locked': raw.get('locked'), 'updatedAt': raw.get('updatedAt')},
        {'$set': {**data, 'updatedAt': datetime.now(UTC), 'updatedBy': str(actor_user_id)}})
    if not changed.matched_count:
        raise HTTPException(409, 'Refresh this attribute set before saving.')
    item = await repo.get(attribute_set_id)
    return item.model_dump(by_alias=True) if item else None


async def delete_attribute_set(
    db: Session, *, db_name: str, tenant_slug: str, actor_user_id: str, attribute_set_id: str
) -> bool:
    repo = MongoRepository(db_name, CommerceAttributeSet)
    current = await repo.get(attribute_set_id)
    if not current:
        raise HTTPException(404, 'Attribute set not found.')
    refs = [attribute_set_id, repo._to_object_id(attribute_set_id), current.key or attribute_set_id]
    for collection in ('commerce_products', 'commerce_categories'):
        if await repo._db()[collection].find_one({'$or': [
            {'attributeSetIds': {'$in': refs}}, {'options.attributeSetId': {'$in': refs}}
        ]}):
            raise HTTPException(409, 'This set is used by a product or category.')
    return await repo.delete(attribute_set_id)


async def bulk_import_attribute_sets(*, db_name: str, payload: list[dict[str, Any]]) -> list[dict[str, Any]]:
    repo = MongoRepository(db_name, CommerceAttributeSet)
    for row in payload:
        row['attributes'] = validate_declarations(row.get('attributes') or [])
    items = await repo.create_many(payload)
    return [item.model_dump(by_alias=True) for item in items]
