"""Platform-only operational inventory. Runtime bindings and recorded information are separate."""
from datetime import UTC, datetime, timedelta
import hashlib
import json
import re
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.engine import make_url

from app.core.permissions import PLATFORM_AUTHORITY_ROLES
from app.db.models import TenantModel, UserModel, PlatformConfigurationModel, OperationalResourceModel, HealthObservationModel
from app.db.mongo import _get_mongo_url_for_db
from app.services.platform_configuration import _fernet
from app.services.auth import verify_password
from app.repositories.platform import create_audit_event

PREFIX = 'OPS_INFO:'
REQUEST_PREFIX = 'OPS_APPROVAL:'
# Public operational metadata is also encrypted at rest. Never serialize the stored envelope.
FIELDS = {
    'serverName': ('Server name', False), 'serverPort': ('Service port', False), 'capacity': ('Capacity / plan', False),
    'owner': ('Operational owner', False), 'region': ('Region / location', False),
    'provider': ('Database / hosting provider', False), 'databaseName': ('Database / schema', False),
    'databaseUrl': ('Database connection URI', True), 'serverUrl': ('Server / service URL', False),
    'storageProvider': ('Storage provider', False), 'storageBucket': ('Bucket / container / cloud name', False),
    'storageUrl': ('Storage endpoint', False), 'storageCredential': ('Storage credential', True),
    'websiteUrl': ('Website URL', False), 'notes': ('Operational notes', False),
    'frontendDomains': ('Additional frontend domains (one per line)', False),
    'dataSources': ('Additional data source information', False),
    'atlasProjectId': ('Atlas project ID', False), 'atlasProcessId': ('Atlas process host:port', False),
    'atlasClientId': ('Atlas service account client ID', True), 'atlasClientSecret': ('Atlas service account client secret', True),
}

def is_platform_actor(db, session):
    principal = db.get(UserModel, session.user_id) if session.user_id else None
    return bool(principal and principal.role in PLATFORM_AUTHORITY_ROLES and session.role in PLATFORM_AUTHORITY_ROLES
                and not session.role_context_role and 'ops.overview.read' in (session.permissions or []))

def require_actor(db, session):
    if not session.user_id:
        raise HTTPException(401, 'Authentication required.')
    if not is_platform_actor(db, session):
        raise HTTPException(403, 'Platform administrator authority is required.')
    return db.get(UserModel, session.user_id)

def scope_tenant(db, scope):
    if scope == 'platform': return None
    tenant = db.get(TenantModel, scope)
    if not tenant: raise HTTPException(404, 'Business not found.')
    return tenant

def safe_url(value):
    """Deliberately drop all query/fragment/userinfo, not just known secret names."""
    try:
        parsed = urlsplit(str(value or ''))
        if parsed.scheme not in {'http', 'https', 'mongodb', 'mongodb+srv', 'redis', 'rediss', 'postgresql', 'postgresql+psycopg'} or not parsed.hostname: return None
        host = parsed.hostname
        if ':' in host: host = f'[{host}]'
        if parsed.port: host += f':{parsed.port}'
        # Infrastructure endpoints may be capability URLs: return host only. Identifiers have separate fields.
        return urlunsplit((parsed.scheme, host, '', '', ''))
    except (ValueError, TypeError): return None

def safe_identifier(value):
    return value if isinstance(value, str) and re.fullmatch(r'[a-zA-Z0-9_.:/ -]{1,180}', value) else None

def row_for(db, key):
    return db.scalar(select(PlatformConfigurationModel).where(PlatformConfigurationModel.key == key))

def decode(settings, row):
    if row is None: return None
    try: return json.loads(_fernet(settings).decrypt(row.encrypted_value.encode()).decode())
    except Exception: raise HTTPException(503, 'Encrypted Ops information is unavailable. Check the server encryption key.') from None

