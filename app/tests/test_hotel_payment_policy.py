"""Real HTTP contracts over disposable SQL/Mongo fixtures; no live money or media."""
import base64
from bson import ObjectId
from app.tests.test_hotel_media_scope import setup
from app.services.billing_defaults import BillingSettings


def fixture(client,slug):
    headers,db=setup(client,slug)
    settings=BillingSettings().model_dump();settings['taxes']['hotel']['enabled']=False
    settings.update(revision=1,logoMode='none')
    db['document_settings'].insert_one({'_id':'billing',**settings})
    db['hotel_settings'].insert_one({'_id':ObjectId(),'name':'Synthetic Hotel','address':'Fixture address','city':'Fixture city'})
    rt=ObjectId();db['room_types'].insert_one({'_id':rt,'roomName':'Fixture room','maxOccupancy':2,'defaultOccupancy':2,'basePrice':100,'currency':'INR'})
    db['rooms'].insert_one({'_id':ObjectId(),'roomNumber':'101','roomTypeId':str(rt),'isActive':True})
    response=client.post('/hotel/bookings',headers=headers|{'Idempotency-Key':'fixture-booking-create'},json={
        'guest_name':'Synthetic Guest','guest_email':'fixture@example.invalid','guest_phone':'0000000000','room_type_id':str(rt),'room_type_name':'Fixture room',
        'check_in':'2026-11-03','check_out':'2026-11-04','nights':1,'adults':1,'children':0,'currency':'INR',
        'total_room_cost':100,'total_meal_cost':0,'grand_total':100,'status':'confirmed','room_number':'101'})
    assert response.status_code==201,response.text
    bid=response.json()['id'];path='/hotel/workspace/mobile/bookings/'+bid
    return headers,db,bid,path


def record(client,headers,path,amount,key,**extra):
    state=client.get(path+'/payments',headers=headers).json()
    payload={'amountMinor':amount,'currency':'INR','method':'cash','reference':key,'note':'Synthetic received funds',
             'received':True,'requestKey':key,'expectedRevision':state['revision'],'sourceHash':state['sourceHash'],**extra}
    result=client.post(path+'/payments',headers=headers,json=payload)
    assert result.status_code==200,result.text
    return result.json(),payload


def test_unpaid_partial_full_finalization_checkout_refund_and_retry(client,transactional_mongo):
    h,db,bid,path=fixture(client,'payment-policy')
    invoice='/hotel/booking-invoices/'+bid
    draft=client.post(invoice,headers=h).json()
    issue={'sourceHash':draft['sourceHash'],'confirmNetCharges':True}
    assert client.post(invoice+'/finalize',headers=h,json=issue).status_code==409
    assert db['hotel_invoice_counters'].count_documents({})==0
    assert client.put('/hotel/bookings',headers=h,json={'id':bid,'status':'checked_out'}).status_code==409
    partial,payload=record(client,h,path,4000,'partial-fixture')
    assert partial['status']=='partially_paid' and partial['balanceMinor']==6000
    assert client.post(path+'/payments',headers=h,json=payload).json()['receivedMinor']==4000
    assert client.post(path+'/payments',headers=h,json=payload|{'amountMinor':3000}).status_code==409
    assert client.post(invoice+'/finalize',headers=h,json=issue).status_code==409
    paid,_=record(client,h,path,6000,'balance-fixture')
    assert paid['canIssue'] and paid['status']=='paid'
    issued=client.post(invoice+'/finalize',headers=h,json=issue)
    assert issued.status_code==200,issued.text
    document=issued.json();assert document['status']=='issued'
    assert client.post(invoice+'/finalize',headers=h,json=issue).json()['number']==document['number']
    assert db['hotel_finance_events'].count_documents({'invoiceId':bid})==2
    ledger=client.get('/hotel/finance-ledger/'+bid,headers=h)
    assert ledger.status_code==200,ledger.text
    summary=ledger.json()['summary']
    adjustment={'kind':'refund','amount_minor':2000,'currency':'INR','mode':'recorded','method':'cash','reference':'refund-fixture',
                'reason':'Synthetic refund','request_key':'refund-fixture','source_hash':summary['sourceHash'],'expected_revision':summary['revision']}
    refund=client.post('/hotel/finance-ledger/'+bid,headers=h,json=adjustment)
    assert refund.status_code==200,refund.text
    payment=client.get(path+'/payments',headers=h).json()
    assert payment['balanceMinor']==2000 and payment['receivedMinor']==8000
    assert client.put('/hotel/bookings',headers=h,json={'id':bid,'status':'checked_out'}).status_code==409
    credit=client.post('/hotel/finance-ledger/'+bid,headers=h,json=adjustment|{'kind':'credit','reference':'credit-fixture','request_key':'credit-fixture','expected_revision':refund.json()['summary']['revision']})
    assert credit.status_code==200,credit.text
    closed=client.put('/hotel/bookings',headers=h,json={'id':bid,'status':'checked_out'})
    assert closed.status_code==200,closed.text
    assert client.put('/hotel/bookings',headers=h,json={'id':bid,'status':'checked_out'}).status_code==200
    assert client.get(invoice,headers=h).json()['html']==document['html']
    assert client.put('/hotel/bookings',headers=h,json={'id':bid,'grand_total':200,'total_room_cost':200}).status_code==409


