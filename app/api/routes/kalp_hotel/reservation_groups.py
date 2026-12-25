from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict
from starlette.concurrency import run_in_threadpool
from app.core.security import get_current_session
from app.schemas.kalp_hotel.reservation_groups import ReservationGroupInput, ManualInvoiceInput, IssueInvoice
from app.services.kalp_hotel import reservation_groups as groups, composite_invoices as invoices
from app.services.kalp_hotel.inventory_lock import inventory_lock
from app.services.document_pdf import render_pdf
from app.services.kalp_hotel.transaction_support import transaction_support

router=APIRouter(tags=['Hotel group reservations and invoices'])


def authority(session,grant):
    if grant not in (session.permissions or []):raise HTTPException(403,'Your role does not permit this Hotel action.')


def group_authority(session,payload=None):
    authority(session,'hotel.reservations.manage')
    if payload and any(row.manual_adjustment or row.nightly_rate_override is not None for row in payload.allocations):authority(session,'hotel.finance.manage')


@router.get('/reservation-groups/capabilities')
async def capabilities(session=Depends(get_current_session)):
    authority(session,'hotel.reservations.read')
    support=await transaction_support(groups.database(session.tenant_db_name))
    from app.services.kalp_hotel.business_features import enabled
    active = await enabled(session.tenant_db_name, 'bulkBooking')
    return {'featureEnabled':active,'groupReservations':active and support['supported'],'pendingGuestRegistration':support['supported'],'consolidatedInvoices':support['supported'],'manualInvoices':support['supported'],'atomicWritesRequireTransactions':True,'dateBasedStaysOnly':True,'transactionSupport':support}


@router.get('/reservation-groups')
async def list_groups(response:Response,session=Depends(get_current_session)):
    authority(session,'hotel.reservations.read');response.headers['Cache-Control']='private, no-store'
    return {'items':await groups.list_all(session.tenant_db_name)}


@router.post('/reservation-groups/quote')
async def quote_group(payload:ReservationGroupInput,group_id:str|None=None,session=Depends(get_current_session)):
    group_authority(session,payload)
    if group_id:await groups.read(session.tenant_db_name,group_id)
    async with inventory_lock(session.tenant_db_name):
        _,_,_,quote=await groups.plan(session.tenant_db_name,payload,group_id)
        return quote


@router.post('/reservation-groups',status_code=201)
async def create_group(payload:ReservationGroupInput,session=Depends(get_current_session)):
    group_authority(session,payload)
    return await groups.save(session.tenant_db_name,payload,session.user_id)


@router.get('/reservation-groups/{identity}')
async def read_group(identity:str,session=Depends(get_current_session)):
    authority(session,'hotel.reservations.read')
    return await groups.read(session.tenant_db_name,identity)


@router.put('/reservation-groups/{identity}')
async def update_group(identity:str,payload:ReservationGroupInput,session=Depends(get_current_session)):
    group_authority(session,payload);await groups.read(session.tenant_db_name,identity)
    return await groups.save(session.tenant_db_name,payload,session.user_id,identity)


@router.get('/invoices/capabilities')
async def invoice_capabilities(session=Depends(get_current_session)):
    authority(session,'hotel.finance.read')
    support=await transaction_support(invoices.database(session.tenant_db_name))
    from app.services.kalp_hotel.business_features import enabled
    return {'directInvoiceContractVersion':'hotel.direct-invoice.v1', 'directInvoiceKinds':['hotel'] + (['food'] if await enabled(session.tenant_db_name,'kitchen') else []), 'manualInvoices':support['supported'],'consolidatedInvoices':support['supported'],'atomicWritesRequireTransactions':True,'transactionSupport':support}


