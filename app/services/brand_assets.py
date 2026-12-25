"""Owned branding assets; bounded offline invoice images, never arbitrary URL fetches."""
import base64
from datetime import UTC, datetime
from hashlib import sha256
from io import BytesIO
from bson import ObjectId
from fastapi import HTTPException
from PIL import Image, UnidentifiedImageError
from app.schemas.brand_assets import AssetSelection

VERSION = 'business.brand-assets.v1'
MAX_BYTES = 2 * 1024 * 1024
POLICY = {'mimeTypes':['image/png','image/jpeg','image/webp'], 'maxBytes':MAX_BYTES,
          'maxWidth':4096, 'maxHeight':4096, 'invoiceBackground':'light', 'missingLogo':'business-name-text'}


def raw_database(database):
    from app.db.hotel_scope import PropertyDatabase
    return database.database if isinstance(database, PropertyDatabase) else database


async def business_document(database, tenant_id=None):
    """Never take the first arbitrary Blueprint in a runtime database."""
    db = raw_database(database)
    if tenant_id is None:
        from sqlalchemy import select
        from app.core.config import get_settings
        from app.db.models import TenantModel
        from app.db.session import get_session_factory
        with get_session_factory(get_settings().database_url)() as control:
            tenant_id = control.scalar(select(TenantModel.id).where(TenantModel.mongo_db_name == db.name))
    query = {'tenant.id':str(tenant_id)} if tenant_id else {}
    rows = await db['business_blueprints_v2'].find(query).limit(2).to_list(length=2)
    if len(rows) == 1:
        return rows[0]
    return {}


def image_snapshot(content):
    """Validate original bytes and create a compact PNG preserving transparency."""
    if not content or len(content) > MAX_BYTES:
        raise ValueError('Use an image no larger than 2 MB.')
    try:
        with Image.open(BytesIO(content)) as original:
            if original.format not in {'PNG','JPEG','WEBP'} or max(original.size) > 4096:
                raise ValueError('Use PNG, JPEG or WebP up to 4096 pixels per side.')
            original.verify()
        with Image.open(BytesIO(content)) as original:
            mime = Image.MIME[original.format]
            width, height = original.size
            transparent = 'A' in original.getbands() or 'transparency' in original.info
            picture = original.convert('RGBA' if transparent else 'RGB')
            for side in (512,384,256,192,128):
                picture.thumbnail((side, side))
                encoded = BytesIO()
                picture.save(encoded, format='PNG', optimize=True)
                if len(encoded.getvalue()) <= 48_000:
                    return {'image':'data:image/png;base64,' + base64.b64encode(encoded.getvalue()).decode(),
                            'width':width,'height':height,'hasTransparency':transparent,'mimeType':mime,
                            'bytes':len(content),'checksum':sha256(content).hexdigest()}
    except (UnidentifiedImageError, OSError, SyntaxError, Image.DecompressionBombError) as error:
        raise ValueError('The file is not a supported, valid image.') from error
    raise ValueError('The image cannot be represented within the invoice image limit.')


def embedded_image(value):
    try:
        if not isinstance(value,str) or len(value)>3_000_000 or not value.startswith(('data:image/png;base64,','data:image/jpeg;base64,','data:image/webp;base64,')):
            return ''
        return image_snapshot(base64.b64decode(value.split(',',1)[1],validate=True))['image']
    except (ValueError, TypeError):
        return ''


async def owned_media(database, identity=None, url=None):
    db = raw_database(database)
    if identity:
        query = {'_id':ObjectId(identity) if ObjectId.is_valid(identity) else identity}
    elif url:
        query = {'url':url}
    else:
        return None
    row = await db['media'].find_one(query)
    if not row or row.get('visibility') == 'private' or row.get('category') in {'customer','payment'}:
        return None
    return row


async def owned_media_many(database, identities):
    """One bounded tenant-local lookup, with the same privacy rules as owned_media."""
    identities = list(dict.fromkeys(str(value) for value in identities if value))
    if len(identities) > 100:
        raise HTTPException(422, 'Load media in bounded pages.')
    if not identities:
        return {}
    keys = [ObjectId(value) if ObjectId.is_valid(value) else value for value in identities]
    rows = await raw_database(database)['media'].find({'_id': {'$in': keys}}).limit(100).to_list(length=100)
    return {str(row['_id']): row for row in rows
            if row.get('visibility') != 'private' and row.get('category') not in {'customer', 'payment'}}


def public_asset(row):
    brand = row.get('branding') or {}
    return {'id':str(row['_id']), 'url':row.get('url') or '',
            **{key:brand.get(key) for key in ('label','kind','background','category','revision','width','height','hasTransparency','mimeType','bytes')},
            'invoiceReady':bool(brand.get('invoiceImage'))}


async def validate_selection(database, selection):
    for key, identity in selection.model_dump().items():
        if identity is None:
            continue
        row = await owned_media(database,identity)
        metadata = (row or {}).get('branding') or {}
        kind = 'favicon' if key == 'faviconId' else 'logo'
        background = {'logoId':'any','logoOnLightId':'light','logoOnDarkId':'dark'}.get(key)
        if not row or metadata.get('kind') != kind or (background and metadata.get('background') not in {background,'any'}):
            raise HTTPException(422,'Select an owned public asset with the matching logo/background or favicon category.')


