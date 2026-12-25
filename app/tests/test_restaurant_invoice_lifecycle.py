"""Authenticated Restaurant contracts, isolated databases, no real money or email."""
from copy import deepcopy
from email import policy
from email.parser import BytesParser
import pytest

from sqlalchemy import select

from app.core.config import get_settings
from app.db.models import BusinessAllocationModel, TenantModel
from app.db.mongo import build_runtime_database_name, get_runtime_mongo_database
from app.db.session import get_session_factory
from app.services.billing_defaults import BillingSettings
from app.tests.support import login, provision_tenant


def setup_restaurant(client, suffix='base'):
    slug = 'invoice-standalone-restaurant-'+suffix
    provision_tenant(client, tenant_slug=slug, vertical_packs=['commerce'], bypass_onboarding_gate=True)
    with get_session_factory(get_settings().database_url)() as control:
        tenant = control.scalar(select(TenantModel).where(TenantModel.slug == slug))
        tid = tenant.id
        allocation = control.get(BusinessAllocationModel, tid)
        if allocation is None:
            allocation = BusinessAllocationModel(tenant_id=tid,primary_vertical='commerce',updated_by='fixture')
            control.add(allocation)
        allocation.modules_json = {'restaurant.workspace': True}
        allocation.features_json = {f'restaurant.{key}': True for key in ('orders', 'menu', 'tables')}
        control.commit()
    headers = {'Authorization': 'Bearer '+login(client, email=slug+'@example.test', tenant_slug=slug)}
    db = get_runtime_mongo_database(get_settings(), database_name=build_runtime_database_name(get_settings(), tenant_slug=slug))
    db['business_blueprints_v2'].delete_many({})
    db['business_blueprints_v2'].insert_one({'_id':'fixture-brand','tenant':{'id':str(tid)},'business':{
        'name':'Synthetic Restaurant','contact':{'addressLine1':'Fixture address','city':'Fixture city','email':'brand@example.invalid'},
        'legal':{'registrationCountry':'IN'}},'localization':{'defaultCurrency':'INR','timezone':'Asia/Kolkata'}})
    settings = BillingSettings().model_dump()
    settings.update(logoMode='none', taxChoicesConfirmed={k:True for k in ('hotel','food','general')})
    settings['templates']['food'] = 'default:invoice-food:light:v4'
    db['document_settings'].replace_one({'_id':'billing'}, {'_id':'billing',**settings}, upsert=True)
    return headers, db, tid