@router.get('/invoices')
async def list_invoices(response:Response,session=Depends(get_current_session)):
    authority(session,'hotel.finance.read');response.headers['Cache-Control']='private, no-store'
    if 'hotel.reservations.read' in session.permissions:
        query={'$or':[{'sourceType':{'$in':['manual','group','order','bookings']}},{'sourceType':{'$exists':False}},{'sourceType':None}]}
    else:
        query={'sourceType':'manual'}
    rows=await invoices.database(session.tenant_db_name)['hotel_invoices'].find(query).sort('updatedAt',-1).limit(1001).to_list(length=1001)
    if len(rows)>1000:raise HTTPException(409,'Invoice result limit reached.')
    items=[]
    for row in rows:
        data=row.get('data') or {}
        inv_data=data.get('invoice') or {}
        booking_id=row.get('bookingId') or (row.get('bookingIds') or [None])[0]
        items.append({
            'id':row.get('id') or str(row.get('_id','')),
            'bookingId':booking_id,
            'bookingIds':row.get('bookingIds') or ([booking_id] if booking_id else []),
            'sourceType':row.get('sourceType') or 'booking',
            'reference':row.get('reference') or row.get('bookingRef') or inv_data.get('po_reference') or booking_id or '',
            'status':row.get('status','draft'),
            'number':row.get('number'),
            'revision':row.get('revision',0),
            'payer':(inv_data.get('client') or {}).get('name',''),
            'guest':(inv_data.get('client') or {}).get('name',''),
            'currency':row.get('currency') or (data.get('currency') or {}).get('code'),
            'total':(inv_data.get('totals') or {}).get('total_payable'),
            'issuedAt':row.get('issuedAt'),
            'paymentStatus':row.get('paymentStatus','unreconciled'),
        })
    return {'items':items}


@router.post('/invoices/manual/preview')
async def preview_manual(payload:ManualInvoiceInput,session=Depends(get_current_session)):
    authority(session,'hotel.finance.manage')
    return invoices.public(await invoices.manual_snapshot(session.tenant_db_name,payload))


@router.post('/invoices/manual')
async def draft_manual(payload:ManualInvoiceInput,session=Depends(get_current_session)):
    authority(session,'hotel.finance.manage')
    return await invoices.manual_draft(session.tenant_db_name,payload,session.user_id)


class GroupDraft(BaseModel):
    model_config=ConfigDict(extra='forbid')
    gst_enabled:bool|None=None
    revision:int=0


@router.post('/invoices/group/{group_id}')
async def draft_group_invoice(group_id:str,payload:GroupDraft,session=Depends(get_current_session)):
    authority(session,'hotel.finance.manage');authority(session,'hotel.reservations.read')
    return await invoices.group_draft(session.tenant_db_name,group_id,session.user_id,payload.gst_enabled,payload.revision)


from app.services.kalp_hotel.invoice_selection import Selection

@router.post('/invoices/selection/preview')
async def preview_selection(payload:Selection,session=Depends(get_current_session)):
    authority(session,'hotel.finance.manage');authority(session,'hotel.reservations.read')
    from app.services.kalp_hotel.invoice_selection import snapshot
    return invoices.public(await snapshot(session.tenant_db_name,payload))

@router.post('/invoices/selection')
async def create_selection(payload:Selection,session=Depends(get_current_session)):
    authority(session,'hotel.finance.manage');authority(session,'hotel.reservations.read')
    from app.services.kalp_hotel.invoice_selection import create
    return await create(session.tenant_db_name,payload,session.user_id)

@router.get('/invoices/{identity}')
async def read_invoice(identity:str,response:Response,session=Depends(get_current_session)):
    authority(session,'hotel.finance.read');response.headers['Cache-Control']='private, no-store'
    doc=await invoices.database(session.tenant_db_name)['hotel_invoices'].find_one({'_id':identity})
    if doc:
        if doc.get('sourceType') in {'group','order','bookings',None}:authority(session,'hotel.reservations.read')
        return invoices.public(doc)
    from app.services.kalp_hotel import invoices as booking_invoices
    authority(session,'hotel.reservations.read')
    booking_doc=await booking_invoices.read(session.tenant_db_name,identity)
    return invoices.public(booking_doc) if booking_doc else None


