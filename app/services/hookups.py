"""Business-owned Hookup use cases. No private Blueprint or draft enters a public read."""
from datetime import UTC, date, datetime, timedelta
from hashlib import sha256
import json
from uuid import uuid4
from urllib.parse import urlsplit
from jose import jwt, JWTError
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from app.db.hookup_models import Hookup, HookupRevision, HookupSlug, HookupCommand, HookupEvent
from app.db.models import TenantModel, BusinessAllocationModel, BusinessLifecycleModel
from app.repositories.hookups import HookupRepository
from app.schemas.hookups import Content, VERSION, safe_url
from app.services.business_allocations import VERTICALS
from app.services.hookup_details import details


class HookupError(Exception):
    def __init__(self, status, message): self.status, self.message = status, message


def fail(status, message): raise HookupError(status, message)
def now(): return datetime.now(UTC).isoformat()
def digest(value): return sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def vertical_path(vertical):
    # Preserve existing CMS links even after moving new CMS businesses to Portfolio.
    if vertical == 'cms': return 'cms'
    if vertical not in VERTICALS: fail(409, 'The business has no supported canonical vertical.')
    return 'hotels' if vertical == 'hotel' else vertical.replace('_', '-')


def route_path(revision):
    # Country is captured from canonical business facts when saving a revision.
    # Old vertical paths remain owned aliases; printed QR identity never changes.
    country = (revision.content or {}).get('countryCode')
    from app.services.business_profile import COUNTRIES
    if country and country.upper() not in COUNTRIES:
        fail(409, 'Complete the business country in Business profile.')
    return f'/{country or vertical_path(revision.vertical)}/{revision.slug}'


def origin(settings):
    value = settings.hookups_public_origin.rstrip('/')
    p = urlsplit(value)
    local = settings.env in {'development', 'test', 'testing'} and p.hostname in {'localhost', '127.0.0.1'}
    if p.username or p.password or p.path or p.query or p.fragment or not p.hostname or (p.scheme != 'https' and not (local and p.scheme == 'http')):
        fail(503, 'The public Hookup origin is not configured correctly.')
    if not local and (p.hostname != 'kalptree.xyz' or p.port not in {None, 443}): fail(503, 'Hookups use the canonical Kalptree domain.')
    return value


def authorized(db, session, permission='publishing.pages.read'):
    from app.core.business_scope import active_business
    tenant = active_business(db, session, permission)
    allocation = db.get(BusinessAllocationModel, tenant.id)
    # Public business identity exists independently of website/module allocation.
    # Existing tenant metadata is the compatibility source, never a client role.
    vertical = allocation.primary_vertical if allocation else tenant.business_type
    if vertical != 'cms' and vertical not in VERTICALS:
        packs = str(tenant.vertical_packs or '').replace(',', ' ').split()
        vertical = next((p for p in packs if p == 'cms' or p in VERTICALS), None)
    vertical_path(vertical)
    return tenant, vertical


def decisions(session):
    permissions = session.permissions or []
    return {'edit': 'publishing.pages.manage' in permissions,
            'publish': 'publishing.pages.publish' in permissions,
            'editBusiness': 'publishing.blueprints.manage' in permissions and 'publishing.blueprints.read' in permissions}


def workspace(db, tenant, vertical, settings, session, database=None):
    repo = HookupRepository(db)
    head = repo.for_business(tenant.id)
    draft = repo.revision(head.draft_id) if head else None
    published = repo.revision(head.published_id) if head else None
    state = ('published' if published else 'preview' if head and head.preview_id == head.draft_id and draft
             else 'unpublished' if head and head.ever_published else 'draft')
    public_url = origin(settings) + route_path(published) if published else None
    content = draft.content if draft else Content(name=tenant.display_name[:120], profileSource='business').model_dump()
    if database is not None:
        content = canonical_content(content, database, tenant.id, tenant.display_name)
    return {'contractVersion': VERSION, 'businessId': tenant.id, 'hookupId': head.id if head else None,
            'details': details(database, tenant, vertical, content, db.get(BusinessAllocationModel,tenant.id)),
            'version': head.version if head else 0, 'status': state, 'permissions': decisions(session),
            'vertical': vertical_path(vertical), 'publicUrl': public_url,
            'proposedUrl': (f"{origin(settings)}/{content['countryCode']}/{draft.slug if draft else tenant.slug}"
                            if content.get('countryCode') else None),
            'qrUrl': f'{origin(settings)}/q/{head.id}' if published else None,
            'nfcUrl': f'{origin(settings)}/q/{head.id}?source=nfc' if published else None,
            'publishedRevisionId': head.published_id if head else None,
            'previewed': bool(draft and head.preview_id == draft.id),
            'hasUnpublishedChanges': bool(draft and (not published or published.id != draft.id)),
            'draft': {'revisionId': draft.id if draft else None, 'slug': draft.slug if draft else tenant.slug,
                      'content': content},
            'observedAt': now()}


