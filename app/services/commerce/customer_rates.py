"""Opt-in, effective-dated price list snapshots for staff orders only."""
from datetime import UTC, datetime
from typing import Literal
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, AwareDatetime, model_validator
from app.services.commerce_customers import identity_query
from app.services.commerce_cart import _object_filter


def is_wholesale(segment):
    return str(segment or '').strip().lower() in ('wholesale', 'b2b')


class RateAssignment(BaseModel):
    model_config = ConfigDict(extra='forbid')
    scope: Literal['customer', 'group']
    customerIds: list[str] = Field(min_length=1, max_length=250)
    priceListId: str | None = Field(default=None, min_length=1, max_length=120)
    effectiveFrom: AwareDatetime
    effectiveTo: AwareDatetime | None = None

    @model_validator(mode='after')
    def valid_assignment(self):
        if self.scope == 'customer' and len(self.customerIds) != 1:
            raise ValueError('Select exactly one customer for a custom rate.')
        if len(set(self.customerIds)) != len(self.customerIds) or not all(0 < len(c.strip()) <= 120 for c in self.customerIds):
            raise ValueError('Choose distinct customers.')
        if self.effectiveTo and self.effectiveTo <= self.effectiveFrom:
            raise ValueError('End must be after the start.')
        return self


async def assign(db, tenant, actor, request, *, wholesale=False):
    # Null priceListId explicitly releases an assignment at the selected date.
    tenant = str(tenant)
    value = request.model_dump()
    for customer in request.customerIds:
        row = await db['customers'].find_one(identity_query(tenant, customer))
        if not row or row.get('status', 'active') != 'active':
            raise HTTPException(422, 'Choose active customers in this business.')
    items = []
    if request.priceListId:
        rates = await db['commerce_price_lists'].find_one(_object_filter(request.priceListId))
        if not rates or rates.get('tenant_id') not in (None, tenant) or rates.get('status') != 'active':
            raise HTTPException(422, 'Choose an active price list in this business.')
        if is_wholesale(rates.get('customer_segment')) and not wholesale:
            raise HTTPException(403, 'Wholesale pricing is unavailable.')
        seen = set()
        for line in rates.get('items') or []:
            variant = line.get('variant_id')
            price = line.get('price_minor')
            if not isinstance(variant, str) or variant in seen or type(price) is not int or not 0 <= price <= 10**12:
                raise HTTPException(422, 'Use distinct variants with a valid minor-unit price.')
            saved = await db['commerce_variants'].find_one(_object_filter(variant))
            if not saved or saved.get('tenant_id') not in (None, tenant) or saved.get('currency') != rates.get('currency'):
                raise HTTPException(422, 'Check variant ownership and currency.')
            seen.add(variant)
            items.append({'variantId': variant, 'priceMinor': price})
        if not items:
            raise HTTPException(422, 'This list has no variant rates.')
        value.update(currency=rates['currency'], segment=rates.get('customer_segment'), name=rates['name'])
    value.update(tenantId=tenant, actorId=str(actor), items=items, createdAt=datetime.now(UTC))
    result = await db['commerce_rate_assignments'].insert_one(value)
    return {'id': str(result.inserted_id), 'assigned': len(request.customerIds)}


async def applicable(db, tenant, customer_id, *, session=None, now=None, wholesale=False):
    instant = now or datetime.now(UTC)
    rates = {}
    for scope in ('group', 'customer'):
        query = {'tenantId': str(tenant), 'customerIds': str(customer_id), 'scope': scope,
                 'effectiveFrom': {'$lte': instant},
                 '$or': [{'effectiveTo': None}, {'effectiveTo': {'$gt': instant}}]}
        latest = await db['commerce_rate_assignments'].find(query, session=session).sort(
            [('effectiveFrom', -1), ('createdAt', -1), ('_id', -1)]).limit(1).to_list(length=1)
        row = latest[0] if latest else None
        if not row or not row.get('priceListId') or (is_wholesale(row.get('segment')) and not wholesale):
            continue
        for item in row['items']:
            rates[item['variantId']] = (scope, str(row['_id']), row['currency'], item['priceMinor'])
    return rates


def apply_rate(item, rates):
    rate = rates.get(item.get('variantId'))
    if not rate:
        return
    scope, revision, currency, amount = rate
    if item['currency'] != currency:
        raise HTTPException(409, 'Check the saved customer price list currency.')
    item.update(pricingSource=scope + '_rate', rateAssignmentId=revision,
                catalogUnitPriceMinor=item['unitPriceMinor'], unitPriceMinor=amount, price=amount / 100)