class SingleBookingDraftOptions(BaseModel):
    gstEnabled:bool|None=None


@router.post('/invoices/{booking_id}')
async def draft_single_booking_invoice(booking_id:str,payload:SingleBookingDraftOptions|None=None,refresh:bool=False,session=Depends(get_current_session)):
    authority(session,'hotel.finance.manage');authority(session,'hotel.reservations.read')
    from app.services.kalp_hotel import invoices as booking_invoices
    doc=await booking_invoices.draft(
        session.tenant_db_name,
        booking_id,
        session.user_id,
        refresh,
        payload.gstEnabled if payload else None,
        payload is not None and 'gstEnabled' in payload.model_fields_set,
    )
    return invoices.public(doc)


class SingleBookingFinalize(BaseModel):
    sourceHash:str
    confirmNetCharges:bool


@router.post('/invoices/{booking_id}/finalize')
async def finalize_single_booking_invoice(booking_id:str,payload:SingleBookingFinalize,session=Depends(get_current_session)):
    authority(session,'hotel.finance.manage');authority(session,'hotel.reservations.read')
    if not payload.confirmNetCharges:raise HTTPException(422,'Review and confirm the source charges and configured tax before issuing.')
    from app.services.kalp_hotel import invoices as booking_invoices
    return invoices.public(await booking_invoices.finalize(session.tenant_db_name,booking_id,payload.sourceHash,session.user_id))


@router.post('/invoices/{identity}/issue')
async def issue_invoice(identity:str,payload:IssueInvoice,session=Depends(get_current_session)):
    authority(session,'hotel.finance.manage')
    doc=await invoices.read(session.tenant_db_name,identity)
    if doc['sourceType'] in {'group','order','bookings'}:authority(session,'hotel.reservations.read')
    if not payload.confirm_net_charges:raise HTTPException(422,'Review and confirm net charges and configured tax before issuing.')
    return await invoices.issue(session.tenant_db_name,identity,payload.source_hash,session.user_id)


@router.get('/invoices/{identity}/pdf')
async def invoice_pdf(identity:str,session=Depends(get_current_session)):
    authority(session,'hotel.finance.read')
    doc=await invoices.database(session.tenant_db_name)['hotel_invoices'].find_one({'_id':identity})
    if not doc:
        from app.services.kalp_hotel import invoices as booking_invoices
        authority(session,'hotel.reservations.read')
        doc=await booking_invoices.read(session.tenant_db_name,identity)
    if not doc:raise HTTPException(404,'Invoice not found in this hotel.')
    if doc.get('sourceType') in {'group','order','bookings',None}:authority(session,'hotel.reservations.read')
    if doc.get('status') not in {'issued','proforma'}:raise HTTPException(409,'Issue the reviewed invoice before downloading its final PDF.')
    from app.services.kalp_hotel.invoice_pdf import runtime_html
    content=await run_in_threadpool(render_pdf,await runtime_html(session.tenant_db_name,doc))
    return Response(content,media_type='application/pdf',headers={'Content-Disposition':f'attachment; filename="{doc["number"]}.pdf"','Cache-Control':'private, no-store'})


@router.get('/invoices/{identity}/payment-summary')
async def invoice_payment_summary(identity:str,response:Response,session=Depends(get_current_session)):
    authority(session,'hotel.finance.read');authority(session,'hotel.reservations.read')
    response.headers['Cache-Control']='private, no-store'
    doc=await invoices.database(session.tenant_db_name)['hotel_invoices'].find_one({'_id':identity})
    if not doc:raise HTTPException(404,'Invoice not found in this business.')
    from app.services.kalp_hotel.invoice_selection import payment_summary
    return await payment_summary(session.tenant_db_name,doc)
