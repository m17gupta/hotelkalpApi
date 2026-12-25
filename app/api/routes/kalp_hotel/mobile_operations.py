"""Mobile Hotel routes mounted inside the protected Hotel router."""
from datetime import date
from typing import Literal
import re
from app.services.kalp_hotel import business_features as features
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, UploadFile, File
from app.core.security import get_current_session
from app.schemas.kalp_hotel.mobile_operations import Company, CatalogItem, ServiceOrder, OrderStatus, GuestPreferences, BillTo, FileMetadata, Receipt, VisitorArrival, VisitorDeparture
from app.services.kalp_hotel import mobile_operations as service
from app.schemas.kalp_hotel.mobile_operations import RoomReadiness, NotificationRead
from app.schemas.kalp_hotel.mobile_operations import HotelMobileSummary
from app.schemas.kalp_hotel.hotel_settings import HotelConfigurationError

router = APIRouter(prefix='/workspace/mobile', tags=['Hotel mobile workspace'])

from pydantic import BaseModel, ConfigDict, Field
from typing import Annotated

class InboxRead(BaseModel):
    model_config = ConfigDict(extra='forbid')
    ids: list[Annotated[str, Field(pattern=r'^[0-9a-f]{64}$')]] = Field(min_length=1, max_length=50)


@router.get('/notifications')
async def business_notifications(response: Response, offset:int=Query(0,ge=0,le=200),limit:int=Query(20,ge=1,le=30),kind:str=Query('',pattern=r'^(|booking|order|payment|registration)$'),unreadOnly:bool=False,summaryOnly:bool=False,session=Depends(get_current_session)):
    from app.services.kalp_hotel.notifications import feed
    response.headers['Cache-Control']='private, no-store'
    return await feed(session.tenant_db_name,session.user_id,session.permissions,offset,limit,kind,unreadOnly,summary_only=summaryOnly)


@router.post('/notifications/read')
async def read_business_notifications(payload:InboxRead,response:Response,session=Depends(get_current_session)):
    from app.services.kalp_hotel.notifications import mark_read
    response.headers['Cache-Control']='private, no-store'
    return await mark_read(session.tenant_db_name,session.user_id,session.permissions,payload.ids)


def access(*grants):
    def check(response: Response, session=Depends(get_current_session)):
        if not set(grants).issubset(session.permissions or []): raise HTTPException(403, 'Your role does not permit this Hotel action.')
        response.headers['Cache-Control'] = 'private, no-store'
        return session
    return check


@router.get('/housekeeping-rooms')
async def housekeeping_rooms(search: str=Query('',max_length=120),offset:int=Query(0,ge=0,le=1000000),limit:int=Query(20,ge=1,le=100),session=Depends(access('hotel.rooms.read'))):
    from app.services.kalp_hotel import housekeeping_mobile
    return await housekeeping_mobile.rooms(session.tenant_db_name,search,offset,limit)


@router.put('/housekeeping-rooms/{identity}')
async def housekeeping_room_status(identity:str,payload:RoomReadiness,session=Depends(access('hotel.rooms.read','hotel.operations.manage'))):
    from app.services.kalp_hotel import housekeeping_mobile
    return await housekeeping_mobile.update(session.tenant_db_name,identity,payload.sourceHash,payload.readiness,session.user_id)


@router.get('/housekeeping-notifications')
async def housekeeping_notifications(offset:int=Query(0,ge=0,le=1000000),limit:int=Query(20,ge=1,le=100),session=Depends(access('hotel.operations.read'))):
    from app.services.kalp_hotel import housekeeping_mobile
    return await housekeeping_mobile.notifications(session.tenant_db_name,session.user_id,offset,limit)


@router.post('/housekeeping-notifications/{identity}/read')
async def housekeeping_notification_read(identity:str,payload:NotificationRead,session=Depends(access('hotel.operations.read'))):
    from app.services.kalp_hotel import housekeeping_mobile
    return await housekeeping_mobile.mark_read(session.tenant_db_name,session.user_id,payload.taskId,identity)


@router.get('/visitors')
async def visitors(search: str = Query('', max_length=120), offset: int = Query(0, ge=0, le=1000000), limit: int = Query(20, ge=1, le=100), session=Depends(access('hotel.reservations.read'))):
    return await service.page(service.database(session.tenant_db_name)['hotel_visitors'], service.search_query(search, ('name','phone','room','guest')), offset, limit)


