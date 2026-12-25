from datetime import date
import asyncio
import pytest
from fastapi import HTTPException
from app.services.kalp_hotel.booking_report import summarize

START=date(2027,4,1);END=date(2027,5,1)
def row(identity,start,end,status='confirmed',**extra):
    return {'_id':identity,'checkIn':start,'checkOut':end,'status':status,**extra}

def test_spanning_month_departure_boundary_and_cancelled_stays():
    data=summarize([row('span','2027-03-20','2027-05-02'),row('departure','2027-03-30','2027-04-01','checked_out'),
        row('pending','2027-04-10','2027-04-12','pending'),row('cancel','2027-04-10','2027-04-12','cancelled'),
        row('next','2027-05-01','2027-05-03')],[],START,END)
    assert data['summary']=={'bookings':4,'arrivals':1,'departures':2,'committedRoomNights':30,'pendingRoomNights':2,'cancelledOrRejected':1,'unknownStatus':0}
    assert sum(day['committedRoomNights'] for day in data['daily'])==30
    assert next(item for item in data['items'] if item['id']=='departure')['roomNights']==0

def test_sample_invalid_unknown_status_and_current_room_inventory_are_explicit():
    data=summarize([row('sample','2027-04-01','2027-04-03',sample_data=True),row('bad','invalid','invalid'),
        row('unknown','2027-04-01','2027-04-03','unrecognized'),row('done','2027-04-01','2027-04-03','checked-out',guestName='PRIVATE')],
        [{'_id':'active'},{'_id':'off','isActive':False},{'_id':'sample','isTest':True}],START,END)
    assert data['summary']['committedRoomNights']==2 and data['summary']['unknownStatus']==1
    assert data['invalidDateRecords']==1 and data['currentRegisteredRooms']==1
    assert 'PRIVATE' not in str(data)

def test_group_provenance_uses_scoped_group_record_and_leap_year():
    data=summarize([row('room','2028-02-01','2028-03-01',groupId='group')],[],date(2028,2,1),date(2028,3,1),[{'_id':'group','travelBookingId':'trip'}])
    assert data['summary']['committedRoomNights']==29 and data['items'][0]['source']=='Travel-linked'

@pytest.mark.parametrize('end',[date(2027,4,1),date(2027,3,31),date(2028,1,1)])
def test_empty_negative_and_unbounded_periods_rejected(end):
    with pytest.raises(HTTPException): summarize([],[],START,end)


def test_persisted_projection_excludes_both_enquiry_flags_but_counts_unpaid_commitment(monkeypatch):
    from mongomock_motor import AsyncMongoMockClient
    from app.services.kalp_hotel import booking_report
    database = AsyncMongoMockClient()['booking-report-enquiry-fixture']
    monkeypatch.setattr(booking_report, 'get_settings', lambda: None)
    monkeypatch.setattr(booking_report, 'get_hotel_database', lambda *_args, **_kwargs: database)

    async def scenario():
        await database['bookings'].insert_many([
            row('unpaid-confirmed', '2027-04-10', '2027-04-12', isEnquiry=False),
            row('canonical-enquiry', '2027-04-10', '2027-04-12', isEnquiry=True),
            row('legacy-enquiry', '2027-04-10', '2027-04-12', 'pending', is_enquiry=True),
        ])
        report = await booking_report.read_report(database.name, START, END)
        assert report['summary'] == {
            'bookings': 1, 'arrivals': 1, 'departures': 1, 'committedRoomNights': 2,
            'pendingRoomNights': 0, 'cancelledOrRejected': 0, 'unknownStatus': 0,
        }
        assert [item['id'] for item in report['items']] == ['unpaid-confirmed']
        assert sum(item['committedRoomNights'] for item in report['daily']) == 2
        # A saved commitment does not require or fabricate receipt evidence.
        assert await database['hotel_finance_events'].count_documents({}) == 0
        assert await database['hotel_invoices'].count_documents({}) == 0

    asyncio.run(scenario())


def test_persisted_day_use_has_movements_without_overnight_room_nights(monkeypatch):
    from mongomock_motor import AsyncMongoMockClient
    from app.services.kalp_hotel import booking_report
    from app.services.kalp_hotel.booking_times import normalize_times
    database = AsyncMongoMockClient()['booking-report-day-use-fixture']
    monkeypatch.setattr(booking_report, 'get_settings', lambda: None)
    monkeypatch.setattr(booking_report, 'get_hotel_database', lambda *_args, **_kwargs: database)

    async def scenario():
        # Both persisted field styles must retain the canonical normalization.
        for identity, fields in (
            ('camel', {'checkIn': '2027-04-10', 'checkOut': '2027-04-10', 'arrivalTime': '10:00',
                       'departureTime': '18:00', 'bookingTimezone': 'Asia/Kolkata', 'roomNumber': '101'}),
            ('snake', {'check_in': '2027-04-11', 'check_out': '2027-04-11', 'arrival_time': '10:00',
                       'departure_time': '18:00', 'booking_timezone': 'Asia/Kolkata', 'room_number': '102'}),
        ):
            normalized = await normalize_times(database.name, fields)
            assert normalized['nights'] == 0
            await database['bookings'].insert_one({'_id': identity, 'status': 'confirmed', **fields})
        report = await booking_report.read_report(database.name, START, END)
        assert report['summary']['bookings'] == 2
        assert report['summary']['arrivals'] == report['summary']['departures'] == 2
        assert report['summary']['committedRoomNights'] == report['summary']['pendingRoomNights'] == 0
        assert report['invalidDateRecords'] == 0
        assert all(item['roomNights'] == 0 for item in report['items'])
        assert all(day['committedRoomNights'] == 0 for day in report['daily'])

    asyncio.run(scenario())


@pytest.mark.parametrize('changes', [
    {'arrivalTime': None}, {'departureTime': None}, {'bookingTimezone': None}, {'roomNumber': None},
    {'arrivalTime': '25:00'}, {'departureTime': '10:00'}, {'departureTime': '09:00'},
    {'bookingTimezone': 'Wrong/Zone'}, {'checkOut': '2027-04-09'}, {'checkIn': 'invalid'},
    {'check_in': '2027-04-11', 'check_out': '2027-04-11'},
    # A repeated civil time remains ambiguous under the canonical time policy.
    {'checkIn': '2027-10-31', 'checkOut': '2027-10-31', 'arrivalTime': '01:30',
     'departureTime': '03:00', 'bookingTimezone': 'Europe/London'},
])
def test_invalid_day_use_stays_remain_flagged(changes):
    booking = row('invalid-day-use', '2027-04-10', '2027-04-10', arrivalTime='10:00',
                  departureTime='18:00', bookingTimezone='Asia/Kolkata', roomNumber='101')
    report = summarize([booking | changes], [], START, END)
    assert report['invalidDateRecords'] == 1
    assert report['summary']['bookings'] == report['summary']['arrivals'] == report['summary']['departures'] == 0
