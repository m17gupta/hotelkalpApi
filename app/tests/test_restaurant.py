import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from app.services import restaurant as service
from app.services.restaurant_print import thermal_html
from app.schemas.restaurant import RestaurantOrder


@asynccontextmanager
async def unlocked(*args):
    yield


def fixture():
    db = pytest.importorskip('mongomock_motor').AsyncMongoMockClient()['restaurant_fixture']
    actor = SimpleNamespace(user_id='actor', role='business_admin', tenant_id='business', tenant_db_name='restaurant_fixture', permissions=['restaurant.read','restaurant.orders.manage','restaurant.setup.manage'])
    tenant = SimpleNamespace(id='business', mongo_db_name='restaurant_fixture', vertical_packs='commerce')
    allocation = SimpleNamespace(modules_json={'restaurant.workspace':True}, features_json={'restaurant.menu':True,'restaurant.orders':True,'restaurant.tables':True}, revision=2)
    control = SimpleNamespace(get=lambda *_: allocation)
    return db, actor, tenant, allocation, control


def test_shared_capability_and_module_off_are_authoritative():
    db, actor, tenant, allocation, control = fixture()
    async def run():
        cap = await service.capabilities(control,actor,tenant)
        assert cap['enabled'] and cap['permissions']['manageSetup'] and not cap['permissions']['roomOrders']
        actor.role='hotel_staff'
        assert not (await service.capabilities(control,actor,tenant))['permissions']['manageSetup']
        actor.role='customer'
        assert not (await service.capabilities(control,actor,tenant))['enabled']
        actor.role='business_admin'; allocation.modules_json['restaurant.workspace']=False
        with pytest.raises(HTTPException) as exc: service.require(await service.capabilities(control,actor,tenant),'menu')
        assert exc.value.status_code==403
    asyncio.run(run())


def test_dining_stay_link_contract_keeps_fulfilment_and_rejects_other_targets():
    from pydantic import ValidationError
    common = dict(requestKey='stay-linked-order', bookingId='stay-one', lines=[{'itemId': 'tea', 'quantity': 1}])
    assert RestaurantOrder(target='table', tableId='table-one', **common).bookingId == 'stay-one'
    assert RestaurantOrder(target='dine_in', **common).tableId is None
    assert RestaurantOrder(target='table', tableId='table-one', **{**common, 'bookingId': ''}).bookingId == ''
    for target in ('takeaway', 'delivery'):
        with pytest.raises(ValidationError): RestaurantOrder(target=target, **common)
    with pytest.raises(ValidationError): RestaurantOrder(target='table', **common)
    with pytest.raises(ValidationError): RestaurantOrder(target='room', **{**common, 'bookingId': None})


def test_linked_table_order_keeps_separate_billing_and_reconciles_replay():
    db, actor, tenant, _, control = fixture()
    tenant.vertical_packs = 'hotel'
    actor.permissions.append('hotel.reservations.read')
    stay = SimpleNamespace(id='stay-one', guest_name='Stay guest', room_number='101', currency='INR', status='checked_in', is_test=False, group_id=None)
    async def run():
        cap = await service.capabilities(control, actor, tenant)
        assert cap['orderLinks'] == {'activeHotelStay': True, 'separateInvoices': True}
        await db.restaurant_areas.insert_one({'_id': 'area', 'name': 'Dining', 'active': True})
        await db.restaurant_tables.insert_one({'_id': 'table-one', 'name': 'D01', 'areaId': 'area', 'active': True, 'status': 'available'})
        await db.hotel_service_catalog.insert_one({'_id': 'tea', 'name': 'Tea', 'kind': 'kitchen', 'unit': 'cup', 'rateMinor': 4000, 'currency': 'INR', 'active': True})
        issued = {'_id': 'stay-one', 'status': 'issued', 'number': 'HOTEL-1', 'immutable': 'room invoice'}
        await db.hotel_invoices.insert_one(dict(issued))
        payload = RestaurantOrder(requestKey='linked-table-order', target='table', tableId='table-one', bookingId='stay-one', guest='Restaurant recipient', lines=[{'itemId': 'tea', 'quantity': 2}]).model_dump()
        with patch.object(service.records, 'database', return_value=db), patch.object(service.records, 'booking', new=AsyncMock(return_value=stay)) as lookup, patch.object(service, 'inventory_lock', unlocked), patch('app.services.kalp_hotel.order_numbering.next_reference', new=AsyncMock(return_value='REST-2')):
            quoted = await service.quote('fixture', payload, cap)
            lookup.assert_awaited_with('fixture', 'stay-one')
            assert (quoted['target'], quoted['tableId'], quoted['tableName'], quoted['areaName']) == ('table', 'table-one', 'D01', 'Dining')
            assert (quoted['bookingId'], quoted['guest'], quoted['room']) == ('stay-one', 'Stay guest', '101')
            assert quoted['customer']['name'] == 'Restaurant recipient'
            assert quoted['subtotalMinor'] == 8000
            row = await service.create_order('fixture', {**payload, 'quoteHash': quoted['quoteHash']}, 'actor', cap)
            # A completed stay may reconcile an earlier save, not acquire new orders.
            stay.status = 'checked_out'
            replay = await service.create_order('fixture', {**payload, 'quoteHash': quoted['quoteHash']}, 'actor', cap)
            assert replay['id'] == row['id']
            assert await db.hotel_service_orders.count_documents({}) == 1
            assert await db.hotel_invoices.find_one({'_id': 'stay-one'}) == issued
            assert await db.hotel_source_advances.count_documents({}) == 0
            with pytest.raises(HTTPException) as exc:
                await service.create_order('fixture', {**payload, 'requestKey': 'new-closed-order', 'quoteHash': quoted['quoteHash']}, 'actor', cap)
            assert exc.value.status_code == 409
            cap['permissions']['roomOrders'] = False
            with pytest.raises(HTTPException) as exc:
                await service.create_order('fixture', {**payload, 'quoteHash': quoted['quoteHash']}, 'actor', cap)
            assert exc.value.status_code == 403
    asyncio.run(run())