@router.post('/visitors', status_code=201)
async def visitor_arrival(payload: VisitorArrival, session=Depends(access('hotel.reservations.manage'))):
    from app.services.kalp_hotel.visitors import arrive
    return await arrive(session.tenant_db_name, payload.model_dump(), session.user_id)


@router.post('/visitors/{identity}/departure')
async def visitor_departure(identity: str, payload: VisitorDeparture, session=Depends(access('hotel.reservations.manage'))):
    from app.services.kalp_hotel.visitors import depart
    return await depart(session.tenant_db_name, identity, payload.expectedRevision, session.user_id)


@router.get('/bookings/{identity}/payments')
async def payments(identity: str, session=Depends(access('hotel.finance.read'))):
    from app.services.kalp_hotel import booking_advances
    return await booking_advances.read(session.tenant_db_name, identity)


@router.get('/bookings/{identity}/payment-summary')
async def booking_payment_summary(identity: str, session=Depends(access('hotel.finance.read','hotel.reservations.read'))):
    from app.services.kalp_hotel.payment_policy import read
    from app.services.kalp_hotel.booking_finance_display import project
    state = await read(session.tenant_db_name,identity)
    return {**state, 'bookingFinanceDisplay': project(state)}


@router.post('/bookings/{identity}/payment-proofs', status_code=201)
async def upload_payment_proof(identity: str, request: Request, file: UploadFile=File(...), session=Depends(access('hotel.finance.manage','hotel.reservations.read'))):
    from app.api.routes.media.hotel import upload
    return await upload(request=request,file=file,category='payment',related_id=identity,label=file.filename or 'Payment evidence',document_type='Payment evidence',session=session)


@router.get('/bookings/{identity}/payment-proofs')
async def payment_proofs(identity: str, session=Depends(access('hotel.finance.read','hotel.reservations.read'))):
    from app.api.routes.media.hotel import database, public_record
    await service.booking(session.tenant_db_name,identity)
    rows=await database(session)['media'].find({'category':'payment','relatedId':identity,'visibility':'private'}).limit(101).to_list(length=101)
    if len(rows)>100:raise HTTPException(409,'Evidence history requires pagination.')
    return {'items':[public_record(row) for row in rows],'notice':'Evidence only. Uploading a file does not confirm payment.'}


@router.get('/bookings/{identity}/payment-proofs/{media_id}')
async def payment_proof_content(identity: str,media_id: str,session=Depends(access('hotel.finance.read','hotel.reservations.read'))):
    from app.api.routes.media.hotel import database, private_content
    from bson import ObjectId
    await service.booking(session.tenant_db_name,identity)
    if not ObjectId.is_valid(media_id) or not await database(session)['media'].find_one({'_id':ObjectId(media_id),'category':'payment','relatedId':identity,'visibility':'private'}):
        raise HTTPException(404,'Payment evidence not found for this booking.')
    return await private_content(media_id,session=session)


@router.post('/bookings/{identity}/payments')
async def receipt(identity: str, payload: Receipt, session=Depends(access('hotel.finance.manage'))):
    from app.services.kalp_hotel import booking_advances
    return await booking_advances.record(session.tenant_db_name, identity, payload.model_dump(), session.user_id)


@router.get('/bookings/{identity}/reminder')
async def reminder(identity: str, session=Depends(access('hotel.finance.read', 'hotel.reservations.read'))):
    from app.services.kalp_hotel import booking_advances
    stay = await service.booking(session.tenant_db_name, identity)
    state = await booking_advances.read(session.tenant_db_name, identity)
    if state['invoiceIssued']: raise HTTPException(409, 'Use the issued invoice balance for reminders.')
    return {'email': stay.guest_email, 'subject': 'Payment reminder for your stay',
            'text': f"Hello {stay.guest_name}, the outstanding amount for your stay {stay.booking_ref or identity} is {state['currency']} {state['balanceMinor']/100:.2f}. Please contact the hotel to arrange payment.",
            'sent': False}


@router.post('/invoices/{identity}/receipts')
async def invoice_receipt(identity: str, payload: Receipt, session=Depends(access('hotel.finance.manage'))):
    from app.services.kalp_hotel import finance_ledger
    return await finance_ledger.record(session.tenant_db_name, identity, {
        'kind': 'receipt', 'amount_minor': payload.amountMinor, 'currency': payload.currency, 'mode': 'recorded',
        'method': 'cash' if payload.method=='cash' else 'bank' if payload.method=='bank_transfer' else 'other',
        'reference': payload.reference, 'reason': payload.note or 'Confirmed received funds', 'request_key': payload.requestKey,
        'source_hash': payload.sourceHash, 'expected_revision': payload.expectedRevision,
        'collector':payload.collector,'collectorName':payload.collectorName,'proofId':payload.proofId,'paymentMethod':payload.method}, session.user_id)


