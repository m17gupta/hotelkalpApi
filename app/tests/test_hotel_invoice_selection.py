from copy import deepcopy
from app.tests.test_hotel_payment_policy import fixture, record


def selection(bid, **kw):
    return dict(bookingIds=[bid],documentType='proforma',recipientKind='guest',showBusinessTaxId=True,requestKey='synthetic-selection',**kw)


def post(client,h,payload):
    return client.post('/hotel/invoices/selection',headers=h,json=payload)


def test_unconfirmed_proforma_is_persisted_idempotent_estimate_only(client,transactional_mongo):
    h,db,bid,path=fixture(client,'invoice-proforma')
    db['bookings'].update_one({'_id':bid},{'$set':{'status':'pending'}})
    before=deepcopy(db['bookings'].find_one({'_id':bid}))
    result=post(client,h,selection(bid))
    assert result.status_code==200,result.text
    doc=result.json();assert doc['status']=='proforma' and 'PROFORMA' in doc['html']
    assert doc['data']['invoice']['badge_text']=='PROFORMA INVOICE'
    assert 'PROFORMA INVOICE' in doc['html'] and 'NOT A TAX INVOICE' not in doc['html']
    assert post(client,h,selection(bid)).json()['id']==doc['id']
    assert client.get('/hotel/invoices/'+doc['id'],headers=h).json()['html']==doc['html']
    pdf=client.get('/hotel/invoices/'+doc['id']+'/pdf',headers=h)
    assert pdf.status_code==200 and pdf.content.startswith(b'%PDF-')
    assert db['bookings'].find_one({'_id':bid})==before
    for col in ('hotel_finance_events','hotel_invoice_numbers','hotel_invoice_claims','hotel_booking_advances'):
        assert db[col].count_documents({})==0
    assert client.post('/hotel/invoices/'+doc['id']+'/issue',headers=h,json={'source_hash':doc['sourceHash'],'confirm_net_charges':True}).status_code==409
    linked=client.get(path+'/invoices',headers=h).json()['items'];assert linked[0]['id']==doc['id']
    assert client.get('/hotel/workspace/mobile/bookings',headers=h).json()['items'][0]['hasInvoice'] is True
    assert client.get(path+'/payment-summary',headers=h).json()['status']=='unpaid'


def test_final_separate_from_proforma_payment_gate_claims_and_reload(client,transactional_mongo):
    h,db,bid,path=fixture(client,'invoice-selection-final')
    proforma=post(client,h,selection(bid)).json()
    payload=selection(bid);payload['documentType']='tax_invoice'
    result=post(client,h,payload);assert result.status_code==200,result.text
    doc=result.json();endpoint='/hotel/invoices/'+doc['id']+'/issue'
    body={'source_hash':doc['sourceHash'],'confirm_net_charges':True}
    assert client.post(endpoint,headers=h,json=body).status_code==409
    assert db['hotel_invoice_numbers'].count_documents({})==0
    record(client,h,path,10000,'selection-receipt')
    issued=client.post(endpoint,headers=h,json=body);assert issued.status_code==200,issued.text
    assert client.post(endpoint,headers=h,json=body).json()['number']==issued.json()['number']
    assert db['hotel_finance_events'].count_documents({})==1
    assert client.get('/hotel/invoices/'+proforma['id'],headers=h).json()['html']==proforma['html']
    docs=client.get(path+'/invoices',headers=h).json()['items'];assert len(docs)==2
    assert {d['status'] for d in docs}=={'proforma','issued'}
    assert client.get(path+'/payment-summary',headers=h).json()['canCheckout']


def test_combined_bookings_share_one_claimed_invoice_and_source_lines(client,transactional_mongo):
    h,db,bid,path=fixture(client,'invoice-selection-club')
    second=deepcopy(db['bookings'].find_one({'_id':bid}));second['_id']='second-selection-booking';second['bookingRef']='SECOND'
    db['bookings'].insert_one(second);bid2=second['_id'];path2='/hotel/workspace/mobile/bookings/'+bid2
    payload=selection(bid);payload.update(bookingIds=[bid,bid2],documentType='tax_invoice')
    draft=post(client,h,payload);assert draft.status_code==200,draft.text
    doc=draft.json();assert doc['data']['invoice']['totals']['total_payable']==200
    assert {r['sourceBookingId'] for r in doc['data']['invoice']['items']}=={bid,bid2}
    record(client,h,path,10000,'first-club-receipt');record(client,h,path2,10000,'second-club-receipt')
    issued=client.post('/hotel/invoices/'+doc['id']+'/issue',headers=h,json={'source_hash':doc['sourceHash'],'confirm_net_charges':True})
    assert issued.status_code==200,issued.text
    for b,p in ((bid,path),(bid2,path2)):
        assert db['hotel_invoice_claims'].find_one({'_id':b})['invoiceId']==doc['id']
        assert client.get(p+'/payment-summary',headers=h).json()['canCheckout']
        assert client.get(p+'/invoices',headers=h).json()['items'][0]['id']==doc['id']
        assert client.post('/hotel/booking-invoices/'+b,headers=h).status_code==409
    assert db['hotel_finance_events'].count_documents({'invoiceId':doc['id']})==2
    summary=client.get('/hotel/invoices/'+doc['id']+'/payment-summary',headers=h).json()
    assert summary['status']=='paid' and summary['paidMinor']==20000 and summary['balanceMinor']==0
    assert len(summary['sources'])==1
    assert issued.json()['data']['invoice']['payment']['view']=='snapshot'
    assert issued.json()['data']['invoice']['payment']['paidMinor']==20000


