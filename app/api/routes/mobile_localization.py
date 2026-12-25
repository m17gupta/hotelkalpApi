"""Canonical business language preferences. English remains an enabled fallback."""
from copy import deepcopy
from datetime import UTC, datetime
from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError
from app.api.routes.mobile_branding import context, require
from app.core.config import get_settings
from app.db.mongo import get_runtime_mongo_database
from app.services.blueprint_v2 import migrate_v1_to_v2

router = APIRouter()
LANGUAGES = [{'code': 'en', 'name': 'English','direction':'ltr'}, {'code': 'hi', 'name': 'हिन्दी','direction':'ltr'}, {'code': 'hr', 'name': 'Hrvatski','direction':'ltr'}, {'code':'ar','name':'العربية (الإمارات)','direction':'rtl','formatLocale':'ar-AE'}, {'code':'zh-Hant','name':'繁體中文','direction':'ltr','formatLocale':'zh-TW'}]


def language_view(row):
    config = row.get('localization') or {}
    enabled = ['en']
    for item in config.get('languages') or []:
        code = item if isinstance(item, str) else item.get('code')
        if code and (isinstance(item, str) or item.get('enabled', True)) and code not in enabled:
            enabled.append(code)
    default = config.get('defaultLanguage') or 'en'
    if default not in enabled: enabled.append(default)
    configured = bool(config.get('defaultLanguage') or config.get('languages'))
    return {'version': (row.get('metadata') or {}).get('blueprintVersion'), 'configured': configured, 'defaultLanguage': default,
            'enabledLanguages': enabled, 'fallbackLanguage': 'en', 'availableLanguages': LANGUAGES,
            'dateFormat': config.get('dateFormat') or 'DD/MM/YYYY', 'timezone': config.get('timezone') or 'UTC'}


class LanguageEdit(BaseModel):
    model_config = ConfigDict(extra='forbid')
    version: int | None = Field(default=None, ge=1)
    initialize: bool = False
    defaultLanguage: str = Field(min_length=2, max_length=35)
    enabledLanguages: list[str] = Field(min_length=1, max_length=50)


def updated_localization(current, payload):
    previous = current.get('localization') or {}
    existing = {item if isinstance(item, str) else item.get('code') for item in previous.get('languages') or []}
    allowed = existing | {item['code'] for item in LANGUAGES} | {previous.get('defaultLanguage', 'en')}
    enabled = list(dict.fromkeys(['en', *payload.enabledLanguages]))
    if any(code not in allowed for code in enabled) or payload.defaultLanguage not in enabled:
        raise HTTPException(422, 'Choose an enabled business language. English is always available.')
    config = deepcopy(previous)
    items = {item if isinstance(item, str) else item['code']: {'code': item} if isinstance(item, str) else deepcopy(item)
             for item in previous.get('languages') or [] if isinstance(item, str) or item.get('code')}
    for code in enabled: items.setdefault(code, {'code': code})
    for code, item in items.items(): item['enabled'] = code in enabled
    config.update(defaultLanguage=payload.defaultLanguage, languages=list(items.values()))
    return config


@router.get('/localization')
async def read_languages(response: Response, scope=Depends(context)):
    _, tenant, db = scope
    row = await db['business_blueprints_v2'].find_one({'tenant.id': str(tenant.id)}, {'localization': 1, 'metadata.blueprintVersion': 1})
    response.headers['Cache-Control'] = 'private, no-store'
    return language_view(row or {})


@router.put('/localization')
def save_languages(payload: LanguageEdit, scope=Depends(context)):
    session, tenant, _ = scope
    require(session, 'publishing.blueprints.manage')
    db = get_runtime_mongo_database(get_settings(), database_name=tenant.mongo_db_name)
    collection = db['business_blueprints_v2']
    tenant_id = str(tenant.id)
    current = collection.find_one({'tenant.id': tenant_id})
    now = datetime.now(UTC)
    if not current:
        if payload.version is not None or not payload.initialize:
            raise HTTPException(409, 'Reload language settings before the first save.')
        # Never create a parallel record beside a blueprint bound to another identity.
        if collection.find_one({}, {'_id': 1}):
            raise HTTPException(409, 'An existing business profile needs its tenant identity reconciled before saving.')
        # Registry identity only: a language save must not invent financial/location values.
        vertical = getattr(tenant, 'vertical_packs', None) or getattr(tenant, 'business_type', None) or ''
        packs = [part.strip() for part in str(vertical).split(',') if part.strip()]
        current = {'tenant': {'id': tenant_id, 'slug': tenant.slug},
                   'business': {'name': tenant.display_name, 'businessType': getattr(tenant, 'business_type', None)},
                   'platform': {'packs': ['commerce' if p in ('ecommerce', 'e-commerce') else p for p in packs]},
                   'localization': {'defaultCurrency': '', 'timezone': '', 'country': '', 'currencies': []}}
        current['localization'] = updated_localization(current, payload)
        current['metadata'] = {**current.get('metadata', {}), 'schemaVersion': '2.0.0', 'blueprintVersion': 1, 'status': 'incomplete'}
        current['audit'] = {**current.get('audit', {}), 'updatedAt': now, 'updatedBy': str(session.user_id)}
        # Deterministic identity and the canonical unique index make concurrent first saves safe.
        current['_id'] = f'business:{tenant_id}'
        collection.create_index('tenant.id', unique=True, name='uq_blueprint_v2_tenant')
        try:
            collection.insert_one(current)
        except DuplicateKeyError as error:
            raise HTTPException(409, 'Business settings changed. Reload before saving.') from error
        saved = current
        action = 'business.localization.initialized'
    else:
        version = (current.get('metadata') or {}).get('blueprintVersion')
        if payload.version is None or version != payload.version:
            raise HTTPException(409, 'Business settings changed. Reload before saving.')
        value = updated_localization(current, payload)
        saved = collection.find_one_and_update({'tenant.id': tenant_id, 'metadata.blueprintVersion': payload.version},
            {'$set': {'localization': value, 'metadata.blueprintVersion': payload.version + 1, 'audit.updatedAt': now, 'audit.updatedBy': str(session.user_id)}}, return_document=ReturnDocument.AFTER)
        if not saved:
            raise HTTPException(409, 'Business settings changed. Reload before saving.')
        db['business_blueprint_history'].insert_one({**{key: value for key, value in current.items() if key != '_id'}, 'recordedAt': now, 'recordedBy': str(session.user_id)})
        action = 'business.localization.updated'
    db['business_audit_events'].insert_one({'tenantId': tenant_id, 'actorId': str(session.user_id), 'action': action, 'section': 'localization', 'fromVersion': payload.version, 'toVersion': saved['metadata']['blueprintVersion'], 'createdAt': now})
    return language_view(saved)
