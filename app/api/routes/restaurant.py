"""Versioned shared Restaurant contract for Mobile and Canvas."""
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from typing import Literal
from starlette.concurrency import run_in_threadpool
from app.api.routes.mobile_workspace import context
from app.db.session import get_db_session
from app.schemas.restaurant import Area, ServiceProfile, Table, TableStatus, MenuItem, RestaurantOrder, MenuImport
from app.schemas.kalp_hotel.mobile_operations import OrderStatus, Receipt
from app.services import restaurant as service
from app.services.kalp_hotel import mobile_operations as records

router = APIRouter(prefix='/restaurant/v1', tags=['Restaurant'])


async def access(response: Response, scope=Depends(context), control=Depends(get_db_session)):
    response.headers['Cache-Control'] = 'private, no-store'
    return (*scope, await service.capabilities(control, scope[0], scope[1]))


@router.get('/capabilities')
async def capabilities(scope=Depends(access)):
    result = dict(scope[3])
    if result['enabled']:
        from app.services.billing_defaults import business_brand
        brand = await business_brand(scope[2])
        result['business'] = {key: brand[key] for key in ('name', 'currency', 'timezone')}
    return result


@router.get('/categories')
async def categories(scope=Depends(access)):
    service.require(scope[3], 'menu')
    rows = await scope[2]['hotel_service_catalog'].aggregate([
        {'$match': {'kind': 'kitchen', **records.OPERATIONAL}},
        {'$group': {'_id': '$category', 'count': {'$sum': 1}}},
        {'$sort': {'_id': 1}}, {'$limit': 101}]).to_list(length=101)
    return {'items': [{'id': row['_id'] or '', 'name': row['_id'] or 'Uncategorized', 'count': row['count']} for row in rows[:100]], 'hasMore': len(rows)>100}


@router.get('/rooms')
async def room_bookings(search: str = Query('', max_length=120), offset: int = Query(0, ge=0, le=10000), scope=Depends(access)):
    service.require(scope[3], 'orders', 'roomOrders')
    query = records.search_query(search, ('guest_name', 'guestName', 'booking_ref', 'bookingRef', 'room_number', 'roomNumber'))
    query.update({'status': {'$in': ['confirmed', 'checked_in', 'checked-in']}, **records.OPERATIONAL})
    result = await records.page(scope[2]['bookings'], query, offset, 20)
    result['items'] = [{'id': str(row.get('id')), 'guest': row.get('guest_name') or row.get('guestName') or '', 'room': str(row.get('room_number') or row.get('roomNumber') or ''), 'reference': row.get('booking_ref') or row.get('bookingRef') or ''} for row in result['items']]
    return result


@router.get('/service-profile')
async def service_profile(scope=Depends(access)):
    service.require(scope[3], 'orders')
    return await service.service_profile(scope[2])


@router.put('/service-profile')
async def save_service_profile(payload: ServiceProfile, scope=Depends(access)):
    service.require(scope[3], 'orders', 'manageSetup')
    return await service.save_service_profile(scope[0].tenant_db_name, payload.model_dump(), scope[0].user_id)


@router.get('/areas')
async def areas(offset: int = Query(0, ge=0, le=10000), limit: int = Query(50, ge=1, le=100), scope=Depends(access)):
    service.require(scope[3], 'tables')
    result = await records.page(scope[2]['restaurant_areas'], {}, offset, limit)
    counts = await scope[2]['restaurant_tables'].aggregate([{'$match': {'areaId': {'$in': [row['id'] for row in result['items']]}, 'active': True}}, {'$group': {'_id': '$areaId', 'count': {'$sum': 1}}}]).to_list(length=100)
    by_area = {row['_id']: row['count'] for row in counts}
    for row in result['items']: row['tableCount'] = by_area.get(row['id'], 0)
    return result


@router.put('/areas/{identity}')
async def save_area(identity: str, payload: Area, scope=Depends(access)):
    service.require(scope[3], 'tables', 'manageSetup')
    return await service.save_area(scope[0].tenant_db_name, identity, payload.model_dump(exclude_none=True), scope[0].user_id)


