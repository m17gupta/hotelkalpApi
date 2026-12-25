"""Append-only invoice settlement records; issued document snapshots stay immutable."""
from datetime import datetime, UTC
from decimal import Decimal
from hashlib import sha256
import json
from fastapi import HTTPException
from app.core.config import get_settings
from app.db.hotel_scope import get_hotel_database as get_runtime_motor_database, property_identity
from app.services.kalp_hotel.inventory_lock import inventory_lock

COLLECTION='hotel_finance_events'

def minor(value):
    try:
        number=Decimal(str(value))
        if not number.is_finite() or number<0 or number*100!=(number*100).to_integral_value():raise ValueError()
        return int(number*100)
    except Exception:raise HTTPException(409,'Invoice amount requires reconciliation.') from None

def summarize(invoice,events):
    currency=invoice['data']['currency']['code'].upper()
    if len(currency)!=3 or not currency.isalpha():raise HTTPException(409,'Invoice currency requires reconciliation.')
    total=minor(invoice['data']['invoice']['totals']['total_payable'])
    totals={'receipt':0,'refund':0,'credit':0}
    mode=events[0]['mode'] if events else None
    for event in events:
        if event['currency']!=currency or event['mode']!=mode or event['kind'] not in totals or not isinstance(event['amountMinor'],int) or event['amountMinor']<=0:
            raise HTTPException(409,'Finance event history requires reconciliation.')
        totals[event['kind']]+=event['amountMinor']
    if totals['credit']>total or totals['refund']>totals['receipt']:raise HTTPException(409,'Finance event history exceeds the source amounts.')
    payable=total-totals['credit'];net=totals['receipt']-totals['refund']
    balance=max(0,payable-net);refund_due=max(0,net-payable)
    status='refund_due' if refund_due else 'settled' if balance==0 else 'partially_paid' if net else 'unpaid'
    from app.services.kalp_hotel.receipt_collection import split
    return {**split(events),'invoiceId':str(invoice['_id']),'invoiceNumber':invoice['number'],'currency':currency,
        'invoiceMinor':total,'creditedMinor':totals['credit'],'receivedMinor':totals['receipt'],'refundedMinor':totals['refund'],
        'payableMinor':payable,'netPaidMinor':net,'balanceMinor':balance,'refundDueMinor':refund_due,
        'isTest':bool(invoice.get('isTest') or invoice.get('seedBatchId')),'status':status,'mode':mode,'revision':len(events),'sourceHash':invoice['sourceHash']}

async def source(database,invoice_id):
    invoice=await database['hotel_invoices'].find_one({'_id':invoice_id,'status':'issued'})
    if not invoice:raise HTTPException(404,'Issue and review the invoice before recording settlement.')
    return invoice

async def events_for(database,invoice_id):
    events=await database[COLLECTION].find({'invoiceId':invoice_id}).sort('createdAt',1).limit(1001).to_list(length=1001)
    if len(events)>1000:raise HTTPException(409,'Invoice event history requires paginated reconciliation.')
    return events

async def read(db_name,invoice_id):
    database=get_runtime_motor_database(get_settings(),database_name=db_name)
    invoice=await source(database,invoice_id);events=await events_for(database,invoice_id)
    return {'summary':summarize(invoice,events),'events':[{key:value for key,value in event.items() if key not in {'_id','_property_id','requestFingerprint'}} for event in events]}

async def record(db_name,invoice_id,payload,actor):
    settings=get_settings()
    if payload['mode']=='simulation' and payload['method']!='simulation' or payload['mode']=='recorded' and payload['method']=='simulation':
        raise HTTPException(422,'Choose matching entry mode and payment method.')
    fingerprint=sha256(json.dumps(payload,sort_keys=True,separators=(',',':')).encode()).hexdigest()
    identity=sha256(json.dumps([property_identity(db_name),invoice_id,payload['request_key']]).encode()).hexdigest()
    database=get_runtime_motor_database(settings,database_name=db_name)
    async with inventory_lock(db_name):
        invoice=await source(database,invoice_id)
        from app.services.kalp_hotel.business_compatibility import command_identity
        identity=await command_identity(database,COLLECTION,lambda name:sha256(json.dumps([name,invoice_id,payload['request_key']]).encode()).hexdigest())
        test_invoice=bool(invoice.get('seedBatchId'))
        if test_invoice and payload['mode']!='simulation':raise HTTPException(403,'TEST invoices accept simulation only; no recorded funds.')
        if payload['mode']=='simulation' and not test_invoice and settings.environment_id!='kalp-hospitality-local':raise HTTPException(403,'Simulation requires an explicitly marked TEST batch invoice.')
        existing=await database[COLLECTION].find_one({'_id':identity})
        if existing:
            if existing['requestFingerprint']!=fingerprint:raise HTTPException(409,'Request key was used for different finance details.')
            return await read(db_name,invoice_id)
        events=await events_for(database,invoice_id);summary=summarize(invoice,events)
        if payload['kind']=='refund' and summary['agentCollectedMinor']:
            raise HTTPException(409,'An OTA or agent collection requires its separate refund reconciliation. Do not record it as a hotel cash refund.')
        if payload['source_hash']!=invoice['sourceHash'] or payload['expected_revision']!=summary['revision']:
            raise HTTPException(409,'Finance state changed. Reload and review before recording.')
        if summary['mode'] and summary['mode']!=payload['mode']:raise HTTPException(409,'Simulation and recorded funds cannot be mixed on one invoice.')
        if payload['currency']!=summary['currency']:raise HTTPException(422,'Currency must match the invoice.')
        if payload['reference'].strip() and any(event['kind']==payload['kind'] and event['reference']==payload['reference'] and event['method']==payload['method'] for event in events):
            raise HTTPException(409,'This reference is already recorded for the invoice.')
        available={'receipt':summary['balanceMinor'],'refund':summary['netPaidMinor'],'credit':summary['invoiceMinor']-summary['creditedMinor']}[payload['kind']]
        if payload['amount_minor']>available:raise HTTPException(409,'The entry exceeds the remaining payable, refundable or adjustable amount.')
        from app.services.kalp_hotel.receipt_collection import validate, metadata
        await validate(database,payload,invoice.get('bookingIds',[]) or [invoice.get('bookingId') or invoice.get('relatedBookingId')])
        event={'_id':identity,'invoiceId':invoice_id,'invoiceNumber':invoice['number'],'kind':payload['kind'],'amountMinor':payload['amount_minor'],
            'currency':payload['currency'],'mode':payload['mode'],'method':payload['method'],'reference':payload['reference'],'reason':payload['reason'],
            'actorId':actor,'createdAt':datetime.now(UTC),'requestKey':payload['request_key'],'requestFingerprint':fingerprint,'sourceHash':invoice['sourceHash']}
        event.update(metadata(payload))
        if test_invoice:event.update(isTest=True,seedBatchId=invoice['seedBatchId'],notificationsSuppressed=True)
        await database[COLLECTION].insert_one(event)
        return await read(db_name,invoice_id)
