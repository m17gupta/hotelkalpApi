from copy import deepcopy
from app.tests.test_hotel_bulk_booking import fixture
from app.tests.test_hotel_business_features import admin, flip
from app.tests.test_hotel_enquiry_modes import enquiry, PATH

def plan(client, headers):
    response=client.post('/hotel/meal-plans',headers=headers,json={'code':'CP','name':'Breakfast','description':'Breakfast included','price_per_person_per_night':200,'active':True})
    assert response.status_code==201,response.text
    return response.json()['id']

def test_checked_meal_cost_is_server_calculated_and_price_changes_reject_old_quote(client):
    h,db,body,kind=fixture(client,'meal-single-cost');meal=plan(client,h)
    request=enquiry(body,kind)|{'meal_plan_id':meal,'booking_source_detail':'TA / Example agency · '+('note '*60)}
    created=client.post(PATH,headers=h,json=request)
    assert created.status_code==201,created.text
    item=created.json();url=f"{PATH}/{item['id']}"
    params={'room_type_id':kind,'room_number':'','booking_source_id':body['booking_source_id'],'status':'pending'}
    quote=client.get(url+'/quote',headers=h,params=params).json()
    assert quote['roomTotal']==1000 and quote['mealTotal']==800 and quote['total']==1800
    assert client.put('/hotel/meal-plans',headers=h,json={'id':meal,'price_per_person_per_night':250}).status_code==200
    assert client.post(url+'/convert',headers=h,json=params|{'quote_hash':quote['enquiryHash']}).status_code==409
    quote=client.get(url+'/quote',headers=h,params=params).json()
    converted=client.post(url+'/convert',headers=h,json=params|{'quote_hash':quote['enquiryHash']})
    assert converted.status_code==200,converted.text
    assert converted.json()['totalMealCost']==1000 and converted.json()['grandTotal']==2000
    assert client.put('/hotel/meal-plans',headers=h,json={'id':meal,'price_per_person_per_night':300}).status_code==200
    assert client.get('/hotel/bookings/'+item['id'],headers=h).json()['grandTotal']==2000

def test_hotel_meal_switch_is_independent_of_restaurant_and_preserves_saved_data(client):
    slug='meal-gate';h,db,body,kind=fixture(client,slug);meal=plan(client,h)
    assert client.post('/hotel/meal-plans',headers=h,json={'code':'CP','name':'Duplicate'}).status_code==409
    assert client.put('/hotel/meal-plans',headers=h,json={'id':meal,'price_per_person_per_night':-1}).status_code==422
    assert client.put('/hotel/meal-plans',headers=h,json={'id':meal,'active':False}).status_code==200
    assert client.get(PATH+'/options',headers=h).json()['meals']==[]
    assert client.post(PATH,headers=h,json=enquiry(body,kind)|{'meal_plan_id':meal}).status_code==422
    client.put('/hotel/meal-plans',headers=h,json={'id':meal,'active':True})
    before=client.get('/hotel/meal-plans',headers=h).json()['items']
    flip(client,admin(client,slug),'kitchen',False)
    assert client.get('/hotel/meal-plans',headers=h).json()['items']==before
    options=client.get(PATH+'/options',headers=h).json()
    assert not options['kitchenEnabled'] and options['mealPlansEnabled'] and options['meals'][0]['code']=='CP'
    assert client.put('/hotel/business-features/mealPlans',headers=h,json={'enabled':False,'revision':1}).status_code==403
    flip(client,admin(client,slug),'mealPlans',False)
    assert client.get('/hotel/meal-plans',headers=h).status_code==403
    options=client.get(PATH+'/options',headers=h).json();assert not options['kitchenEnabled'] and options['meals']==[]
    assert client.post(PATH,headers=h,json=enquiry(body,kind)|{'meal_plan_id':meal}).status_code==403
    assert client.post(PATH,headers=h,json=enquiry(body,kind)).status_code==201
    flip(client,admin(client,slug),'kitchen',True)
    assert client.get('/hotel/meal-plans',headers=h).status_code==403
    flip(client,admin(client,slug),'mealPlans',True)
    assert client.get('/hotel/meal-plans',headers=h).json()['items']==before

def test_single_and_bulk_quotes_include_only_selected_meals(client):
    h,db,body,kind=fixture(client,'meal-bulk-cost');meal=plan(client,h)
    single={'room_type_id':kind,'room_number':'101','check_in':'2026-12-01','check_out':'2026-12-03','adults':2,'children':0}
    assert client.post('/hotel/bookings/quote',headers=h,json=single).json()['mealTotal']==0
    q=client.post('/hotel/bookings/quote',headers=h,json=single|{'meal_plan_id':meal}).json()
    assert q['mealTotal']==800 and q['total']==1800
    discounted=client.post('/hotel/bookings/quote',headers=h,json=single|{'meal_plan_id':meal,'manual_adjustment':-100,'manual_adjustment_reason':'Agreed rate'})
    assert discounted.status_code==200,discounted.text
    assert discounted.json()['total']==1700 and discounted.json()['mealTotal']==800
    assert client.post('/hotel/bookings/quote',headers=h,json=single|{'manual_adjustment':-1001,'manual_adjustment_reason':'Too much'}).status_code==422
    group=deepcopy(body)
    for a in group['allocations']:a['meal_plan_id']=meal
    q=client.post('/hotel/reservation-groups/quote',headers=h,json=group)
    assert q.status_code==200,q.text
    assert q.json()['total']==4400