def canonical_content(content, database, tenant_id, fallback_name=''):
    content = Content.model_validate(content).model_dump()
    if content['profileSource'] != 'business':
        return content
    from app.services.business_presence import profile
    source = profile(database, tenant_id, fallback_name or content['name'])
    actions = [a for a in content['actions'] if a['kind'] not in {'call', 'website', 'map'} and a['id'] not in {'business-call', 'business-website', 'business-map'}]
    occupied = {a['id'] for a in actions} | {item['id'] for item in content['catalog']}
    for kind, label, value in [('call', 'Call', 'tel:' + source['phone'] if source['phone'] else ''), ('website', 'Website', source['website']), ('map', 'Directions', source['googleMapsUrl'])]:
        if value:
            identity = f'business-{kind}'
            while identity in occupied:
                identity += '-1'
            actions.append({'id': identity, 'kind': kind, 'label': label, 'url': value})
    # Canonical identity is projected on every read. Submitted copies never
    # become authority and must not write back into the Business profile.
    return {**content, **{key: source[key] for key in ('name', 'description', 'address', 'logoMediaId', 'countryCode')}, 'actions': actions[:20]}


def validate_business_actions(submitted, canonical):
    """A draft command must not report success for discarded contact edits.

    Read projections still refresh from Business Profile. A stale editor must
    reload that projection before saving; this command never writes the profile.
    Legacy snapshot actions keep their existing ownership.
    """
    if submitted['profileSource'] != 'business':
        return

    def owned_actions(content):
        return sorted((a for a in content['actions']
                       if a['kind'] in {'call', 'website', 'map'}
                       or a['id'] in {'business-call', 'business-website', 'business-map'}),
                      key=lambda action: action['id'])

    if owned_actions(submitted) != owned_actions(canonical):
        fail(422, 'Call, Website and Directions come from Business Profile. '
             'Update them there, reload Hookup, then save your draft.')


def resolve_public_images(ids, database):
    """Resolve a bounded set of owned public images; never fetch remote URLs."""
    from bson import ObjectId
    lookup = {identity: ObjectId(identity) if ObjectId.is_valid(identity) else identity for identity in filter(None, ids)}
    rows = {str(row['_id']): row for row in database['media'].find({'_id': {'$in': list(lookup.values())}})} if lookup else {}
    images = {}
    for identity, media_id in lookup.items():
        row = rows.get(str(media_id))
        mime = str(((row or {}).get('branding') or {}).get('mimeType') or (row or {}).get('type') or '').lower().lstrip('.')
        # The canonical /media uploader stores extensions (png/jpg/...) and its
        # public library includes legacy rows with no visibility field.
        mime = {'png':'image/png','jpg':'image/jpeg','jpeg':'image/jpeg','webp':'image/webp','avif':'image/avif','gif':'image/gif'}.get(mime, mime)
        if not row or row.get('visibility') not in {None, 'public'} or row.get('category') in {'customer', 'payment'} or row.get('deletedAt') or row.get('isDeleted') or mime not in {'image/png', 'image/jpeg', 'image/webp', 'image/avif', 'image/gif'}:
            fail(422, 'Choose an owned public image from Material Library.')
        url = row.get('url') or ''
        try: safe_url(url)
        except ValueError: fail(422, 'This image needs a public HTTPS media URL.')
        images[identity] = {'id': identity, 'url': url, 'alt': str(row.get('alt') or row.get('altText') or row.get('filename') or row.get('name') or '')[:160]}
    return images, {identity: rows[str(media_id)] for identity, media_id in lookup.items()}