def test_ota_name_is_not_payment_but_confirmed_agent_collection_is_separate(client,transactional_mongo):
    h,db,bid,path=fixture(client,'payment-ota')
    db['bookings'].update_one({'_id':bid},{'$set':{'bookingSource':'MakeMyTrip'}})
    initial=client.get(path+'/payment-summary',headers=h).json()
    assert initial['status']=='unpaid' and initial['balanceMinor']==10000
    paid,_=record(client,h,path,10000,'agent-fixture',collector='agent',collectorName='Fixture OTA',method='bank_transfer')
    assert paid['receivedMinor']==10000 and paid['hotelReceivedMinor']==0 and paid['agentCollectedMinor']==10000
    assert paid['agentSettlementStatus']=='not_recorded'
    result=client.post(path+'/issue-invoice',headers=h,json={'sourceHash':paid['sourceHash']})
    assert result.status_code==200,result.text
    assert client.get(path+'/payments',headers=h).json()['agentCollectedMinor']==10000
    assert client.get(path+'/payment-summary',headers=h).json()['canCheckout'] is True


def test_real_private_proof_bytes_persist_without_marking_paid(client,transactional_mongo):
    h,db,bid,path=fixture(client,'payment-evidence')
    db['business_blueprints_v2'].insert_one({'_id':'fixture','integrations':{'media':{'provider':'local'}}})
    content=base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jr1cAAAAASUVORK5CYII=')
    result=client.post(path+'/payment-proofs',headers=h,files={'file':('synthetic-proof.png',content,'image/png')})
    assert result.status_code==201,result.text
    mid=result.json()['data']['_id']
    items=client.get(path+'/payment-proofs',headers=h).json()['items']
    assert len(items)==1 and items[0]['relatedId']==bid and items[0]['visibility']=='private'
    assert client.get(path+'/payment-proofs/'+mid,headers=h).content==content
    assert client.get(path+'/payment-proofs/'+mid).status_code in (401,403)
    assert client.get(path+'/payment-proofs/'+mid,headers=h|{'x-tenant-db':'foreign'}).status_code==403
    assert client.get('/media/',headers=h).json()['data']==[]
    assert client.get(path+'/payments',headers=h).json()['receivedMinor']==0
    paid,_=record(client,h,path,10000,'proof-receipt-fixture',proofId=mid)
    assert paid['events'][0]['proofId']==mid
    assert client.get(path+'/payments',headers=h).json()['events'][0]['proofId']==mid