def write_record(db, settings, key, value, actor, expected=0):
    encoded = json.dumps(value, separators=(',', ':'))
    values = dict(encrypted_value=_fernet(settings).encrypt(encoded.encode()).decode(), value_digest=hashlib.sha256(encoded.encode()).hexdigest(),
                  sensitive=True, status='ops_recorded', version=expected + 1, updated_by=actor, updated_at=datetime.now(UTC))
    if expected:
        changed = db.execute(update(PlatformConfigurationModel).where(PlatformConfigurationModel.key == key, PlatformConfigurationModel.version == expected).values(**values))
        if changed.rowcount != 1: raise HTTPException(409, 'Information changed. Refresh and request approval again.')
    else:
        db.add(PlatformConfigurationModel(key=key, **values))
        try: db.flush()
        except IntegrityError:
            db.rollback(); raise HTTPException(409, 'Information changed. Refresh before saving.') from None

def values_for(db, settings, scope):
    row = row_for(db, PREFIX + scope)
    return decode(settings, row) or {}, row.version if row else 0

def registered_database_name(settings, tenant):
    if tenant is None:
        return settings.runtime_mongo_db
    if not tenant.mongo_db_name:
        raise HTTPException(409, 'Business runtime database registration is missing.')
    return tenant.mongo_db_name

def effective_values(db, settings, scope):
    saved, version = values_for(db, settings, scope)
    tenant = scope_tenant(db, scope)
    name = registered_database_name(settings, tenant)
    defaults = {'databaseName':name, 'databaseUrl':_get_mongo_url_for_db(settings,name), 'region':settings.region,
                'provider':'MongoDB', 'serverUrl':safe_url(settings.public_api_url)}
    return {**defaults, **saved}, version

def audit(db, actor, action, scope, field):
    create_audit_event(db, tenant_id=None, actor_user_id=actor, action='ops.infrastructure.' + action,
        subject_type='ops_information', subject_id=scope, description='Platform infrastructure information action', metadata_json={'field': field})

def fields_projection(db, settings, scope):
    values, version = effective_values(db, settings, scope)
    saved, _ = values_for(db, settings, scope)
    return {'version': version, 'fields': [{'key': key, 'label': label, 'sensitive': secret,
        'configured': bool(values.get(key)), 'value': None if secret else values.get(key), 'source':'Recorded information' if key in saved else 'Active server configuration' if values.get(key) else 'Not supplied',
        'maskedValue': '••••••••' if secret and values.get(key) else None,
        'usage': 'Monitoring connector' if key.startswith('atlas') else 'Recorded information; does not change runtime connections'}
        for key, (label, secret) in FIELDS.items()]}

def runtime_projection(db, settings, scope):
    tenant = scope_tenant(db, scope)
    control = make_url(settings.database_url)
    sql = {'kind': 'control', 'provider': control.get_backend_name(), 'database': safe_identifier(control.database),
           'endpoint': f'{control.get_backend_name()}://{control.host}' + (f':{control.port}' if control.port else '') if control.host else None,
           'isolation': 'Shared platform control database; tenant records use tenant_id', 'health': 'not_measured'}
    name = registered_database_name(settings, tenant)
    uri = _get_mongo_url_for_db(settings, name)
    sharing = db.scalars(select(TenantModel).where(TenantModel.mongo_db_name == name)).all()
    return {'scope': scope, 'name': tenant.display_name if tenant else 'Platform', 'environment': settings.env,
        'observedAt': datetime.now(UTC).isoformat(), 'source': 'Active server configuration and canonical runtime resolver',
        'databases': [sql, {'kind':'runtime', 'provider':'mongodb', 'database':name, 'endpoint':safe_url(uri),
            'configuredDatabase': tenant.mongo_db_name if tenant else settings.runtime_mongo_db,
            'configurationMismatch': bool(tenant and tenant.mongo_db_name and tenant.mongo_db_name != name),
            'serverSharing': 'Platform MongoDB server' if uri == settings.runtime_mongo_url else 'Business-specific MongoDB server',
            'sharedWith': [{'id': t.id, 'name': t.display_name} for t in sharing if not tenant or t.id != tenant.id],
            'isolation':'Database resolved from business registration' if tenant else 'Platform runtime database', 'health':'not_measured'}],
        'services': [{'label':'Configured public API', 'endpoint':safe_url(settings.public_api_url)}, {'label':'Configured public web', 'endpoint':safe_url(settings.public_web_url)}],
        'serverRegion':settings.region, 'regionSource':'Server configuration; provider region not measured',
        'storage': {'status':'not_checked', 'provider':None}, **resource_projection(db,scope), **fields_projection(db, settings, scope)}

