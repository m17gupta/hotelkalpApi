from copy import deepcopy
import pytest
from app.core.google_maps_url import google_maps_url
from app.tests.test_hotel_website_draft import fixture, scoped_content
from app.tests.test_hotel_floor_settings import isolated_property_database

PATH = '/hotel/nearby-places'


@pytest.mark.parametrize('url', ['https://maps.app.goo.gl/Example', 'https://goo.gl/maps/Example', 'https://g.co/kgs/Example', 'https://www.google.co.in/maps/place/Example', 'https://maps.google.com/?q=Example'])
def test_google_link_accepts_pasted_place_links(url):
    assert google_maps_url(url) == url


@pytest.mark.parametrize('url', ['javascript:alert(1)', 'https://google.com.evil.test/maps', 'https://google.com/url?q=https://evil.test', 'https://user:pass@google.com/maps', 'https://maps.app.goo.gl:444/Example', '//google.com/maps', 'http://google.com/maps'])
def test_google_link_rejects_invalid_destinations(url):
    with pytest.raises(ValueError):
        google_maps_url(url)


def test_manual_crud_order_and_dynamic_draft_projection(client):
    h, db, _ = fixture(client, 'nearby-manual')
    document = client.get('/hotel/website-draft', headers=h).json()['document']
    document['pages'][0]['sections'][0]['title'] = 'Keep my CMS edit'
    assert client.put('/hotel/website-draft', headers=h, json={'document':document,'expectedRevision':0}).status_code == 200
    rows=[]
    for name,category,distance in [('Airport','transport','12 km'),('Hospital','hospital','2 km'),('College','education','900 m')]:
        response=client.post(PATH,headers=h,json={'name':name,'category':category,'distance':distance,'googleMapsUrl':'https://maps.app.goo.gl/Example'})
        assert response.status_code == 201, response.text
        rows.append(response.json())
        assert rows[-1]['category']==category and rows[-1]['googleMapsUrl'].startswith('https:')
    state=client.get(PATH,headers=h).json()
    assert state['capabilities']['reorder']
    ids=[row['id'] for row in rows]
    response=client.put(PATH+'/order',headers=h,json={'ids':ids,'expectedRevision':0})
    assert response.status_code==200,response.text
    assert [row['id'] for row in response.json()['items']]==ids
    assert client.put(PATH+'/order',headers=h,json={'ids':ids[::-1],'expectedRevision':0}).status_code==409
    assert client.put(PATH+'/order',headers=h,json={'ids':ids[:2],'expectedRevision':1}).status_code==409
    edited=client.put(PATH,headers=h,json={'id':ids[1],'distance':'1.5 km','googleMapsUrl':'https://www.google.com/maps/place/Hospital'})
    assert edited.status_code==200,edited.text
    projected=client.get('/hotel/website-draft',headers=h).json()['document']
    assert projected['pages'][0]['sections'][0]['title']=='Keep my CMS edit'
    nearby=next(section for section in projected['pages'][0]['sections'] if section['id']=='nearby')
    assert nearby['type']=='nearby'
    assert [row['title'] for row in nearby['items']]==['Airport','Hospital','College']
    assert nearby['items'][1]['distance']=='1.5 km'
    assert nearby['items'][1]['link']['href']=='https://www.google.com/maps/place/Hospital'
    projected['pages'][0]['sections'][0]['title']='Still editable'
    assert client.put('/hotel/website-draft',headers=h,json={'document':projected,'expectedRevision':1}).status_code==200
    assert client.delete(PATH+'/'+ids[1],headers=h).status_code==200
    assert len(client.get(PATH,headers=h).json()['items'])==2
    assert db['site_release_pointers'].count_documents({})==0


def test_nearby_validation_and_business_isolation(client):
    h,db,_=fixture(client,'nearby-scope')
    other,_,_=fixture(client,'nearby-other')
    row=client.post(PATH,headers=h,json={'name':'Park','category':'park','googleMapsUrl':'https://g.co/kgs/Example'}).json()
    assert client.get(PATH,headers=other).json()['items']==[]
    assert client.put(PATH,headers=other,json={'id':row['id'],'name':'No access'}).status_code==404
    assert client.delete(PATH+'/'+row['id'],headers=other).status_code==404
    for value in [{'name':' '},{'name':'Place','category':'invalid'},{'name':'Place','googleMapsUrl':'javascript:alert(1)'}]:
        assert client.post(PATH,headers=h,json=value).status_code==422
    db['business_feature_controls'].insert_one({'_id':'hotel','flags':{'cms':False}})
    assert client.get(PATH,headers=h).status_code==403
    assert client.post(PATH,headers=h,json={'name':'Denied'}).status_code==403
