"""Business appointment use cases; no CMS dependency and no provider execution."""
from datetime import UTC, datetime, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from sqlalchemy.exc import IntegrityError
from app.db.models import BusinessAllocationModel, BusinessLifecycleModel, TenantModel
from app.repositories.platform import enqueue_outbox_event
from app.services.business_allocations import serialize as allocation_projection
from app.modules.appointments.domain.scheduling import available_slots, fail, transition, validate_answers
from app.modules.appointments.api.schemas import Configuration, VERSION
from app.modules.appointments.infrastructure.models import Appointment, AppointmentSettings
from app.modules.appointments.infrastructure.repository import Repository, digest


def now():
    return datetime.now(UTC)


def active_business(db, identity, public=False):
    tenant = db.get(TenantModel, identity)
    allocation = db.get(BusinessAllocationModel, identity)
    lifecycle = db.get(BusinessLifecycleModel, identity)
    assigned = allocation_projection(tenant, allocation) if tenant else {}
    enabled = bool(tenant and tenant.mongo_db_name and
        assigned.get('modules', {}).get('appointments.workspace') is True and
        assigned.get('features', {}).get('appointments.booking') is True and
        (not lifecycle or lifecycle.status == 'active'))
    if not enabled:
        fail(404 if public else 403, 'Appointments is unavailable for this business.')
    return tenant


def authorized(db, session, permission='appointments.read'):
    if not session.user_id or not session.tenant_id or permission not in (session.permissions or []):
        fail(403, 'Your access does not allow this appointment action.')
    tenant = active_business(db, session.tenant_id)
    if tenant.mongo_db_name != session.tenant_db_name:
        fail(403, 'Select an authorized business.')
    return tenant


def decisions(db, session):
    tenant = db.get(TenantModel, session.tenant_id) if session.tenant_id else None
    if not session.user_id or not tenant or tenant.mongo_db_name != session.tenant_db_name:
        fail(403, 'Select an authorized business.')
    try:
        active_business(db, tenant.id)
        enabled = True
    except Exception as error:
        from app.modules.appointments.domain.scheduling import AppointmentError
        if not isinstance(error, AppointmentError):
            raise
        enabled = False
    permissions = session.permissions or []
    return {'enabled': enabled and 'appointments.read' in permissions,
        'read': enabled and 'appointments.read' in permissions,
        'manage': enabled and 'appointments.manage' in permissions,
        'setup': enabled and 'appointments.settings.manage' in permissions,
        'cmsRequired': False}


def envelope(tenant, data):
    return {'contractVersion': VERSION, 'businessId': tenant.id, 'observedAt': now().isoformat(), 'data': data}


def settings(db, tenant):
    row = Repository(db, tenant.id).settings()
    return {'revision': row.revision if row else 0,
        'config': row.config if row else Configuration().model_dump(mode='json'),
        'emailDelivery': 'Uses Business email rules and a verified connection; preferences alone do not send email.'}


def save_settings(db, session, payload):
    tenant = authorized(db, session, 'appointments.settings.manage')
    repo = Repository(db, tenant.id)
    fingerprint = digest([session.user_id, 'settings', payload.model_dump(mode='json')])
    replay = repo.replay(payload.requestKey, fingerprint)
    if replay:
        return replay
    row = repo.settings()
    try:
        if row:
            row = repo.lock()
            replay = repo.replay(payload.requestKey, fingerprint)
            if replay:
                db.rollback()
                return replay
        if (row.revision if row else 0) != payload.expectedRevision:
            fail(409, 'Appointment settings changed. Reload before saving.')
        if not row:
            row = AppointmentSettings(tenant_id=tenant.id, revision=0, serial=0, config={})
            db.add(row)
        row.revision += 1
        row.config = payload.config.model_dump(mode='json')
        result = {'revision': row.revision, 'config': row.config}
        repo.receipt(payload.requestKey, fingerprint, session.user_id, 'settings', tenant.id, result, now())
        db.commit()
        return result
    except IntegrityError:
        db.rollback()
        fail(409, 'Appointment settings changed. Reload before retrying.')
    except Exception:
        db.rollback()
        raise


def public_settings(db, tenant):
    active_business(db, tenant.id, public=True)
    data = settings(db, tenant)
    config = data['config']
    if not config['publicBooking']:
        fail(404, 'Public appointment booking is unavailable.')
    return {'revision': data['revision'], 'services': [s for s in config['services'] if s['active']],
        'fields': config['fields'], 'phoneRequired': config['phoneRequired'],
        'confirmation': config['confirmation'], 'horizonDays': config['horizonDays']}


def timezone_for(profile):
    timezone = profile.get('timezone')
    try:
        ZoneInfo(timezone or '')
    except (ValueError, ZoneInfoNotFoundError):
        fail(409, 'Set the timezone in Business profile before using Appointments.')
    return timezone


def slots(db, tenant, profile, service, day, public=False):
    if public:
        public_settings(db, tenant)
    config = settings(db, tenant)['config']
    timezone = timezone_for(profile)
    point = datetime.combine(day, datetime.min.time(), tzinfo=ZoneInfo(timezone)).astimezone(UTC)
    busy = Repository(db, tenant.id).busy(point - timedelta(days=1), point + timedelta(days=2))
    return {'timezone': timezone, 'items': available_slots(config, service, day, timezone, busy, now())}