def resource_projection(db, scope):
    query=select(OperationalResourceModel).where(OperationalResourceModel.active.is_(True))
    query=query.where(OperationalResourceModel.scope_type=='platform') if scope=='platform' else query.where(OperationalResourceModel.tenant_id==scope)
    resources=db.scalars(query.order_by(OperationalResourceModel.name)).all()
    observations=db.scalars(select(HealthObservationModel).where(HealthObservationModel.resource_id.in_([r.id for r in resources])).order_by(HealthObservationModel.observed_at.desc())).all() if resources else []
    latest={}
    for observation in observations: latest.setdefault(observation.resource_id,observation)
    output=[]
    for row in resources:
        health=latest.get(row.id)
        fresh=bool(health and health.valid_until.replace(tzinfo=UTC)>datetime.now(UTC))
        metadata=row.metadata_json or {}
        output.append({'id':row.id,'name':row.name,'type':row.resource_type,'service':row.service,'environment':row.environment,'region':row.region,
            'scope':row.scope_type,'provider':safe_identifier(metadata.get('provider')),'endpoint':safe_url(metadata.get('url') or metadata.get('endpoint') or metadata.get('healthUrl')),
            'capacity':safe_identifier(metadata.get('capacity')),'port':metadata.get('port') if isinstance(metadata.get('port'),int) else None,
            'status':health.status if fresh else 'stale' if health else 'not_checked','verified':bool(fresh and health.status=='healthy'),
            'lastChecked':health.observed_at.isoformat() if health else None,'validUntil':health.valid_until.isoformat() if health else None})
    return {'resources':output,'resourceSummary':{'registered':len(output),'verified':sum(r['verified'] for r in output),
        'servers':sum(r['type'] in {'server','server_target'} for r in output),'databases':sum(r['type']=='database' for r in output),
        'note':'Distinct resource registry entries, not business copies. Missing registrations and stale observations are not verified connections.'}}

def validate_value(field, value):
    if field not in FIELDS: raise HTTPException(422, 'Unknown information field.')
    value = value.strip()
    if not value or len(value) > 8192: raise HTTPException(422, 'Enter a value between 1 and 8192 characters.')
    if field in {'serverUrl','storageUrl','websiteUrl'}:
        parsed = urlsplit(value)
        if parsed.scheme not in {'http','https'} or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise HTTPException(422, 'Use a plain HTTP(S) endpoint without credentials, query or fragment. Store credentials in a masked field.')
    if field == 'atlasProjectId' and not re.fullmatch(r'[a-fA-F0-9]{24}', value): raise HTTPException(422, 'Atlas project ID must contain 24 hexadecimal characters.')
    if field == 'atlasProcessId' and not re.fullmatch(r'[a-zA-Z0-9.-]+:[0-9]{1,5}', value): raise HTTPException(422, 'Use the Atlas process hostname:port.')
    return value

