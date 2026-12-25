"""Business directory dates from successful persisted business mutations."""
from datetime import UTC, datetime
from sqlalchemy import and_, or_, func, select
from app.db.models import AuditEventModel, TenantModel

PREFIXES=('/mobile/business','/mobile/branding','/mobile/localization','/commerce/','/hotel/','/travel/','/cms/','/media/','/v2/business-blueprint')
READ_SEGMENTS=('/preview','/search','/quote','/validate','/estimate','/availability','/notifications','/resolve','/read','/options','/query','/list','/get-','/fetch','/render','/download','/count','/filter','/analyze','/analyse')


def is_business_change(method, path, status_code):
    path=path.removeprefix('/api')
    return (method in {'POST','PUT','PATCH','DELETE'} and 200<=status_code<300
            and path.startswith(PREFIXES) and not any(segment in path for segment in READ_SEGMENTS))


def record_business_change(tenant_id, actor_id, *, actor=None, method=None, route=None,
                           status_code=200, user_agent=None, request_id=None, duration_ms=None,
                           handler=None):
    """Record the observed successful request used by business directory activity."""
    from app.core.config import get_settings
    from app.db.session import get_session_factory
    with get_session_factory(get_settings().database_url)() as db:
        tenant = db.get(TenantModel, tenant_id)
        if tenant is None:
            return
        actor = actor or {}
        metadata = {key: value for key, value in {
            'evidence_kind': 'business_request_completed',
            'request_id': request_id, 'duration_ms': duration_ms,
            'handler': handler, 'principal_type': actor.get('principal_type'),
            'actor_name': actor.get('name'), 'actor_role': actor.get('role'),
            'access_surface': actor.get('access_surface'),
        }.items() if value is not None}
        db.add(AuditEventModel(
            tenant_id=tenant_id, tenant_name=tenant.display_name[:120],
            actor_user_id=actor_id or 'unknown', actor_email=actor.get('email'),
            action='business.record.updated', subject_type='business', subject_id=tenant_id,
            description=f'{method} {route} returned HTTP {status_code}'[:255] if method and route else 'Successful business update recorded',
            request_method=method, request_path=route[:255] if route else None,
            status_code=status_code, user_agent=user_agent[:500] if user_agent else None,
            metadata_json=metadata,
        ))
        db.commit()


def activity_subquery():
    audit=AuditEventModel
    paths=or_(*(audit.request_path.startswith(prefix) for prefix in (*PREFIXES, *('/api'+p for p in PREFIXES))))
    historical=and_(audit.action=='api.request.mutation',audit.request_method.in_(['POST','PUT','PATCH','DELETE']),
        audit.status_code>=200,audit.status_code<300,paths,*(~audit.request_path.contains(segment) for segment in READ_SEGMENTS))
    explicit=and_(audit.action.in_(['business.record.updated','platform.tenant.updated','business.lifecycle.updated','business.permissions.reconciled']),or_(audit.status_code.is_(None),and_(audit.status_code>=200,audit.status_code<300)))
    return select(audit.tenant_id,func.max(audit.created_at).label('last_updated')).where(or_(historical,explicit)).group_by(audit.tenant_id).subquery()


def recent_businesses(query):
    activity=activity_subquery()
    return query.outerjoin(activity,activity.c.tenant_id==TenantModel.id).order_by(
        func.coalesce(activity.c.last_updated,TenantModel.created_at).desc(),TenantModel.id)


def iso(value):
    if value is None:return None
    return (value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)).isoformat()


def add_business_dates(db, items):
    if not items:return items
    ids=[str(item['id']) for item in items]
    activity=activity_subquery()
    rows=db.execute(select(TenantModel.id,TenantModel.created_at,activity.c.last_updated).outerjoin(
        activity,activity.c.tenant_id==TenantModel.id).where(TenantModel.id.in_(ids))).all()
    dates={str(row.id):{'onboardedAt':iso(row.created_at),'lastUpdatedAt':iso(row.last_updated)} for row in rows}
    result=[{**item,**dates.get(str(item['id']),{})} for item in items]
    return sorted(result,key=lambda item:(-(datetime.fromisoformat(item.get('lastUpdatedAt') or item.get('onboardedAt')).timestamp()) if item.get('lastUpdatedAt') or item.get('onboardedAt') else float('inf'),str(item['id'])))
