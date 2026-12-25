from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool
from app.core.security import get_current_session
from app.services.kalp_hotel import invoices as service
from app.services.document_pdf import render_pdf
from app.services.kalp_hotel.invoice_pdf import runtime_html
from app.core.config import get_settings
from app.db.mongo import get_runtime_motor_database as get_unscoped_motor_database

router = APIRouter(prefix='/booking-invoices', tags=['Hotel invoices'])

def authority(session, write=False):
    required = {'hotel.reservations.read', 'hotel.finance.manage' if write else 'hotel.finance.read'}
    if not required.issubset(set(session.permissions or [])): raise HTTPException(403, 'Hotel reservation and finance access are required.')

def result(doc, include_html=True):
    if not doc:
        return None
    excluded = {'_id', 'templateHtml'}
    if not include_html:
        excluded.add('html')
    return {key: value for key, value in doc.items() if key not in excluded}

@router.get('')
async def list_invoices(response: Response, session=Depends(get_current_session)):
    authority(session)
    response.headers['Cache-Control'] = 'private, no-store'
    # Intentionally unscoped: lists every invoice in the tenant database, including legacy ones without _property_id.
    rows = await get_unscoped_motor_database(get_settings(), database_name=session.tenant_db_name)['hotel_invoices'].find({}).sort('updatedAt', -1).to_list(length=None)
    items = []
    for row in rows:
        data = row.get('data') or {}
        invoice_data = data.get('invoice') or {}
        booking_id = row.get('bookingId') or (row.get('bookingIds') or [None])[0] or str(row.get('_id', ''))
        items.append({
            **result(row, include_html=False),
            'id': row.get('id') or str(row.get('_id', '')),
            'isTest': bool(row.get('isTest')),
            'seedBatchId': row.get('seedBatchId'),
            'bookingId': booking_id,
            'sourceType': row.get('sourceType') or 'booking',
            'reference': row.get('reference') or row.get('bookingRef') or invoice_data.get('po_reference') or booking_id,
            'number': row.get('number'),
            'status': row.get('status', 'draft'),
            'issuedAt': row.get('issuedAt'),
            'guest': (invoice_data.get('client') or {}).get('name', ''),
            'total': (invoice_data.get('totals') or {}).get('total_payable'),
            'currency': row.get('currency') or (data.get('currency') or {}).get('code'),
            'paymentStatus': row.get('paymentStatus', 'unreconciled'),
        })
    return {'items': items, 'limit': None}

@router.get('/{booking_id}')
async def read(booking_id: str, response: Response, session=Depends(get_current_session)):
    authority(session)
    response.headers['Cache-Control'] = 'private, no-store'
    return result(await service.read(session.tenant_db_name, booking_id))

class DraftOptions(BaseModel):
    gstEnabled: bool | None = None

@router.post('/{booking_id}')
async def draft(booking_id: str, payload: DraftOptions | None = None, refresh: bool=False, session=Depends(get_current_session)):
    authority(session, True)
    return result(await service.draft(session.tenant_db_name, booking_id, session.user_id, refresh, payload.gstEnabled if payload else None, payload is not None and "gstEnabled" in payload.model_fields_set))

class Finalize(BaseModel):
    sourceHash: str
    confirmNetCharges: bool

@router.post('/{booking_id}/finalize')
async def finalize(booking_id: str, payload: Finalize, session=Depends(get_current_session)):
    authority(session, True)
    if not payload.confirmNetCharges: raise HTTPException(422, 'Review and confirm the source charges and configured tax before issuing.')
    return result(await service.finalize(session.tenant_db_name, booking_id, payload.sourceHash, session.user_id))

@router.get('/{booking_id}/pdf')
async def pdf(booking_id: str, session=Depends(get_current_session)):
    authority(session)
    doc = await service.read(session.tenant_db_name, booking_id)
    if not doc or doc['status'] != 'issued': raise HTTPException(409, 'Finalize the reviewed invoice before downloading.')
    content = await run_in_threadpool(render_pdf, await runtime_html(session.tenant_db_name, doc))
    return Response(content, media_type='application/pdf', headers={'Content-Disposition': f'attachment; filename="{doc["number"]}.pdf"', 'Cache-Control': 'private, no-store'})
