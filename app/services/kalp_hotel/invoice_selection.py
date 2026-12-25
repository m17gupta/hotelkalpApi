"""Booking selection over the existing Hotel invoice, claim and receipt authorities.

Proformas are immutable estimates in the same document store, never issued bills.
Selection does not mutate bookings, payer profiles, receipt state or room groups.
"""
from copy import deepcopy
from datetime import datetime, UTC
from decimal import Decimal, InvalidOperation
from math import isfinite
from uuid import uuid5, NAMESPACE_URL
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from typing import Literal
from app.db.hotel_scope import property_identity
from app.repositories.kalp_hotel import customers
from app.services.kalp_hotel import composite_invoices as composite
from app.services.kalp_hotel.mobile_operations import database, booking, company, bill_to, fingerprint
from app.services.kalp_hotel.inventory_lock import inventory_lock
from app.services.document_templates import compile_document


class Selection(BaseModel):
    model_config = ConfigDict(extra='forbid')
    bookingIds: list[str] = Field(min_length=1, max_length=25)
    documentType: Literal['proforma', 'tax_invoice', 'without_tax']
    taxEnabled: bool | None = None  # Omitted by older clients: retain saved tax policy.
    recipientKind: Literal['guest', 'company'] = 'guest'
    companyId: str | None = None
    showBusinessTaxId: bool = True
    requestKey: str = Field(min_length=8, max_length=100)
    revision: int = Field(default=0, ge=0)
    expectedSourceHash: str | None = None