def test_company_snapshot_tax_visibility_and_incompatible_selection(client,transactional_mongo):
    h,db,bid,path=fixture(client,'invoice-selection-company')
    company={'_id':'mobile-company-selection','recordType':'organization','name':'Synthetic Legal Company','addressLine1':'Office 1',
             'city':'Fixture city','country':'IN','taxId':'TEST-GSTIN','active':True,'revision':1}
    db['business_crm_contacts'].insert_one(company)
    p=selection(bid);p.update(recipientKind='company',companyId=company['_id'])
    result=post(client,h,p);assert result.status_code==200,result.text
    doc=result.json();assert doc['data']['invoice']['client']['name']==company['name']
    assert doc['data']['invoice']['stay']['guest_name']=='Synthetic Guest'
    db['business_crm_contacts'].update_one({'_id':company['_id']},{'$set':{'name':'Changed legal name'}})
    assert client.get('/hotel/invoices/'+doc['id'],headers=h).json()['data']['invoice']['client']['name']==company['name']
    db['document_settings'].update_one({'_id':'billing'},{'$set':{'gstin':'TEST-ISSUER','taxes.hotel.enabled':True,'taxes.hotel.cgst_rate':9,'taxes.hotel.sgst_rate':9}})
    p.update(requestKey='hidden-registration',showBusinessTaxId=False)
    hidden=post(client,h,p);assert hidden.status_code==200,hidden.text
    assert hidden.json()['data']['invoice']['tax']['enabled'] is True
    assert hidden.json()['data']['invoice']['totals']['total_payable']==118
    assert hidden.json()['data']['business']['gstin']==''
    p['documentType']='tax_invoice';assert post(client,h,p).status_code==422
    p['bookingIds']=[bid,'missing-other-property'];assert post(client,h,p).status_code==404
    p['bookingIds']=[bid,bid];assert post(client,h,p).status_code==422
    assert client.get(path+'/invoices').status_code in (401,403)


def test_stale_review_and_changed_tax_or_customer_do_not_silently_save(client,transactional_mongo):
    h,db,bid,path=fixture(client,'invoice-selection-stale')
    p=selection(bid)
    preview=client.post('/hotel/invoices/selection/preview',headers=h,json=p)
    assert preview.status_code==200,preview.text
    db['bookings'].update_one({'_id':bid},{'$set':{'guestName':'Changed guest'}})
    result=post(client,h,p|{'expectedSourceHash':preview.json()['sourceHash']})
    assert result.status_code==409,result.text
    assert db['hotel_invoices'].count_documents({})==0
    second=deepcopy(db['bookings'].find_one({'_id':bid}));second['_id']='other-payer';second['guestName']='Different guest'
    db['bookings'].insert_one(second)
    assert post(client,h,p|{'bookingIds':[bid,second['_id']]}).status_code==422
    db['bookings'].update_one({'_id':second['_id']},{'$set':{'currency':'USD'}})
    assert post(client,h,p|{'bookingIds':[bid,second['_id']]}).status_code==422


def test_invoice_search_matches_saved_number_payer_and_booking_with_literal_input(client):
    h,db,bid,path=fixture(client,'invoice-search')
    for identity,number,payer in [('one','INV[1]','Example Guest'),('two','INV-2','Example Company')]:
        db['hotel_invoices'].insert_one({'_id':identity,'status':'issued','sourceType':'manual','number':number,'bookingIds':[bid],
            'data':{'currency':{'code':'INR'},'invoice':{'client':{'name':payer},'totals':{'total_payable':100}}},'html':'<p>Test document</p>'})
    endpoint='/hotel/workspace/mobile/invoices'
    for text, expected in [('[1]',{'one'}),('example guest',{'one'}),('COMPANY',{'two'}),(bid,{'one','two'}),('.*',set())]:
        response=client.get(endpoint,headers=h,params={'search':text})
        assert response.status_code==200,response.text
        assert {item['id'] for item in response.json()['items']}==expected
        assert response.json()['total']==len(expected)
    page=client.get(endpoint,headers=h,params={'search':'Example','limit':1}).json()
    assert len(page['items'])==1 and page['total']==2
    assert client.get(endpoint,headers=h,params={'search':'x'*121}).status_code==422
