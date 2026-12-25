"""Package grants and business activation use separate canonical records.

Approved commercial plans/overrides grant features; tenant.feature_flags records
the business's choices. Existing activation is grandfathered once for legacy
accounts, so an owner toggle cannot erase pre-package access or create a grant.
Reads never create commercial accounts or migrate data.
"""
from typing import Any
from sqlalchemy import select
from app.db.models import CommercialAccountModel, CommercialPlanModel
from app.services.capabilities import CAPABILITY_CATALOG, capability_codes, inspect_capability_codes, normalize_capability_codes
from app.services.errors import ValidationError

BASELINE = 'legacyCapabilityGrants'
APPROVED = 'approvedCapabilityActivations'
APPROVAL_REQUIRED = frozenset({'commerce.wholesale', 'commerce.checkout'})

_FEATURE_TO_CAPABILITIES: dict[str, tuple[str, ...]] = {
    'catalog': ('commerce.catalog', 'commerce.search'),
    'basic_cart': ('commerce.cart',),
    'basic_checkout': ('commerce.checkout',),
    'inventory_stock': ('commerce.inventory',),
    'coupons_promos': ('commerce.coupons',),
    'customer_accounts': ('commerce.customer-accounts',),
    'wishlist': ('commerce.wishlist',),
    'reviews_ratings': ('commerce.reviews',),
    'online_payments': ('commerce.payments.razorpay', 'commerce.payments.stripe', 'commerce.payments.paypal'),
    'shipping': ('commerce.shipping.local', 'commerce.shipping.ups', 'commerce.shipping.usps', 'commerce.shipping.india-post'),
    'seo_metadata': ('seo-suite',),
}
_FOUNDATION_CAPABILITIES = ('website', 'studio', 'tenant-ai-governance')
_OPT_IN_CAPABILITIES = ('custom-domain', 'seo-pro', 'commerce.wholesale')


def _blueprint_capability_codes(document: dict, allowed: set[str]) -> set[str]:
    """Derive active capability codes directly from the tenant's MongoDB Blueprint."""
    from app.services.features.resolver import resolve_effective_features

    payload = document.get('payload') if isinstance(document.get('payload'), dict) else {}
    platform = document.get('platform') if isinstance(document.get('platform'), dict) else {}
    canonical = platform.get('features') if isinstance(platform.get('features'), dict) else {}
    enabled_list = document.get('enabled_features') or payload.get('enabled_features') or []
    checkout = ((((document.get('verticals') or {}).get('commerce') or {}).get('configuration') or {}).get('checkout') or {})

    resolved = resolve_effective_features(document, bypass_cache=True)
    effective_map = resolved.get('effectiveMap') or {}

    active: set[str] = set()
    for code in _FOUNDATION_CAPABILITIES:
        activated = canonical.get(code) is True if code == "tenant-ai-governance" else canonical.get(code) is not False
        if code in allowed and activated:
            active.add(code)

    for feature_key, cap_codes in _FEATURE_TO_CAPABILITIES.items():
        if effective_map.get(feature_key):
            for code in cap_codes:
                if code in allowed:
                    active.add(code)

    for code in _OPT_IN_CAPABILITIES:
        if code in allowed and (canonical.get(code) is True or (isinstance(enabled_list, list) and code in enabled_list)):
            active.add(code)

    # AI activation is an explicit Blueprint choice, independent of key storage.
    for code in ("ai.connections.byok", "ai.text.generate", "ai.image.generate", "ai.video.generate"):
        if code in allowed and canonical.get(code) is True:
            active.add(code)

    # Explicit False overrides on canonical platform.features keys still take precedence.
    for code, enabled in canonical.items():
        if enabled is False:
            active.discard(code)
    if checkout.get('enabled') is False or 'commerce.checkout' not in active:
        active.discard('commerce.cart')
        active.discard('commerce.checkout')

    changed = True
    while changed:
        changed = False
        for item in CAPABILITY_CATALOG:
            if item['code'] in active and not set(item.get('requires', [])) <= active:
                active.remove(item['code'])
                changed = True
    if 'commerce.checkout' not in active:
        active.discard('commerce.cart')

    return active