def test_dining_stay_link_denies_unauthorized_foreign_closed_and_currency_mismatch():
    db, actor, tenant, _, control = fixture()
    tenant.vertical_packs = 'hotel'
    actor.permissions.append('hotel.reservations.read')
    stay = SimpleNamespace(id='stay-one', guest_name='Stay guest', room_number='101', currency='INR', status='confirmed', is_test=False)
    payload = RestaurantOrder(requestKey='dining-stay-order', target='dine_in', bookingId='stay-one', lines=[{'itemId': 'tea', 'quantity': 1}]).model_dump()
    async def run():
        cap = await service.capabilities(control, actor, tenant)
        await db.hotel_service_catalog.insert_one({'_id': 'tea', 'name': 'Tea', 'kind': 'kitchen', 'unit': 'cup', 'rateMinor': 4000, 'currency': 'INR', 'active': True})
        with patch.object(service.records, 'database', return_value=db), patch.object(service.records, 'booking', new=AsyncMock(return_value=stay)) as lookup:
            cap['permissions']['roomOrders'] = False
            with pytest.raises(HTTPException) as exc: await service.quote('fixture', payload, cap)
            assert exc.value.status_code == 403 and lookup.await_count == 0
            cap['permissions']['roomOrders'] = True
            for status in ('cancelled', 'checked_out', 'checked-out', 'pending'):
                stay.status = status
                with pytest.raises(HTTPException) as exc: await service.quote('fixture', payload, cap)
                assert exc.value.status_code == 409
            stay.status = 'confirmed'; stay.currency = 'USD'
            with pytest.raises(HTTPException) as exc: await service.quote('fixture', payload, cap)
            assert exc.value.status_code == 422
            stay.currency = 'INR'; stay.is_test = True
            with pytest.raises(HTTPException) as exc: await service.quote('fixture', payload, cap)
            assert exc.value.status_code == 422
            stay.is_test = False
            await db.hotel_service_catalog.update_one({'_id': 'tea'}, {'$set': {'isTest': True}})
            with pytest.raises(HTTPException) as exc: await service.quote('fixture', payload, cap)
            assert exc.value.status_code == 409
            lookup.side_effect = HTTPException(404, 'Booking not found in this business.')
            with pytest.raises(HTTPException) as exc: await service.quote('fixture', {**payload, 'bookingId': 'foreign-stay'}, cap)
            assert exc.value.status_code == 404
            lookup.assert_awaited_with('fixture', 'foreign-stay')
    asyncio.run(run())


