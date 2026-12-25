from fastapi import APIRouter, Depends, HTTPException, Response, Query
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool
from app.core.authz import require_permission
from app.services import travel_lifecycle as service, travel_invoices as invoices
from app.services.document_pdf import render_pdf
from app.services import travel_hotel_allocations
from app.services import travel_hotel_fulfilment
from app.services import travel_customer_quotes
from app.services import travel_finance_ledger
from app.services import travel_roster_import
from app.services import travel_cancellation_requests as cancellations
from app.services import travel_cancellation
from app.services import travel_credit_notes
from app.services import travel_finance_review
from app.services import travel_supplier_stays as suppliers
from app.schemas.finance_ledger import Entry as FinanceEntry
from app.db.session import get_db_session

router = APIRouter()


@router.get('/bookings/{identity}/supplier-stays')
async def supplier_stays(identity: str, response: Response, session=Depends(require_permission('travel.bookings.read'))):
    response.headers['Cache-Control'] = 'private, no-store'
    return await suppliers.read(session.tenant_db_name, identity)


@router.post('/bookings/{identity}/supplier-stays')
async def request_supplier_stay(identity: str, payload: suppliers.RequestStay, response: Response, session=Depends(require_permission('travel.bookings.manage'))):
    response.headers['Cache-Control'] = 'private, no-store'
    return await suppliers.change(session.tenant_db_name, identity, payload, session.user_id)


@router.post('/bookings/{identity}/supplier-stays/{stay_id}')
async def update_supplier_stay(identity: str, stay_id: str, payload: suppliers.UpdateStay, response: Response, session=Depends(require_permission('travel.bookings.manage'))):
    response.headers['Cache-Control'] = 'private, no-store'
    return await suppliers.change(session.tenant_db_name, identity, payload, session.user_id, stay_id)






@router.get('/finance-review/{invoice_id}')
async def read_finance_review(invoice_id: str, response: Response, session=Depends(require_permission('travel.finance.read'))):
    response.headers['Cache-Control'] = 'private, no-store'
    return await travel_finance_review.read(session.tenant_db_name, invoice_id)


@router.post('/finance-review/{invoice_id}')
async def complete_finance_review(invoice_id: str, payload: travel_finance_review.Complete, response: Response,
                                  session=Depends(require_permission('travel.finance.manage'))):
    response.headers['Cache-Control'] = 'private, no-store'
    return await travel_finance_review.complete(session.tenant_db_name, invoice_id, payload, session.user_id)

@router.get('/credit-notes/{invoice_id}')
async def list_credit_notes(invoice_id: str, response: Response, session=Depends(require_permission('travel.finance.read'))):
    response.headers['Cache-Control'] = 'private, no-store'
    return await travel_credit_notes.list_notes(session.tenant_db_name, invoice_id)


@router.post('/credit-notes/{invoice_id}/preview')
async def preview_credit_note(invoice_id: str, payload: travel_credit_notes.Credit, response: Response,
                              session=Depends(require_permission('travel.finance.manage'))):
    response.headers['Cache-Control'] = 'private, no-store'
    return await travel_credit_notes.preview(session.tenant_db_name, invoice_id, payload)


@router.post('/credit-notes/{invoice_id}/issue')
async def issue_credit_note(invoice_id: str, payload: travel_credit_notes.Issue, response: Response,
                            session=Depends(require_permission('travel.finance.manage'))):
    response.headers['Cache-Control'] = 'private, no-store'
    return await travel_credit_notes.issue(session.tenant_db_name, invoice_id, payload, session.user_id)


@router.get('/credit-notes/{invoice_id}/{note_id}/pdf')
async def credit_note_pdf(invoice_id: str, note_id: str, session=Depends(require_permission('travel.finance.read'))):
    content = await travel_credit_notes.read_html(session.tenant_db_name, invoice_id, note_id)
    pdf = await run_in_threadpool(render_pdf, content)
    return Response(pdf, media_type='application/pdf', headers={'Cache-Control':'private, no-store',
        'Content-Disposition':'attachment; filename="travel-credit-note.pdf"'})

@router.get('/bookings/{identity}/cancellation-preview')
async def preview_trip_cancellation(identity: str, response: Response,
    session=Depends(require_permission('travel.bookings.manage')), sql=Depends(get_db_session)):
    response.headers['Cache-Control'] = 'private, no-store'
    return await travel_cancellation.preview(identity, session, sql)


