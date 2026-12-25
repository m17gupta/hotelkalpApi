import pytest
from fastapi import HTTPException
from app.services.travel_booking_list import filters
from app.tests.test_travel_authoring_access import setup_travel


def test_search_is_literal_and_status_is_validated():
    query=filters('  .*  ','confirmed')
    assert query['status']=='confirmed' and query['$or'][0]['title']['$regex']==r'\.\*'
    with pytest.raises(HTTPException): filters('','unsupported')


def test_summary_pages_are_bounded_stable_searchable_and_exclude_details(client,db_session,monkeypatch):
    tenant,headers=setup_travel(client,db_session)
    # The shared light test cursor ignores projections and compound sort. Use
    # the established Mongo mock for these query semantics in this test only.
    import mongomock
    from mongomock_motor import AsyncMongoMockClient
    from app.services import travel_booking_list
    backing=mongomock.MongoClient()
    db=backing[tenant.mongo_db_name]
    motor=AsyncMongoMockClient(mock_mongo_client=backing)
    monkeypatch.setattr(travel_booking_list.travel,'database',lambda name:motor[name])
    db['travel_bookings'].insert_many([{'_id':f'page-{i:02}','title':f'Hotel trip {i}',
        'status':'confirmed' if i%2 else 'draft','updatedAt':'2026-09-15T00:00:00Z','travelers_count':2,
        'customer_snapshot':{'name':'Customer','email':'PRIVATE'},'notes':'PRIVATE',
        'itinerary_days':[{'title':'PRIVATE'}],'travelers':[{'name':'PRIVATE'}]} for i in range(25)])
    first=client.get('/travel/bookings?summary=true&limit=10',headers=headers)
    assert first.status_code==200 and first.headers['cache-control']=='private, no-store'
    data=first.json();assert data['total']==25 and len(data['items'])==10
    assert 'PRIVATE' not in first.text and data['items'][0]['id']=='page-00'
    second=client.get('/travel/bookings?summary=true&limit=10&offset=10',headers=headers).json()
    assert not {row['id'] for row in data['items']} & {row['id'] for row in second['items']}
    filtered=client.get('/travel/bookings?summary=true&status=confirmed&q=Hotel%20trip%201',headers=headers).json()
    assert filtered['total']==6 and all(row['status']=='confirmed' for row in filtered['items'])
    assert client.get('/travel/bookings?summary=true&q=.*',headers=headers).json()['total']==0
    assert client.get('/travel/bookings/page-01',headers=headers).json()['notes']=='PRIVATE'
    assert client.get('/travel/bookings?summary=true&limit=51',headers=headers).status_code==422
    assert client.get('/travel/bookings?summary=true',headers={**headers,'x-tenant-db':'foreign'}).status_code==403
    assert client.get('/travel/bookings?summary=true').status_code==401
