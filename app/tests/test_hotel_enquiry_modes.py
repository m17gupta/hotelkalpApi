"""Single/bulk enquiry contracts in isolated stores, without live guest writes."""
from bson import ObjectId
from app.tests.test_hotel_bulk_booking import fixture
from app.tests.test_hotel_business_features import admin, flip

PATH='/hotel/bookings/enquiries'

def enquiry(body, kind='', bulk=False):
    return {'guest_name':'Synthetic enquiry','guest_phone':'9999999999','guest_email':'guest@example.test',
        'check_in':'2026-12-01','check_out':'2026-12-03','adults':4 if bulk else 2,'children':0,
        'booking_source_id':body['booking_source_id'],'request_key':'synthetic-enquiry-request',
        'mode':'bulk' if bulk else 'single','room_count':2 if bulk else 1,'room_type_id':'' if bulk else kind,
        'room_preferences':[{'room_type_id':kind,'count':2}] if bulk else []}

def allocations(body,kind):
    return {'booking_source_id':body['booking_source_id'],'status':'pending',
        'allocations':[{'room_type_id':kind,'room_number':number,'adults':2,'children':0} for number in ('101','102')]}

def test_single_enquiry_no_room_no_hold_or_money_and_idempotent(client):
    h,db,body,kind=fixture(client,'enquiry-modes-single')
    request=enquiry(body)
    created=client.post(PATH,headers=h,json=request)
    assert created.status_code==201,created.text
    item=created.json();identity=item['id']
    assert item['isEnquiry'] and item['enquiryMode']=='single' and item['roomNumber'] is None
    assert item['status']=='pending' and item['grandTotal']==0
    assert client.post(PATH,headers=h,json=request).json()['id']==identity
    assert client.post(PATH,headers=h,json=request|{'guest_name':'Changed'}).status_code==409
    assert db['bookings'].count_documents({})==1
    assert client.post('/hotel/reservation-groups/quote',headers=h,json=body).status_code==200
    listing=client.get('/hotel/workspace/mobile/bookings',headers=h)
    assert listing.status_code==200,listing.text
    assert listing.json()['items'][0]['is_enquiry']
    assert client.get(f'/hotel/workspace/mobile/bookings/{identity}/payment-summary',headers=h).status_code==409
    assert client.put('/hotel/bookings',headers=h,json={'id':identity,'status':'confirmed'}).status_code==409

def test_bulk_enquiry_retains_count_and_preferences_without_reservations(client):
    h,db,body,kind=fixture(client,'enquiry-modes-bulk')
    response=client.post(PATH,headers=h,json=enquiry(body,kind,True))
    assert response.status_code==201,response.text
    item=response.json()
    assert item['enquiryMode']=='bulk' and item['enquiryRoomCount']==2
    assert item['enquiryRoomPreferences'][0]['room_type_name']=='Bulk fixture'
    assert 'guests_per_room' not in item['enquiryRoomPreferences'][0]
    assert db['hotel_reservation_groups'].count_documents({})==0
    assert client.post('/hotel/reservation-groups/quote',headers=h,json=body).status_code==200
    params={'room_type_id':kind,'booking_source_id':body['booking_source_id']}
    assert client.get(f"{PATH}/{item['id']}/quote",headers=h,params=params).status_code==409
    assert client.post(PATH,headers=h,json=enquiry(body,kind,True)|{'room_count':3}).status_code==422
    assert client.post(PATH,headers=h,json=enquiry(body,kind,True)|{'room_preferences':[{'room_type_id':'foreign','count':2}]}).status_code==422
    flip(client,admin(client,'enquiry-modes-bulk'),'bulkBooking',False)
    assert client.post(PATH,headers=h,json=enquiry(body,kind,True)|{'request_key':'another-enquiry-request'}).status_code==403