def test_linked_dining_quote_binds_table_stay_customer_and_prices():
    db, actor, tenant, _, control = fixture()
    tenant.vertical_packs = 'hotel'; actor.permissions.append('hotel.reservations.read')
    stay = SimpleNamespace(id='stay-one', guest_name='Stay guest', room_number='101', currency='INR', status='confirmed', is_test=False)
    payload = RestaurantOrder(requestKey='linked-quote-one', target='table', tableId='table-one', bookingId='stay-one', lines=[{'itemId': 'tea', 'quantity': 1}]).model_dump()
    async def run():
        cap = await service.capabilities(control, actor, tenant)
        await db.restaurant_areas.insert_one({'_id': 'area', 'name': 'Dining', 'active': True})
        await db.restaurant_tables.insert_many([{'_id': key, 'name': key, 'areaId': 'area', 'active': True} for key in ('table-one', 'table-two')])
        await db.hotel_service_catalog.insert_one({'_id': 'tea', 'name': 'Tea', 'kind': 'kitchen', 'unit': 'cup', 'rateMinor': 4000, 'currency': 'INR', 'active': True})
        with patch.object(service.records, 'database', return_value=db), patch.object(service.records, 'booking', new=AsyncMock(return_value=stay)), patch.object(service, 'inventory_lock', unlocked):
            quoted = await service.quote('fixture', payload, cap)
            assert quoted['customer']['name'] == 'Stay guest'
            for changed in ({'tableId': 'table-two'}, {'guest': 'Different recipient'}):
                with pytest.raises(HTTPException) as exc:
                    await service.create_order('fixture', {**payload, **changed, 'quoteHash': quoted['quoteHash']}, 'actor', cap)
                assert exc.value.status_code == 409
            stay.id = 'another-stay'
            with pytest.raises(HTTPException) as exc:
                await service.create_order('fixture', {**payload, 'bookingId': 'another-stay', 'quoteHash': quoted['quoteHash']}, 'actor', cap)
            assert exc.value.status_code == 409
            assert await db.hotel_service_orders.count_documents({}) == 0
    asyncio.run(run())


@pytest.mark.parametrize('customer', [{}, {'name': 'Explicit diner', 'email': 'diner@example.test'}])
def test_linked_dining_invoice_uses_own_recipient_and_table_without_company_inheritance(customer):
    from app.services.kalp_hotel import source_advances
    stay = SimpleNamespace(is_test=False, guest_name='Stay guest')
    row = {'status': 'done', 'bookingId': 'stay-one', 'target': 'table', 'tableId': 'table-one', 'tableName': 'D01', 'areaName': 'Dining', 'guest': 'Stay guest', 'room': '101', 'customer': customer,
           'lines': [{'kind': 'kitchen', 'name': 'Tea', 'unit': 'cup', 'quantity': 1, 'rateMinor': 4000}], 'currency': 'INR', 'reference': 'REST-3'}
    compiler = AsyncMock(return_value={})
    async def run():
        with patch.object(source_advances, 'source', new=AsyncMock(return_value=row)), patch.object(source_advances, 'booking', new=AsyncMock(return_value=stay)), patch.object(source_advances, 'bill_to', new=AsyncMock(side_effect=AssertionError('Company must not be inherited'))), patch('app.services.kalp_hotel.composite_invoices.compiled_snapshot', new=compiler):
            result = await source_advances.order_snapshot('fixture', 'order-one', 'kitchen')
            args = compiler.call_args.args
            assert args[1] == 'order-kitchen-order-one' and result['relatedBookingId'] == 'stay-one'
            assert args[3]['name'] == (customer.get('name') or 'Stay guest')
            assert 'billingRecipient' not in args[3]
            assert args[9]['dining']['table'] == 'Dining · D01'
            assert args[9]['bookingId'] == 'stay-one'
    asyncio.run(run())


def test_linked_restaurant_checkout_keeps_bill_identity_balances_and_receipts_separate():
    from app.services.kalp_hotel import payment_policy
    db, *_ = fixture()
    room = {'invoiceId': 'stay-one', 'currency': 'INR', 'chargeMinor': 500000, 'receivedMinor': 500000, 'balanceMinor': 0, 'status': 'paid', 'invoiceReady': True, 'invoiceIssued': True}
    food = {'invoiceId': 'order-kitchen-food-one', 'currency': 'INR', 'chargeMinor': 8000, 'receivedMinor': 2000, 'balanceMinor': 6000, 'status': 'partially_paid', 'invoiceReady': True, 'invoiceIssued': False}
    async def run():
        await db.hotel_service_orders.insert_many([
            {'_id': 'food-one', 'bookingId': 'stay-one', 'target': 'table', 'tableId': 'D01', 'reference': 'REST-4', 'status': 'done', 'lines': [{'kind': 'kitchen'}]},
            {'_id': 'other-guest', 'bookingId': 'stay-other', 'status': 'done', 'lines': [{'kind': 'kitchen'}]},
            {'_id': 'cancelled', 'bookingId': 'stay-one', 'status': 'cancelled', 'lines': [{'kind': 'kitchen'}]},
        ])
        with patch.object(payment_policy, 'database', return_value=db), patch.object(payment_policy, 'booking', new=AsyncMock(return_value=SimpleNamespace(group_id=None))), patch.object(payment_policy.booking_advances, 'read', new=AsyncMock(return_value=room)), patch.object(payment_policy.source_advances, 'read', new=AsyncMock(return_value=food)) as food_read:
            state = await payment_policy.read('fixture', 'stay-one')
            assert [c['invoiceId'] for c in state['charges']] == ['stay-one', 'order-kitchen-food-one']
            assert (state['chargeMinor'], state['receivedMinor'], state['balanceMinor']) == (508000, 502000, 6000)
            assert state['canCheckout'] is False
            food_read.assert_awaited_once_with('fixture', 'kitchen', 'food-one')
    asyncio.run(run())


