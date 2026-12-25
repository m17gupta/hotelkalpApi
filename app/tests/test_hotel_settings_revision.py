import asyncio
from copy import deepcopy
from unittest.mock import patch
import pytest
from app.tests.test_hotel_payment_policy import fixture
from app.services.billing_defaults import BillingSettings
from app.services.kalp_hotel.order_numbering import OrderNumbering, next_reference, read, validate
from fastapi import HTTPException


def test_three_document_choices_use_explicit_tax_and_saved_decimal_rates(client):
    h,db,bid,_=fixture(client,'invoice-three-types')
    endpoint='/cms/proposal-builder/billing/settings'
    data=client.get(endpoint,headers=h).json()['data']
    data['gstin']='SYNTHETIC-GST'
    data['taxes']['hotel'].update(enabled=True,cgst_rate=2.5,sgst_rate=2.5)
    data['taxChoicesConfirmed']['hotel']=True
    data['hotelNumbering']={'fiscalYear':'2026-27','gst':{'prefix':'TAX','lastIssued':41},'regular':{'prefix':'BILL','lastIssued':7}}
    result=client.put(endpoint,headers=h,json=data);assert result.status_code==200,result.text
    saved=client.get(endpoint,headers=h).json()['data']
    assert saved['taxes']['hotel']['cgst_rate']==2.5
    assert saved['hotelNumbering']['gst']['lastIssued']==41
    before=deepcopy(db['bookings'].find_one({'_id':bid}))
    for kind,total,enabled in [('proforma',105,True),('tax_invoice',105,True),('without_tax',100,False)]:
        payload={'bookingIds':[bid],'documentType':kind,'taxEnabled':None if kind=='proforma' else enabled,'showBusinessTaxId':kind!='without_tax','requestKey':'three-types-'+kind}
        response=client.post('/hotel/invoices/selection/preview',headers=h,json=payload)
        assert response.status_code==200,response.text
        doc=response.json();assert doc['data']['invoice']['totals']['total_payable']==total
        assert doc['data']['invoice']['tax']['enabled'] is enabled
        if kind=='without_tax':
            assert not doc['data']['business'].get('gstin') and not doc['data']['business'].get('tax_id')
            assert 'SYNTHETIC-GST' not in doc['html']
    assert db['bookings'].find_one({'_id':bid})==before
    assert db['hotel_invoice_numbers'].count_documents({})==0


def test_order_prefix_sequence_concurrency_and_business_authority():
    from app.db.hotel_scope import PropertyDatabase
    async def scenario():
        mongo=pytest.importorskip('mongomock_motor').AsyncMongoMockClient()
        raw=mongo['order_series'];a=PropertyDatabase(raw,{'id':'one','database':raw.name});b=PropertyDatabase(raw,{'id':'two','database':raw.name})
        setup={'kitchen':{'prefix':'FOOD','lastIssued':40},'service':{'prefix':'SERV','lastIssued':8}}
        await a['document_settings'].insert_one({'_id':'billing','orderNumbering':setup})
        results=await asyncio.gather(*[next_reference(a,[{'kind':'kitchen'}],str(i)) for i in range(5)])
        assert len(set(results))==5 and set(results)=={f'FOOD-{n:06d}' for n in range(41,46)}
        assert await next_reference(b,[{'kind':'kitchen'}],'different-property')=='FOOD-000046'
        assert await next_reference(a,[{'kind':'service'}],'service')=='SERV-000009'
        with pytest.raises(HTTPException):await validate(a,OrderNumbering.model_validate(setup))
        saved=await read(a,deepcopy(setup));assert saved['kitchen']['lastIssued']==46
        saved['kitchen']['prefix']='CAFE'
        await a['document_settings'].update_one({'_id':'billing'},{'$set':{'orderNumbering':saved}})
        assert await next_reference(a,[{'kind':'kitchen'}],'next')=='CAFE-000047'
        other=mongo['another_business']
        await other['document_settings'].insert_one({'_id':'billing','orderNumbering':setup})
        assert await next_reference(other,[{'kind':'kitchen'}],'separate-business')=='FOOD-000041'
    asyncio.run(scenario())


def test_platform_admin_property_authority_does_not_leak_into_role_preview():
    from types import SimpleNamespace
    from app.core.hotel_property_access import property_administrator
    for role in ['platform_admin','platform_owner','super_admin']:
        assert property_administrator(None,SimpleNamespace(role=role,role_context_role=None))
        assert not property_administrator(None,SimpleNamespace(role=role,role_context_role='hotel_frontdesk'))