def test_bulk_enquiry_conversion_is_atomic_and_retry_safe(client,transactional_mongo):
    h,db,body,kind=fixture(client,'enquiry-modes-convert')
    item=client.post(PATH,headers=h,json=enquiry(body,kind,True)).json()
    url=f"{PATH}/{item['id']}";request=allocations(body,kind)
    quoted=client.post(url+'/bulk-quote',headers=h,json=request)
    assert quoted.status_code==200,quoted.text
    quote=quoted.json();assert quote['total']==2000
    converted=client.post(url+'/bulk-convert',headers=h,json=request|{'quote_hash':quote['enquiryHash']})
    assert converted.status_code==200,converted.text
    assert len(converted.json()['bookingIds'])==2
    assert db['bookings'].count_documents({})==3
    assert client.get('/hotel/bookings/'+item['id'],headers=h).json()['status']=='converted'
    retry=client.post(url+'/bulk-convert',headers=h,json=request|{'quote_hash':quote['enquiryHash']})
    assert retry.status_code==200 and retry.json()['id']==converted.json()['id']
    assert db['bookings'].count_documents({})==3

def test_bulk_stale_quote_and_failed_conversion_leave_pending_enquiry(client,transactional_mongo,monkeypatch):
    h,db,body,kind=fixture(client,'enquiry-modes-rollback')
    item=client.post(PATH,headers=h,json=enquiry(body,kind,True)).json()
    url=f"{PATH}/{item['id']}";request=allocations(body,kind)
    quote=client.post(url+'/bulk-quote',headers=h,json=request).json()
    db['room_types'].update_one({'_id':ObjectId(kind)},{'$set':{'basePrice':600}})
    assert client.post(url+'/bulk-convert',headers=h,json=request|{'quote_hash':quote['enquiryHash']}).status_code==409
    quote=client.post(url+'/bulk-quote',headers=h,json=request).json()
    table=transactional_mongo[db.name]['bookings'];original=table.update_one
    async def fail(query,changes,**kwargs):
        if changes.get('$set',{}).get('status')=='converted':raise RuntimeError('Synthetic parent write failure')
        return await original(query,changes,**kwargs)
    monkeypatch.setattr(table,'update_one',fail)
    result=client.post(url+'/bulk-convert',headers=h,json=request|{'quote_hash':quote['enquiryHash']})
    assert result.status_code==503,result.text
    assert db['bookings'].count_documents({})==1
    assert db['hotel_reservation_groups'].count_documents({})==0
    assert client.get('/hotel/bookings/'+item['id'],headers=h).json()['status']=='pending'

def test_active_preferences_and_single_conversion(client):
    h,db,body,kind=fixture(client,'enquiry-modes-options')
    options=client.get(PATH+'/options',headers=h)
    assert options.status_code==200,options.text
    item=client.post(PATH,headers=h,json=enquiry(body,kind)).json()
    args={'room_type_id':kind,'booking_source_id':body['booking_source_id'],'status':'pending'}
    quote=client.get(f"{PATH}/{item['id']}/quote",headers=h,params=args)
    assert quote.status_code==200,quote.text
    converted=client.post(f"{PATH}/{item['id']}/convert",headers=h,json=args|{'quote_hash':quote.json()['enquiryHash']})
    assert converted.status_code==200,converted.text
    assert not converted.json()['isEnquiry'] and converted.json()['roomNumber'] is None
    assert db['bookings'].count_documents({})==1
    selected=client.get('/hotel/hotel-settings/room-types',headers=h).json()
    assert client.put('/hotel/hotel-settings/room-types',headers=h,json={'selected':[],'revision':selected['revision']}).status_code==200
    assert client.get(PATH+'/options',headers=h).json()['roomTypes']==[]
    assert client.post(PATH,headers=h,json=enquiry(body,kind)|{'request_key':'disabled-type-enquiry'}).status_code==409


def test_sharing_preferences_keep_room_counts_guests_and_no_inventory_hold(client):
    h,db,body,kind=fixture(client,'enquiry-sharing-count')
    request=enquiry(body,kind,True)|{'adults':30,'room_count':10,
        'room_preferences':[{'room_type_id':kind,'count':10,'guests_per_room':3}]}
    result=client.post(PATH,headers=h,json=request)
    assert result.status_code==201,result.text
    row=result.json()
    assert row['adults']==30 and row['enquiryRoomCount']==10
    assert row['enquiryRoomPreferences'][0]['guests_per_room']==3
    assert row['grandTotal']==0 and db['hotel_reservation_groups'].count_documents({})==0
    assert client.post('/hotel/reservation-groups/quote',headers=h,json=body).status_code==200
    assert client.post(PATH,headers=h,json=request|{'adults':29,'request_key':'incorrect-sharing-count'}).status_code==422