def test_business_and_role_isolation_and_guest_photo_reload(client,transactional_mongo,monkeypatch):
    from app.db import mongo,hotel_scope
    from app.api.routes.kalp_hotel import properties
    from app.repositories.kalp_hotel import bookings,customers,hotel_settings
    from app.services.kalp_hotel import inventory_lock, invoices, finance_ledger
    from app.db.session import get_session_factory
    from app.core.config import get_settings
    from app.db.models import UserModel,RolesList,PermissionsList,RolePermissionsList
    from sqlalchemy import select
    h,db,bid,path=fixture(client,'payment-scope')
    monkeypatch.setattr(hotel_scope,'raw_database',mongo.get_runtime_motor_database)
    monkeypatch.setattr(properties,'get_runtime_motor_database',mongo.get_runtime_motor_database)
    for module in (bookings,customers,hotel_settings,inventory_lock,invoices,finance_ledger):monkeypatch.setattr(module,'get_runtime_motor_database',hotel_scope.get_hotel_database)
    with get_session_factory(get_settings().database_url)() as sql:
        actor=sql.scalar(select(UserModel).where(UserModel.email=='payment-scope@example.test'));actor.istenantowner=True
        role=RolesList(role_name='fixture_reservation_reader',tenant_id=actor.tenant_id);sql.add(role);sql.flush()
        for grant in ('hotel.reservations.read','hotel.properties.read'):
            permission=sql.scalar(select(PermissionsList).where(PermissionsList.permission_name==grant))
            if not permission:
                permission=PermissionsList(permission_name=grant);sql.add(permission);sql.flush()
            sql.add(RolePermissionsList(role_id=role.id,permission_id=permission.id,status='active'))
        sql.commit()
    db['hotel_properties'].insert_many([{'_id':'a','name':'A','enabled':True,'includesLegacyRecords':True},{'_id':'b','name':'B','enabled':True}])
    a=h|{'x-hotel-property-id':'a'};b=h|{'x-hotel-property-id':'b'}
    assert client.get(path+'/payment-summary',headers=a).status_code==200
    detailed=client.get(path+'/payment-summary',headers=a)
    assert detailed.json()['bookingFinanceDisplay']['available'] is True
    assert detailed.json()['bookingFinanceDisplay']['paymentMethods'] == []
    # Legacy property headers are inert; business membership remains the boundary.
    assert client.get(path+'/payment-summary',headers=b).status_code==200
    foreign,foreign_db=setup(client,'payment-scope-foreign')
    assert client.get(path+'/payment-summary',headers=foreign).status_code==404
    assert client.get(path+'/payment-summary',headers=h|{'x-tenant-db':'foreign'}).status_code==403
    narrowed=client.post('/auth/role-contexts',headers=a,json={'role':'fixture_reservation_reader'})
    assert narrowed.status_code==200,narrowed.text
    reader=a|{'x-kalp-role-context':narrowed.json()['context']}
    assert client.get(path+'/payment-summary',headers=reader).status_code==403
    listing=client.get('/hotel/workspace/mobile/bookings',headers=reader)
    assert listing.status_code==200,listing.text
    assert all('paymentSummary' not in row for row in listing.json()['items'])
    assert all('bookingFinanceDisplay' not in row for row in listing.json()['items'])
    explicitly_requested=client.get('/hotel/workspace/mobile/bookings',headers=reader,params={'includePayments':'true'})
    assert explicitly_requested.status_code==200,explicitly_requested.text
    assert all('bookingFinanceDisplay' not in row for row in explicitly_requested.json()['items'])
    selection={'bookingIds':[bid],'documentType':'proforma','requestKey':'scoped-invoice-proforma'}
    document=client.post('/hotel/invoices/selection',headers=a,json=selection)
    assert document.status_code==200,document.text
    doc_id=document.json()['id']
    assert client.post('/hotel/invoices/selection',headers=b,json=selection).json()['id']==doc_id
    assert client.post('/hotel/invoices/selection',headers=foreign,json=selection).status_code==404
    assert client.post('/hotel/invoices/selection',headers=reader,json=selection).status_code==403
    assert client.get('/hotel/invoices/'+doc_id,headers=b).status_code==200
    assert client.get('/hotel/invoices/'+doc_id,headers=foreign).status_code==404
    assert client.get('/hotel/invoices/'+doc_id,headers=reader).status_code==403
    assert client.get('/hotel/invoices/'+doc_id+'/payment-summary',headers=b).status_code==200
    assert client.get('/hotel/invoices/'+doc_id+'/payment-summary',headers=foreign).status_code==404
    assert client.get(path+'/invoices',headers=reader).status_code==403
    db['business_blueprints_v2'].insert_one({'_id':'fixture','integrations':{'media':{'provider':'local'}}})
    guest='guest-fixture-photo'
    profile=client.put('/hotel/customers/profiles/'+guest,headers=a,json={'name':'Synthetic Photo Guest','phone':'0000000000','email':'photo@example.invalid'})
    assert profile.status_code==200,profile.text
    content=base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jr1cAAAAASUVORK5CYII=')
    uploaded=client.post('/hotel/customers/profiles/'+guest+'/files',headers=a,data={'purpose':'Photo'},files={'file':('synthetic-photo.png',content,'image/png')})
    assert uploaded.status_code==201,uploaded.text
    mid=uploaded.json()['data']['_id']
    saved=client.put('/hotel/customers/profiles/'+guest,headers=a,json={'name':'Synthetic Photo Guest','phone':'0000000000','email':'photo@example.invalid','sourceHash':profile.json()['sourceHash'],'photo':{'mediaId':mid}})
    assert saved.status_code==200,saved.text
    assert client.get('/hotel/customers/profiles/'+guest,headers=a).json()['photo']['mediaId']==mid
    assert client.get('/hotel/customers/profiles/'+guest+'/files/'+mid,headers=a).content==content
    assert client.get('/hotel/customers/profiles/'+guest+'/files/'+mid,headers=b).content==content
    assert client.get('/hotel/customers/profiles/'+guest+'/files/'+mid,headers=foreign).status_code==404

    # Old property-labelled records remain accessible to the same business;
    # neither the stale header nor a shared record ID can cross businesses.
    other=dict(db['bookings'].find_one({'_id':bid}));other.update(_id='booking-property-b',_property_id='b')
    db['bookings'].insert_one(other)
    bpath='/hotel/workspace/mobile/bookings/booking-property-b'
    upload=client.post(bpath+'/payment-proofs',headers=b,files={'file':('proof.png',content,'image/png')})
    assert upload.status_code==201,upload.text
    proof=upload.json()['data']['_id']
    assert client.get(bpath+'/payment-proofs/'+proof,headers=a).content==content
    assert client.get(bpath+'/payment-proofs/'+proof,headers=foreign).status_code==404
    result,_=record(client,b,bpath,1000,'property-b-receipt',proofId=proof)
    assert result['events'][0]['proofId']==proof
    assert client.post(path+'/payment-proofs',headers=reader,files={'file':('proof.png',content,'image/png')}).status_code==403


