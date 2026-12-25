"""Versioned business-wide branding; reading never initializes a blueprint."""
from copy import deepcopy
from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field
from app.core.config import get_settings
from app.core.security import get_current_session
from app.db.session import get_db_session
from app.db.mongo import get_runtime_mongo_database
from app.services.blueprint_v2 import BlueprintService, BlueprintVersionConflict
from fastapi import File, Form, UploadFile, Request, Query
from app.schemas.brand_assets import AssetMetadata, AssetMetadataEdit, AssetSelectionEdit, AssetLibrary, AssetResult, AssetError
from app.services import brand_assets
from app.core.allocation_authz import require_business_module

router = APIRouter()
FONTS = ['Arial', 'Georgia', 'Times New Roman', 'Verdana', 'Tahoma']
HEADING_FONTS = FONTS + ['sans-serif', 'serif', 'monospace', 'Barlow', 'Barlow Condensed', 'Outfit', 'Inter', 'Space Grotesk', 'JetBrains Mono', 'Cormorant Garamond, Georgia, Times New Roman, serif']

def context(session=Depends(get_current_session), control=Depends(get_db_session)):
    from app.api.routes.mobile_workspace import context as business_context
    return business_context(session, control)

def require(session, permission):
    from app.api.routes.mobile_workspace import require as business_permission
    return business_permission(session, permission)

def brand_view(row):
    theme = ((row.get('experience') or {}).get('public') or {}).get('theme') or {}
    tokens = theme.get('tokens') or {}
    palettes = theme.get('palettes') or []
    palette = next((p for p in palettes if p.get('isGlobal')), palettes[0] if palettes else {})
    colors = palette.get('brand') or (palette.get('colors') or {}).get('brand') or palette.get('colors') or theme.get('colors') or tokens.get('color') or {}
    typography = theme.get('typography') or {}
    fonts = tokens.get('font') or {}
    return {'version': (row.get('metadata') or {}).get('blueprintVersion'),
        'colors': {'primary': colors.get('primary', ''), 'secondary': colors.get('secondary', ''), 'tertiary': colors.get('tertiary') or colors.get('accent', '')},
        'headingFont': typography.get('headingFont') or typography.get('fontHeading') or fonts.get('heading') or typography.get('fontFamily', ''),
        'bodyFont': typography.get('bodyFont') or typography.get('fontBody') or typography.get('fontFamily') or fonts.get('body', ''),
        'fonts': FONTS, 'headingFonts': HEADING_FONTS, 'configured': bool(row)}

@router.get('/branding')
async def read_branding(response: Response, scope=Depends(context)):
    session, tenant, db = scope
    require(session, 'publishing.blueprints.read')
    response.headers['Cache-Control'] = 'private, no-store'
    row = await db['business_blueprints_v2'].find_one({'tenant.id': str(tenant.id)}, {'experience.public.theme': 1, 'metadata.blueprintVersion': 1})
    return brand_view(row or {})

