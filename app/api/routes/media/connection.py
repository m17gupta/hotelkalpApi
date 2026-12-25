"""Storage configuration belongs to the selected business, across verticals."""
from datetime import UTC, datetime
from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from starlette.concurrency import run_in_threadpool
import cloudinary.api
from app.core.authz import require_permission
from app.core.config import get_settings
from app.db.mongo import get_runtime_motor_database
from app.api.routes.media.routes import _get_cloudinary_config

router = APIRouter(prefix='/connection')


class ConnectionInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    cloudName: str = Field(min_length=1, max_length=100, pattern=r'^[a-zA-Z0-9_-]+$')
    apiKey: SecretStr = Field(min_length=1, max_length=500)
    apiSecret: SecretStr = Field(min_length=1, max_length=500)


def database(session):
    if not session.tenant_id or not session.tenant_db_name:
        raise HTTPException(400, 'Select a business.')
    return get_runtime_motor_database(get_settings(), database_name=session.tenant_db_name)


def can_manage(session):
    return {'media.assets.manage', 'publishing.blueprints.manage'}.issubset(set(session.permissions or []))


def write_authority(session):
    if not can_manage(session):
        raise HTTPException(403, 'Business settings and media management permissions are required.')


async def status(session):
    db = database(session)
    provider, configured, cloud_name = 'unconfigured', False, None
    try:
        config = await _get_cloudinary_config(db)
        provider, configured, cloud_name = 'cloudinary', True, config['cloudName']
    except HTTPException as exc:
        if exc.status_code != 400:
            raise
        blueprint = await db['business_blueprints_v2'].find_one({}, {'integrations.media.provider': 1}) or {}
        saved = (blueprint.get('integrations') or {}).get('media') or {}
        if saved.get('provider') == 'local':
            provider, configured = 'local', True
    private = await db['business_media_credentials'].find_one({'_id': 'cloudinary'}, {'accountSourceDatabase': 1}) or {}
    # Registered bytes are this business's records, never the shared provider quota.
    summary = await db['media'].aggregate([
        {'$match': {'deletedAt': {'$exists': False}}},
        {'$group': {'_id': None, 'assets': {'$sum': 1}, 'bytes': {'$sum': {'$cond': [{'$isNumber': '$size'}, '$size', 0]}}, 'knownSizes': {'$sum': {'$cond': [{'$isNumber': '$size'}, 1, 0]}}}},
    ]).to_list(length=1)
    usage = summary[0] if summary else {'assets': 0, 'bytes': 0, 'knownSizes': 0}
    return {'provider': provider, 'configured': configured, 'cloudName': cloud_name,
            'sharedAccount': bool(private.get('accountSourceDatabase')), 'canManage': can_manage(session),
            'assets': usage['assets'], 'registeredBytes': usage['bytes'], 'sizesComplete': usage['knownSizes'] == usage['assets']}


@router.get('')
async def read_connection(response: Response, session=Depends(require_permission('media.assets.read'))):
    response.headers['Cache-Control'] = 'private, no-store'
    return await status(session)


@router.put('')
async def save_connection(payload: ConnectionInput, session=Depends(require_permission('media.assets.manage'))):
    write_authority(session)
    db = database(session)
    key, secret = payload.apiKey.get_secret_value().strip(), payload.apiSecret.get_secret_value().strip()
    if not key or not secret:
        raise HTTPException(422, 'Enter the account API key and secret.')
    from app.services.bizcred import _encrypt_value
    await db['business_media_credentials'].update_one({'_id': 'cloudinary'}, {
        '$unset': {'accountSourceDatabase': ''}, '$set': {'cloudName': payload.cloudName,
        'apiKey': _encrypt_value(key), 'apiSecret': _encrypt_value(secret), 'updatedAt': datetime.now(UTC), 'updatedBy': session.user_id}}, upsert=True)
    await db['audit_events'].insert_one({'action': 'media.connection.saved', 'actorId': session.user_id, 'at': datetime.now(UTC)})
    return await status(session)


@router.post('/test')
async def test_connection(session=Depends(require_permission('media.assets.manage'))):
    write_authority(session)
    config = await _get_cloudinary_config(database(session))
    try:
        await run_in_threadpool(cloudinary.api.ping, cloud_name=config['cloudName'], api_key=config['apiKey'], api_secret=config['apiSecret'], timeout=10)
    except Exception:
        raise HTTPException(503, 'Storage connection could not be verified.') from None
    return {'connected': True}
