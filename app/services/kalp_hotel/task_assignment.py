"""Task responsibility uses current identities; it never grants operational access."""
from fastapi import HTTPException
from sqlalchemy import select, or_
from app.core.permissions import get_permissions_by_user
from app.db.models import UserModel


def current_property(session):
    return session.tenant_id  # Compatibility argument; no secondary scope.


def eligible(db, session, user, property_id):
    if not user or user.tenant_id!=session.tenant_id or user.role in {'guest','customer'}:
        return False
    grants=set(get_permissions_by_user(db,user))
    required={'hotel.operations.read','hotel.operations.manage'}
    if not required.issubset(grants):
        return False
    return True


def display_name(user):
    return (user.name or ' '.join(filter(None,[user.first_name,user.last_name])) or 'Staff '+str(user.id)[:8])[:255]


def choices(db,session):
    property_id=current_property(session)
    users=list(db.scalars(select(UserModel).where(
        UserModel.tenant_id==session.tenant_id,
        UserModel.role.notin_(['guest','customer']),
    ).order_by(UserModel.id).limit(201)))
    if len(users)>200:
        raise HTTPException(409,'Staff selection requires a paginated directory for this business.')
    return {'taskRevisions':True,'items':[{'id':user.id,'name':display_name(user)} for user in users if eligible(db,session,user,property_id)]}


def prepare(db,session,data,existing=None):
    explicit='assigned_user_id' in data
    selected=data.get('assigned_user_id') if explicit else (existing or {}).get('assignedUserId')
    if not selected:
        if explicit:
            data['assigned_user_id']=None
            data['assigned_user_name']=None
        return data
    property_id=current_property(session)
    target=db.get(UserModel,selected)
    if not eligible(db,session,target,property_id):
        raise HTTPException(422,'Assignee is no longer authorized for this business. Clear or choose an eligible staff identity.')
    if explicit:
        data['assigned_user_name']=display_name(target)
    return data