@router.post('/bookings/{identity}/cancel-reviewed')
async def approve_trip_cancellation(identity: str, payload: travel_cancellation.Cancel, response: Response,
    session=Depends(require_permission('travel.bookings.manage')), sql=Depends(get_db_session)):
    response.headers['Cache-Control'] = 'private, no-store'
    try:
        return await travel_cancellation.cancel(identity, payload, session, sql)
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(503, 'Cancellation could not be confirmed. Reload the trip before retrying; an exact retry will not duplicate the action.') from None

@router.get('/bookings/{identity}/cancellation-request')
async def read_cancellation_request(identity: str, response: Response,
                                    session=Depends(require_permission('travel.bookings.manage'))):
    booking = await service.find(service.database(session.tenant_db_name), 'travel_bookings', identity)
    response.headers['Cache-Control'] = 'private, no-store'
    return {'request': cancellations.public_request(booking)}


@router.post('/bookings/{identity}/cancellation-request/review')
async def review_cancellation_request(identity: str, payload: cancellations.Review, response: Response,
                                      session=Depends(require_permission('travel.bookings.manage'))):
    response.headers['Cache-Control'] = 'private, no-store'
    return {'request': await cancellations.review(session.tenant_db_name, identity, payload, session.user_id)}

@router.post('/roster-import/preview')
async def preview_roster(payload: travel_roster_import.RosterImport, response: Response,
                         session=Depends(require_permission('travel.bookings.manage'))):
    response.headers['Cache-Control'] = 'private, no-store'
    return travel_roster_import.preview(payload)


@router.get('/finance-ledger/{identity}')
async def read_finance_ledger(identity: str, response: Response,
                              session=Depends(require_permission('travel.finance.read'))):
    response.headers['Cache-Control'] = 'private, no-store'
    return await travel_finance_ledger.read(session.tenant_db_name, identity)


@router.post('/finance-ledger/{identity}')
async def record_finance_entry(identity: str, payload: FinanceEntry, response: Response,
                              session=Depends(require_permission('travel.finance.manage'))):
    response.headers['Cache-Control'] = 'private, no-store'
    return await travel_finance_ledger.record(session.tenant_db_name, identity, payload.model_dump(), session.user_id)


@router.get('/booking-history')
async def booking_history(response: Response, session=Depends(require_permission('travel.bookings.read'))):
    response.headers['Cache-Control'] = 'private, no-store'
    rows = await service.database(session.tenant_db_name)['source_stay_vacation_bookings'].find({}).to_list(length=1000)
    # A review projection only: do not infer missing travelers, payment truth or
    # activate old user credentials when preserving historical source bookings.
    fields = ('bookingId', 'packageId', 'packageTitle', 'packageName', 'userId', 'userName', 'userEmail', 'userPhone', 'travelDate', 'returnDate', 'adults', 'children', 'status', 'bookingStatus', 'paymentStatus', 'totalAmount', 'currency', 'notes')
    return {'items': [{**{key:row.get(key) for key in fields}, 'id':str(row['_id']), 'read_only':True, 'traveler_names_available':isinstance(row.get('travellers'),list)} for row in rows], 'limit':1000}


@router.get('/customers')
async def customers(response: Response, session=Depends(require_permission('travel.customers.read'))):
    response.headers['Cache-Control'] = 'private, no-store'
    rows = await service.database(session.tenant_db_name)['travel_customers'].find({}).sort('updatedAt', -1).to_list(length=1000)
    return {'items': [service.public(row) for row in rows], 'limit': 1000}


@router.post('/leads/{identity}/link-customer')
async def link_lead_customer(identity: str, session=Depends(require_permission('travel.customers.manage'))):
    if 'travel.leads.manage' not in session.permissions:
        raise HTTPException(403, 'Lead management permission is required to link a customer.')
    return await service.link_website_customer(session.tenant_db_name, identity, session.user_id, session.tenant_id)


@router.post('/customers', status_code=201)
async def create_customer(payload: service.Customer, session=Depends(require_permission('travel.customers.manage'))):
    return await service.save_customer(session.tenant_db_name, payload, session.user_id)


@router.put('/customers/{identity}')
async def update_customer(identity: str, payload: service.Customer, session=Depends(require_permission('travel.customers.manage'))):
    return await service.save_customer(session.tenant_db_name, payload, session.user_id, identity)