@router.get('/invoices')
async def invoices(offset: int = Query(0, ge=0, le=1000000), limit: int = Query(20, ge=1, le=100), search: str = Query('', max_length=120), invoiceId: str = Query('', max_length=200), session=Depends(access('hotel.finance.read'))):
    query = {'status': {'$in':['issued','draft','proforma']}, **service.OPERATIONAL}
    if invoiceId: query.update(await service.identity_filter(service.database(session.tenant_db_name)['hotel_invoices'], invoiceId))
    if 'hotel.reservations.read' not in session.permissions: query['sourceType'] = 'manual'
    if search.strip():
        text = {'$regex': re.escape(search.strip()), '$options': 'i'}
        query['$or'] = [{field: text} for field in ('number', 'bookingId', 'bookingIds', 'data.invoice.client.name', 'data.invoice.po_reference')]
    result = await service.page(service.database(session.tenant_db_name)['hotel_invoices'], query, offset, limit)
    from app.services.kalp_hotel.invoice_selection import summary
    result['items'] = [summary({**row,'_id':row['id']}) for row in result['items']]
    return result


@router.post('/bookings/{identity}/issue-invoice')
async def issue_invoice(identity: str, payload: dict, session=Depends(access('hotel.finance.manage', 'hotel.reservations.read'))):
    from app.services.kalp_hotel import booking_advances, invoices
    state = await booking_advances.read(session.tenant_db_name, identity)
    if state['invoiceIssued']:
        doc=await service.database(session.tenant_db_name)['hotel_invoices'].find_one({'_id':state.get('invoiceId',identity)})
        return {k:v for k,v in doc.items() if k not in {'_id','_property_id','templateHtml'}}
    saved=await service.database(session.tenant_db_name)['hotel_invoices'].find_one({'_id':identity})
    if saved and saved.get('selection'):
        raise HTTPException(409,'A reviewed invoice draft exists. Open it from the booking Invoice section to issue it with its saved billing recipient.')
    from app.services.kalp_hotel.transaction_support import require_transactions
    await require_transactions(service.database(session.tenant_db_name))
    if not state['canIssue'] or payload.get('sourceHash') != state['sourceHash']:
        raise HTTPException(409, 'Reload the current charges and complete payment before issuing a new invoice.')
    draft = await invoices.draft(session.tenant_db_name, identity, session.user_id, refresh=True)
    if draft['sourceHash'] != payload['sourceHash']: raise HTTPException(409, 'Invoice details changed. Review again before issuance.')
    result = await invoices.finalize(session.tenant_db_name, identity, draft['sourceHash'], session.user_id)
    return {k: v for k, v in result.items() if k not in {'_id', '_property_id', 'templateHtml'}}


@router.get('/summary', response_model=HotelMobileSummary, response_model_exclude_unset=True,
            responses={409: {'model': HotelConfigurationError}, 503: {'model': HotelConfigurationError}})
async def summary(response: Response, day: date | None = None, session=Depends(get_current_session)):
    response.headers['Cache-Control'] = 'private, no-store'
    permissions = set(session.permissions or [])
    if not any(p.startswith('hotel.') and p.endswith('.read') for p in permissions): raise HTTPException(403, 'Hotel access is required.')
    return await service.summary(session.tenant_db_name, day, permissions)


@router.get('/receipts')
async def receipt_report(start: date, end: date, session=Depends(access('hotel.finance.read'))):
    from app.services.kalp_hotel.mobile_metrics import receipts
    return await receipts(session.tenant_db_name, start, end)


@router.get('/calendar-context')
async def calendar_context(session=Depends(access('hotel.reservations.read'))):
    from app.services.kalp_hotel.mobile_metrics import timezone
    name,zone = await timezone(session.tenant_db_name)
    return {'date': service.datetime.now(zone).date().isoformat(), 'timezone': name}


@router.get('/billing/{kind}/{identity}/payments')
async def source_payments(kind: str, identity: str, session=Depends(access('hotel.finance.read', 'hotel.reservations.read'))):
    from app.services.kalp_hotel import source_advances
    return await source_advances.read(session.tenant_db_name, kind, identity)


