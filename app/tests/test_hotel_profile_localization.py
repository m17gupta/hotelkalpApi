"""Canonical Business Profile locale reaches Hotel without duplicate writes."""
import asyncio
from copy import deepcopy
from datetime import UTC, date, datetime

import pytest
from fastapi import HTTPException
from mongomock_motor import AsyncMongoMockClient
from pymongo.errors import ServerSelectionTimeoutError

from app.services import brand_assets
from app.services.kalp_hotel import booking_times, hotel_settings, mobile_metrics, mobile_operations


@pytest.fixture
def locale_store(monkeypatch):
    mongo = AsyncMongoMockClient()
    database = mongo['locale-fixture']
    original = brand_assets.business_document

    async def registered_document(db):
        # Exercise the shared resolver with the already authenticated identity;
        # this unit fixture does not need a SQL control-plane connection.
        return await original(db, tenant_id='hotel-one')

    monkeypatch.setattr(hotel_settings, 'business_document', registered_document)
    monkeypatch.setattr(hotel_settings, 'get_hotel_database', lambda *_a, **_k: database)
    monkeypatch.setattr(hotel_settings.repo, 'get_runtime_motor_database', lambda *_a, **_k: database)
    monkeypatch.setattr(mobile_operations, 'database', lambda _name: database)
    return database


async def seed(database, localization, legacy='Europe/London'):
    await database['business_blueprints_v2'].insert_one({
        'tenant': {'id': 'hotel-one'}, 'localization': localization,
    })
    if legacy is not None:
        await database['hotel_settings'].insert_one({'_id': 'business', 'name': 'Synthetic Hotel', 'timezone': legacy})


def test_canonical_locale_projects_into_settings_summary_and_local_day_without_writes(locale_store):
    async def scenario():
        await seed(locale_store, {'defaultCurrency': 'INR', 'timezone': 'Asia/Kolkata'})
        await locale_store['business_blueprints_v2'].insert_one({
            'tenant': {'id': 'foreign'}, 'localization': {'timezone': 'America/New_York'},
        })
        legacy_before = await locale_store['hotel_settings'].find_one({})
        canonical_before = await locale_store['business_blueprints_v2'].find_one({'tenant.id': 'hotel-one'})
        profile = await hotel_settings.get_first(locale_store.name)
        assert profile['timezone'] == 'Asia/Kolkata'
        assert profile['timezoneSource'] == 'business_blueprint_v2'
        assert profile['timezoneLegacyConflict'] is True
        summary = await mobile_operations.summary(locale_store.name, date(2026, 12, 8), set())
        assert summary['timezone'] == 'Asia/Kolkata' and summary['timezoneConfigured'] is True
        assert 'configurationIssues' not in summary
        name, zone = await mobile_metrics.timezone(locale_store.name)
        assert name == 'Asia/Kolkata'
        assert datetime(2026, 12, 7, 18, 30, tzinfo=UTC).astimezone(zone).date() == date(2026, 12, 8)
        assert await locale_store['hotel_settings'].find_one({}) == legacy_before
        assert await locale_store['business_blueprints_v2'].find_one({'tenant.id': 'hotel-one'}) == canonical_before
    asyncio.run(scenario())


@pytest.mark.parametrize('localization,expected,source', [
    ({}, 'Europe/London', 'hotel_settings_legacy'),
    ({'timezone': ''}, '', 'business_blueprint_v2'),
    ({'timezone': None}, '', 'business_blueprint_v2'),
])
def test_only_absent_canonical_field_uses_legacy_timezone(locale_store, localization, expected, source):
    async def scenario():
        await seed(locale_store, localization)
        profile = await hotel_settings.get_first(locale_store.name)
        assert profile['timezone'] == expected and profile['timezoneSource'] == source
        summary = await mobile_operations.summary(locale_store.name, date(2026, 12, 8), set())
        assert summary['timezoneConfigured'] is bool(expected)
        if not expected:
            assert summary['timezone'] == 'UTC'  # Existing compatibility view is explicitly unconfigured.
            issue = summary['configurationIssues'][0]
            assert issue['contractVersion'] == 'hotel.configuration-issue.v1'
            assert issue['reason'] == 'missing_configuration' and issue['field'] == 'localization.timezone'
            assert 'Business Profile' in issue['nextAction']
    asyncio.run(scenario())