def hydrate(content, database):
    """Resolve canonical, owned public image IDs at every exposure; never fetch arbitrary URLs."""
    content = Content.model_validate(content).model_dump()
    ids = list(dict.fromkeys([content['logoMediaId'], content['paymentQrMediaId'], *content['galleryMediaIds'], *[x['mediaId'] for x in content['catalog']]]))
    images, _ = resolve_public_images(ids, database)
    return {**content, 'logo': images.get(content['logoMediaId']), 'paymentQr': images.get(content['paymentQrMediaId']),
            'gallery': [images[x] for x in content['galleryMediaIds']],
            'catalog': [{**item, 'image': images.get(item['mediaId'])} for item in content['catalog']]}


def gallery_media(db, session, identity, database):
    """Current saved gallery membership, independent of asset folders or list caps."""
    tenant, _ = authorized(db, session)
    if 'media.assets.read' not in (session.permissions or []):
        fail(403, 'Media library read access is required.')
    repo = HookupRepository(db)
    head = repo.for_business(tenant.id)
    if not head or head.id != identity or not head.draft_id:
        fail(404, 'Save a shared draft before viewing its gallery in Material Library.')
    revision = repo.revision(head.draft_id)
    if not revision or revision.hookup_id != head.id:
        fail(503, 'The saved gallery revision is unavailable. Reload Hookup.')
    content = Content.model_validate(revision.content)
    images, rows = resolve_public_images(content.galleryMediaIds, database)
    data = []
    for media_id in content.galleryMediaIds:
        row = rows[media_id]
        data.append({**images[media_id], 'alt': str(row.get('alt') or row.get('altText') or ''),
                     'filename': str(row.get('filename') or row.get('name') or media_id),
                     'foldername': str(row.get('foldername') or ''),
                     'tags': [tag for tag in (row.get('tags') or []) if isinstance(tag, str)]
                     if isinstance(row.get('tags'), list) else [], 'type': 'image'})
    return {'contractVersion': VERSION, 'businessId': tenant.id, 'success': True,
            'gallery': {'id': head.id, 'name': content.galleryName, 'revisionId': revision.id,
                        'mediaIds': content.galleryMediaIds, 'source': 'draft'}, 'data': data}


