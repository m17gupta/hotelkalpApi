from datetime import date, timedelta
from bson import ObjectId
from app.tests.test_hotel_bulk_booking import fixture
from app.tests.test_hotel_enquiry_modes import enquiry, PATH


def setup(client,slug,bulk=False):
    h,db,booking,kind=fixture(client,slug)
    result=client.post(PATH,headers=h,json=enquiry(booking,kind,bulk))
    assert result.status_code==201,result.text
    item=result.json()
    request={'rooms':[{'room_type_id':kind,'count':2 if bulk else 1,'guests_per_room':2}],
             'valid_until':(date.today()+timedelta(days=7)).isoformat(),'terms':'Please confirm availability before paying.'}
    return h,db,kind,item,request,PATH+'/'+item['id']+'/proposals'


def test_single_proposal_save_retry_and_immutable_reprint_without_booking(client):
    h,db,kind,item,request,path=setup(client,'proposal-single')
    request|={'discount':100,'discount_reason':'Agreed offer','advance_requested':200}
    preview=client.post(path+'/preview',headers=h,json=request)
    assert preview.status_code==200,preview.text
    quote=preview.json();assert quote['total']==900 and quote['roomTotal']==1000
    assert quote['business']['name'] and quote['guest']['name']==item['guestName']
    assert 'excludes applicable taxes' in quote['taxNote']
    body=request|{'quote_hash':quote['quoteHash'],'request_key':'proposal-one-save'}
    saved=client.post(path,headers=h,json=body)
    assert saved.status_code==201,saved.text
    snapshot=saved.json();assert snapshot['number'].startswith('PROP-')
    assert client.post(path,headers=h,json=body).json()['id']==snapshot['id']
    assert client.post(path,headers=h,json=body|{'terms':'Different offer'}).status_code==409
    db['room_types'].update_one({'_id':ObjectId(kind)},{'$set':{'basePrice':900}})
    history=client.get(path,headers=h)
    assert history.status_code==200 and history.json()['items'][0]['total']==900
    assert db['bookings'].count_documents({})==1
    assert db['hotel_reservation_groups'].count_documents({})==0
    assert client.get('/hotel/bookings/'+item['id'],headers=h).json()['grandTotal']==0
    assert db['hotel_enquiry_proposals'].count_documents({})==1


def test_bulk_proposal_meals_sharing_stale_quote_and_guest_bounds(client):
    h,db,kind,item,request,path=setup(client,'proposal-bulk',True)
    meal=ObjectId();db['meal_plans'].insert_one({'_id':meal,'code':'CP','name':'Breakfast','active':True,'pricePerPersonPerNight':200})
    request|={'meal_plan_id':str(meal)}
    response=client.post(path+'/preview',headers=h,json=request)
    assert response.status_code==200,response.text
    quote=response.json();assert quote['roomTotal']==2000 and quote['mealTotal']==1600 and quote['total']==3600
    for patch in ({'discount':4000,'discount_reason':'Too much'},{'advance_requested':4000},
                  {'rooms':[{'room_type_id':kind,'count':2,'guests_per_room':3}]}):
        assert client.post(path+'/preview',headers=h,json=request|patch).status_code==422
    db['meal_plans'].update_one({'_id':meal},{'$set':{'pricePerPersonPerNight':300}})
    stale=client.post(path,headers=h,json=request|{'quote_hash':quote['quoteHash'],'request_key':'stale-proposal-save'})
    assert stale.status_code==409,stale.text
    assert db['hotel_enquiry_proposals'].count_documents({})==0
    quote=client.post(path+'/preview',headers=h,json=request).json()
    result=client.post(path,headers=h,json=request|{'quote_hash':quote['quoteHash'],'request_key':'updated-proposal-save'})
    assert result.status_code==201,result.text
    assert result.json()['total']==4400


def test_proposals_scope_permissions_and_cancelled_enquiry(client,monkeypatch):
    h,db,kind,item,request,path=setup(client,'proposal-owner')
    other,_,_,_=fixture(client,'proposal-other')
    assert client.get(path,headers=other).status_code==404
    assert client.post(path+'/preview',headers=other,json=request).status_code==404
    assert client.get(path).status_code in [401,403]
    assert client.post(path+'/preview',headers=h,json=request|{'rooms':[{'room_type_id':'foreign','count':1,'guests_per_room':2}]}).status_code==422
    from app.api.routes.kalp_hotel.enquiries import proposal_business
    from fastapi import HTTPException
    from types import SimpleNamespace
    import pytest
    with pytest.raises(HTTPException) as error:
        proposal_business(SimpleNamespace(permissions=['hotel.reservations.manage']),None,SimpleNamespace(discount=1))
    assert error.value.status_code==403
    db['bookings'].update_one({'_id':item['id']},{'$set':{'status':'cancelled'}})
    assert client.post(path+'/preview',headers=h,json=request).status_code==409