def request_action(db, settings, session, scope, field, action, value, version):
    scope_tenant(db, scope)
    if field not in FIELDS: raise HTTPException(422, 'Unknown information field.')
    current, current_version = effective_values(db, settings, scope)
    if current_version != version: raise HTTPException(409, 'Information changed. Refresh first.')
    if action == 'copy' and not current.get(field): raise HTTPException(409, 'No saved value is available to copy. Add it first.')
    # Bounded requests per actor also prevent password-verification brute force through fresh approvals.
    recent = db.scalars(select(PlatformConfigurationModel).where(PlatformConfigurationModel.key.startswith(REQUEST_PREFIX),
        PlatformConfigurationModel.updated_by == session.user_id, PlatformConfigurationModel.created_at > datetime.now(UTC)-timedelta(minutes=10))).all()
    if len(recent) >= 10: raise HTTPException(429, 'Too many requests. Try again in ten minutes.')
    request_id = str(uuid4())
    record = {'id':request_id, 'scope':scope, 'field':field, 'action':action, 'requester':session.user_id,
              'status':'pending', 'version':version, 'valueDigest':hashlib.sha256(str(current.get(field,'')).encode()).hexdigest(), 'expiresAt':(datetime.now(UTC)+timedelta(minutes=5)).isoformat(), 'attempts':0}
    if action == 'save': record['proposedValue'] = validate_value(field, value or '')
    write_record(db, settings, REQUEST_PREFIX+request_id, record, session.user_id)
    audit(db, session.user_id, 'requested', scope, field); db.commit()
    return notification(record)

def notification(record):
    result = {k:record[k] for k in ('id','scope','field','action','requester','status','expiresAt')}
    if record['status']=='pending' and datetime.fromisoformat(record['expiresAt']) <= datetime.now(UTC): result['status']='expired'
    result['label'] = FIELDS[record['field']][0]
    return result

def notifications(db, settings):
    rows = db.scalars(select(PlatformConfigurationModel).where(PlatformConfigurationModel.key.startswith(REQUEST_PREFIX)).order_by(PlatformConfigurationModel.created_at.desc()).limit(50)).all()
    return [notification(decode(settings, row)) for row in rows]

def decide(db, settings, session, request_id, yes, password):
    principal = require_actor(db, session)
    row = row_for(db, REQUEST_PREFIX+request_id)
    if not row: raise HTTPException(404, 'Approval request not found.')
    record = decode(settings, row)
    if record['requester'] != session.user_id: raise HTTPException(403, 'Only the requesting Platform Admin can verify this action.')
    if record['status'] != 'pending' or datetime.fromisoformat(record['expiresAt']) <= datetime.now(UTC): raise HTTPException(409, 'Approval is expired or already used.')
    if not yes:
        record['status']='rejected'; record.pop('proposedValue',None)
        write_record(db,settings,row.key,record,session.user_id,row.version)
        audit(db,session.user_id,'declined',record['scope'],record['field']); db.commit(); return {'status':'rejected'}
    if not verify_password(password, principal.hashed_password):
        record['attempts'] += 1
        if record['attempts'] >= 3: record['status']='locked'; record.pop('proposedValue',None)
        write_record(db,settings,row.key,record,session.user_id,row.version)
        audit(db,session.user_id,'verification_failed',record['scope'],record['field']); db.commit()
        raise HTTPException(403, 'Password verification failed.')
    scope_tenant(db, record['scope'])
    current, version = effective_values(db,settings,record['scope'])
    if version != record['version']: raise HTTPException(409,'Information changed. Create a new approval request.')
    if hashlib.sha256(str(current.get(record['field'],'')).encode()).hexdigest() != record['valueDigest']: raise HTTPException(409,'The configured value changed. Create a new approval request.')
    record['status']='completed'
    output = {'status':'saved'}
    if record['action']=='save':
        current, _ = values_for(db,settings,record['scope'])
        current[record['field']] = record.pop('proposedValue')
        write_record(db,settings,PREFIX+record['scope'],current,session.user_id,version)
    else: output = {'status':'approved', 'value':current[record['field']]}
    write_record(db,settings,row.key,record,session.user_id,row.version)
    audit(db,session.user_id,record['action'],record['scope'],record['field']); db.commit()
    return output