async def library(database, tenant_id, offset=0, limit=40):
    document = await business_document(database, tenant_id)
    selection = ((document.get('business') or {}).get('brand') or {}).get('assetSelection') or {}
    query = {'branding.revision':{'$exists':True},'visibility':{'$ne':'private'}}
    table = database['media']
    rows = await table.find(query).sort('_id',-1).skip(offset).limit(limit).to_list(length=limit)
    total = await table.count_documents(query)
    return {'contractVersion':VERSION,'version':(document.get('metadata') or {}).get('blueprintVersion'),
            'selection':AssetSelection.model_validate(selection).model_dump(),'items':[public_asset(row) for row in rows],
            'total':total,'nextOffset':offset+limit if offset+limit<total else None,'policy':POLICY}


async def upload(database, session, content, content_type, metadata, store):
    try:
        snapshot = image_snapshot(content)
    except ValueError as error:
        raise HTTPException(422,str(error)) from None
    if content_type not in POLICY['mimeTypes'] or content_type != snapshot['mimeType']:
        raise HTTPException(422,'The declared image type must match PNG, JPEG or WebP file contents.')
    # Same configured storage provider; the asset, snapshot and audit are one
    # Mongo document. Exact content/metadata retries return that owned document.
    import json
    from app.services.kalp_hotel.inventory_lock import inventory_lock
    command = sha256(json.dumps([str(session.tenant_id),str(session.user_id),snapshot['checksum'],metadata.model_dump()],sort_keys=True).encode()).hexdigest()
    identity = ObjectId(command[:24])
    ext = {'image/png':'png','image/jpeg':'jpg','image/webp':'webp'}[snapshot['mimeType']]
    async with inventory_lock(database.name,namespace='branding',property_catalogue=True):
        existing = await database['media'].find_one({'_id':identity})
        if existing:
            if (existing.get('branding') or {}).get('uploadFingerprint')!=command:
                raise HTTPException(409,'Asset identity conflict. Reload the library.')
            return {'contractVersion':VERSION,'item':public_asset(existing)}
        storage = await store(content,command,ext)
        now = datetime.now(UTC)
        brand = {**metadata.model_dump(),'revision':1,'uploadFingerprint':command,'invoiceImage':snapshot.pop('image'),**snapshot}
        row = {'_id':identity,**storage,'tenantSlug':session.tenant_slug,'filename':metadata.label or 'Brand asset',
            'foldername':'branding','type':ext,'size':len(content),'alt':metadata.label,'branding':brand,
            'visibility':'public','createdAt':now,'updatedAt':now,'createdBy':session.user_id,
            'brandAudit':[{'action':'upload','actorId':session.user_id,'at':now,'revision':1}]}
        try:
            await database['media'].insert_one(row)
        except Exception:
            raise HTTPException(503,'Brand asset save outcome is uncertain. Reload the library before retrying the identical file and metadata.') from None
        return {'contractVersion':VERSION,'item':public_asset(row)}


async def edit_metadata(database, identity, payload, actor):
    row = await owned_media(database, identity)
    if not row or not row.get('branding'):
        raise HTTPException(404,'Brand asset not found in this business.')
    if len(row.get('brandAudit') or [])>=1000:
        raise HTTPException(409,'Asset audit retention requires administrator review.')
    brand = row['branding'] | payload.model_dump(exclude={'revision'}) | {'revision':payload.revision+1}
    result = await database['media'].update_one({'_id':row['_id'],'branding.revision':payload.revision},
        {'$set':{'branding':brand,'updatedAt':datetime.now(UTC)},'$push':{'brandAudit':{'action':'metadata','actorId':actor,'revision':payload.revision+1,'at':datetime.now(UTC)}}})
    if not result.matched_count:
        raise HTTPException(409,'Brand asset changed. Reload before editing.')
    return {'contractVersion':VERSION,'item':public_asset(row | {'branding':brand})}


async def invoice_logo(database, brand, settings, *, background='light'):
    """White invoices choose own on-light/neutral branding; absence stays absent."""
    selection = brand.get('assetSelection')
    legacy_url = brand.get('logo') or ''
    source = 'business'
    if settings.get('logoMode') == 'none':
        return {'image':'','source':'disabled','assetId':None}
    elif settings.get('logoMode') == 'custom':
        return {'image':embedded_image(settings.get('logoData')),'source':'business-custom','assetId':None}
    identity = None
    if selection is not None:
        if not isinstance(selection,dict):
            return {'image':'','source':source+'-name-only','assetId':None}
        identity = selection.get('logoOnDarkId' if background=='dark' else 'logoOnLightId') or selection.get('logoId')
        legacy_url = ''  # Explicit null selection never falls back to an old logo.
    row = await owned_media(database,identity=identity,url=legacy_url)
    if not row:
        return {'image':'','source':source+'-name-only','assetId':None}
    metadata = row.get('branding') or {}
    if metadata and (metadata.get('kind') != 'logo' or metadata.get('background') not in {'any',background}):
        return {'image':'','source':source+'-name-only','assetId':None}
    image = embedded_image(metadata.get('invoiceImage'))
    if not image and row.get('providerKind') == 'server_storage':
        from app.services.server_storage import local_path_from_record, safe_tenant_slug
        document = await business_document(database)
        slug = (document.get('tenant') or {}).get('slug') or (document.get('payload') or {}).get('tenant_slug')
        path = row.get('storagePath') or ''
        if slug and path.startswith(safe_tenant_slug(slug)+'/'):
            local = local_path_from_record(path,None)
            try:
                if local and local.stat().st_size <= MAX_BYTES:
                    image = image_snapshot(local.read_bytes())['image']
            except (OSError,ValueError): pass
    return {'image':image,'source':source if image else source+'-name-only','assetId':str(row['_id']) if image else None}