@router.get('/bookings')
async def bookings(response: Response, summary: bool = False, limit: int = Query(20, ge=1, le=50),
                   offset: int = Query(0, ge=0, le=100000), q: str = Query('', max_length=200),
                   status: str = Query('all', max_length=30), session=Depends(require_permission('travel.bookings.read'))):
    response.headers['Cache-Control'] = 'private, no-store'
    if summary:
        from app.services.travel_booking_list import read_page
        return await read_page(session.tenant_db_name, limit, offset, q, status)
    rows = await service.database(session.tenant_db_name)['travel_bookings'].find({}).sort('updatedAt', -1).to_list(length=1000)
    return {'items': [service.public(row) for row in rows], 'limit': 1000}


@router.get('/bookings/{identity}')
async def read_booking(identity: str, response: Response, session=Depends(require_permission('travel.bookings.read'))):
    response.headers['Cache-Control'] = 'private, no-store'
    return service.public(await service.find(service.database(session.tenant_db_name), 'travel_bookings', identity))


@router.post('/bookings', status_code=201)
async def create_booking(payload: service.Booking, session=Depends(require_permission('travel.bookings.manage'))):
    if payload.lead_id and 'travel.leads.manage' not in session.permissions: raise HTTPException(403, 'Lead management permission is required for conversion.')
    return await service.save_booking(session.tenant_db_name, payload, session.user_id)


@router.post('/bookings/{identity}/hotel-allocation-quote')
async def quote_hotel_allocation(identity: str, payload: travel_hotel_allocations.AllocationQuote,
                                response: Response,
                                session=Depends(require_permission('travel.bookings.manage')),
                                db=Depends(get_db_session)):
    response.headers['Cache-Control'] = 'private, no-store'
    return await travel_hotel_allocations.quote(identity, payload, session, db)


@router.get('/bookings/{identity}/hotel-allocation-options')
async def hotel_allocation_options(identity: str, response: Response,
                                  session=Depends(require_permission('travel.bookings.manage')),
                                  db=Depends(get_db_session)):
    response.headers['Cache-Control'] = 'private, no-store'
    return await travel_hotel_allocations.options(identity, session, db)


@router.get('/bookings/{identity}/hotel-allocation-plans')
async def hotel_allocation_plans(identity: str, response: Response,
                                session=Depends(require_permission('travel.bookings.manage')),
                                db=Depends(get_db_session)):
    response.headers['Cache-Control'] = 'private, no-store'
    return await travel_hotel_allocations.list_plans(identity, session, db)


@router.post('/bookings/{identity}/hotel-allocation-plans')
async def save_hotel_allocation_plan(identity: str, payload: travel_hotel_allocations.SaveAllocation,
                                    response: Response,
                                    session=Depends(require_permission('travel.bookings.manage')),
                                    db=Depends(get_db_session)):
    response.headers['Cache-Control'] = 'private, no-store'
    return await travel_hotel_allocations.save_plan(identity, payload, session, db)


@router.post('/bookings/{identity}/hotel-allocation-plans/{plan_id}/prepare-guests')
async def prepare_allocation_guests(identity: str, plan_id: str, payload: travel_hotel_allocations.PlanRevision,
                                    response: Response,
                                    session=Depends(require_permission('travel.bookings.manage')),
                                    db=Depends(get_db_session)):
    response.headers['Cache-Control'] = 'private, no-store'
    return await travel_hotel_allocations.link_guests(identity, plan_id, payload, session, db)


@router.post('/bookings/{identity}/hotel-allocation-plans/{plan_id}/reservation-quote')
async def allocation_reservation_quote(identity: str, plan_id: str, payload: travel_hotel_allocations.PlanRevision,
                                       response: Response,
                                       session=Depends(require_permission('travel.bookings.manage')),
                                       db=Depends(get_db_session)):
    response.headers['Cache-Control'] = 'private, no-store'
    return await travel_hotel_fulfilment.create_quote(identity, plan_id, payload, session, db)


@router.post('/bookings/{identity}/hotel-allocation-plans/{plan_id}/reserve')
async def reserve_allocation(identity: str, plan_id: str, payload: travel_hotel_fulfilment.Reserve,
                             response: Response,
                             session=Depends(require_permission('travel.bookings.manage')),
                             db=Depends(get_db_session)):
    response.headers['Cache-Control'] = 'private, no-store'
    return await travel_hotel_fulfilment.reserve(identity, plan_id, payload, session, db)


@router.put('/bookings/{identity}')
async def update_booking(identity: str, payload: service.Booking, session=Depends(require_permission('travel.bookings.manage'))):
    return await service.save_booking(session.tenant_db_name, payload, session.user_id, identity)


