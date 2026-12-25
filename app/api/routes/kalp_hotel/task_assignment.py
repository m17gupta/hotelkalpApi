from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy.orm import Session
from app.core.security import SessionContext, get_current_session
from app.db.session import get_db_session
from app.services.kalp_hotel.task_assignment import choices

router=APIRouter(prefix='/operations',tags=['kalp-hotel - Task assignments'])


@router.get('/assignees')
def assignees(response:Response,session:SessionContext=Depends(get_current_session),db:Session=Depends(get_db_session)):
    if 'hotel.operations.manage' not in (session.permissions or []):
        raise HTTPException(403,'Task management permission is required.')
    response.headers['Cache-Control']='private, no-store'
    return choices(db,session)