def test_group_final_bill_rejects_unpaid_before_number_and_allocates_once(client,transactional_mongo):
    h,db,bid,path=fixture(client,'payment-group')
    db['bookings'].update_one({'_id':bid},{'$set':{'groupId':'fixture-group','baseQuote':{'fixture':True}}})
    db['hotel_reservation_groups'].insert_one({'_id':'fixture-group','bookingIds':[bid],'payer':{'name':'Fixture group payer'},'reference':'FIXTURE-GROUP','revision':1,'currency':'INR','status':'confirmed'})
    estimate=client.post('/hotel/invoices/selection',headers=h,json={'bookingIds':[bid],'documentType':'proforma','requestKey':'group-estimate-fixture'})
    assert estimate.status_code==200,estimate.text
    assert estimate.json()['data']['invoice']['client']['name']=='Fixture group payer'
    assert estimate.json()['data']['invoice']['items'][0]['sourceBookingId']==bid
    draft=client.post('/hotel/invoices/group/fixture-group',headers=h,json={'revision':0})
    assert draft.status_code==200,draft.text
    issue='/hotel/invoices/group-fixture-group/issue'
    issue_body={'source_hash':draft.json()['sourceHash'],'confirm_net_charges':True}
    denied=client.post(issue,headers=h,json=issue_body)
    assert denied.status_code==409,denied.text
    assert db['hotel_invoice_numbers'].count_documents({})==0
    assert db['hotel_invoice_counters'].count_documents({})==0
    assert client.get(path+'/payment-summary',headers=h).json()['canCheckout'] is False
    group='/hotel/workspace/mobile/billing/group/fixture-group'
    state=client.get(group+'/payments',headers=h).json()
    paid=client.post(group+'/payments',headers=h,json={'amountMinor':state['chargeMinor'],'currency':'INR','method':'upi','reference':'group-fixture','received':True,'requestKey':'group-fixture','sourceHash':state['sourceHash'],'expectedRevision':state['revision']})
    assert paid.status_code==200,paid.text
    issued=client.post(issue,headers=h,json=issue_body)
    assert issued.status_code==200,issued.text
    assert client.post(issue,headers=h,json=issue_body).json()['number']==issued.json()['number']
    assert db['hotel_finance_events'].count_documents({'invoiceId':'group-fixture-group'})==1
    assert client.get(path+'/payment-summary',headers=h).json()['canCheckout'] is True
