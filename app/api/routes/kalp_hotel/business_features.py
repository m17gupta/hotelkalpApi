from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from app.core.security import get_current_session
from app.services.kalp_hotel import business_features as service

router = APIRouter(prefix='/business-features', tags=['Hotel business features'])


class FeatureUpdate(BaseModel):
    model_config = ConfigDict(extra='forbid')
    enabled: StrictBool
    revision: int = Field(ge=0)


async def event_policy():
    from app.services.business_allocations import event_catalog_access
    from app.db.session import get_session_factory
    from app.core.config import get_settings
    from starlette.concurrency import run_in_threadpool

    def catalogue():
        with get_session_factory(get_settings().database_url)() as control:
            return event_catalog_access(control)

    return await run_in_threadpool(catalogue)


async def financial_controls(result, session):
    from app.db.session import get_session_factory
    from app.core.config import get_settings
    from app.services.business_allocations import FINANCE_APPS, read, require_module, require_feature
    from app.db.models import BusinessAllocationModel
    from starlette.concurrency import run_in_threadpool

    def assigned():
        with get_session_factory(get_settings().database_url)() as db:
            row = db.get(BusinessAllocationModel, session.tenant_id)
            if not row or not any((row.modules_json or {}).get(name+'.workspace') for name in FINANCE_APPS):
                return {'modules': {}, 'features': {}}
            result_scope = read(db, session.tenant_id)
            for name, features in FINANCE_APPS.items():
                module = name + '.workspace'
                try:
                    require_module(db, session.tenant_id, module)
                except PermissionError:
                    result_scope['modules'][module] = False
                for feature in features:
                    try:
                        require_feature(db, session.tenant_id, feature)
                    except PermissionError:
                        result_scope['features'][feature] = False
            return result_scope

    if not getattr(session, 'tenant_id', None):
        result['flags'].update(dict.fromkeys(FINANCE_APPS, False))
        result['financialLocks'] = list(FINANCE_APPS)
        return result
    from sqlalchemy.exc import SQLAlchemyError
    try:
        allocation = await run_in_threadpool(assigned)
    except (SQLAlchemyError, LookupError, TimeoutError, ConnectionError):
        result['flags'].update(dict.fromkeys(FINANCE_APPS, False))
        result['financialLocks'] = list(FINANCE_APPS)
        result['financialUnavailable'] = True
        return result
    result['financialLocks'] = []
    result['financialFeatures'] = []
    for key, features in FINANCE_APPS.items():
        if not allocation['modules'].get(key + '.workspace'):
            result['flags'][key] = False
            result['financialLocks'].append(key)
        elif not any(allocation['features'].get(f) for f in features):
            result['flags'][key] = False
            result['financialLocks'].append(key)
        elif result['flags'][key]:
            result['financialFeatures'].extend(f for f in features if allocation['features'].get(f))
    return result


@router.get('')
async def runtime(response: Response, session=Depends(get_current_session)):
    response.headers['Cache-Control'] = 'private, no-store'
    result = await service.snapshot(session.tenant_db_name)
    # Isolate optional catalogue failures from unrelated hotel operations.
    from sqlalchemy.exc import SQLAlchemyError
    from pymongo.errors import PyMongoError
    try:
        active, choices = await event_policy()
    except (SQLAlchemyError, PyMongoError, TimeoutError, ConnectionError):
        active, choices = False, set()
        result['eventsUnavailable'] = True
    result['flags']['events'] = active and result['flags']['events']
    result['eventFeatures'] = sorted(choices) if result['flags']['events'] else []
    result['eventsLocked'] = not active
    return {**await financial_controls(result, session), 'items': [{'key': key, 'title': title, 'description': description} for key, title, description in service.CATALOG]}


@router.put('/{feature}')
async def update(feature: str, payload: FeatureUpdate, response: Response, session=Depends(get_current_session)):
    service.require_manager(session)
    if feature in service.FINANCIAL and payload.enabled:
        state = await financial_controls(await service.snapshot(session.tenant_db_name), session)
        if feature in state['financialLocks']:
            from fastapi import HTTPException
            raise HTTPException(403, "Assign this app to the business first.")
    if feature == 'events' and payload.enabled and not (await event_policy())[0]:
        from fastapi import HTTPException
        raise HTTPException(403, "Ask the platform administrator to activate Events in the catalog.")
    result = await service.save(session.tenant_db_name, feature, payload.enabled, payload.revision, session.user_id)
    response.headers['Cache-Control'] = 'private, no-store'
    return {**await financial_controls(result, session), 'items': [{'key': key, 'title': title, 'description': description} for key, title, description in service.CATALOG]}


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