@router.post('/billing/{kind}/{identity}/payments')
async def source_receipt(kind: str, identity: str, payload: Receipt, session=Depends(access('hotel.finance.manage', 'hotel.reservations.read'))):
    from app.services.kalp_hotel import source_advances
    return await source_advances.record(session.tenant_db_name, kind, identity, payload.model_dump(), session.user_id)


@router.post('/billing/{kind}/{identity}/issue-invoice')
async def source_issue(kind: str, identity: str, payload: dict, session=Depends(access('hotel.finance.manage', 'hotel.reservations.read'))):
    from app.services.kalp_hotel import source_advances
    return await source_advances.issue(session.tenant_db_name, kind, identity, payload.get('sourceHash'), session.user_id)


@router.get('/billing/{kind}/{identity}/reminder')
async def source_reminder(kind: str, identity: str, session=Depends(access('hotel.finance.read', 'hotel.reservations.read'))):
    from app.services.kalp_hotel import source_advances
    return await source_advances.reminder(session.tenant_db_name, kind, identity)


@router.get('/groups/{identity}/bill-to')
async def group_bill_to(identity: str, session=Depends(access('hotel.reservations.read'))):
    from app.services.kalp_hotel import source_advances
    return await source_advances.group_bill_to(session.tenant_db_name, identity)


@router.put('/groups/{identity}/bill-to')
async def save_group_bill_to(identity: str, payload: BillTo, session=Depends(access('hotel.reservations.manage'))):
    from app.services.kalp_hotel import source_advances
    return await source_advances.save_group_bill_to(session.tenant_db_name, identity, payload.model_dump(), session.user_id)


@router.get('/bookings')
async def bookings(search: str = Query('', max_length=120), status: str = '', guestId: str = '', sourceId: str = '',
                   createdDay: date | None = None, includePayments: bool = True,
                   checkInDay: date | None = None, checkInMonth: str | None = Query(None,pattern=r'^\d{4}-(0[1-9]|1[0-2])$'),
                   dateBasis: str = Query('check-in', pattern=r'^(check-in|check-out)$'),
                   dateDay: date | None = None, dateMonth: str | None = Query(None,pattern=r'^\d{4}-(0[1-9]|1[0-2])$'),
                   movement: str = Query('',pattern=r'^(|arrivals|departures)$'), groupId: str = Query('',max_length=200),
                   attention: Literal['', 'registration'] = '',
                   offset: int = Query(0, ge=0, le=1000000), limit: int = Query(20, ge=1, le=100),
                   session=Depends(access('hotel.reservations.read'))):
    if status and status not in {'pending', 'confirmed', 'checked_in', 'checked_out', 'cancelled', 'upcoming'}: raise HTTPException(422, 'Choose a booking status.')
    if sum(value is not None for value in (dateDay, dateMonth, checkInDay, checkInMonth)) > 1:
        raise HTTPException(422, 'Choose one booking day or month filter.')
    return await service.booking_page(session.tenant_db_name, search, status, offset, limit, guestId, sourceId, finance=includePayments and 'hotel.finance.read' in session.permissions, created_day=createdDay, checkin_day=dateDay or checkInDay, checkin_month=dateMonth or checkInMonth, date_basis=dateBasis, movement=movement, group_id=groupId, attention=attention)


@router.get('/booking-calendar')
async def booking_calendar(month: str = Query(pattern=r'^\d{4}-(0[1-9]|1[0-2])$'),search: str = Query('',max_length=120),status: str = '',sourceId: str = '',
        dateBasis: str = Query('check-in',pattern=r'^(check-in|check-out)$'), movement: str = Query('',pattern=r'^(|arrivals|departures)$'), groupId: str = Query('',max_length=200),
                   attention: Literal['', 'registration'] = '',
        session=Depends(access('hotel.reservations.read'))):
    if status and status not in {'pending','confirmed','checked_in','checked_out','cancelled','upcoming'}:
        raise HTTPException(422, 'Choose a booking status.')
    return await service.booking_month(session.tenant_db_name,month,search,status,sourceId,date_basis=dateBasis,movement=movement,group_id=groupId,attention=attention)


