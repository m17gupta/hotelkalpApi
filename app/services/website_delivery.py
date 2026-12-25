"""Delivery preferences on the existing canonical website record, not deployment."""
from datetime import datetime, UTC
from fastapi import HTTPException
from sqlalchemy import select
from app.db.models import TenantModel, TenantWebsiteModel
from app.repositories.platform import create_audit_event
from app.schemas.website_delivery import route_segment
from app.core.config import get_settings
from app.services.website_hosts import reserved_website_host

KEY = 'websiteDelivery'

def scoped_records(db, session, *, lock=False):
    if not session.tenant_id or not session.user_id:
        raise HTTPException(403, 'Select an authorized business.')
    query = select(TenantModel).where(TenantModel.id == session.tenant_id)
    tenant = db.scalar(query.with_for_update() if lock else query)
    if tenant is None:
        query = select(TenantModel).where(TenantModel.slug == session.tenant_id)
        tenant = db.scalar(query.with_for_update() if lock else query)
    if not tenant or (session.tenant_slug and session.tenant_slug != tenant.slug):
        raise HTTPException(403, 'Business scope does not match the session.')
    site_query = select(TenantWebsiteModel).where(TenantWebsiteModel.tenant_id == tenant.id)
    site = db.scalar(site_query.with_for_update() if lock else site_query)
    return tenant, site

def projection(tenant, site):
    config = dict((site.metadata_json or {}).get(KEY) or {}) if site else {}
    try:
        slug = route_segment(tenant.slug)
        suffix = route_segment(config.get('hookupSuffix', 'hookup'))
    except (ValueError, TypeError):
        raise HTTPException(409, 'The saved business slug or card suffix is not compatible with Hub routing.')
    return {'contractVersion': 'website.delivery.v1', 'businessSlug': slug,
            'revision': config.get('revision', 0), 'saved': bool(config),
            'mode': config.get('mode') or 'platform-subdomain', 'hookupSuffix': suffix,
            'addresses': {'hub-path': f'https://hub.kalptree.xyz/{slug}',
                          'platform-subdomain': f'https://{slug}.kalptree.xyz',
                          'hookup': f'https://hub.kalptree.xyz/{slug}/',
                          'hookup-proposal': f'https://hub.kalptree.xyz/{slug}/{suffix}'},
            'configurationAvailable': site is not None,
            'publication': {'state': 'not-verified', 'reason': 'Saved preferences are not a deployment or card migration receipt.'}}

def read(db, session):
    return projection(*scoped_records(db, session))

def save(db, store, session, payload):
    if getattr(session, 'role_context_role', None):
        raise HTTPException(403, 'Role preview cannot change website delivery settings.')
    tenant, site = scoped_records(db, session, lock=True)
    if not site:
        raise HTTPException(409, 'Register this business website through the existing website setup before saving delivery settings.')
    current = dict((site.metadata_json or {}).get(KEY) or {})
    candidate = {'mode': payload.mode, 'hookupSuffix': payload.hookupSuffix}
    if current.get('requestId') == str(payload.requestId):
        if any(current.get(k) != v for k, v in candidate.items()):
            raise HTTPException(409, 'Request identifier already used for different settings.')
        return projection(tenant, site)
    if current.get('revision', 0) != payload.expectedRevision:
        raise HTTPException(409, 'Delivery settings changed. Reload before saving.')
    if payload.mode == 'platform-subdomain' and reserved_website_host(get_settings(), f'{tenant.slug}.kalptree.xyz'):
        raise HTTPException(409, 'This subdomain is reserved. Use a Hub path instead.')
    # The server reads canonical page routes; the client cannot claim a free path.
    if not tenant.mongo_db_name:
        raise HTTPException(409, 'Business content storage is not configured.')
    pages = store.list_documents(collection='site_pages', tenant_slug=tenant.slug, database_name=tenant.mongo_db_name)
    for row in pages:
        page = row.get('payload') or row
        path = str(page.get('route_path') or page.get('slug') or row.get('document_key') or '').strip('/')
        if path.split('/')[0] == payload.hookupSuffix:
            raise HTTPException(409, 'Hookup suffix conflicts with an existing website page.')
    next_config = {**candidate, 'revision': payload.expectedRevision + 1,
                   'requestId': str(payload.requestId), 'updatedAt': datetime.now(UTC).isoformat(),
                   'updatedBy': session.user_id}
    site.metadata_json = {**(site.metadata_json or {}), KEY: next_config}
    create_audit_event(db, tenant_id=tenant.id, actor_user_id=session.user_id,
                      action='website.delivery.settings.saved', subject_type='tenant_website',
                      subject_id=site.id, metadata_json={'before': current, 'after': next_config}, force=True)
    db.commit()
    return projection(tenant, site)