def book(db, tenant, profile, payload, actor, public=False):
    active_business(db, tenant.id, public=public)
    if public:
        public_settings(db, tenant)
    if not payload.consent or payload.website:
        fail(422, 'Review the appointment request before submitting.')
    repo = Repository(db, tenant.id)
    operation = 'public-book' if public else 'book'
    fingerprint = digest([actor, operation, payload.model_dump(mode='json')])
    replay = repo.replay(payload.requestKey, fingerprint)
    if replay:
        return replay
    try:
        row = repo.lock()
        replay = repo.replay(payload.requestKey, fingerprint)
        if replay:
            db.rollback()
            return replay
        if row.revision != payload.expectedRevision:
            fail(409, 'The appointment form changed. Reload and review your request.')
        config = row.config
        if public and not config['publicBooking']:
            fail(404, 'Public appointment booking is unavailable.')
        if public:
            repo.check_rate(actor, now())
        validate_answers(config['fields'], payload.answers)
        if config['phoneRequired'] and not payload.phone:
            fail(422, 'Enter a contact phone number.')
        timezone = timezone_for(profile)
        start = payload.startsAt.astimezone(UTC)
        day = start.astimezone(ZoneInfo(timezone)).date()
        chosen = next((s for s in slots(db, tenant, profile, payload.serviceId, day)['items']
            if datetime.fromisoformat(s['startsAt']) == start), None)
        if not chosen:
            fail(409, 'This slot is no longer available. Choose another time.')
        service = next(s for s in config['services'] if s['id'] == payload.serviceId)
        created = now()
        identity = str(uuid4())
        status = 'confirmed' if config['confirmation'] == 'automatic' else 'requested'
        appointment = Appointment(id=identity, tenant_id=tenant.id, revision=1,
            service_id=service['id'], service_name=service['name'], starts_at=start.isoformat(),
            ends_at=chosen['endsAt'], blocked_until=(datetime.fromisoformat(chosen['endsAt']) + timedelta(minutes=config['bufferMinutes'])).isoformat(),
            status=status, customer={'name': payload.name, 'email': payload.email, 'phone': payload.phone,
                'answers': payload.answers, 'consentedAt': created.isoformat()}, created_at=created.isoformat())
        db.add(appointment)
        result = {'id': identity, 'revision': 1, 'status': status, 'serviceName': service['name'],
            'startsAt': appointment.starts_at, 'endsAt': appointment.ends_at, 'timezone': timezone}
        repo.receipt(payload.requestKey, fingerprint, actor, operation, identity, result, created)
        emit_event(db, tenant.id, appointment, config, 'appointment.created')
        db.commit()
        return result
    except IntegrityError:
        db.rollback()
        fail(409, 'Another booking changed this slot. Reload before retrying.')
    except Exception:
        db.rollback()
        raise


def emit_event(db, tenant_id, appointment, config, name):
    enqueue_outbox_event(db, tenant_id=tenant_id, aggregate_id=appointment.id, event_name=name,
        payload_json={'schemaVersion': 1, 'appointmentId': appointment.id, 'status': appointment.status,
            'emailCustomer': config['emailCustomer'], 'emailOwner': config['emailOwner']})


def change_status(db, session, identity, payload):
    tenant = authorized(db, session, 'appointments.manage')
    repo = Repository(db, tenant.id)
    fingerprint = digest([session.user_id, identity, payload.model_dump(mode='json')])
    replay = repo.replay(payload.requestKey, fingerprint)
    if replay:
        return replay
    try:
        config = repo.lock().config
        replay = repo.replay(payload.requestKey, fingerprint)
        if replay:
            db.rollback()
            return replay
        row = repo.appointment(identity)
        if not row:
            fail(404, 'Appointment not found.')
        if row.revision != payload.expectedRevision:
            fail(409, 'Appointment changed. Reload before saving.')
        transition(row.status, payload.status, datetime.fromisoformat(row.starts_at), now())
        row.status = payload.status
        row.revision += 1
        result = {'id': row.id, 'revision': row.revision, 'status': row.status}
        repo.receipt(payload.requestKey, fingerprint, session.user_id, 'status', row.id, result, now())
        emit_event(db, tenant.id, row, config, 'appointment.status_changed')
        db.commit()
        return result
    except Exception:
        db.rollback()
        raise


def listing(db, session, limit=20, before=None, upcoming=True):
    tenant = authorized(db, session)
    rows = Repository(db, tenant.id).listing(limit, before, upcoming, now())
    items = [{'id': r.id, 'revision': r.revision, 'serviceName': r.service_name,
        'startsAt': r.starts_at, 'endsAt': r.ends_at, 'status': r.status,
        'customer': r.customer} for r in rows[:limit]]
    return {'items': items, 'nextCursor': f'{rows[limit-1].starts_at}|{rows[limit-1].id}' if len(rows) > limit else None}