@router.get('/tables')
async def tables(areaId: str = Query('', max_length=100), search: str = Query('', max_length=120),
                 offset: int = Query(0, ge=0, le=10000), limit: int = Query(20, ge=1, le=100), scope=Depends(access)):
    service.require(scope[3], 'tables')
    query = records.search_query(search, ('name',))
    if areaId: query['areaId'] = areaId
    result = await records.page(scope[2]['restaurant_tables'], query, offset, limit)
    await service.decorated(scope[2], result['items'])
    table_ids = [item['id'] for item in result['items']]
    counts = await scope[2]['hotel_service_orders'].aggregate([
        {'$match': {'tableId': {'$in': table_ids}, 'status': {'$in': ['open', 'in_progress']}}},
        {'$group': {'_id': '$tableId', 'count': {'$sum': 1}}},
    ]).to_list(length=limit) if table_ids else []
    by_table = {str(row['_id']): row['count'] for row in counts}
    for item in result['items']:
        active = by_table.get(item['id'], 0)
        item['openOrders'] = active
        item['effectiveStatus'] = 'occupied' if active else item.get('status', 'available')
    return result


@router.put('/tables/{identity}')
async def save_table(identity: str, payload: Table, scope=Depends(access)):
    service.require(scope[3], 'tables', 'manageSetup')
    return await service.save_table(scope[0].tenant_db_name, identity, payload.model_dump(), scope[0].user_id)


@router.put('/tables/{identity}/status')
async def table_status(identity: str, payload: TableStatus, scope=Depends(access)):
    service.require(scope[3], 'tables', 'manageTables')
    return await service.save_status(scope[0].tenant_db_name, identity, payload.model_dump(), scope[0].user_id)


@router.get('/menu')
async def menu(search: str = Query('', max_length=120), category: str = Query('', max_length=60), active: bool | None = None,
               offset: int = Query(0, ge=0, le=100000), limit: int = Query(20, ge=1, le=100), scope=Depends(access)):
    service.require(scope[3], 'menu')
    query = records.search_query(search, ('name', 'description', 'category'))
    query.update({'kind': 'kitchen', **records.OPERATIONAL})
    if category: query['category'] = category
    if active is not None: query['active'] = active
    collection = scope[2]['hotel_service_catalog']
    total = await collection.count_documents(query)
    rows = await collection.find(query).sort([('category', 1), ('name', 1), ('_id', 1)]).skip(offset).limit(limit).to_list(length=limit)
    result = {'items': [records.public(row) for row in rows], 'total': total, 'offset': offset, 'limit': limit, 'nextOffset': offset+len(rows) if offset+len(rows)<total else None}
    await service.decorated(scope[2], result['items'])
    return result


@router.put('/menu/{identity}')
async def save_menu(identity: str, payload: MenuItem, scope=Depends(access)):
    service.require(scope[3], 'menu', 'manageSetup')
    if payload.kind != 'kitchen': raise HTTPException(422, 'Restaurant menu requires a food or drink item.')
    return await service.save_record(scope[0].tenant_db_name, 'hotel_service_catalog', identity, payload.model_dump(), scope[0].user_id, service.validate_menu)


@router.post('/menu/import')
async def import_menu(payload: MenuImport, scope=Depends(access)):
    service.require(scope[3], 'menu', 'manageSetup')
    return await service.import_menu(scope[0].tenant_db_name, payload.model_dump(), scope[0].user_id)


@router.get('/orders')
async def orders(search: str = Query('', max_length=120), status: str = Query('', pattern=r'^(|active|open|in_progress|done|cancelled)$'),
                 source: str = Query('', pattern=r'^(|direct|swiggy|zomato|other)$'), tableId: str = Query('', max_length=100),
                 offset: int = Query(0, ge=0, le=100000), limit: int = Query(10, ge=1, le=50), scope=Depends(access)):
    service.require(scope[3], 'orders')
    query = records.search_query(search, ('guest', 'room', 'tableName', 'reference', 'lines.name', 'externalReference'))
    query.update({'lines.kind': 'kitchen', **records.OPERATIONAL})
    if status: query['status'] = {'$in': ['open', 'in_progress']} if status == 'active' else status
    if source: query['source'] = {'$in': ['direct', None]} if source == 'direct' else source
    if tableId: query['tableId'] = tableId
    return await records.page(scope[2]['hotel_service_orders'], query, offset, limit, sort='createdAt')