@router.get('/inventory/{resource}')
async def inventory(resource: str, offset: int = Query(0, ge=0, le=1000000), limit: int = Query(100, ge=1, le=200), session=Depends(access('hotel.rooms.read'))):
    if resource not in {'rooms', 'room-types'}: raise HTTPException(404, 'Inventory section not found.')
    from app.models.kalp_hotel.rooms import KalpHotelRoom
    from app.models.kalp_hotel.room_types import KalpHotelRoomType
    model, collection = (KalpHotelRoom, 'rooms') if resource == 'rooms' else (KalpHotelRoomType, 'room_types')
    result = await service.page(service.database(session.tenant_db_name)[collection], service.OPERATIONAL, offset, limit)
    result['items'] = [model(**row).model_dump(mode='json') for row in result['items']]
    if resource == 'rooms':
        from app.services.kalp_hotel.reservation_status import room_rows
        result['items'] = await room_rows(session.tenant_db_name, result['items'])
    return result


@router.get('/companies')
async def companies(search: str = Query('', max_length=120), offset: int = Query(0, ge=0, le=1000000), limit: int = Query(20, ge=1, le=100), session=Depends(access('hotel.reservations.read'))):
    return await service.page(service.database(session.tenant_db_name)['business_crm_contacts'],
                              {'recordType': 'organization', **service.search_query(search, ('name', 'taxId', 'email'))}, offset, limit)


@router.get('/tasks/{kind}')
async def tasks(kind: str, search: str = Query('', max_length=120), offset: int = Query(0, ge=0, le=1000000), limit: int = Query(20, ge=1, le=100), session=Depends(access('hotel.operations.read'))):
    from app.repositories.kalp_hotel.compatibility import collection_name
    from app.models.kalp_hotel.housekeeping import KalpHotelHousekeeping
    from app.models.kalp_hotel.maintenance import KalpHotelMaintenance
    if kind not in {'housekeeping', 'maintenance'}: raise HTTPException(404, 'Task section not found.')
    db = service.database(session.tenant_db_name)
    collection = await collection_name(db, kind, 'kalp_hotel_'+kind) if kind=='maintenance' else 'housekeeping'
    result = await service.page(db[collection], {**service.OPERATIONAL, **service.search_query(search, ('roomNumber','room_number','issue','notes','assignedTo'))}, offset, limit)
    model = KalpHotelMaintenance if kind=='maintenance' else KalpHotelHousekeeping
    result['items'] = [model(**row).model_dump(mode='json') for row in result['items']]
    return result


@router.put('/companies/{identity}')
async def save_company(identity: str, payload: Company, session=Depends(access('hotel.reservations.manage'))):
    return await service.save_versioned(session.tenant_db_name, 'business_crm_contacts', identity, payload.model_dump(), session.user_id, {'recordType': 'organization'})


@router.get('/bookings/{identity}/bill-to')
async def bill_to(identity: str, session=Depends(access('hotel.reservations.read'))):
    return await service.bill_to(session.tenant_db_name, identity)


@router.put('/bookings/{identity}/bill-to')
async def save_bill_to(identity: str, payload: BillTo, session=Depends(access('hotel.reservations.manage'))):
    return await service.save_bill_to(session.tenant_db_name, identity, payload.model_dump(), session.user_id)


@router.get('/catalog')
async def catalog(search: str = Query('', max_length=120), active: bool | None = None, kind: Literal['kitchen', 'service'] | None = None, offset: int = Query(0, ge=0, le=1000000), limit: int = Query(20, ge=1, le=100), session=Depends(access('hotel.operations.read'))):
    query = service.search_query(search, ('name', 'description'))
    if active is not None: query['active'] = active
    flags = {key: await features.enabled(session.tenant_db_name, key) for key in ('kitchen', 'serviceOrders')}
    query['kind'] = {'$in':[item_kind for item_kind,key in [('kitchen','kitchen'),('service','serviceOrders')] if flags[key] and (kind is None or item_kind == kind)]}
    return await service.page(service.database(session.tenant_db_name)['hotel_service_catalog'], query, offset, limit)


@router.put('/catalog/{identity}')
async def save_item(identity: str, payload: CatalogItem, session=Depends(access('hotel.operations.manage'))):
    await features.require_enabled(session.tenant_db_name, 'kitchen' if payload.kind == 'kitchen' else 'serviceOrders')
    previous = await service.database(session.tenant_db_name)['hotel_service_catalog'].find_one({'_id': identity})
    if previous:
        await features.require_enabled(session.tenant_db_name, 'kitchen' if previous.get('kind') == 'kitchen' else 'serviceOrders')
    return await service.save_versioned(session.tenant_db_name, 'hotel_service_catalog', identity, payload.model_dump(), session.user_id)


