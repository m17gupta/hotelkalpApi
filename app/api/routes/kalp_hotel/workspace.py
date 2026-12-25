from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pymongo.errors import PyMongoError
from app.core.hotel_access import require_hotel_business
from app.core.security import SessionContext
from app.services.kalp_hotel.workspace import SECTIONS, read_section
from app.schemas.kalp_hotel.business_scope import HotelBusinessCapabilities

router=APIRouter(prefix='/workspace',tags=['Hotel business workspace'])
capabilities_router=APIRouter(prefix='/workspace',tags=['Hotel business workspace'],dependencies=[Depends(require_hotel_business)])

@router.get('/website-preview')
async def website_preview(response: Response, session: SessionContext = Depends(require_hotel_business)):
    from app.services.kalp_hotel.website_projection import read
    if 'hotel.properties.read' not in (session.permissions or []):
        raise HTTPException(403,'Hotel business read access is required.')
    response.headers['Cache-Control']='private, no-store'
    return await read(session.tenant_db_name, session.tenant_id)

@capabilities_router.get('/capabilities',response_model=HotelBusinessCapabilities)
async def hotel_capabilities(session: SessionContext = Depends(require_hotel_business)):
    return {'roomAttributes': any(p in (session.permissions or []) for p in ['hotel.properties.read', 'hotel.rooms.read']),
            'bootstrapVersion':2,'scopeModel':'hotel.business.v1','businessId':session.tenant_id,
            'propertySelectionRequired':False,'bookingSourceCategories':'hotel.properties.read' in (session.permissions or [])}

@router.get('/{section}')
async def hotel_workspace_section(section: str, response: Response, include_samples: bool = True,
                                  dataset_version: str | None = Query(None,max_length=80),
                                  page: int = Query(1,ge=1), page_size: int = Query(50,ge=1,le=100),
                                  session: SessionContext = Depends(require_hotel_business)):
    if section not in SECTIONS: raise HTTPException(404,'Unknown hotel workspace section.')
    if SECTIONS[section][1] not in (session.permissions or []): raise HTTPException(403,'This hotel section is not permitted.')
    response.headers['Cache-Control']='private, no-store'
    try:
        result=await read_section(session.tenant_db_name,section,include_samples=include_samples,page=page,page_size=page_size,dataset_version=dataset_version)
    except PyMongoError:
        raise HTTPException(503,'Hotel records are temporarily unavailable.') from None
    return result | {'tenantId':session.tenant_id,'tenantSlug':session.tenant_slug}
