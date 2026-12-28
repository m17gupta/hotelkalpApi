from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy.orm import Session
from app.services import business_map_pages
from app.core.authz import require_permission
from app.core.security import SessionContext
from app.db.session import get_db_session
from app.schemas.business_allocations import BusinessAllocationWrite
from app.services import business_allocations as service
from app.api.routes.catalog_verticals_modules import get_inactive_catalog_keys

router=APIRouter(prefix='/business-allocations',tags=['platform business allocations'])

@router.get('/catalog')
def allocation_catalog(_:SessionContext=Depends(require_permission('platform.tenants.manage')),db:Session=Depends(get_db_session)): return service.catalog_from_db(db)

@router.get('/businesses')
def allocation_businesses(search:str|None=None,vertical:str|None=None,module:str|None=None,addon:str|None=None,tag:str|None=None,state:str|None=None,price_status:str|None=None,_:SessionContext=Depends(require_permission('platform.tenants.manage')),db:Session=Depends(get_db_session)):
 try:return service.business_index(db,search,vertical,module,addon,tag,state,price_status)
 except ValueError as exc:raise HTTPException(422,str(exc)) from exc

@router.get('/{tenant_id}')
def allocation_read(tenant_id:str,response:Response,_:SessionContext=Depends(require_permission('platform.tenants.manage')),db:Session=Depends(get_db_session)):
 response.headers['Cache-Control']='private, no-store'
 try:return service.read(db,tenant_id)
 except LookupError as exc:raise HTTPException(404,str(exc)) from exc

@router.put('/{tenant_id}')
def allocation_save(tenant_id:str,payload:BusinessAllocationWrite,response:Response,session:SessionContext=Depends(require_permission('platform.tenants.manage')),db:Session=Depends(get_db_session)):
 if session.role not in {'platform_owner','platform_admin','super_admin'}:raise HTTPException(403,'Business allocation requires Platform authority.')
 inactive_catalog = get_inactive_catalog_keys(db)
 for mod_key, enabled in (payload.modules or {}).items():
  if enabled and mod_key in inactive_catalog['modules']:
   raise HTTPException(422, f"Module '{mod_key}' is inactive in the platform catalog.")
 for feat_key, enabled in (payload.features or {}).items():
  if enabled and feat_key.lower() in inactive_catalog['features']:
   raise HTTPException(422, f"Feature '{feat_key}' is inactive in the platform catalog.")
 response.headers['Cache-Control']='private, no-store'
 try:updated=service.save(db,tenant_id,payload,str(session.user_id or session.email or 'platform'))
 except LookupError as exc:raise HTTPException(404,str(exc)) from exc
 except RuntimeError as exc:raise HTTPException(409,str(exc)) from exc
 except ValueError as exc:raise HTTPException(422,str(exc)) from exc
 return {**updated, "mapPages": business_map_pages.after_allocation(db, session, tenant_id, updated, platform=True)}