def test_mixed_sharing_of_same_type_survives_quote_and_capacity_validation(client):
    h,db,body,kind=fixture(client,'enquiry-sharing-mixed')
    request=enquiry(body,kind,True)|{'room_preferences':[
        {'room_type_id':kind,'count':1,'guests_per_room':1},
        {'room_type_id':kind,'count':1,'guests_per_room':3}]}
    result=client.post(PATH,headers=h,json=request)
    assert result.status_code==201,result.text
    row=result.json()
    assert [p['guests_per_room'] for p in row['enquiryRoomPreferences']]==[1,3]
    conversion=allocations(body,kind)
    conversion['allocations'][0]['adults']=1
    conversion['allocations'][1]['adults']=3
    quoted=client.post(f"{PATH}/{row['id']}/bulk-quote",headers=h,json=conversion)
    assert quoted.status_code==200,quoted.text
    assert quoted.json()['total']==2400
    db['room_types'].update_one({'_id':ObjectId(kind)},{'$set':{'maxOccupancy':2}})
    assert client.post(PATH,headers=h,json=request|{'request_key':'sharing-over-capacity'}).status_code==422
    assert client.post(f"{PATH}/{row['id']}/bulk-quote",headers=h,json=conversion).status_code==422


def test_multiple_alternative_preferences_keep_independent_counts_and_retry(client):
    h,db,body,kind=fixture(client,'enquiry-alternatives')
    # Two active types are alternatives for the same rooms, not additive rows.
    original=db['room_types'].find_one({'_id':ObjectId(kind)})
    second=ObjectId();db['room_types'].insert_one(original|{'_id':second})
    request=enquiry(body,bulk=True)|{'room_count':5,'adults':7,'room_preferences':[],
        'room_type_preferences':[kind,str(second)],'sharing_preferences':[2,3]}
    response=client.post(PATH,headers=h,json=request)
    assert response.status_code==201,response.text
    item=response.json()
    assert item['adults']==7 and item['enquiryRoomCount']==5
    assert len(item['enquiryRoomTypePreferences'])==2
    assert item['enquirySharingPreferences']==[2,3] and item['enquiryRoomPreferences']==[]
    assert item['grandTotal']==0 and item['roomNumber'] is None
    assert client.post(PATH,headers=h,json=request).json()['id']==item['id']
    assert db['bookings'].count_documents({})==1
    assert db['hotel_reservation_groups'].count_documents({})==0
    assert client.get('/hotel/bookings/'+item['id'],headers=h).json()['enquirySharingPreferences']==[2,3]
    # Conversion still requires the saved guest/room totals and capacity checks.
    converted=client.post(PATH+'/'+item['id']+'/bulk-quote',headers=h,json=allocations(body,kind))
    assert converted.status_code==422
    for patch in ({'room_type_preferences':['foreign']},{'room_type_preferences':[kind,kind]},
                  {'sharing_preferences':[2,2]},{'sharing_preferences':[0,5]}):
        assert client.post(PATH,headers=h,json=request|patch).status_code==422


def test_single_alternative_sharing_is_optional_and_does_not_derive_guests(client):
    h,db,body,kind=fixture(client,'enquiry-single-alternatives')
    request=enquiry(body)|{'room_type_preferences':[kind],'sharing_preferences':[2,3],'adults':1}
    response=client.post(PATH,headers=h,json=request)
    assert response.status_code==201,response.text
    item=response.json()
    assert item['enquiryRoomCount']==1 and item['adults']==1
    assert item['enquirySharingPreferences']==[2,3]
    assert item['enquiryRoomTypePreferences'][0]['room_type_name']=='Bulk fixture'
    assert item['roomTypeId']=='' and item['grandTotal']==0
    selected=client.get('/hotel/hotel-settings/room-types',headers=h).json()
    assert client.put('/hotel/hotel-settings/room-types',headers=h,json={'selected':[],'revision':selected['revision']}).status_code==200
    assert client.post(PATH,headers=h,json=request|{'request_key':'inactive-alternative'}).status_code==409