@pytest.mark.parametrize('template_id', ['default:invoice-food:light:v4', 'default:invoice-food:creative:v7'])
def test_restaurant_without_hotel_order_receipts_invoice_pdf_and_email_draft(client, transactional_mongo, tmp_path, template_id):
    h, db, tid = setup_restaurant(client, template_id.rsplit(':',1)[-1])
    from app.tests.test_invoice_design_signatures import pen_image
    db['document_settings'].update_one({'_id':'billing'}, {'$set':{'templates.food':template_id,
        'signature':{'enabled':True, 'signerName':'Fixture signer', 'imageData':pen_image()}}})
    base = '/restaurant/v1'
    cap = client.get(base+'/capabilities', headers=h)
    assert cap.status_code == 200, cap.text
    assert cap.json()['enabled'] and not cap.json()['permissions']['roomOrders']
    assert client.get(base+'/rooms', headers=h).status_code == 403
    menu = client.put(base+'/menu/menu-tea-fixture', headers=h, json={
        'revision':0,'requestKey':'menu-tea-fixture','name':'Tea <special>','kind':'kitchen','category':'Drinks',
        'description':'Fixture only','unit':'cup','currency':'INR','rateMinor':5000,'active':True})
    assert menu.status_code == 200, menu.text
    payload = {'requestKey':'restaurant-fixture-order','target':'takeaway','source':'zomato',
               'externalReference':'FIXTURE-EXTERNAL','guest':'Synthetic Customer','email':'guest@example.invalid',
               'lines':[{'itemId':'menu-tea-fixture','quantity':2}]}
    assert client.post(base+'/orders/quote', headers=h, json=payload|{'email':'invalid address'}).status_code == 422
    quote = client.post(base+'/orders/quote', headers=h, json=payload)
    assert quote.status_code == 200, quote.text
    payload['quoteHash'] = quote.json()['quoteHash']
    created = client.post(base+'/orders', headers=h, json=payload)
    assert created.status_code == 201, created.text
    order = created.json(); path = base+'/orders/'+order['id']
    assert not order.get('bookingId')
    assert client.post(base+'/orders',headers=h,json=payload).json()['id'] == order['id']
    assert db['bookings'].count_documents({}) == 0 and db['hotel_settings'].count_documents({}) == 0
    initial = client.get(path+'/billing',headers=h).json()
    assert initial['receivedMinor'] == 0 and initial['balanceMinor'] == 10000
    assert initial['invoiceReady'], initial
    assert client.post(path+'/invoice',headers=h,json={'sourceHash':initial['sourceHash']}).status_code == 409
    assert client.get(path+'/print?kind=invoice',headers=h).status_code == 409
    assert 'not an invoice or payment receipt' in client.get(path+'/print',headers=h).json()['html']
    for amount, key in ((4000,'partial-receipt-fixture'),(6000,'full-receipt-fixture')):
        state = client.get(path+'/billing',headers=h).json()
        receipt = {'requestKey':key,'amountMinor':amount,'currency':'INR','method':'cash','reference':'',
                   'received':True,'note':'Isolated fixture','expectedRevision':state['revision'],'sourceHash':state['sourceHash']}
        result = client.post(path+'/receipts',headers=h,json=receipt)
        assert result.status_code == 200, result.text
        assert client.post(path+'/receipts',headers=h,json=receipt).json()['receivedMinor'] == result.json()['receivedMinor']
        assert client.post(path+'/receipts',headers=h,json=receipt|{'amountMinor':1}).status_code == 409
    paid = client.get(path+'/billing',headers=h).json()
    assert paid['canIssue'] and paid['balanceMinor'] == 0
    assert client.post(path+'/invoice',headers=h,json={'sourceHash':'stale'}).status_code == 409
    issued = client.post(path+'/invoice',headers=h,json={'sourceHash':paid['sourceHash']})
    assert issued.status_code == 200, issued.text
    doc = issued.json()
    assert doc['status'] == 'issued' and doc['data']['invoice']['billing_kind'] == 'food'
    assert doc['data']['invoice']['client']['email'] == 'guest@example.invalid'
    assert doc['data']['invoice']['totals']['total_payable'] == 100
    assert client.post(path+'/invoice',headers=h,json={'sourceHash':paid['sourceHash']}).json()['number'] == doc['number']
    stored = deepcopy(db['hotel_invoices'].find_one({'_id':doc['id']}))
    printed_html = client.get(path+'/print?kind=invoice',headers=h).json()['html']
    assert 'Signature of Fixture signer' in printed_html
    assert 'Signature of Fixture signer' not in client.get(path+'/print',headers=h).json()['html']
    db['hotel_service_catalog'].update_one({'_id':'menu-tea-fixture'}, {'$set':{'rateMinor':999999}})
    db['document_settings'].update_one({'_id':'billing'}, {'$set':{'taxes.food.enabled':True,'taxes.food.igst_rate':18}})
    for width in (58,80):
        printed = client.get(path+f'/pdf?kind=invoice&width={width}',headers=h)
        assert printed.status_code == 200, printed.text[:200]
        assert printed.content.startswith(b'%PDF-') and b'%%EOF' in printed.content[-1024:]
        assert printed.headers['cache-control'] == 'private, no-store'
        (tmp_path/f'restaurant-{width}.pdf').write_bytes(printed.content)
    assert db['hotel_invoices'].find_one({'_id':doc['id']}) == stored
    assert db['hotel_invoices'].count_documents({}) == 1 and db['hotel_finance_events'].count_documents({}) == 2
    assert client.get(path+'/pdf?width=60',headers=h).status_code == 422
    assert client.get(path+'/pdf').status_code in (401,403)
    assert client.get(path+'/pdf',headers=h|{'x-tenant-db':'foreign'}).status_code == 403
    # The current email surface exports a reviewable MIME draft, it does not send.
    # Supplying the saved template here tests the generic export contract only;
    # there is currently no order-bound email action that obtains it for users.
    export = {'html':stored['templateHtml'],'data':doc['data'],'name':doc['number']+'\r\nBcc: injected', 'recipient':'guest@example.invalid'}
    mail = client.post('/cms/proposal-builder/billing/email-draft',headers=h,json=export)
    assert mail.status_code == 200, mail.text[:200]
    message = BytesParser(policy=policy.default).parsebytes(mail.content)
    assert message['X-Unsent'] == '1' and message['To'] == export['recipient']
    assert message['Bcc'] is None and '\n' not in str(message['Subject'])
    attachment = list(message.iter_attachments())
    assert len(attachment) == 1 and attachment[0].get_content_type() == 'application/pdf'
    assert attachment[0].get_payload(decode=True).startswith(b'%PDF-')
    (tmp_path/'restaurant-email-draft.eml').write_bytes(mail.content)
    assert client.post('/cms/proposal-builder/billing/email-draft',headers=h,json=export|{'recipient':'a@b.test\r\nBcc: a@b.test'}).status_code == 422
    with get_session_factory(get_settings().database_url)() as control:
        allocation = control.get(BusinessAllocationModel,tid)
        allocation.modules_json = {'restaurant.workspace':False}
        control.commit()
    for endpoint in ('/billing','/print','/pdf'):
        assert client.get(path+endpoint,headers=h).status_code == 403
    assert client.post(path+'/invoice',headers=h,json={'sourceHash':paid['sourceHash']}).status_code == 403
    assert db['hotel_invoices'].find_one({'_id':doc['id']}) == stored