def test_room_service_retains_existing_explicit_stay_company_recipient():
    from app.services.kalp_hotel import source_advances
    stay = SimpleNamespace(is_test=False, guest_name='Stay guest', guest_email='guest@example.test', guest_phone='0000000000')
    row = {'status': 'done', 'bookingId': 'stay-one', 'target': 'room', 'guest': 'Stay guest', 'room': '101',
           'lines': [{'kind': 'kitchen', 'name': 'Tea', 'unit': 'cup', 'quantity': 1, 'rateMinor': 4000}], 'currency': 'INR', 'reference': 'REST-5'}
    compiler = AsyncMock(return_value={})
    recipient = {'kind': 'company', 'companySnapshot': {'name': 'Explicit stay company', 'country': 'IN'}}
    async def run():
        with patch.object(source_advances, 'source', new=AsyncMock(return_value=row)), patch.object(source_advances, 'booking', new=AsyncMock(return_value=stay)), patch.object(source_advances, 'bill_to', new=AsyncMock(return_value=recipient)), patch('app.services.kalp_hotel.composite_invoices.compiled_snapshot', new=compiler):
            await source_advances.order_snapshot('fixture', 'room-order', 'kitchen')
            assert compiler.call_args.args[3]['name'] == 'Explicit stay company'
            assert compiler.call_args.args[9]['dining']['table'] == 'Room 101'
    asyncio.run(run())


def test_dining_stay_link_http_quote_create_and_permission_contract():
    from app.api.routes.restaurant import router, access
    db, actor, tenant, _, control = fixture()
    tenant.vertical_packs = 'hotel'; actor.permissions.append('hotel.reservations.read')
    stay = SimpleNamespace(id='stay-one', guest_name='Stay guest', room_number='101', currency='INR', status='checked_in', is_test=False)
    async def setup():
        await db.hotel_service_catalog.insert_one({'_id': 'tea', 'name': 'Tea', 'kind': 'kitchen', 'unit': 'cup', 'rateMinor': 4000, 'currency': 'INR', 'active': True})
    asyncio.run(setup())
    app = FastAPI(); app.include_router(router)
    async def scope(): return actor, tenant, db, await service.capabilities(control, actor, tenant)
    app.dependency_overrides[access] = scope
    payload = dict(requestKey='http-linked-dining', target='dine_in', bookingId='stay-one', lines=[{'itemId': 'tea', 'quantity': 1}])
    with patch.object(service.records, 'database', return_value=db), patch.object(service.records, 'booking', new=AsyncMock(return_value=stay)), patch.object(service, 'inventory_lock', unlocked), patch('app.services.kalp_hotel.order_numbering.next_reference', new=AsyncMock(return_value='REST-6')), TestClient(app) as client:
        quote = client.post('/restaurant/v1/orders/quote', json=payload)
        assert quote.status_code == 200, quote.text
        submitted = {**payload, 'quoteHash': quote.json()['quoteHash']}
        created = client.post('/restaurant/v1/orders', json=submitted)
        assert created.status_code == 201, created.text
        assert created.json()['target'] == 'dine_in' and created.json()['bookingId'] == 'stay-one'
        actor.permissions.remove('hotel.reservations.read')
        assert client.post('/restaurant/v1/orders', json=submitted).status_code == 403
        assert client.post('/restaurant/v1/orders/quote', json={**payload, 'target': 'delivery'}).status_code == 422