@router.post('/orders/quote')
async def quote(payload: RestaurantOrder, scope=Depends(access)):
    service.require(scope[3], 'orders', 'manageOrders'); service.require(scope[3], 'menu')
    return await service.quote(scope[0].tenant_db_name, payload.model_dump(), scope[3])


@router.post('/orders', status_code=201)
async def create_order(payload: RestaurantOrder, scope=Depends(access)):
    service.require(scope[3], 'orders', 'manageOrders'); service.require(scope[3], 'menu')
    return await service.create_order(scope[0].tenant_db_name, payload.model_dump(), scope[0].user_id, scope[3])


@router.get('/orders/{identity}')
async def order(identity: str, scope=Depends(access)):
    service.require(scope[3], 'orders')
    row = await scope[2]['hotel_service_orders'].find_one({'_id': identity, 'lines.kind': 'kitchen', **records.OPERATIONAL})
    if not row: raise HTTPException(404, 'Restaurant order not found in this business.')
    return records.public(row)


@router.put('/orders/{identity}/status')
async def order_status(identity: str, payload: OrderStatus, scope=Depends(access)):
    service.require(scope[3], 'orders', 'manageOrders')
    await order(identity, scope)
    return await records.order_status(scope[0].tenant_db_name, identity, payload.model_dump(), scope[0].user_id)


@router.get('/orders/{identity}/billing')
async def billing(identity: str, scope=Depends(access)):
    service.require(scope[3], 'orders', 'readBilling')
    await order(identity, scope)
    from app.services.kalp_hotel import source_advances
    return await source_advances.read(scope[0].tenant_db_name, 'kitchen', identity)


@router.post('/orders/{identity}/receipts')
async def receipt(identity: str, payload: Receipt, scope=Depends(access)):
    service.require(scope[3], 'orders', 'manageBilling')
    await order(identity, scope)
    # External source labels are not evidence of collected funds.
    from app.services.kalp_hotel import source_advances
    return await source_advances.record(scope[0].tenant_db_name, 'kitchen', identity, payload.model_dump(), scope[0].user_id)


@router.post('/orders/{identity}/invoice')
async def issue(identity: str, payload: dict, scope=Depends(access)):
    service.require(scope[3], 'orders', 'manageBilling')
    await order(identity, scope)
    from app.services.kalp_hotel import source_advances
    return await source_advances.issue(scope[0].tenant_db_name, 'kitchen', identity, payload.get('sourceHash'), scope[0].user_id)


@router.get('/orders/{identity}/print')
async def print_order(identity: str, kind: Literal['order', 'invoice'] = 'order', width: int = Query(80, ge=58, le=80), scope=Depends(access)):
    service.require(scope[3], 'orders', 'readBilling' if kind == 'invoice' else 'read')
    from app.services.restaurant_print import projection, thermal_html
    doc = await projection(scope[0].tenant_db_name, identity, kind)
    return {'html': thermal_html(doc, width), 'filename': 'restaurant-'+kind+'.pdf', 'widthMm': width, 'kind': kind}


@router.get('/orders/{identity}/pdf')
async def print_pdf(identity: str, kind: Literal['order', 'invoice'] = 'order', width: int = Query(80, ge=58, le=80), scope=Depends(access)):
    from app.services.document_pdf import render_pdf
    doc = await print_order(identity, kind, width, scope)
    content = await run_in_threadpool(render_pdf, doc['html'])
    return Response(content, media_type='application/pdf', headers={'Content-Disposition': 'inline; filename="'+doc['filename']+'"', 'Cache-Control': 'private, no-store'})
