"""Business-owned discounts shared by pricing domains, with no client pricing authority.

Shared coupons have no usage-limit or customer-targeting promises. Legacy
domain coupons retain their existing counters and eligibility rules.
"""
from datetime import UTC, datetime
from decimal import Decimal, ROUND_HALF_UP
from fastapi import HTTPException
from sqlalchemy import select
from app.db.models import BusinessAllocationModel, TenantModel
from app.services.kalp_hotel import mobile_operations as records

MODULE='discounts.workspace'


def allocation(name):
    from app.core.config import get_settings
    from app.db.session import get_session_factory
    with get_session_factory(get_settings().database_url)() as control:
        tenant=control.scalar(select(TenantModel).where(TenantModel.mongo_db_name==name))
        if not tenant: raise HTTPException(403,'Select a registered business.')
        row=control.get(BusinessAllocationModel,str(tenant.id))
        return (row.modules_json or {},row.features_json or {}) if row else ({},{})


def enabled(name,feature='coupons',*,legacy=False):
    modules,features=allocation(name)
    if MODULE not in modules: return legacy
    return modules.get(MODULE) is True and features.get('discounts.'+feature) is True


def require(name,feature='coupons',*,legacy=False):
    if not enabled(name,feature,legacy=legacy): raise HTTPException(403,'Coupons & discounts are disabled for this business.')


def capabilities(control,session,tenant):
    row=control.get(BusinessAllocationModel,str(tenant.id))
    modules,features=(row.modules_json or {},row.features_json or {}) if row else ({},{})
    permissions=set(session.permissions or [])
    active=modules.get(MODULE) is True
    return {'contractVersion':'business.discounts.v1','businessId':str(tenant.id),'enabled':active and 'discounts.read' in permissions,
        'coupons':active and features.get('discounts.coupons') is True,
        'manual':active and features.get('discounts.manual') is True and 'discounts.manual.apply' in permissions,
        'manage':'discounts.manage' in permissions,'legacyUnspecified':MODULE not in modules}


async def find(name,code):
    return await records.database(name)['business_coupons'].find_one({'_id':'coupon-'+str(code).strip().upper()})


async def save(name,payload,actor):
    from app.repositories.business_coupons import save as save_policy
    from app.repositories.kalp_hotel.coupons import get as hotel_coupon
    require(name)
    if await hotel_coupon(name,payload['code']) or await records.database(name)['commerce_coupons'].find_one({'code':payload['code']}):
        raise HTTPException(409,'This code already belongs to an existing domain coupon. Use a different code; existing policies are preserved.')
    return await save_policy(name,payload,actor)


def amount(base,value,kind,maximum=None):
    raw=Decimal(base)*Decimal(str(value))/100 if kind=='percent' else Decimal(str(value))*100
    result=int(raw.quantize(Decimal('1'),rounding=ROUND_HALF_UP))
    return min(base,result,maximum if maximum is not None else base)


async def coupon(name,code,domain,base,currency):
    row=await find(name,code)
    if not row:return None
    require(name)
    now=datetime.now(UTC)
    def stamp(value):
        value=datetime.fromisoformat(value.replace('Z','+00:00')) if isinstance(value,str) else value
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value
    if not row.get('active') or not stamp(row['startsAt'])<=now<stamp(row['expiresAt']): raise HTTPException(422,'Coupon is inactive or outside its valid dates.')
    if domain not in row['domains']: raise HTTPException(422,'Coupon does not apply to this type of order.')
    if row['currency']!=currency: raise HTTPException(422,'Coupon currency does not match this order.')
    if base<row['minimumMinor']: raise HTTPException(422,'Order amount is below the coupon minimum.')
    value=amount(base,row['value'],row['discountType'],row.get('maximumMinor'))
    return {'id':str(row['_id']),'code':row['code'],'revision':row['revision'],'source':'business_discount',
        'domain':domain,'amountMinor':value,'amount':value/100,'baseMinor':base,'currency':currency,
        'reason':row['description'],'basis':'before-invoice-tax'}


async def for_order(name,payload,base,currency,can_manual=False):
    code=str(payload.get('couponCode') or '').strip().upper()
    manual=payload.get('discountValue') or 0
    if code and Decimal(str(manual)): raise HTTPException(422,'Choose a coupon or manual discount, not both.')
    if code:
        value=await coupon(name,code,'restaurant',base,currency)
        if not value: raise HTTPException(422,'Coupon not found for this business.')
        return value
    if Decimal(str(manual)):
        require(name,'manual')
        if not can_manual: raise HTTPException(403,'Manual discounts require permission.')
        reason=str(payload.get('discountReason') or '').strip()
        if len(reason)<3: raise HTTPException(422,'Give a reason for the manual discount.')
        return {'source':'manual_discount','amountMinor':amount(base,manual,payload['discountType']),
            'baseMinor':base,'currency':currency,'reason':reason,'basis':'before-invoice-tax'}
    return None