async def snapshot(name, payload):
    ids = sorted(payload.bookingIds)
    tax_override = False if payload.documentType == 'without_tax' else payload.taxEnabled
    if payload.documentType == 'tax_invoice' and payload.taxEnabled is False:
        raise HTTPException(422, 'Choose Without tax for a non-tax invoice.')
    if len(set(ids)) != len(ids): raise HTTPException(422, 'Select each booking only once.')
    stays = [await booking(name, bid) for bid in ids]
    for stay in stays:
        if stay.is_test or getattr(stay, 'sample_data', False): raise HTTPException(422, 'Choose operational bookings.')
        if stay.status in {'cancelled', 'canceled', 'rejected', 'no-show'}: raise HTTPException(409, 'Cancelled bookings cannot be invoiced.')
    groups = {stay.group_id for stay in stays if stay.group_id}
    group_id = next(iter(groups)) if groups else None
    if groups:
        group = await database(name)['hotel_reservation_groups'].find_one({'_id':group_id})
        if len(groups)!=1 or any(s.group_id!=group_id for s in stays) or not group or set(ids)!=set(group['bookingIds']):
            raise HTTPException(409, 'Select the complete existing reservation group. Group and independent stays cannot be mixed.')
        doc = await composite.group_snapshot(name, group_id, tax_override)
    else:
        # Compile each stay first: identical saved taxes, currency and canonical charges.
        from app.services.kalp_hotel.invoices import snapshot as single
        parts = [await single(name, bid, tax_override) for bid in ids]
        if len({p['data']['currency']['code'] for p in parts}) != 1:
            raise HTTPException(422, 'Selected bookings must use one currency.')
        lines = []
        for stay, part in zip(stays, parts):
            for line in part['data']['invoice']['items']:
                lines.append({**line, 'sourceBookingId': str(stay.id), 'sourceBookingReference': stay.booking_ref or str(stay.id),
                              'description': f"{stay.booking_ref or stay.id} · {stay.guest_name} · {line.get('description','')}"})
        iid = ids[0] if len(ids)==1 else 'bookings-'+str(uuid5(NAMESPACE_URL, property_identity(name)+':'+','.join(ids)))
        await composite.check_claims(database(name), ids, iid)
        doc = await composite.compiled_snapshot(name, iid, 'bookings', {'name':stays[0].guest_name},
            parts[0]['data']['currency']['code'], ', '.join(s.booking_ref or str(s.id) for s in stays), lines,
            'Recorded stay charges; service orders are billed separately.', tax_override,
            {'bookings':[p['sourceHash'] for p in parts], 'stay':parts[0]['data']['invoice'].get('stay',{})}, ids)
        # Avoid a difference between per-booking rounding and consolidated tax rounding.
        from app.services.kalp_hotel.booking_advances import amount_minor
        if amount_minor(doc['data']['invoice']['totals']['total_payable']) != sum(amount_minor(p['data']['invoice']['totals']['total_payable']) for p in parts):
            raise HTTPException(409, 'Combined tax rounding differs from the booking quotes. Invoice these bookings separately.')
    if payload.recipientKind == 'company':
        if not payload.companyId: raise HTTPException(422, 'Select a billing company.')
        chosen = await company(name, payload.companyId)
        if not chosen.get('active') or not all(chosen.get(k) for k in ('name','addressLine1','city','country')):
            raise HTTPException(422, 'Complete the active company legal name, address, city and country.')
        recipients = [await bill_to(name, bid) for bid in ids]
        if group_id:recipients.append(group.get('billingRecipient') or {})
        if any(r.get('kind')=='company' and r.get('companyId')!=payload.companyId for r in recipients):
            raise HTTPException(409, 'A selected booking belongs to another billing company. Review its billing recipient first.')
        from app.services.kalp_hotel.source_advances import recipient_payer
        payer = recipient_payer({}, {'kind':'company','companyId':payload.companyId,'companySnapshot':chosen})
        recipient = payer['billingRecipient']
    elif group_id:
        if (group.get('billingRecipient') or {}).get('kind')=='company':
            raise HTTPException(409,'Choose the reservation group billing company.')
        payer=dict(group['payer'])
        recipient={'kind':'guest','customerId':payer.get('profile_id'),'name':payer['name']}
    else:
        identities = {s.customer_id or (s.guest_name.strip().casefold(), s.guest_email.strip().casefold(), s.guest_phone.strip()) for s in stays}
        if len(identities)!=1: raise HTTPException(422, 'Person billing requires the same customer for every selected booking. Choose a shared company or invoice separately.')
        recipients = [await bill_to(name, bid) for bid in ids]
        if any(r.get('kind')=='company' for r in recipients):
            raise HTTPException(409, 'Review the saved company billing recipient before changing to person billing.')
        guest = await customers.get_by_id(name, stays[0].customer_id) if stays[0].customer_id else None
        payer = {'name':stays[0].guest_name, 'address':guest.address or '' if guest else '', 'email':stays[0].guest_email, 'phone':stays[0].guest_phone}
        recipient = {'kind':'guest','customerId':stays[0].customer_id,'name':payer['name']}
    data = deepcopy(doc['data']); inv = data['invoice']; client = inv['client']
    client.update(name=payer['name'], address_line1=payer.get('address',''), address_line2='', country=payer.get('country',''),
                  email=payer.get('email',''), phone=payer.get('phone',''), gstin=payer.get('gstin',''), tax_id=payer.get('tax_id',''),
                  tax_label='GSTIN' if payer.get('country')=='IN' else 'Tax ID')
    inv['billing_recipient'] = recipient
    tax = inv['tax']
    if payload.documentType=='tax_invoice' and tax.get('enabled') and not payload.showBusinessTaxId:
        raise HTTPException(422, 'The business tax registration is required on this taxable invoice. It cannot be hidden; tax calculation is unchanged.')
    show_tax_id = payload.documentType != 'without_tax' and payload.showBusinessTaxId
    inv['show_business_tax_id'] = show_tax_id
    inv['issuer_registration'] = {k:data['business'].get(k,'') for k in ('gstin','tax_id','tax_label')}
    if not show_tax_id:
        for key in ('gstin','tax_id'): data['business'][key]=''
    doc.update(data=data, documentType=payload.documentType, selection=payload.model_dump(exclude={'revision','expectedSourceHash'}))
    doc['sourceHash'] = fingerprint({'source':doc['sourceHash'],'selection':doc['selection'],'recipient':recipient})
    if payload.documentType=='proforma':
        from app.services.kalp_hotel.business_compatibility import command_identity
        doc['_id']=await command_identity(database(name),'hotel_invoices',lambda scope:'proforma-'+str(uuid5(NAMESPACE_URL,scope+':'+payload.requestKey)))
        doc['id']=doc['_id']; doc['status']='proforma'
        doc['number']='PF-'+doc['_id'][-12:].upper()
        inv.update(number=doc['number'], badge_text='PROFORMA INVOICE', document_type='proforma')
        inv['terms']=['Estimate / payment request only. This document does not confirm the booking, record payment or issue a tax invoice.']
    else:
        inv['badge_text']='DRAFT TAX INVOICE' if tax.get('enabled') else 'DRAFT INVOICE · NO TAX APPLICABLE'
        inv['document_type']='invoice'
    data['invoice']['payment']=await payment_summary(name,doc)
    data['invoice']['payment']['view']='snapshot'
    doc['html']=compile_document(doc['templateHtml'],data)
    existing=await database(name)['hotel_invoices'].find_one({'_id':doc['_id']})
    doc['revision']=(existing or {}).get('revision',0)
    return doc