@router.get('/invoice-settings')
async def read_settings(session=Depends(require_permission('travel.finance.read'))):
    return await invoices.settings(session.tenant_db_name)


@router.get('/bookings/{identity}/customer-quote-preview')
async def customer_quote_preview(identity: str, response: Response,
                                 session=Depends(require_permission('travel.bookings.manage'))):
    if 'travel.finance.read' not in session.permissions:
        raise HTTPException(403, 'Travel finance permission is required to review customer pricing.')
    response.headers['Cache-Control'] = 'private, no-store'
    return await travel_customer_quotes.preview(session.tenant_db_name, identity)


@router.post('/bookings/{identity}/customer-quotes')
async def publish_customer_quote(identity: str, payload: travel_customer_quotes.PublishOffer, response: Response,
                                 session=Depends(require_permission('travel.bookings.manage'))):
    if 'travel.finance.manage' not in session.permissions:
        raise HTTPException(403, 'Travel finance management is required to publish customer pricing.')
    response.headers['Cache-Control'] = 'private, no-store'
    return await travel_customer_quotes.publish(session.tenant_db_name, identity, payload, session.user_id, session.tenant_id)


@router.get('/bookings/{identity}/customer-quotes/current')
async def current_customer_quote(identity: str, response: Response,
                                 session=Depends(require_permission('travel.bookings.read'))):
    response.headers['Cache-Control'] = 'private, no-store'
    db = service.database(session.tenant_db_name)
    booking = await service.find(db, 'travel_bookings', identity)
    return await travel_customer_quotes.current_offer(db, booking)


@router.put('/invoice-settings')
async def save_settings(payload: invoices.Settings, session=Depends(require_permission('travel.finance.manage'))):
    return await invoices.save_settings(session.tenant_db_name, payload, session.user_id)


def invoice_result(doc):
    return {k:v for k,v in doc.items() if k not in {'_id', 'templateHtml'}} if doc else None


@router.get('/invoices')
async def list_invoices(response: Response, session=Depends(require_permission('travel.finance.read'))):
    response.headers['Cache-Control'] = 'private, no-store'
    rows = await service.database(session.tenant_db_name)['travel_invoices'].find({}).sort('updatedAt', -1).to_list(length=1000)
    return {'items': [{'id': row['bookingId'], 'bookingId': row['bookingId'], 'number': row.get('number'), 'status': row['status'], 'customer': row['data']['invoice']['client']['name'], 'total': row['data']['invoice']['totals']['total_payable'], 'currency': row['data']['currency']['code']} for row in rows], 'limit': 1000}


@router.get('/invoices/{identity}')
async def read_invoice(identity: str, response: Response, session=Depends(require_permission('travel.finance.read'))):
    response.headers['Cache-Control'] = 'private, no-store'
    return invoice_result(await invoices.read(session.tenant_db_name, identity))


class DraftOptions(BaseModel):
    gstEnabled: bool | None = None

@router.post('/invoices/{identity}')
async def draft_invoice(identity: str, payload: DraftOptions | None = None, refresh: bool=False, session=Depends(require_permission('travel.finance.manage'))):
    return invoice_result(await invoices.draft(session.tenant_db_name, identity, session.user_id, refresh, payload.gstEnabled if payload else None, payload is not None and "gstEnabled" in payload.model_fields_set))


class Finalize(BaseModel):
    sourceHash: str
    confirmNetCharges: bool


@router.post('/invoices/{identity}/finalize')
async def finalize_invoice(identity: str, payload: Finalize, session=Depends(require_permission('travel.finance.manage'))):
    if not payload.confirmNetCharges: raise HTTPException(422, 'Review and confirm the booking charges and configured tax.')
    return invoice_result(await invoices.finalize(session.tenant_db_name, identity, payload.sourceHash, session.user_id))


@router.get('/invoices/{identity}/pdf')
async def invoice_pdf(identity: str, session=Depends(require_permission('travel.finance.read'))):
    doc = await invoices.read(session.tenant_db_name, identity)
    if not doc or doc['status'] != 'issued': raise HTTPException(409, 'Finalize the reviewed invoice before downloading.')
    content = await run_in_threadpool(render_pdf, doc['html'])
    filename = doc['number'].replace('/', '-') + '.pdf'
    return Response(content, media_type='application/pdf', headers={'Content-Disposition': f'attachment; filename="{filename}"', 'Cache-Control': 'private, no-store'})