def project_capability_policy(tenant, account=None, plan=None):
    vertical = tenant.vertical_packs or 'cms'
    # Single source of truth: PostgreSQL tenant.feature_flags is intentionally bypassed
    # so Blueprint (MongoDB) governs tenant features without dual-source drift.
    # current,unsupported=inspect_capability_codes(tenant.feature_flags or [],vertical=vertical)
    allowed = capability_codes(vertical=vertical)
    ordered = lambda values: [item['code'] for item in CAPABILITY_CATALOG if item['code'] in values]
    current = ordered(allowed)
    unsupported: list[str] = []
    required = {item['code'] for item in CAPABILITY_CATALOG if item.get('required') and item['code'] in allowed}
    if account is None:
        return {
            'codes': current,
            'requestedCodes': current,
            'grantedCodes': current,
            'legacyCodes': current,
            'activationAllowedCodes': current,
            'unsupportedCodes': unsupported,
            'canConfigure': True,
            'source': 'blueprint',
            'packageName': None,
        }
    active = account.status == 'active'
    def features(values):
        # Exact booleans only. Quotas, text and catalog entries are not grants.
        return {str(key).removeprefix('feature.'):value for key,value in (values or {}).items() if str(key).removeprefix('feature.') in allowed and isinstance(value,bool)}
    explicit = {**features(plan.entitlements_json if plan and plan.status == 'active' else {}), **features(account.entitlement_overrides_json)}
    denied = {code for code, value in explicit.items() if value is False}
    granted = (set(allowed) - denied) if active else set()
    granted |= required
    effective = set(current) & granted
    # A dependent feature cannot be effective when a prerequisite was revoked.
    changed = True
    while changed:
        changed = False
        for item in CAPABILITY_CATALOG:
            if item['code'] in effective and not set(item.get('requires', [])) <= effective:
                effective.remove(item['code'])
                changed = True
    return {
        'codes': ordered(effective),
        'requestedCodes': current,
        'grantedCodes': ordered(granted),
        'legacyCodes': current,
        'activationAllowedCodes': ordered(granted),
        'unsupportedCodes': unsupported,
        'canConfigure': active and (plan is None or plan.status == 'active'),
        'source': 'blueprint',
        'packageName': plan.name if plan else None,
    }


_CAPABILITY_POLICY_CACHE: dict[str, tuple[float, tuple[dict, Any]]] = {}
_CAPABILITY_POLICY_TTL = 60.0  # seconds


def clear_capability_policy_cache(tenant_id: str | None = None):
    if tenant_id:
        _CAPABILITY_POLICY_CACHE.pop(str(tenant_id), None)
    else:
        _CAPABILITY_POLICY_CACHE.clear()


def tenant_capability_policy(db, tenant):
    account = db.scalar(select(CommercialAccountModel).where(CommercialAccountModel.owner_type == 'business', CommercialAccountModel.owner_id == str(tenant.id)))
    plan = db.get(CommercialPlanModel, account.plan_id) if account and account.plan_id else None
    policy = project_capability_policy(tenant, account, plan)
    if tenant.mongo_db_name:
        allowed = capability_codes(vertical=tenant.vertical_packs or 'cms')
        _, _, document = read_business_controls(tenant.id, tenant.slug, tenant.mongo_db_name)
        if document:
            effective = _blueprint_capability_codes(document, allowed) & set(policy['grantedCodes'])
            ordered = [item['code'] for item in CAPABILITY_CATALOG if item['code'] in effective]
            policy['codes'] = ordered
            policy['requestedCodes'] = ordered
        else:
            # Missing configuration is not a platform activation decision.
            from app.services.ai_activation import AI_ACTIVATION_CODES
            policy['codes'] = [code for code in policy['codes'] if code not in AI_ACTIVATION_CODES]
            policy['requestedCodes'] = list(policy['codes'])
    return policy, account