class BrandingEdit(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    version: int = Field(ge=1)
    primary: str = Field(pattern=r'^#[0-9a-fA-F]{6}$')
    secondary: str = Field(pattern=r'^#[0-9a-fA-F]{6}$')
    tertiary: str = Field(pattern=r'^#[0-9a-fA-F]{6}$')
    headingFont: str = Field(min_length=1, max_length=80)
    bodyFont: str = Field(min_length=1, max_length=80)

def updated_experience(current, payload):
    previous = brand_view(current)
    for field in ('headingFont', 'bodyFont'):
        value = getattr(payload, field)
        choices = HEADING_FONTS if field == 'headingFont' else FONTS
        if value not in choices and value != previous[field]:
            raise HTTPException(422, 'Choose an available font or retain the saved business font.')
    experience = deepcopy(current.get('experience') or {})
    theme = experience.setdefault('public', {}).setdefault('theme', {})
    colors = {'primary': payload.primary, 'secondary': payload.secondary, 'tertiary': payload.tertiary, 'accent': payload.tertiary}
    theme['colors'] = {**theme.get('colors', {}), **colors}
    tokens = theme.setdefault('tokens', {})
    tokens['color'] = {**tokens.get('color', {}), **{k:v for k,v in colors.items() if k != 'tertiary'}}
    tokens['font'] = {**tokens.get('font', {}), 'heading': payload.headingFont, 'body': payload.bodyFont}
    theme['typography'] = {**theme.get('typography', {}), 'headingFont': payload.headingFont, 'bodyFont': payload.bodyFont, 'fontHeading': payload.headingFont, 'fontBody': payload.bodyFont, 'fontFamily': payload.bodyFont}
    palettes = theme.get('palettes') or []
    if palettes:
        palette = next((p for p in palettes if p.get('isGlobal')), palettes[0])
        if isinstance(palette.get('brand'), dict): palette['brand'].update(colors)
        elif isinstance((palette.get('colors') or {}).get('brand'), dict): palette['colors']['brand'].update(colors)
        else: palette['colors'] = {**palette.get('colors', {}), **colors}
    return experience

@router.put('/branding')
def save_branding(payload: BrandingEdit, scope=Depends(context)):
    session, tenant, _ = scope
    require(session, 'publishing.blueprints.manage')
    service = BlueprintService(get_runtime_mongo_database(get_settings(), database_name=tenant.mongo_db_name))
    current = service.get(str(tenant.id))
    if not current: raise HTTPException(409, 'Complete the business profile before saving branding.')
    if current.metadata.blueprintVersion != payload.version: raise HTTPException(409, 'Business branding changed. Reload before saving.')
    experience = updated_experience(current.model_dump(mode='json'), payload)
    try:
        updated = service.patch_section(tenant_id=str(tenant.id), actor_id=str(session.user_id), section='experience', value=experience, expected_version=payload.version)
    except BlueprintVersionConflict as error: raise HTTPException(409, 'Business branding changed. Reload before saving.') from error
    return brand_view(updated.model_dump(mode='json'))


# Media module allocation is checked in addition to business membership/grants.
from app.api.routes.kalp_hotel.command_contract import HotelCommandRoute

class BrandAssetRoute(HotelCommandRoute):
    error_contract = 'business.brand-assets.errors.v1'

assets_router = APIRouter(route_class=BrandAssetRoute,dependencies=[Depends(require_business_module('media.workspace'))],
    responses={code:{'model':AssetError} for code in (401,403,404,409,422,503)})


def asset_permission(session, *, write=False):
    require(session, 'publishing.blueprints.manage' if write else 'publishing.blueprints.read')
    require(session, 'media.assets.manage' if write else 'media.assets.read')


@assets_router.get('/branding/assets',response_model=AssetLibrary)
async def read_assets(response: Response, offset: int = Query(0,ge=0,le=10000),
                      limit: int = Query(40,ge=1,le=100), scope=Depends(context)):
    session, tenant, db = scope
    asset_permission(session)
    response.headers['Cache-Control'] = 'private, no-store'
    return await brand_assets.library(db,str(tenant.id),offset,limit)


@assets_router.post('/branding/assets/upload',status_code=201,response_model=AssetResult)
async def upload_asset(request: Request, file: UploadFile = File(...), label: str = Form('',max_length=120),
                       kind: str = Form('logo',pattern='^(logo|favicon|other)$'),
                       background: str = Form('any',pattern='^(any|light|dark)$'),
                       category: str = Form('',max_length=60), scope=Depends(context)):
    session, _, db = scope
    asset_permission(session,write=True)
    from app.services.media_brand_storage import BrandAssetStorage
    return await brand_assets.upload(db,session,await file.read(brand_assets.MAX_BYTES+1),file.content_type,
        AssetMetadata(label=label,kind=kind,background=background,category=category),BrandAssetStorage(db,session,request).save)


@assets_router.patch('/branding/assets/{identity}',response_model=AssetResult)
async def edit_asset(identity: str, payload: AssetMetadataEdit, scope=Depends(context)):
    session, _, db = scope
    asset_permission(session,write=True)
    return await brand_assets.edit_metadata(db,identity,payload,session.user_id)


@assets_router.put('/branding/assets',response_model=AssetLibrary)
async def select_assets(payload: AssetSelectionEdit, scope=Depends(context)):
    session, tenant, db = scope
    asset_permission(session,write=True)
    await brand_assets.validate_selection(db,payload.selection)
    service = BlueprintService(get_runtime_mongo_database(get_settings(),database_name=tenant.mongo_db_name))
    current = service.get(str(tenant.id))
    if not current:
        raise HTTPException(409,'Complete the business profile before selecting brand assets.')
    if current.metadata.blueprintVersion != payload.version:
        raise HTTPException(409,'Business branding changed. Reload before saving.')
    business = current.business.model_dump(mode='json')
    business.setdefault('brand',{})['assetSelection'] = payload.selection.model_dump()
    try:
        service.patch_section(tenant_id=str(tenant.id),actor_id=str(session.user_id),
            section='business',value=business,expected_version=payload.version)
    except BlueprintVersionConflict as error:
        raise HTTPException(409,'Business branding changed. Reload before saving.') from error
    return await brand_assets.library(db,str(tenant.id))


router.include_router(assets_router)