def test_shared_permissions_survive_business_projection_and_hotel_activation():
    from app.services.access_control import permission_available, permission_scope
    policy = {'verticals': {'commerce'}, 'capabilities': set(), 'modules': [], 'features': [], 'standardFeatures': {}, 'cms': {}}
    assert permission_scope('restaurant.read').level == 'tenant'
    assert permission_available('restaurant.read', policy)
    assert permission_available('restaurant.setup.manage', policy)
    db, actor, tenant, allocation, control = fixture()
    tenant.vertical_packs = 'hotel'
    actor.permissions = ['hotel.operations.read', 'hotel.operations.manage']
    async def run():
        cap = await service.capabilities(control, actor, tenant)
        assert cap['enabled'] and cap['permissions']['manageSetup']
        allocation.modules_json['restaurant.workspace'] = False
        assert not (await service.capabilities(control, actor, tenant))['enabled']
    asyncio.run(run())


def test_area_table_conflicts_foreign_area_and_active_orders():
    db,*_=fixture()
    async def run():
        with patch.object(service.records,'database',return_value=db),patch.object(service,'inventory_lock',unlocked):
            area=await service.save_area('fixture','area-rooftop',{'revision':0,'requestKey':'area-create','name':'Rooftop','active':True},'actor')
            same=await service.save_area('fixture','area-rooftop',{'revision':0,'requestKey':'area-create','name':'Rooftop','active':True},'actor')
            assert area==same and 'audit' not in area
            with pytest.raises(HTTPException):await service.save_area('fixture','area-duplicate',{'revision':0,'requestKey':'area-another','name':'rooftop','active':True},'actor')
            payload={'revision':0,'requestKey':'table-create','name':'2','areaId':'area-foreign','seats':4,'active':True}
            with pytest.raises(HTTPException):await service.save_table('fixture','table-two',payload,'actor')
            payload['areaId']='area-rooftop'
            table=await service.save_table('fixture','table-two',payload,'actor')
            assert table['status']=='available' and table['revision']==1
            await db.hotel_service_orders.insert_one({'_id':'order-active','tableId':'table-two','status':'open'})
            with pytest.raises(HTTPException):await service.save_status('fixture','table-two',{'revision':1,'requestKey':'status-change','status':'available'},'actor')
            with pytest.raises(HTTPException):await service.save_table('fixture','table-two',{**payload,'revision':1,'requestKey':'archive-table','active':False},'actor')
            with pytest.raises(HTTPException):await service.save_area('fixture','area-rooftop',{'revision':1,'requestKey':'archive-area','name':'Rooftop','active':False},'actor')
            with pytest.raises(HTTPException):await service.save_status('fixture','table-two',{'revision':0,'requestKey':'status-stale','status':'reserved'},'actor')
    asyncio.run(run())


def test_table_order_quote_replay_stale_price_and_source():
    db,actor,tenant,_,control=fixture()
    async def run():
        cap=await service.capabilities(control,actor,tenant)
        await db.restaurant_areas.insert_one({'_id':'area-main','name':'Main Hall','active':True})
        await db.restaurant_tables.insert_one({'_id':'table-two','name':'2','areaId':'area-main','status':'available','active':True})
        await db.hotel_service_catalog.insert_one({'_id':'tea-item','name':'Tea','kind':'kitchen','unit':'cup','currency':'INR','active':True,'rateMinor':4000})
        payload=RestaurantOrder(requestKey='restaurant-order-one',target='table',tableId='table-two',source='swiggy',externalReference='external-reference',lines=[{'itemId':'tea-item','quantity':2}]).model_dump()
        with patch.object(service.records,'database',return_value=db),patch.object(service,'inventory_lock',unlocked),patch('app.services.kalp_hotel.order_numbering.next_reference',new=AsyncMock(return_value='REST-1')):
            quote=await service.quote('fixture',payload,cap)
            assert quote['subtotalMinor']==8000 and quote['bookingId'] is None and quote['source']=='swiggy'
            payload['quoteHash']=quote['quoteHash']
            row=await service.create_order('fixture',payload,'actor',cap)
            assert (await service.create_order('fixture',payload,'actor',cap))['id']==row['id']
            assert await db.hotel_service_orders.count_documents({})==1
            await db.hotel_service_catalog.update_one({'_id':'tea-item'},{'$set':{'rateMinor':5000}})
            with pytest.raises(HTTPException):await service.create_order('fixture',{**payload,'requestKey':'restaurant-order-two'},'actor',cap)
            cap['features']['tables']=False
            with pytest.raises(HTTPException):await service.quote('fixture',payload,cap)
    asyncio.run(run())