@router.get('/orders')
async def orders(search: str = Query('', max_length=120), status: str = '', bookingId: str = '', offset: int = Query(0, ge=0, le=1000000), limit: int = Query(20, ge=1, le=100), session=Depends(access('hotel.operations.read'))):
    query = service.search_query(search, ('guest', 'room', 'reference', 'lines.name'))
    flags = {key: await features.enabled(session.tenant_db_name, key) for key in ('kitchen', 'serviceOrders')}
    flags['kitchen'] = flags['kitchen'] and features.restaurant_orders_enabled(session.tenant_db_name)
    query['lines.kind'] = {'$in':[kind for kind,key in [('kitchen','kitchen'),('service','serviceOrders')] if flags[key]]}
    if status:
        if status not in {'active', 'open', 'in_progress', 'done', 'cancelled'}: raise HTTPException(422, 'Choose an order status.')
        query['status'] = {'$in':['open','in_progress']} if status == 'active' else status
    if bookingId: query['bookingId'] = bookingId
    return await service.page(service.database(session.tenant_db_name)['hotel_service_orders'], query, offset, limit)


@router.post('/orders/quote')
async def order_quote(payload: ServiceOrder, session=Depends(access('hotel.operations.manage'))):
    await features.require_order_items(session.tenant_db_name, payload.model_dump())
    return await service.quote_order(session.tenant_db_name, payload.model_dump())


@router.get('/orders/{identity}')
async def order_detail(identity:str,session=Depends(access('hotel.operations.read'))):
    row=await service.database(session.tenant_db_name)['hotel_service_orders'].find_one({'_id':identity,**service.OPERATIONAL})
    if not row: raise HTTPException(404,'Order not found in this business.')
    for kind in {line.get('kind', 'service') for line in row.get('lines', [])}:
        await features.require_enabled(session.tenant_db_name, 'kitchen' if kind == 'kitchen' else 'serviceOrders')
        if kind == 'kitchen' and not features.restaurant_orders_enabled(session.tenant_db_name): raise HTTPException(403, 'Restaurant orders are disabled for this business.')
    return service.public(row)


@router.post('/orders', status_code=201)
async def save_order(payload: ServiceOrder, session=Depends(access('hotel.operations.manage'))):
    await features.require_order_items(session.tenant_db_name, payload.model_dump())
    return await service.create_order(session.tenant_db_name, payload.model_dump(), session.user_id)


@router.put('/orders/{identity}/status')
async def order_status(identity: str, payload: OrderStatus, session=Depends(access('hotel.operations.manage'))):
    record = await service.database(session.tenant_db_name)['hotel_service_orders'].find_one({'_id': identity})
    for kind in {line.get('kind', 'service') for line in (record or {}).get('lines', [])}:
        await features.require_enabled(session.tenant_db_name, 'kitchen' if kind == 'kitchen' else 'serviceOrders')
        if kind == 'kitchen' and not features.restaurant_orders_enabled(session.tenant_db_name): raise HTTPException(403, 'Restaurant orders are disabled for this business.')
    return await service.order_status(session.tenant_db_name, identity, payload.model_dump(), session.user_id)


@router.put('/guests/{identity}/preferences')
async def guest_preferences(identity: str, payload: GuestPreferences, session=Depends(access('hotel.reservations.manage'))):
    from app.api.routes.kalp_hotel.mobile_editors import profile, database, digest
    from app.services.kalp_hotel.inventory_lock import inventory_lock
    from app.repositories.kalp_hotel import customers
    async with inventory_lock(session.tenant_db_name):
        current = await profile(session, identity)
        if current['sourceHash'] != payload.sourceHash: raise HTTPException(409, 'Guest profile changed. Reload before saving.')
        if payload.companyId != current.get('companyId'):
            await features.require_enabled(session.tenant_db_name, 'companies')
            if payload.companyId:
                company = await service.company(session.tenant_db_name, payload.companyId)
                if not company['active']: raise HTTPException(422, 'Choose an active company.')
        # Materialize legacy guest through the canonical profile command first.
        db = database(session)
        old = await db['hotel_guests'].find_one({'_id': customers._to_object_id(identity)})
        if not old: raise HTTPException(409, 'Save the guest details before assigning categories or a company.')
        details = {**(old.get('profileDetails') or {}), 'tags': list(dict.fromkeys(payload.tags)), 'companyId': payload.companyId}
        await db['hotel_guests'].update_one({'_id': old['_id']}, {'$set': {'profileDetails': details, '_profileRequestHash': None}})
        await db['audit_events'].insert_one({'action': 'hotel.guest.preferences', 'guestId': identity, 'actorId': session.user_id, 'at': service.datetime.now(service.UTC)})
        return await profile(session, identity)


