from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from app.core.security import get_current_session
from app.services.kalp_hotel import business_features as service

router = APIRouter(prefix='/business-features', tags=['Hotel business features'])


class FeatureUpdate(BaseModel):
    model_config = ConfigDict(extra='forbid')
    enabled: StrictBool
    revision: int = Field(ge=0)


@router.get('')
async def runtime(response: Response, session=Depends(get_current_session)):
    response.headers['Cache-Control'] = 'private, no-store'
    result = await service.snapshot(session.tenant_db_name)
    return {**result, 'items': [{'key': key, 'title': title, 'description': description} for key, title, description in service.CATALOG]}


@router.put('/{feature}')
async def update(feature: str, payload: FeatureUpdate, response: Response, session=Depends(get_current_session)):
    service.require_manager(session)
    result = await service.save(session.tenant_db_name, feature, payload.enabled, payload.revision, session.user_id)
    response.headers['Cache-Control'] = 'private, no-store'
    return {**result, 'items': [{'key': key, 'title': title, 'description': description} for key, title, description in service.CATALOG]}


async def guard(request: Request, session=Depends(get_current_session)):
    path = request.url.path.split('/kalp-hotel/api/')[-1] if '/kalp-hotel/api/' in request.url.path else request.url.path.split('/hotel/')[-1]
    feature = None
    if path.startswith(('meal-plans', 'workspace/meal-plans')): feature = 'mealPlans'
    if path.startswith('workspace/mobile/companies'): feature = 'companies'
    elif '/files' in path and path.startswith(('customers/', 'workspace/mobile/guests/')): feature = 'guestUploads'
    elif path.startswith('workspace/mobile/visitors'): feature = 'visitors'
    elif path.startswith(('housekeeping', 'workspace/housekeeping', 'workspace/mobile/tasks/housekeeping', 'workspace/mobile/housekeeping-')): feature = 'housekeeping'
    elif path.startswith(('maintenance', 'workspace/maintenance', 'workspace/mobile/tasks/maintenance')): feature = 'maintenance'
    elif path.startswith('nearby-places'):
        # A saved Core allocation gives Nearby Places its own Hotel add-on.
        # Legacy businesses retain the historical CMS switch until migrated.
        if not service.has_business_allocation(session.tenant_db_name): feature = 'cms'
    elif path.startswith(('pages', 'testimonials', 'workspace/content')): feature = 'cms'
    elif path.startswith('reservation-groups') and request.method not in {'GET', 'HEAD', 'OPTIONS'}: feature = 'bulkBooking'
    if feature: await service.require_enabled(session.tenant_db_name, feature)
    if request.method == 'GET' and path.startswith('workspace/mobile/orders/') and 'hotel.operations.read' in (session.permissions or []):
        from app.services.kalp_hotel.mobile_operations import database
        row = await database(session.tenant_db_name)['hotel_service_orders'].find_one({'_id': path.rsplit('/', 1)[-1]})
        if row:
            flags = (await service.snapshot(session.tenant_db_name))['flags']
            kinds = {line.get('kind', 'service') for line in row.get('lines', [])}
            if not any(flags['kitchen' if kind == 'kitchen' else 'serviceOrders'] for kind in kinds):
                from fastapi import HTTPException
                raise HTTPException(403, 'This order feature is turned off for this business.')


async def cms_guard(session=Depends(get_current_session)):
    # Public website delivery is independent; toggling management never unpublishes it.
    if session.user_id and session.tenant_db_name:
        await service.require_enabled(session.tenant_db_name, 'cms')