async def create(name, payload, actor):
    async with inventory_lock(name):
        doc=await snapshot(name,payload)
        if payload.expectedSourceHash and payload.expectedSourceHash!=doc['sourceHash']:
            raise HTTPException(409,'Source details changed after preview. Review the document again before saving.')
        if payload.documentType=='proforma':
            existing=await database(name)['hotel_invoices'].find_one({'_id':doc['_id']})
            if existing:
                if existing['sourceHash']!=doc['sourceHash']:raise HTTPException(409,'This request already saved a different estimate. Start a new proforma.')
                return composite.public(existing)
            doc.update(updatedAt=datetime.now(UTC),updatedBy=actor,revision=1)
            await database(name)['hotel_invoices'].insert_one(doc)
            return composite.public(doc)
        return await composite.save_draft(name,doc,actor,payload.revision)


def document_values(doc):
    """Old metadata-only records are visible, but never acquire invented amounts."""
    mapping=lambda value: value if isinstance(value,dict) else {}
    data=mapping(doc.get('data')); invoice=mapping(data.get('invoice'))
    currency=mapping(data.get('currency')).get('code')
    currency=currency if isinstance(currency,str) and len(currency)==3 and currency.isalpha() else None
    value=mapping(invoice.get('totals')).get('total_payable')
    total=None
    if isinstance(value,(int,float,str,Decimal)) and not isinstance(value,bool):
        try:
            parsed=Decimal(str(value))
            if parsed.is_finite() and isfinite(float(parsed)):total=float(parsed)
        except (InvalidOperation,ValueError,OverflowError):pass
    payer=mapping(invoice.get('client')).get('name')
    return total,currency,payer if isinstance(payer,str) else None


def summary(doc):
    total,currency,payer=document_values(doc)
    available=total is not None and currency is not None and isinstance(doc.get('html'),str) and bool(doc['html'].strip())
    return {'id':str(doc['_id']), 'documentType':doc.get('documentType','tax_invoice'), 'status':doc['status'],
            'number':doc.get('number'), 'date':doc.get('issuedAt') or doc.get('updatedAt'), 'revision':doc.get('revision',0),
            'bookingIds':doc.get('bookingIds') or ([doc['bookingId']] if doc.get('bookingId') else []),
            'total':total, 'currency':currency, 'payer':payer,
            'documentAvailable':available,
            'unavailableReason':None if available else 'Saved document details are unavailable. Review the original record before billing.',
            'url': '/hotel/invoices/'+str(doc['_id']) if doc.get('sourceType') else '/hotel/booking-invoices/'+doc['bookingId'] if doc.get('bookingId') else None}


