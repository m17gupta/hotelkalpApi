from fastapi import APIRouter, Depends, Response
from sqlalchemy.orm import Session
from app.core.authz import require_permission
from app.core.allocation_authz import require_business_feature
from app.core.security import SessionContext
from app.db.session import get_db_session
from app.db.mongo import RuntimeDocumentStore, get_runtime_document_store
from app.schemas.website_delivery import WebsiteDeliveryWrite
from app.services import website_delivery as service

router = APIRouter()

@router.get('/website-delivery')
def read(response: Response, session: SessionContext = Depends(require_permission('publishing.blueprints.read')),
         db: Session = Depends(get_db_session)):
    response.headers['Cache-Control'] = 'private, no-store'
    return service.read(db, session)

@router.put('/website-delivery', dependencies=[Depends(require_business_feature('cms.website'))])
def save(payload: WebsiteDeliveryWrite, response: Response,
         session: SessionContext = Depends(require_permission('publishing.blueprints.manage')),
         db: Session = Depends(get_db_session), store: RuntimeDocumentStore = Depends(get_runtime_document_store)):
    response.headers['Cache-Control'] = 'private, no-store'
    return service.save(db, store, session, payload)
