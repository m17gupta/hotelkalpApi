"""Business-wide order references; IDs and previous references never change."""
from fastapi import HTTPException
from pydantic import BaseModel, model_validator
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError
from app.services.hotel_invoice_numbering import InvoiceSeries


class OrderNumbering(BaseModel):
    kitchen: InvoiceSeries
    service: InvoiceSeries

    @model_validator(mode='after')
    def distinct(self):
        if self.kitchen.prefix == self.service.prefix:
            raise ValueError('Use different kitchen and service prefixes')
        return self


async def read(db, setup):
    if not setup:
        return None
    for kind in ('kitchen', 'service'):
        counter = await db['hotel_order_counters'].find_one({'_id': kind}) or {}
        setup[kind]['lastIssued'] = max(setup[kind]['lastIssued'], counter.get('value', 0))
    return setup


async def validate(db, setup):
    for kind in ('kitchen', 'service'):
        counter = await db['hotel_order_counters'].find_one({'_id': kind}) or {}
        if getattr(setup, kind).lastIssued < counter.get('value', 0):
            raise HTTPException(409, 'Order numbers advanced. Reload before saving.')


async def next_reference(db, lines, identity):
    settings = await db['document_settings'].find_one({'_id': 'billing'}) or {}
    setup = settings.get('orderNumbering')
    if not setup:
        return 'SO-' + identity[:10].upper()
    kind = 'kitchen' if all(row['kind'] == 'kitchen' for row in lines) else 'service'
    series = setup[kind]
    await db['hotel_order_counters'].update_one({'_id': kind}, {'$max': {'value': series['lastIssued']}}, upsert=True)
    counter = await db['hotel_order_counters'].find_one_and_update({'_id': kind}, {'$inc': {'value': 1}}, return_document=ReturnDocument.AFTER)
    reference = f"{series['prefix']}-{counter['value']:06d}"
    if await db['hotel_service_orders'].find_one({'reference': reference}):
        raise HTTPException(409, 'Order reference already exists. Review numbering settings.')
    try:
        await db['hotel_order_numbers'].insert_one({'_id': reference, 'orderId': identity, 'kind': kind})
    except DuplicateKeyError:
        raise HTTPException(409, 'Order reference already reserved. Review numbering settings.') from None
    return reference