def test_food_invoice_without_booking_uses_saved_order_and_recipient():
    from app.services.kalp_hotel import source_advances
    row={'status':'done','lines':[{'kind':'kitchen','name':'Tea','unit':'cup','quantity':2,'rateMinor':4000}], 'target':'delivery','guest':'Customer','customer':{'name':'Customer','address':'Delivery address'},'currency':'INR','reference':'REST-1','source':'zomato','externalReference':'partner-order'}
    compile=AsyncMock(return_value={})
    async def run():
        with patch.object(source_advances,'source',new=AsyncMock(return_value=row)),patch.object(source_advances,'booking',new=AsyncMock(side_effect=AssertionError('No fabricated booking'))),patch('app.services.kalp_hotel.composite_invoices.compiled_snapshot',new=compile):
            result=await source_advances.order_snapshot('fixture','order-one','kitchen')
            assert result['relatedBookingId'] is None
            assert compile.call_args.args[3]['name']=='Customer'
            assert compile.call_args.args[9]['source']=='zomato'
            assert compile.call_args.kwargs['billing_kind']=='food'
    asyncio.run(run())


def test_photo_ownership_and_deleted_assets_are_enforced():
    async def run():
        for item in ({'_id':'image','secure_url':'https://example.com/image.png','type':'image'}, {'_id':'image','url':'https://example.com/image.png','mime_type':'image/png'}):
            with patch.object(service,'owned_media',new=AsyncMock(return_value=item)):
                assert (await service.photo(None,'image'))['url']=='https://example.com/image.png'
        for item in (None,{'_id':'image','url':'https://example.com/image.png','type':'png','deletedAt':'removed'},{'_id':'image','url':'file:///private.png','type':'png'}):
            with patch.object(service,'owned_media',new=AsyncMock(return_value=item)):
                with pytest.raises(HTTPException):await service.photo(None,'image')
    asyncio.run(run())


def test_thermal_print_escapes_content_and_keeps_document_identity():
    doc={'brand':{'name':'<script>bad()</script>','logo_url':'https://external.invalid/track'},'title':'Restaurant order slip','reference':'R-1','date':'6 Dec','lines':[{'name':'Tea & coffee','quantity':2}],'notice':'Not an invoice or payment receipt.'}
    for width in (58,80):
        html=thermal_html(doc,width)
        assert '<script>' not in html and '&lt;script&gt;' in html and 'external.invalid' not in html
        assert f'content="{width}"' in html and 'Not an invoice' in html and 'Tea &amp; coffee' in html


def test_print_accepts_browser_query_width_and_pdf_download():
    from app.api.routes.restaurant import router, access
    _,actor,tenant,_,control=fixture()
    app=FastAPI();app.include_router(router)
    async def scope():return actor,tenant,None,await service.capabilities(control,actor,tenant)
    app.dependency_overrides[access]=scope
    doc={'brand':{'name':'Restaurant'},'title':'Restaurant order slip','reference':'R-1','date':'6 Dec','lines':[],'notice':'Not an invoice.'}
    with patch('app.services.restaurant_print.projection',new=AsyncMock(return_value=doc)),patch('app.services.document_pdf.render_pdf',return_value=b'%PDF-fixture'),TestClient(app) as client:
        for width in (58,80):
            assert client.get(f'/restaurant/v1/orders/order-one/print?kind=order&width={width}').status_code==200
            pdf=client.get(f'/restaurant/v1/orders/order-one/pdf?kind=order&width={width}')
            assert pdf.status_code==200 and pdf.headers['content-type']=='application/pdf'
        assert client.get('/restaurant/v1/orders/order-one/print?width=70').status_code==422


def test_restaurant_routes_reject_off_module_and_setup_without_role():
    from app.api.routes.restaurant import router,access
    db,actor,tenant,allocation,control=fixture()
    app=FastAPI();app.include_router(router)
    async def scope():return actor,tenant,db,await service.capabilities(control,actor,tenant)
    app.dependency_overrides[access]=scope
    with TestClient(app) as client:
        allocation.modules_json['restaurant.workspace']=False
        for url in ('/restaurant/v1/menu','/restaurant/v1/orders','/restaurant/v1/tables','/restaurant/v1/orders/hidden/print'):
            assert client.get(url).status_code==403
        allocation.modules_json['restaurant.workspace']=True;actor.role='hotel_staff'
        assert client.put('/restaurant/v1/areas/area-main',json={'name':'Main Hall','revision':0,'requestKey':'create-area'}).status_code==403
        assert client.get('/restaurant/v1/orders/hidden/billing').status_code==403


