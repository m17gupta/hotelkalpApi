"""Business suspension is persisted independently of grants and user identities."""
from fastapi import HTTPException
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from app.db.models import BusinessLifecycleModel, AuditEventModel, TenantModel


def lifecycle_view(db, tenant_id):
    row = db.get(BusinessLifecycleModel, tenant_id)
    return {'status': row.status if row else 'active', 'revision': row.revision if row else 0}


def enforce_business_status(db, session, request):
    if not session.tenant_id or session.tenant_id == 'platform_control':
        return
    # Account switching and control-plane recovery retain their own guards.
    path = request.url.path.removeprefix('/api') + '/'
    if session.user_id and path.startswith(('/auth/', '/platform/', '/mobile/platform-', '/mobile/agencies/', '/v2/operations/')):
        return
    if lifecycle_view(db, session.tenant_id)['status'] != 'active':
        raise HTTPException(403, {'code': 'business_disabled', 'message': 'This business is disabled. Contact an authorized administrator.'})


def change_status(db, tenant: TenantModel, *, status, revision, actor, reason):
    if revision == 0:
        if db.get(BusinessLifecycleModel, tenant.id):
            raise HTTPException(409, 'Business status changed. Reload before saving.')
        db.add(BusinessLifecycleModel(tenant_id=tenant.id, status=status, revision=1, changed_by=actor, reason=reason))
    else:
        result = db.execute(update(BusinessLifecycleModel).where(BusinessLifecycleModel.tenant_id == tenant.id,
            BusinessLifecycleModel.revision == revision).values(status=status, revision=revision + 1, changed_by=actor, reason=reason))
        if result.rowcount != 1:
            raise HTTPException(409, 'Business status changed. Reload before saving.')
    db.add(AuditEventModel(tenant_id=tenant.id, actor_user_id=actor, action='business.lifecycle.updated',
        subject_type='business', subject_id=tenant.id, status_code=200, metadata_json={'status': status, 'reason': reason}))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, 'Business status changed. Reload before saving.')
    db.expire_all()
    return lifecycle_view(db, tenant.id)