def command(db, session, payload, operation, key, settings, database):
    permission = 'publishing.pages.publish' if operation in {'publish', 'unpublish'} else 'publishing.pages.manage'
    tenant, vertical = authorized(db, session, permission)
    # Validate origin before committing, including create/save commands.
    origin(settings)
    repo = HookupRepository(db)
    identity = digest([tenant.id, str(key)])
    normalized_payload = payload.model_dump(mode='json')
    if operation == 'draft' and 'presentation' not in payload.content.model_fields_set:
        normalized_payload['content'].pop('presentation', None)
    fingerprint = digest([session.user_id, operation, normalized_payload])
    previous = repo.command(identity)
    if previous:
        accepted_fingerprints = {fingerprint}
        # Preserve retry receipts written before the additive galleryName field.
        # An explicit new name must never match an older unnamed request.
        if operation == 'draft' and 'galleryName' not in payload.content.model_fields_set:
            legacy_payload = {**normalized_payload, 'content': {name: value for name, value in normalized_payload['content'].items() if name != 'galleryName'}}
            accepted_fingerprints.add(digest([session.user_id, operation, legacy_payload]))
        if previous.fingerprint not in accepted_fingerprints: fail(409, 'The command key was already used for different input.')
        return {**workspace(db, tenant, vertical, settings, session, database), 'replayed': True}
    head = repo.for_business(tenant.id)
    expected = payload.expectedVersion
    if (head.version if head else 0) != expected: fail(409, 'Hookup changed. Reload before saving or publishing.')
    if not head and operation != 'draft': fail(409, 'Save a shared draft first.')
    try:
        if not head:
            head = Hookup(id=str(uuid4()), tenant_id=tenant.id, version=0)
            db.add(head)
            db.flush()
        draft = repo.revision(head.draft_id)
        changes = {}
        if operation == 'draft':
            submitted = payload.content.model_dump()
            # Old clients must not reset a renamed gallery when sending their
            # previous complete Content shape without this additive field.
            if draft and 'galleryName' not in payload.content.model_fields_set:
                submitted['galleryName'] = Content.model_validate(draft.content).galleryName
            if draft and 'presentation' not in payload.content.model_fields_set:
                submitted['presentation'] = draft.content.get('presentation')
            canonical = canonical_content(submitted, database, tenant.id, tenant.display_name)
            validate_business_actions(submitted, canonical)
            if canonical['profileSource'] == 'business' and not canonical.get('countryCode'):
                fail(422, 'Choose the business country in Business profile to generate its public link.')
            hydrate(canonical, database)
            draft = HookupRevision(id=str(uuid4()), hookup_id=head.id, number=expected + 1,
                                   vertical=vertical, slug=payload.slug, content=canonical, created_at=now())
            path = route_path(draft)
            reservation = repo.slug(path)
            if reservation and reservation.hookup_id != head.id: fail(409, 'This public path belongs to another business.')
            if not reservation: db.add(HookupSlug(path=path, hookup_id=head.id, was_published=False))
            db.add(draft)
            changes = {'draft_id': draft.id, 'preview_id': None}
        elif operation == 'preview':
            if not draft: fail(409, 'Save a shared draft first.')
            hydrate(canonical_content(draft.content, database, tenant.id, tenant.display_name), database)
            changes = {'preview_id': draft.id}
        elif operation == 'publish':
            if not draft or head.preview_id != draft.id: fail(409, 'Preview this exact saved revision before publishing.')
            if draft.vertical != vertical: fail(409, 'Business vertical changed. Save and preview a new draft.')
            hydrate(canonical_content(draft.content, database, tenant.id, tenant.display_name), database)
            reservation = repo.slug(route_path(draft))
            if not reservation or reservation.hookup_id != head.id: fail(409, 'Public path ownership could not be confirmed.')
            reservation.was_published = True
            changes = {'published_id': draft.id, 'ever_published': True}
        elif operation == 'unpublish':
            changes = {'published_id': None, 'preview_id': None}
        else: fail(422, 'Unsupported Hookup operation.')
        if not repo.advance(head, expected, **changes): fail(409, 'Hookup changed. Reload before retrying.')
        db.add(HookupCommand(id=identity, tenant_id=tenant.id, hookup_id=head.id, actor_id=session.user_id,
                            operation=operation, fingerprint=fingerprint, from_version=expected,
                            to_version=expected + 1, created_at=now()))
        db.commit()
    except IntegrityError:
        db.rollback()
        fail(409, 'A concurrent command or reserved path conflicts. Reload to reconcile before retrying.')
    except Exception:
        db.rollback()
        raise
    return {**workspace(db, tenant, vertical, settings, session, database), 'replayed': False}


def public_revision(db, identity):
    repo = HookupRepository(db)
    head = repo.public_head(identity)
    if not head or not head.published_id: fail(404, 'This Hookup is not published.')
    tenant = db.get(TenantModel, head.tenant_id)
    allocation = db.get(BusinessAllocationModel, head.tenant_id)
    lifecycle = db.get(BusinessLifecycleModel, head.tenant_id)
    if not tenant or not tenant.mongo_db_name or (lifecycle and lifecycle.status != 'active'):
        fail(404, 'This Hookup is not available.')
    revision = repo.revision(head.published_id)
    if not revision or revision.hookup_id != head.id: fail(503, 'The published revision is unavailable.')
    if revision.content.get('profileSource', 'snapshot') == 'snapshot' and (not allocation or (allocation.modules_json or {}).get('cms.workspace') is not True):
        fail(404, 'This legacy website Hookup is unavailable.')
    return head, revision, tenant


