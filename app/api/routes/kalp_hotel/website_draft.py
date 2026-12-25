"""Authenticated review surface; never a public-site or publishing endpoint."""
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from app.core.hotel_access import require_hotel_business
from app.core.security import SessionContext
from app.schemas.vertical_website import VerticalWebsiteDocument
from app.services.kalp_hotel import business_features, website_draft as service

router = APIRouter(prefix='/website-draft', tags=['Hotel website preview'])


class DraftWrite(BaseModel):
    model_config = ConfigDict(extra='forbid')
    document: VerticalWebsiteDocument
    expectedRevision: int = Field(ge=0)


async def editor(request: Request, session: SessionContext = Depends(require_hotel_business)):
    await business_features.require_enabled(session.tenant_db_name, 'cms')
    permissions = set(session.permissions or [])
    write = request.method not in {'GET', 'HEAD', 'OPTIONS'}
    grants = {'publishing.blueprints.manage', 'publishing.templates.manage', 'templates.manage'}
    if not write:
        grants.add('publishing.pages.read')
    if not permissions.intersection(grants):
        raise HTTPException(403, 'Website content access is required.')
    if write and (session.role in {'tenant_staff', 'staff', 'hotel_frontdesk', 'hotel_housekeeping', 'customer', 'guest'}
                  or getattr(session, 'role_context_role', None)):
        raise HTTPException(403, 'A business administrator must save this website draft.')
    return session


@router.get('')
async def read(response: Response, session=Depends(editor)):
    response.headers['Cache-Control'] = 'private, no-store'
    response.headers['X-Robots-Tag'] = 'noindex, nofollow'
    return await service.read(session)


@router.put('')
async def save(payload: DraftWrite, response: Response, session=Depends(editor)):
    response.headers['Cache-Control'] = 'private, no-store'
    response.headers['X-Robots-Tag'] = 'noindex, nofollow'
    return await service.save(session, payload.document.model_dump(mode='json'), payload.expectedRevision)