def test_canonical_profile_does_not_require_or_create_hotel_settings(locale_store):
    async def scenario():
        await seed(locale_store, {'timezone': 'Asia/Kolkata'}, legacy=None)
        profile = await hotel_settings.get_first(locale_store.name)
        assert profile['timezone'] == 'Asia/Kolkata' and 'createdAt' not in profile
        assert await hotel_settings.upsert(locale_store.name, {'timezone': 'Asia/Kolkata'}) == profile
        assert await locale_store['hotel_settings'].count_documents({}) == 0
    asyncio.run(scenario())


def test_timed_reservations_use_canonical_timezone_and_keep_explicit_booking_timezone(locale_store):
    async def scenario():
        await seed(locale_store, {'timezone': 'Asia/Kolkata'})
        booking = {'check_in': '2026-12-08', 'check_out': '2026-12-08',
                   'arrival_time': '10:00', 'departure_time': '18:00', 'room_number': '101'}
        normalized = await booking_times.normalize_times(locale_store.name, booking)
        assert normalized['booking_timezone'] == 'Asia/Kolkata'
        assert normalized['arrival_at'] == '2026-12-08T04:30:00+00:00'
        await locale_store['business_blueprints_v2'].update_one({}, {'$set': {'localization.timezone': 'Wrong/Zone'}})
        historical = await booking_times.normalize_times(locale_store.name, booking | {'booking_timezone': 'UTC'})
        assert historical['booking_timezone'] == 'UTC'
        assert historical['arrival_at'] == '2026-12-08T10:00:00+00:00'
    asyncio.run(scenario())


def test_legacy_write_still_works_when_canonical_field_is_absent(locale_store):
    async def scenario():
        await seed(locale_store, {})
        saved = await hotel_settings.upsert(locale_store.name, {'timezone': 'UTC'})
        assert saved['timezone'] == 'UTC' and saved['timezoneSource'] == 'hotel_settings_legacy'
        assert (await locale_store['business_blueprints_v2'].find_one({}))['localization'] == {}
    asyncio.run(scenario())


@pytest.mark.parametrize('localization', [False, [], 'invalid'])
def test_malformed_canonical_localization_is_invalid_not_absent(locale_store, localization):
    async def scenario():
        await seed(locale_store, localization)
        with pytest.raises(HTTPException) as error:
            await hotel_settings.get_first(locale_store.name)
        assert error.value.status_code == 409
        assert error.value.detail['reason'] == 'invalid_configuration'
    asyncio.run(scenario())


@pytest.mark.parametrize('value', ['Wrong/Zone', 0, False])
def test_invalid_canonical_timezone_never_uses_legacy_or_looks_missing(locale_store, value):
    async def scenario():
        await seed(locale_store, {'timezone': value})
        with pytest.raises(HTTPException) as error:
            await mobile_operations.summary(locale_store.name, None, set())
        assert error.value.status_code == 409
        assert error.value.detail['reason'] == 'invalid_configuration'
    asyncio.run(scenario())


def test_old_client_cannot_receive_success_for_an_ignored_timezone_edit(locale_store):
    async def scenario():
        await seed(locale_store, {'timezone': 'Asia/Kolkata'})
        before = await locale_store['hotel_settings'].find_one({})
        for action in (hotel_settings.create, hotel_settings.upsert):
            with pytest.raises(HTTPException) as error:
                await action(locale_store.name, {'timezone': 'UTC', 'name': 'Must not save'})
            assert error.value.status_code == 409
            assert error.value.detail['code'] == 'BUSINESS_PROFILE_TIMEZONE_AUTHORITATIVE'
            assert await locale_store['hotel_settings'].find_one({}) == before
        saved = await hotel_settings.upsert(locale_store.name, {'timezone': 'Asia/Kolkata', 'name': 'Updated Hotel'})
        assert saved['timezone'] == 'Asia/Kolkata' and saved['name'] == 'Updated Hotel'
        assert (await locale_store['hotel_settings'].find_one({}))['timezone'] == 'Europe/London'
        assert saved['timezoneLegacyConflict'] is True
    asyncio.run(scenario())