def activate_business_profile(db, session, payload, key, settings, database):
    """Initialize a missing public presence from approved public business facts.

    Never republish an explicitly unpublished profile or replace a legacy draft.
    Creation, route reservation and audit are one transaction, safe to reconcile.
    """
    tenant, vertical = authorized(db, session, 'publishing.pages.publish')
    if 'publishing.pages.manage' not in (session.permissions or []):
        fail(403, 'Your access does not allow creating this Hookup.')
    origin(settings)
    repo = HookupRepository(db)
    identity = digest([tenant.id, str(key)])
    fingerprint = digest([session.user_id, 'activate-profile', payload.model_dump(mode='json')])
    previous = repo.command(identity)
    if previous:
        if previous.fingerprint != fingerprint:
            fail(409, 'The command key was already used for different input.')
        return {**workspace(db, tenant, vertical, settings, session, database), 'replayed': True}
    existing = repo.for_business(tenant.id)
    if existing or payload.expectedVersion != 0:
        fail(409, 'A saved Hookup already exists. Reload its current state.')
    content = canonical_content(Content(name=tenant.display_name[:120], profileSource='business').model_dump(), database, tenant.id, tenant.display_name)
    if not content.get('countryCode'):
        fail(422, 'Choose the business country in Business profile to generate its public link.')
    # Validate the server-owned slug and media before any write.
    from app.schemas.hookups import Draft
    Draft(expectedVersion=0, slug=tenant.slug, content=content)
    hydrate(content, database)
    try:
        head = Hookup(id=str(uuid4()), tenant_id=tenant.id, version=0)
        db.add(head)
        db.flush()
        revision = HookupRevision(id=str(uuid4()), hookup_id=head.id, number=1,
                                  vertical=vertical, slug=tenant.slug, content=content, created_at=now())
        path = route_path(revision)
        if repo.slug(path):
            fail(409, 'This country and slug belong to another business. Update the business slug first.')
        db.add(revision)
        db.add(HookupSlug(path=path, hookup_id=head.id, was_published=True))
        db.flush()
        if not repo.advance(head, 0, draft_id=revision.id, preview_id=revision.id, published_id=revision.id, ever_published=True):
            fail(409, 'Hookup changed. Reload before retrying.')
        db.add(HookupCommand(id=identity, tenant_id=tenant.id, hookup_id=head.id, actor_id=session.user_id,
                            operation='activate-profile', fingerprint=fingerprint, from_version=0, to_version=1, created_at=now()))
        db.commit()
    except IntegrityError:
        db.rollback()
        fail(409, 'Hookup was created concurrently. Reload its current state.')
    except Exception:
        db.rollback()
        raise
    return {**workspace(db, tenant, vertical, settings, session, database), 'replayed': False}


def resolve(db, vertical, slug, settings):
    reservation = HookupRepository(db).slug(f'/{vertical}/{slug}')
    if not reservation or not reservation.was_published: fail(404, 'This Hookup is not published.')
    head, revision, tenant = public_revision(db, reservation.hookup_id)
    return head, revision, tenant, route_path(revision) != reservation.path


def public_payload(head, revision, settings, database, *, preview=False, tenant=None, db=None):
    content = canonical_content(revision.content, database, head.tenant_id, tenant.display_name if tenant else '')
    return {'contractVersion': VERSION, 'hookupId': head.id, 'revisionId': revision.id,
            'details': details(database,tenant,revision.vertical,content,
                               db.get(BusinessAllocationModel,tenant.id)) if tenant and db else {},
            'path': route_path(revision), 'canonicalUrl': origin(settings) + route_path(revision),
            'preview': preview, 'content': hydrate(content, database)}


def visit_token(event, settings):
    issued = int(datetime.fromisoformat(event.occurred_at).timestamp())
    return jwt.encode({'aud': 'hookup-visit-v1', 'hid': event.hookup_id, 'rid': event.revision_id,
                       'vid': event.visit_id, 'source': event.source, 'iat': issued, 'exp': issued + 1800},
                      settings.jwt_secret, algorithm='HS256')


