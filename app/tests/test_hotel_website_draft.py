from copy import deepcopy
from bson import ObjectId
import pytest
from sqlalchemy import select
from app.tests.test_hotel_floor_settings import setup, isolated_property_database
from app.core.config import get_settings
from app.core.security import SessionContext, get_current_session
from app.db.models import UserModel
from app.db.session import get_session_factory

PATH = '/hotel/website-draft'


@pytest.fixture(autouse=True)
def scoped_content(isolated_property_database, monkeypatch):
    from app.db.hotel_scope import get_hotel_database
    from app.db import mongo
    from app.repositories import forms
    from app.repositories.kalp_hotel import room_types, amenities, gallery, nearby_places
    monkeypatch.setattr(forms, 'get_runtime_motor_database', mongo.get_runtime_motor_database)
    for module in (room_types, amenities, gallery, nearby_places):
        monkeypatch.setattr(module, 'get_runtime_motor_database', get_hotel_database)


def fixture(client, slug):
    headers, db, name = setup(client, slug)
    db['hotel_settings'].insert_one({'_id': ObjectId(), 'name': 'API Hotel', 'shortDescription': 'Saved business description',
        'phone': '0000000000', 'email': 'hotel@example.invalid', 'address': 'Test address', 'amenityIds': ['Wi-Fi (Free)']})
    db['room_types'].insert_one({'_id': ObjectId(), 'roomName': 'Deluxe', 'bedType': 'Double', 'images': ['https://example.invalid/room.jpg']})
    db['room_types'].insert_one({'_id': ObjectId(), 'roomName': 'Fixture only', 'isTest': True})
    return headers, db, name


def test_prefill_only_business_content_and_no_publication(client):
    h, db, _ = fixture(client, 'site-prefill')
    response = client.get(PATH, headers=h)
    assert response.status_code == 200, response.text
    data = response.json()
    assert data['source'] == 'business-data' and data['revision'] == 0
    assert data['publishable'] is False and data['stage'] == 'draft'
    assert response.headers['cache-control'] == 'private, no-store'
    assert response.headers['x-robots-tag'] == 'noindex, nofollow'
    document = data['document']
    assert document['brand']['name'] == 'API Hotel'
    assert [page['slug'] for page in document['pages']] == ['/', '/rooms', '/contact']
    rooms = document['pages'][1]['sections'][0]['items']
    assert [room['title'] for room in rooms] == ['Deluxe']
    assert rooms[0]['price'] == ''
    assert not any(document['features'].values())
    assert db['hotel_website_drafts'].count_documents({}) == 0
    assert db['site_release_pointers'].count_documents({}) == 0
    assert client.get(PATH).status_code == 401


def test_save_reload_theme_change_and_conflict(client):
    h, db, _ = fixture(client, 'site-save')
    document = client.get(PATH, headers=h).json()['document']
    document['brand']['name'] = 'Edited hotel'
    document['themeRevisionId'] = 'hotel-boutique'
    saved = client.put(PATH, headers=h, json={'document': document, 'expectedRevision': 0})
    assert saved.status_code == 200, saved.text
    assert saved.json()['revision'] == 1
    assert client.get(PATH, headers=h).json()['document'] == document
    assert client.put(PATH, headers=h, json={'document': document, 'expectedRevision': 0}).status_code == 409
    document['themeRevisionId'] = 'hotel-city'
    assert client.put(PATH, headers=h, json={'document': document, 'expectedRevision': 1}).json()['revision'] == 2
    assert db['hotel_settings'].find_one({})['name'] == 'API Hotel'
    assert db['site_release_pointers'].count_documents({}) == 0


def test_validation_rejects_unsafe_urls_activation_and_unknown_theme(client):
    h, _, _ = fixture(client, 'site-validation')
    document = client.get(PATH, headers=h).json()['document']
    for change in ('url', 'features', 'theme', 'duplicate'):
        edited = deepcopy(document)
        if change == 'url': edited['pages'][0]['sections'][0]['image'] = 'javascript:alert(1)'
        if change == 'features': edited['features']['payments'] = True
        if change == 'theme': edited['themeRevisionId'] = 'unreviewed-theme'
        if change == 'duplicate': edited['pages'][1]['slug'] = '/'
        response = client.put(PATH, headers=h, json={'document': edited, 'expectedRevision': 0})
        assert response.status_code == 422, response.text


