from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from app.core.security import SessionContext, get_current_session
from app.repositories.kalp_hotel import booking_sources as repository

router = APIRouter(prefix='/booking-sources', tags=['kalp-hotel - Booking Sources'])

class Source(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    active: bool = True
    category: str | None = Field(default=None, max_length=80)
    otaProvider: str | None = Field(default=None,max_length=60)

class UpdateSource(Source):
    id: str

@router.get('')
async def list_sources(session: SessionContext = Depends(get_current_session)):
    return {'items': await repository.list_all(session.tenant_db_name)}

@router.get('/ota-catalog')
async def ota_catalog(session: SessionContext = Depends(get_current_session)):
    from app.services.kalp_hotel.ota_catalog import catalog
    return catalog()

@router.post('', status_code=201)
async def create(payload: Source, session: SessionContext = Depends(get_current_session)):
    return await repository.save(session.tenant_db_name, payload.name, payload.active, category=payload.category,ota_provider=payload.otaProvider)

@router.put('')
async def update(payload: UpdateSource, session: SessionContext = Depends(get_current_session)):
    return await repository.save(session.tenant_db_name, payload.name, payload.active, payload.id, category=payload.category,ota_provider=payload.otaProvider)