def record_visit(db, identity, payload, settings):
    key = digest([identity, str(payload.eventId)])
    # Page views previously had an empty target. Only this bounded class is
    # retained for views. Click targets continue to identify published links.
    target = 'device:' + payload.device if payload.device != 'unknown' else ''
    fingerprint = digest(['page_view', payload.source, target] if target else ['page_view', payload.source])
    event = db.get(HookupEvent, key)
    if event:
        if event.fingerprint != fingerprint: fail(409, 'Event ID was already used for different input.')
        return {'accepted': True, 'duplicate': True, 'receipt': visit_token(event, settings)}
    # Serialize ingestion per Hookup for bounded admission on PostgreSQL. No IP,
    # fingerprint, cookie, referrer URL or account identifier is collected.
    # Acquire the same row lock used by publication UPDATE before inspecting the
    # pointer: a concurrent unpublish must not admit a newly recorded visit.
    db.scalar(select(Hookup).where(Hookup.id == identity).with_for_update().execution_options(populate_existing=True))
    _, revision, tenant = public_revision(db, identity)
    recent = (datetime.now(UTC) - timedelta(minutes=1)).isoformat()
    count = db.scalar(select(func.count()).select_from(HookupEvent).where(HookupEvent.hookup_id == identity,
                        HookupEvent.kind == 'page_view', HookupEvent.occurred_at >= recent))
    if count >= 600: fail(429, 'Too many visits. Try later.')
    event = HookupEvent(id=key, hookup_id=identity, revision_id=revision.id, visit_id=str(payload.eventId),
                        kind='page_view', target=target, source=payload.source, fingerprint=fingerprint, occurred_at=now())
    try:
        db.add(event)
        db.commit()
    except IntegrityError:
        db.rollback()
        existing = db.get(HookupEvent, key)
        if not existing or existing.fingerprint != fingerprint: fail(409, 'Concurrent visit conflicts. Reload the page.')
        return {'accepted': True, 'duplicate': True, 'receipt': visit_token(existing, settings)}
    return {'accepted': True, 'duplicate': False, 'receipt': visit_token(event, settings)}


def record_event(db, identity, payload, settings):
    try:
        claims = jwt.decode(payload.receipt, settings.jwt_secret, algorithms=['HS256'], audience='hookup-visit-v1')
        if claims['hid'] != identity: fail(403, 'Visit receipt is for another Hookup.')
    except (JWTError, KeyError): fail(403, 'Visit receipt is invalid or expired.')
    key = digest([identity, str(payload.eventId)])
    fingerprint = digest([claims['vid'], payload.kind, payload.target])
    previous = db.get(HookupEvent, key)
    if previous:
        if previous.fingerprint != fingerprint: fail(409, 'Event ID was already used for different input.')
        return {'accepted': True, 'duplicate': True}
    db.scalar(select(Hookup).where(Hookup.id == identity).with_for_update().execution_options(populate_existing=True))
    _, revision, tenant = public_revision(db, identity)
    if revision.id != claims['rid']: fail(409, 'The public page changed. Reload it before recording interactions.')
    content_value = revision.content
    if content_value.get('profileSource') == 'business':
        from app.db.mongo import get_runtime_mongo_database
        database = get_runtime_mongo_database(settings, database_name=tenant.mongo_db_name)
        content_value = canonical_content(content_value, database, tenant.id, tenant.display_name)
        if payload.target.startswith('auto-'):
            extra = details(database, tenant, revision.vertical, content_value, db.get(BusinessAllocationModel, tenant.id))
            content_value['actions'] = [a for a in content_value['actions'] + extra.get('links', []) if a['id'] == payload.target]
    content = Content.model_validate(content_value)
    if payload.kind == 'action_click' and payload.target == 'payment-qr': valid = bool(content.paymentQrMediaId)
    elif payload.kind == 'gallery_click': valid = payload.target in content.galleryMediaIds
    elif payload.kind == 'catalog_click': valid = payload.target in [x.id for x in content.catalog] or any(a.id == payload.target and a.kind == 'catalog' for a in content.actions)
    else:
        action = next((a for a in content.actions if a.id == payload.target), None)
        valid = action and payload.kind == {'booking': 'booking_click', 'call': 'call_click', 'catalog': 'catalog_click'}.get(action.kind, 'action_click')
    if not valid: fail(422, 'This interaction does not match the published page.')
    count = db.scalar(select(func.count()).select_from(HookupEvent).where(HookupEvent.hookup_id == identity, HookupEvent.visit_id == claims['vid']))
    if count >= 100: fail(429, 'This visit has reached its interaction limit.')
    db.add(HookupEvent(id=key, hookup_id=identity, revision_id=revision.id, visit_id=claims['vid'], kind=payload.kind,
                       target=payload.target, source=claims['source'], fingerprint=fingerprint, occurred_at=now()))
    try: db.commit()
    except IntegrityError:
        db.rollback()
        existing = db.get(HookupEvent, key)
        if not existing or existing.fingerprint != fingerprint: fail(409, 'Event conflicts with an existing interaction.')
        return {'accepted': True, 'duplicate': True}
    return {'accepted': True, 'duplicate': False}