async def linked(name, identity):
    await booking(name,identity)
    docs=await database(name)['hotel_invoices'].find({'$or':[{'bookingId':identity},{'bookingIds':identity},{'relatedBookingId':identity}]}).sort('updatedAt',-1).limit(101).to_list(length=101)
    if len(docs)>100:raise HTTPException(409,'Document history requires pagination.')
    return {'items':[summary(d) for d in docs]}


async def payment_summary(name, doc):
    """Deduplicate canonical balances; never infer a collection from a bill."""
    from app.services.kalp_hotel import booking_advances, source_advances, finance_ledger
    from app.services.kalp_hotel.booking_advances import amount_minor
    document_total,document_currency,_=document_values(doc)
    if document_total is None or document_currency is None:
        return {'view':'live','asOf':datetime.now(UTC).isoformat(),'status':'unrecorded','currency':document_currency,
                'totalMinor':None,'paidMinor':None,'balanceMinor':None,'matchesDocumentCharges':None,'sources':[],
                'basis':'The saved invoice amount or currency is unavailable. Payment and balance cannot be verified.'}
    states=[]
    settlement={}
    if doc['status']=='issued':
        ledger=await finance_ledger.read(name,str(doc['_id']));s=ledger['summary']
        settlement={key:s[key] for key in ('refundedMinor','creditedMinor','refundDueMinor','mode')}
        states=[{'currency':s['currency'],'chargeMinor':s['payableMinor'],'receivedMinor':s['netPaidMinor'],
                 'balanceMinor':s['balanceMinor'],'status':'unrecorded' if not ledger['events'] else s['status'],
                 'overpaidMinor':s['refundDueMinor'],'sourceId':str(doc['_id']),'kind':'invoice'}]
    elif doc.get('groupId'):
        states=[{**await source_advances.read(name,'group',doc['groupId']),'kind':'group','sourceId':doc['groupId']}]
    elif doc.get('orderId'):
        states=[{**await source_advances.read(name,doc['orderKind'],doc['orderId']),'kind':doc['orderKind'],'sourceId':doc['orderId']}]
    else:
        seen=set()
        for bid in doc.get('bookingIds') or ([doc['bookingId']] if doc.get('bookingId') else []):
            s=await booking_advances.read(name,bid)
            key=s.get('invoiceId') if s.get('invoiceIssued') else bid
            if key in seen:continue
            seen.add(key);states.append({**s,'kind':'invoice' if s.get('invoiceIssued') else 'booking','sourceId':key})
    currency=doc['data']['currency']['code']
    if any(s['currency']!=currency for s in states):raise HTTPException(409,'Payment currencies require reconciliation.')
    total=sum(s['chargeMinor'] for s in states);paid=sum(s['receivedMinor'] for s in states);balance=sum(s['balanceMinor'] for s in states)
    uncertain=not states or any(s['status']=='unrecorded' or s.get('invoiceReady') is False for s in states)
    status='unrecorded' if uncertain else 'refund_due' if any(s.get('overpaidMinor',0) for s in states) else 'unpaid' if not paid else 'partially_paid' if balance else 'paid'
    if settlement.get('mode')=='simulation':status='simulation'
    elif not uncertain and not total and settlement.get('creditedMinor'):status='credited'
    return {'view':'live','asOf':datetime.now(UTC).isoformat(),'status':status,'currency':currency,'totalMinor':total,
            **settlement,
            'paidMinor':None if uncertain else paid,'balanceMinor':None if uncertain else balance,'matchesDocumentCharges':total==amount_minor(doc['data']['invoice']['totals']['total_payable']),
            'sources':[{'kind':s['kind'],'sourceId':s['sourceId']} for s in states],
            'basis':'Current linked charge balances; combined invoices counted once. Saved document content remains unchanged.'}