@pytest.mark.parametrize('template_id', [None, 'default:invoice-hotel:business:v7'])
def test_booking_invoice_email_draft_uses_booking_document_without_sending(client, transactional_mongo, tmp_path, template_id):
    from app.tests.test_hotel_payment_policy import fixture, record
    h, db, bid, path = fixture(client,'booking-email-draft-'+('v7' if template_id else 'legacy'))
    if template_id:
        from app.tests.test_invoice_design_signatures import pen_image
        db['document_settings'].update_one({'_id':'billing'}, {'$set':{'templates.hotel':template_id,
            'signature':{'enabled':True,'signerName':'Booking fixture signer','imageData':pen_image()}}})
    url = '/hotel/booking-invoices/'+bid
    draft = client.post(url,headers=h).json()
    record(client,h,path,10000,'booking-email-full-payment')
    issued = client.post(url+'/finalize',headers=h,json={'sourceHash':draft['sourceHash'],'confirmNetCharges':True})
    assert issued.status_code == 200, issued.text
    stored = deepcopy(db['hotel_invoices'].find_one({'_id':bid}))
    export = {'html':stored['templateHtml'],'data':stored['data'],'name':issued.json()['number'], 'recipient':'fixture@example.invalid'}
    result = client.post('/cms/proposal-builder/billing/email-draft',headers=h,json=export)
    assert result.status_code == 200, result.text[:200]
    message = BytesParser(policy=policy.default).parsebytes(result.content)
    assert message['X-Unsent'] == '1' and message['To'] == export['recipient']
    attachment = list(message.iter_attachments())[0].get_payload(decode=True)
    from io import BytesIO
    from pypdf import PdfReader
    text = '\n'.join(page.extract_text() for page in PdfReader(BytesIO(attachment)).pages)
    assert 'Synthetic Guest' in text and issued.json()['number'] in text
    assert 'Room charge' in text or 'Fixture room' in text
    (tmp_path/'booking-email-draft.eml').write_bytes(result.content)
    (tmp_path/'booking-email-attachment.pdf').write_bytes(attachment)
    assert db['hotel_invoices'].find_one({'_id':bid}) == stored
    assert client.post('/cms/proposal-builder/billing/email-draft',json=export).status_code in (401,403)