def validate_capability_update(db,tenant,codes,*,approved_codes=frozenset()):
    policy,account=tenant_capability_policy(db,tenant)
    if account is None or not policy['canConfigure']:
        raise ValidationError('An active business package must be configured before changing features. Existing business records are preserved.')
    normalized=normalize_capability_codes(codes,vertical=tenant.vertical_packs or 'cms')
    unavailable=set(normalized)-set(policy['grantedCodes'])
    if unavailable: raise ValidationError('Your business package does not grant: '+', '.join(sorted(unavailable)))
    restricted=(set(normalized)-set(policy['activationAllowedCodes'])) & APPROVAL_REQUIRED - set(approved_codes)
    if restricted: raise ValidationError('Request platform approval before activating: '+', '.join(sorted(restricted)))
    return normalized,policy,account

def require_tenant_capability(db,session,code):
    from fastapi import HTTPException
    from app.db.models import TenantModel
    tenant=db.get(TenantModel,session.tenant_id) if session.tenant_id else None
    if not tenant or not tenant.mongo_db_name or tenant.mongo_db_name != session.tenant_db_name:
        raise HTTPException(403,'Select an authorized business.')
    policy,_=tenant_capability_policy(db,tenant)
    if code not in policy['codes']: raise HTTPException(403,'This feature is not active in the selected business: '+code)
    if code.startswith('commerce.'):
        from app.services.capabilities import enabled_verticals
        modules, _, _ = read_business_controls(tenant.id, tenant.slug, tenant.mongo_db_name)
        if 'commerce' not in enabled_verticals(tenant.vertical_packs) or isinstance(modules, list) and not {'commerce','ecommerce','catalog'}.intersection(modules):
            raise HTTPException(403, 'Commerce is unavailable in this business.')
    return policy


def require_business_capability(code):
    from fastapi import Depends
    from app.core.security import get_current_session
    from app.db.session import get_db_session
    def dependency(session=Depends(get_current_session), db=Depends(get_db_session)):
        require_tenant_capability(db, session, code)
        return session
    return dependency


async def inventory_tracking_enabled(db_name):
    from starlette.concurrency import run_in_threadpool
    from app.core.config import get_settings
    from app.db.session import get_session_factory
    from app.db.models import TenantModel
    def read():
        with get_session_factory(get_settings().database_url)() as db:
            tenant=db.scalar(select(TenantModel).where(TenantModel.mongo_db_name==db_name))
            if not tenant: raise ValidationError('The business inventory policy could not be resolved.')
            return 'commerce.inventory' in tenant_capability_policy(db,tenant)[0]['codes']
    enabled = await run_in_threadpool(read)
    if not enabled: return False
    from app.db.mongo import get_runtime_motor_database
    document = await get_runtime_motor_database(get_settings(), database_name=db_name)['business_blueprints_v2'].find_one({}, {'verticals.commerce.configuration.inventory.trackingEnabled':1}) or {}
    inventory = (((document.get('verticals') or {}).get('commerce') or {}).get('configuration') or {}).get('inventory') or {}
    return inventory.get('trackingEnabled') is not False


_CONTROLS_CACHE: dict[str, tuple[float, tuple[Any, Any, dict]]] = {}
_CONTROLS_TTL = 60.0  # seconds


def clear_business_controls_cache(tenant_slug: str | None = None):
    if tenant_slug:
        to_del = [k for k in _CONTROLS_CACHE if f":{tenant_slug}:" in k or k.startswith(f"{tenant_slug}:")]
        for k in to_del:
            _CONTROLS_CACHE.pop(k, None)
    else:
        _CONTROLS_CACHE.clear()


def read_business_controls(tenant_id, tenant_slug, database_name):
    """Current persisted Blueprint controls; absent legacy controls stay absent."""
    from app.core.config import get_settings
    from app.db.mongo import get_runtime_mongo_database
    from app.services.platform import select_business_blueprint_record
    runtime = get_runtime_mongo_database(get_settings(), database_name=database_name)
    document = select_business_blueprint_record(runtime, tenant_id, tenant_slug=tenant_slug) or {}
    payload = document.get('payload') or {}
    platform = document.get('platform') or {}
    def control(key):
        value = platform.get(key)
        if not value:
            value = document.get('enabled_' + key, payload.get('enabled_' + key))
        if isinstance(value, dict):
            return [k for k, enabled in value.items() if enabled is True] if value else None
        return value if isinstance(value, list) else None
    return control('modules'), control('features'), document
