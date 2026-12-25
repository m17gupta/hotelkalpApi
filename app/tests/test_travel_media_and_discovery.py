from bson import ObjectId
from app.core.config import get_settings
from app.db import mongo
from app.tests.test_travel_authoring_access import setup_travel

def test_shared_media_deduplicates_references_and_rejects_private_assets(client,db_session):
    tenant,headers=setup_travel(client,db_session)
    url='https://example.invalid/shared-source.jpg'
    hotel=client.post('/travel/catalog/hotels',headers=headers,json={'name':'Test hotel','images':[url]}).json()
    assert client.post('/travel/catalog/activities',headers=headers,json={'name':'Test activity','images':[url]}).status_code==201
    assets=client.get('/media/',headers=headers).json()['data']
    assert len(assets)==1 and assets[0]['url']==url and len(assets[0]['travelReferences'])==2
    assert client.put('/travel/catalog/hotels/'+hotel['id'],headers=headers,json={'name':'Test hotel','images':[]}).status_code==200
    assets=client.get('/media/',headers=headers).json()['data']
    assert len(assets)==1 and len(assets[0]['travelReferences'])==1
    runtime=mongo.get_runtime_mongo_database(get_settings(),database_name=tenant.mongo_db_name)
    private='https://example.invalid/private.jpg'
    runtime['media'].insert_one({'_id':ObjectId(),'url':private,'visibility':'private','category':'customer'})
    assert client.post('/travel/catalog/hotels',headers=headers,json={'name':'Forbidden hotel','images':[private]}).status_code==422
    assert len(client.get('/travel/catalog/hotels',headers=headers).json()['items'])==1
    assert len(client.get('/media/',headers=headers).json()['data'])==1

def test_saved_package_locations_deduplicate_without_inventing_geography(client,db_session):
    _,headers=setup_travel(client,db_session)
    for index,name in enumerate(['Test Haven','  test   haven  ']):
        response=client.post('/travel/packages',headers=headers,json={'code':f'LOC-{index}','slug':f'loc-{index}','title':'Discovery test','destination_city':name,'duration_days':1,'base_price_minor':100,'source_details':{'faqs':[{'id':'original','question':'Question','answer':'Answer'}],'unsupported':{'preserve':True}},'itinerary_days':[{'day_number':1,'title':'Explore','city':name,'images':['https://example.invalid/day.jpg']}]})
        assert response.status_code==201
    rows=client.get('/travel/locations',headers=headers).json()['items']
    assert len(rows)==1 and rows[0]['location_type']=='place'
    assert rows[0]['package_usage_count']==2 and rows[0]['day_usage_count']==2
    assert rows[0]['country_code']=='' and rows[0]['parent_id'] is None
    package=client.get('/travel/packages',headers=headers).json()['packages'][0]
    assert client.put('/travel/packages/'+package['id'],headers=headers,json={'title':'Changed title'}).status_code==200
    reopened=next(row for row in client.get('/travel/packages',headers=headers).json()['packages'] if row['id']==package['id'])
    assert reopened['source_details']['unsupported']=={'preserve':True}
    assert reopened['itinerary_days'][0]['images']==['https://example.invalid/day.jpg']
