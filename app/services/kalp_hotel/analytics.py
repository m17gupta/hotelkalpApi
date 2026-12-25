from fastapi import HTTPException
from app.services.kalp_hotel.finance_ledger import summarize

async def finance_projection(db):
    invoices=await db['hotel_invoices'].find({'status':'issued'}).limit(1001).to_list(length=1001)
    events=await db['hotel_finance_events'].find({}).limit(5001).to_list(length=5001)
    if len(invoices)>1000 or len(events)>5000:raise HTTPException(409,'Invoice settlement projection exceeds its supported limit.')
    return [summarize(invoice,[e for e in events if str(e['invoiceId'])==str(invoice['_id'])]) | {'bookingId':invoice['bookingId']} for invoice in invoices]
