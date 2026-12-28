"""Tenant-local invoice series; counters never reset when presentation prefixes change."""
from pydantic import BaseModel, Field, model_validator
from fastapi import HTTPException
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError


class InvoiceSeries(BaseModel):
    prefix: str = Field(min_length=1, max_length=24, pattern=r"^[A-Za-z0-9/_-]+$")
    lastIssued: int = Field(default=0, ge=0, le=999999998)


class HotelNumbering(BaseModel):
    fiscalYear: str = Field(min_length=1, max_length=12, pattern=r"^[A-Za-z0-9-]+$")
    gst: InvoiceSeries
    regular: InvoiceSeries

    @model_validator(mode="after")
    def distinct_prefixes(self):
        if self.gst.prefix == self.regular.prefix:
            raise ValueError("GST and regular invoice prefixes must be different")
        return self


async def validate_setup(db, setup, namespace='hotel'):
    for kind in ("gst", "regular"):
        counter = await db[f'{namespace}_invoice_counters'].find_one({'_id': f"{setup.fiscalYear}:{kind}"})
        if counter and setup.model_dump()[kind]['lastIssued'] < counter.get('value', 0):
            raise HTTPException(409, f"{kind} series has advanced. Reload its last issued number before saving.")


async def next_number(db, setup, kind, booking_id, namespace='hotel', *, stream='rooms'):
    series = setup[kind]
    key = f"{setup['fiscalYear']}:{kind}"
    if stream != 'rooms':
        key = f"{stream}:{key}"
    # Atomic floor and increment are separate: interleaving cannot lower or reuse a value.
    await db[f'{namespace}_invoice_counters'].update_one({'_id': key}, {'$max': {'value': series['lastIssued']}}, upsert=True)
    counter = await db[f'{namespace}_invoice_counters'].find_one_and_update({'_id': key}, {'$inc': {'value': 1}}, return_document=ReturnDocument.AFTER)
    number = f"{series['prefix']}-{setup['fiscalYear']}-{counter['value']:06d}"
    # _id is the durable uniqueness constraint, including prefix changes and retry/crash gaps.
    if await db[f'{namespace}_invoices'].find_one({'number': number, 'status': 'issued'}):
        raise HTTPException(409, "Invoice number already exists. Review the series setup.")
    try:
        await db[f'{namespace}_invoice_numbers'].insert_one({'_id': number, 'bookingId': booking_id, 'series': kind, 'period': setup['fiscalYear'], 'sequence': counter['value']})
    except DuplicateKeyError:
        raise HTTPException(409, "Invoice number already reserved. Review the series setup.") from None
    return number