def test_dependency_failure_is_sanitized_and_never_becomes_missing(locale_store, monkeypatch):
    async def failed(_database):
        raise ServerSelectionTimeoutError('sensitive connection details')

    async def scenario():
        await seed(locale_store, {'timezone': 'Asia/Kolkata'})
        before = await locale_store['hotel_settings'].find_one({})
        monkeypatch.setattr(hotel_settings, 'business_document', failed)
        for action in (lambda: hotel_settings.get_first(locale_store.name),
                       lambda: hotel_settings.upsert(locale_store.name, {'timezone': 'UTC'}),
                       lambda: hotel_settings.upsert(locale_store.name, {'name': 'Must not save'})):
            with pytest.raises(HTTPException) as error:
                await action()
            assert error.value.status_code == 503
            assert error.value.detail['reason'] == 'dependency_unavailable'
            assert 'sensitive' not in str(error.value.detail)
        assert await locale_store['hotel_settings'].find_one({}) == before
    asyncio.run(scenario())


def test_business_profile_save_readback_and_hotel_contract(client):
    from app.tests.test_hotel_floor_settings import setup
    headers, database, _ = setup(client, 'locale-http')
    profile = client.get('/mobile/business', headers=headers).json()
    version = profile['version']
    patch = {'version': version, 'initialize': version is None, 'defaultCurrency': 'INR', 'timezone': 'Asia/Kolkata'}
    result = client.patch('/mobile/business', headers=headers, json=patch)
    assert result.status_code == 200, result.text
    assert client.get('/mobile/business', headers=headers).json()['localization']['defaultCurrency'] == 'INR'
    before = deepcopy(list(database['hotel_settings'].find({})))
    for prefix in ('/hotel',):
        settings = client.get(prefix + '/hotel-settings', headers=headers)
        assert settings.status_code == 200, settings.text
        assert settings.json()['timezone'] == 'Asia/Kolkata'
        summary = client.get(prefix + '/workspace/mobile/summary', headers=headers)
        assert summary.status_code == 200, summary.text
        assert summary.json()['timezoneConfigured'] is True and summary.json()['timezone'] == 'Asia/Kolkata'
        assert summary.json()['propertyId'] is None
        for changed in ('UTC', '', None):
            denied = client.put(prefix + '/hotel-settings', headers=headers, json={'timezone': changed})
            assert denied.status_code == 409 and denied.json()['detail']['reason'] == 'canonical_setting'
    assert list(database['hotel_settings'].find({})) == before
    assert client.get('/hotel/hotel-settings', headers=headers | {'x-tenant-db': 'foreign'}).status_code == 403
    assert client.get('/hotel/workspace/mobile/summary').status_code in (401, 403)
    schema = client.app.openapi()
    summary_schema = schema['paths']['/hotel/workspace/mobile/summary']['get']['responses']['200']['content']['application/json']['schema']
    assert summary_schema['$ref'].endswith('/HotelMobileSummary')
    assert schema['components']['schemas']['HotelConfigurationIssue']['properties']['field']['const'] == 'localization.timezone'
    assert 'timezoneSource' in schema['components']['schemas']['HotelSettingsResponse']['properties']
    errors = schema['components']['schemas']['HotelConfigurationError']['properties']['detail']['anyOf']
    assert {'type': 'string'} in errors  # Existing non-configuration failures remain valid.
    assert any(item.get('$ref', '').endswith('/HotelConfigurationIssue') for item in errors)