def test_route_rejects_cross_business_database_context():
    from app.api.routes.restaurant import router
    from app.core.security import get_current_session
    from app.db.session import get_db_session
    _,actor,tenant,_,control=fixture();actor.tenant_db_name='another_business';control.get=lambda *_:tenant
    app=FastAPI();app.include_router(router);app.dependency_overrides[get_current_session]=lambda:actor;app.dependency_overrides[get_db_session]=lambda:control
    with TestClient(app) as client:assert client.get('/restaurant/v1/capabilities').status_code==403


def test_import_keeps_existing_tea_price_and_replays_without_duplicates():
    db,*_=fixture()
    async def run():
        await db.hotel_service_catalog.insert_one({'_id':'existing-tea','revision':1,'name':'Tea','description':'Original tea','kind':'kitchen','unit':'cup','currency':'INR','rateMinor':5000,'active':True})
        item={'name':'Tea','description':'New suggestion','kind':'kitchen','category':'Drinks','unit':'cup','currency':'INR','rateMinor':4000,'active':False,'revision':0,'requestKey':'item-import'}
        payload={'requestKey':'import-menu-one','items':[item,{**item,'name':'Coffee','requestKey':'item-coffee'}]}
        with patch.object(service.records,'database',return_value=db),patch.object(service,'inventory_lock',unlocked):
            result=await service.import_menu('fixture',payload,'actor')
            assert result['complete']
            assert await db.hotel_service_catalog.count_documents({})==2
            tea=await db.hotel_service_catalog.find_one({'_id':'existing-tea'})
            assert tea['rateMinor']==5000 and tea['active'] and tea['category']=='Drinks' and tea['description']=='Original tea'
            coffee=await db.hotel_service_catalog.find_one({'name':'Coffee'})
            assert not coffee['active'] and coffee['rateMinor']==4000
            assert (await service.import_menu('fixture',payload,'actor'))['complete']
            assert await db.hotel_service_catalog.count_documents({})==2
    asyncio.run(run())


def test_list_photos_and_table_counts_are_batched_and_private_assets_stay_hidden():
    from bson import ObjectId
    from app.api.routes.restaurant import tables
    db, actor, tenant, _, control = fixture()
    async def run():
        image_id = ObjectId()
        private_id = ObjectId()
        await db.media.insert_many([
            {'_id': image_id, 'url': 'https://fixture.invalid/menu.jpg', 'type': 'jpg'},
            {'_id': private_id, 'url': 'https://fixture.invalid/private.jpg', 'type': 'jpg', 'visibility': 'private'},
        ])
        rows = [{'id': str(i), 'photoId': str(image_id)} for i in range(20)]
        rows += [{'id': 'private', 'photoId': str(private_id)}, {'id': 'foreign', 'photoId': str(ObjectId())}]
        media = db.media
        with patch('app.services.brand_assets.raw_database', return_value={'media': media}), patch.object(media, 'find', wraps=media.find) as find:
            await service.decorated(db, rows)
            assert find.call_count == 1
        assert all(row['photo']['url'].endswith('/menu.jpg') for row in rows[:20])
        assert rows[-2]['photo'] is None and rows[-1]['photo'] is None
        for i in range(10):
            await db.restaurant_tables.insert_one({'_id': 'table-'+str(i), 'status': 'reserved' if i == 9 else 'available'})
        await db.hotel_service_orders.insert_many([
            {'_id': 'a', 'tableId': 'table-0', 'status': 'open'},
            {'_id': 'b', 'tableId': 'table-0', 'status': 'in_progress'},
            {'_id': 'c', 'tableId': 'table-1', 'status': 'done'},
            {'_id': 'foreign', 'tableId': 'outside-page', 'status': 'open'},
        ])
        orders = db.hotel_service_orders
        scoped_db = {'restaurant_tables': db.restaurant_tables, 'hotel_service_orders': orders}
        with patch.object(orders, 'count_documents', side_effect=AssertionError('No per-table reads')), patch.object(orders, 'aggregate', wraps=orders.aggregate) as aggregate:
            result = await tables('', '', 0, 20, (actor, tenant, scoped_db, await service.capabilities(control, actor, tenant)))
            assert aggregate.call_count == 1
        found = {row['id']: row for row in result['items']}
        assert found['table-0']['openOrders'] == 2 and found['table-0']['effectiveStatus'] == 'occupied'
        assert found['table-1']['openOrders'] == 0 and found['table-1']['effectiveStatus'] == 'available'
        assert found['table-9']['effectiveStatus'] == 'reserved'
    asyncio.run(run())