def analytics(db, tenant, start: date, end: date, source=None):
    if end < start or (end-start).days > 89: fail(422, 'Choose a date range of up to 90 days.')
    if start < datetime.now(UTC).date() - timedelta(days=89): fail(422, 'Analytics are retained for 90 days.')
    head = HookupRepository(db).for_business(tenant.id)
    filters = [HookupEvent.hookup_id == (head.id if head else ''), HookupEvent.occurred_at >= start.isoformat(),
               HookupEvent.occurred_at < (end + timedelta(days=1)).isoformat()]
    if source: filters.append(HookupEvent.source == source)
    counts = dict(db.execute(select(HookupEvent.kind, func.count()).where(*filters).group_by(HookupEvent.kind)).all())
    sources = dict(db.execute(select(HookupEvent.source, func.count()).where(*filters, HookupEvent.kind == 'page_view').group_by(HookupEvent.source)).all())
    daily = db.execute(_daily_counts(filters)).all()
    devices, pages = {}, {}
    views = [*filters, HookupEvent.kind == 'page_view']
    for target, count in db.execute(select(HookupEvent.target, func.count()).where(*views).group_by(HookupEvent.target)):
        key = target[7:] if target in {'device:mobile','device:tablet','device:desktop'} else 'unknown'
        devices[key] = devices.get(key, 0) + count
    per_revision = (select(HookupEvent.revision_id, func.count().label('views'))
                    .where(*views).group_by(HookupEvent.revision_id).subquery())
    if head:
        for revision, count in db.execute(select(HookupRevision, per_revision.c.views)
                .join(per_revision, per_revision.c.revision_id == HookupRevision.id)
                .where(HookupRevision.hookup_id == head.id)):
            path = route_path(revision)
            pages[path] = pages.get(path, 0) + count
    targets = db.execute(select(HookupEvent.kind, HookupEvent.target, func.count()).where(*filters, HookupEvent.kind != 'page_view')
                        .group_by(HookupEvent.kind, HookupEvent.target).order_by(func.count().desc()).limit(100)).all()
    return {'contractVersion': VERSION, 'businessId': tenant.id, 'hookupId': head.id if head else None,
            'from': start.isoformat(), 'to': end.isoformat(), 'timezone': 'UTC', 'source': source,
            'counts': {kind: counts.get(kind, 0) for kind in ['page_view', 'booking_click', 'call_click', 'gallery_click', 'catalog_click', 'action_click']},
            'devices': devices, 'pages': pages,
            'sources': sources, 'daily': [{'date': day, 'kind': kind, 'count': count} for day, kind, count in daily],
            'targets': [{'kind': kind, 'target': target, 'count': count} for kind, target, count in targets],
            'observedAt': now(), 'retentionDays': 90, 'metric': 'Recorded page loads and clicks; not unique people or confirmed bookings.'}


def _daily_counts(filters):
    # PostgreSQL compares parameter identities when matching grouped expressions.
    day = func.substr(HookupEvent.occurred_at, 1, 10)
    return (select(day, HookupEvent.kind, func.count()).where(*filters)
            .group_by(day, HookupEvent.kind).order_by(day, HookupEvent.kind))