@router.get('/guests/{identity}/files')
async def files(identity: str, offset: int = Query(0, ge=0, le=1000000), limit: int = Query(20, ge=1, le=100), session=Depends(access('hotel.reservations.read'))):
    from app.api.routes.kalp_hotel.mobile_editors import profile
    from app.db.mongo import get_runtime_motor_database
    from app.api.routes.media.hotel import public_record
    await profile(session, identity)
    col = get_runtime_motor_database(service.get_settings(), database_name=session.tenant_db_name)['media']
    query = {'relatedId': identity, 'category': 'customer', 'visibility': 'private'}
    total = await col.count_documents(query)
    rows = await col.find(query).sort('createdAt', -1).skip(offset).limit(limit).to_list(length=limit)
    return {'items': [{**public_record(row), 'id': str(row['_id'])} for row in rows], 'total': total, 'offset': offset, 'limit': limit}


async def guest_file(session, identity, media_id):
    from app.api.routes.kalp_hotel.mobile_editors import profile
    from app.db.mongo import get_runtime_motor_database
    await profile(session, identity)
    if not service.ObjectId.is_valid(media_id): raise HTTPException(404, 'Guest file not found.')
    db = get_runtime_motor_database(service.get_settings(), database_name=session.tenant_db_name)
    query = {'_id': service.ObjectId(media_id), 'relatedId': identity, 'category': 'customer', 'visibility': 'private'}
    if not await db['media'].find_one(query): raise HTTPException(404, 'Guest file not found.')
    return db, query


@router.put('/guests/{identity}/files/{media_id}')
async def edit_file(identity: str, media_id: str, payload: FileMetadata, session=Depends(access('hotel.reservations.manage'))):
    from app.api.routes.media.hotel import public_record
    db, query = await guest_file(session, identity, media_id)
    row = await db['media'].find_one(query)
    if payload.purpose == 'Photo' and row['type'] not in {'image/png', 'image/jpeg'}: raise HTTPException(422, 'Photos require JPEG or PNG.')
    await db['media'].update_one(query, {'$set': {'filename': payload.label, 'documentType': payload.purpose}})
    return public_record(await db['media'].find_one(query))


@router.delete('/guests/{identity}/files/{media_id}')
async def remove_file(identity: str, media_id: str, session=Depends(access('hotel.reservations.manage'))):
    from app.services.kalp_hotel.inventory_lock import inventory_lock
    from app.repositories.kalp_hotel import customers
    async with inventory_lock(session.tenant_db_name):
        db, query = await guest_file(session, identity, media_id)
        # Revoke authenticated delivery; retain bytes for the storage retention policy.
        await db['media'].update_one(query, {'$set': {'visibility': 'removed', 'removedAt': service.datetime.now(service.UTC), 'removedBy': session.user_id}})
        guests = service.database(session.tenant_db_name)['hotel_guests']
        row = await guests.find_one({'_id': customers._to_object_id(identity)})
        if row:
            details = row.get('profileDetails') or {}
            for key in ('photo', 'proof'):
                if (details.get(key) or {}).get('mediaId') == media_id: details[key] = None
            for entry in details.get('identities', []):
                if (entry.get('proof') or {}).get('mediaId') == media_id: entry['proof'] = None
            await guests.update_one({'_id': row['_id']}, {'$set': {'profileDetails': details, '_profileRequestHash': None}})
        await db['audit_events'].insert_one({'action': 'hotel.media.remove', 'guestId': identity, 'mediaId': media_id, 'actorId': session.user_id, 'at': service.datetime.now(service.UTC)})
        return {'removed': True, 'storage': 'Retained under the configured storage retention policy; delivery revoked.'}


@router.get('/bookings/{identity}/invoices')
async def linked_invoices(identity:str,session=Depends(access('hotel.finance.read','hotel.reservations.read'))):
    from app.services.kalp_hotel.invoice_selection import linked
    return await linked(session.tenant_db_name,identity)