def test_notification_badge_skips_payment_enrichment_but_preserves_actor_read_count():
    from app.services.kalp_hotel import notifications
    db, *_ = fixture()
    async def run():
        await db.hotel_notification_reads.insert_one({'_id':'seen','actor':'one','eventKey':'event-one'})
        items = [{'id':'event-one','kind':'booking','paymentSource':['booking','private']}, {'id':'event-two','kind':'order'}]
        with patch.object(notifications, 'database', return_value=db), patch.object(notifications, 'candidates', AsyncMock(return_value=items)), patch.object(notifications, 'enrich', AsyncMock(side_effect=AssertionError('Badge must not load billing'))):
            result = await notifications.feed('fixture','one',[],summary_only=True)
            assert result['unreadCount'] == 1 and result['items'] == []
            other = await notifications.feed('fixture','two',[],summary_only=True)
            assert other['unreadCount'] == 2
    asyncio.run(run())


def test_service_profile_authority_idempotency_location_and_order_gate():
    from app.schemas.restaurant import ServiceProfile, Area
    db, actor, tenant, allocation, control = fixture()

    async def run():
        cap = await service.capabilities(control, actor, tenant)
        with pytest.raises(HTTPException):
            service.require({**cap, 'permissions': {'manageSetup': False}}, 'orders', 'manageSetup')
        change = ServiceProfile(name='Test kitchen', services=['takeaway'], revision=0, requestKey='setup-key').model_dump()
        assert 'delivery' in (await service.service_profile(db))['services']
        with patch.object(service.records, 'database', return_value=db), patch.object(service, 'inventory_lock', unlocked):
            for _ in range(2):
                await service.save_service_profile('test', change, actor.user_id)
            assert (await service.service_profile(db))['revision'] == 1
            with pytest.raises(HTTPException) as exc:
                await service.quote('test', {'target': 'delivery'}, cap)
            assert exc.value.status_code == 409
            area = Area(name='Main hall', location='East wing', revision=0, requestKey='area-test').model_dump()
            saved = await service.save_area('test', 'area-test', area, actor.user_id)
            assert saved['location'] == 'East wing'

    asyncio.run(run())


def test_standalone_table_can_be_released_after_order_completion():
    from app.services.kalp_hotel import mobile_operations as records

    db, actor, tenant, allocation, control = fixture()
    async def run():
        capability = await service.capabilities(control, actor, tenant)
        assert not capability['permissions']['roomOrders']
        assert allocation.modules_json == {'restaurant.workspace': True}
        with patch.object(records,'database',return_value=db), patch.object(service,'inventory_lock',unlocked), patch.object(records,'inventory_lock',unlocked), patch('app.services.kalp_hotel.order_numbering.next_reference',new=AsyncMock(return_value='REST-TABLE-1')):
            await service.save_area('fixture','area-one',{'revision':0,'requestKey':'area-standalone','name':'Main Hall','active':True},actor.user_id)
            table = await service.save_table('fixture','table-one',{'revision':0,'requestKey':'table-standalone','name':'1','areaId':'area-one','seats':4,'active':True},actor.user_id)
            await db.hotel_service_catalog.insert_one({'_id':'tea-item','name':'Tea','kind':'kitchen','unit':'cup','currency':'INR','active':True,'rateMinor':4000})
            payload = RestaurantOrder(requestKey='standalone-table-order',target='table',tableId='table-one',lines=[{'itemId':'tea-item','quantity':2}]).model_dump()
            payload['quoteHash'] = (await service.quote('fixture',payload,capability))['quoteHash']
            order = await service.create_order('fixture',payload,actor.user_id,capability)
            assert not order.get('bookingId')
            with pytest.raises(HTTPException) as error:
                await service.save_status('fixture','table-one',{'revision':table['revision'],'requestKey':'reset-blocked','status':'available'},actor.user_id)
            assert error.value.status_code == 409
            started = await records.order_status('fixture',order['id'],{'revision':order['revision'],'status':'in_progress'},actor.user_id)
            completed = await records.order_status('fixture',order['id'],{'revision':started['revision'],'status':'done'},actor.user_id)
            assert completed['status'] == 'done'
            reset = await service.save_status('fixture','table-one',{'revision':table['revision'],'requestKey':'reset-completed','status':'available'},actor.user_id)
            assert reset['status'] == 'available'
            assert await db.hotel_service_orders.count_documents({}) == 1
            assert await db.bookings.count_documents({}) == 0
    asyncio.run(run())