def test_business_and_property_isolation(client):
    h, db, _ = fixture(client, 'site-scope')
    other, _, _ = fixture(client, 'site-other')
    with get_session_factory(get_settings().database_url)() as sql:
        sql.scalar(select(UserModel).where(UserModel.email == 'site-scope@example.test')).istenantowner = True
        sql.commit()
    db['hotel_properties'].insert_many([{'_id':'a','name':'A','enabled':True}, {'_id':'b','name':'B','enabled':True}])
    a, b = h | {'x-hotel-property-id':'a'}, h | {'x-hotel-property-id':'b'}
    document = client.get(PATH, headers=a).json()['document']
    document['brand']['name'] = 'Property A'
    assert client.put(PATH, headers=a, json={'document': document, 'expectedRevision': 0}).status_code == 200
    assert client.get(PATH, headers=b).json()['revision'] == 1
    assert client.get(PATH, headers=other).json()['document']['brand']['name'] == 'API Hotel'
    assert client.get(PATH, headers=h | {'x-hotel-property-id':'foreign'}).status_code == 200


def test_feature_off_and_frontdesk_are_denied(client):
    h, db, name = fixture(client, 'site-permissions')
    document = client.get(PATH, headers=h).json()['document']
    tenant = client.get('/platform/tenant', headers=h).json()['tenants'][0]
    session = SessionContext(user_id='frontdesk', email='desk@example.invalid', tenant_id=tenant['id'], tenant_slug='site-permissions',
        agency_id=None, role='hotel_frontdesk', tenant_db_name=name,
        permissions=['hotel.properties.read','hotel.properties.manage','publishing.pages.read','publishing.blueprints.manage'])
    client.app.dependency_overrides[get_current_session] = lambda: session
    try:
        assert client.get(PATH).status_code == 200
        assert client.put(PATH, json={'document': document, 'expectedRevision': 0}).status_code == 403
        session.permissions = ['hotel.properties.read']
        assert client.get(PATH).status_code == 403
    finally:
        client.app.dependency_overrides.pop(get_current_session, None)
    db['business_feature_controls'].insert_one({'_id':'hotel', 'flags':{'cms':False}})
    from app.services.kalp_hotel.business_features import _HOTEL_FLAGS_CACHE
    _HOTEL_FLAGS_CACHE.pop(name,None)  # Direct fixture mutation bypasses the normal save invalidation.
    assert client.get(PATH, headers=h).status_code == 403
    assert client.put(PATH, headers=h, json={'document': document, 'expectedRevision': 0}).status_code == 403


def test_form_reference_uses_existing_business_form_without_copying(client):
    h, db, _ = fixture(client, 'site-forms')
    _, other_db, _ = fixture(client, 'site-foreign-forms')
    own_id, foreign_id = ObjectId(), ObjectId()
    original = {'_id': own_id, 'name': 'Stay enquiry', 'fields': [{'name': 'email', 'type': 'email'}],
                'settings': {'recipient': 'private@example.invalid'}}
    db['forms'].insert_one(deepcopy(original))
    other_db['forms'].insert_one({'_id': foreign_id, 'name': 'Foreign form', 'fields': []})
    document = client.get(PATH, headers=h).json()['document']
    contact = next(section for page in document['pages'] for section in page['sections'] if section['type'] == 'contact')
    for form_id in (str(foreign_id), str(ObjectId())):
        contact['references'] = {'formId': form_id}
        assert client.put(PATH, headers=h, json={'document': document, 'expectedRevision': 0}).status_code == 422
    contact['references'] = {'formId': str(own_id)}
    saved = client.put(PATH, headers=h, json={'document': document, 'expectedRevision': 0})
    assert saved.status_code == 200, saved.text
    assert str(own_id) in saved.text
    assert 'private@example.invalid' not in saved.text and 'recipient' not in saved.text
    assert db['forms'].find_one({'_id': own_id}) == original
    assert db['forms'].count_documents({}) == 1
    contact['references'] = None
    assert client.put(PATH, headers=h, json={'document': document, 'expectedRevision': 1}).status_code == 200
    document['pages'][0]['sections'][0]['references'] = {'formId': str(own_id)}
    assert client.put(PATH, headers=h, json={'document': document, 'expectedRevision': 2}).status_code == 422
