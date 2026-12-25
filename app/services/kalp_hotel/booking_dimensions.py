"""Additive dimensions fed only by the canonical report's eligible bookings."""
from datetime import timedelta
from fastapi import HTTPException
from app.schemas.kalp_hotel.booking_report import RoomTypeBreakdown, VisitPurposeBreakdown
from app.schemas.kalp_hotel.visit_purpose import VISIT_PURPOSE_NAMES
from app.services.kalp_hotel.inventory_calendar import operational, value

MAX_DAILY_CELLS = 10000


def room_type_identity(booking):
    identity = value(booking, 'roomTypeId', 'room_type_id', None)
    return identity if isinstance(identity, str) and identity.strip() and len(identity) <= 200 else None


def counts():
    return dict(eligibleBookings=0, arrivals=0, departures=0, committedRoomNights=0,
                pendingRoomNights=0, arrivalBookedNights=0)


def daily_counts():
    return dict(arrivals=0, departures=0, committedRoomNights=0, pendingRoomNights=0)


def metrics(row):
    return row | {'averageStayNights': round(row['arrivalBookedNights'] / row['arrivals'], 2) if row['arrivals'] else None}


class BookingDimensions:
    def __init__(self, start, end, room_types):
        self.start, self.end = start, end
        self.days = (end - start).days
        self.rooms = {None: counts()}
        self.purposes = {None: counts()}
        self.labels, self.weekdays, self.daily = {}, {None: [0] * 7}, {None: {}}
        self.daily_available = True
        self.catalog = {}
        for row in room_types:
            if not operational(row): continue
            aliases = {str(row['_id'])} | ({str(row['id'])} if row.get('id') else set())
            for identity in aliases:
                if identity in self.catalog and self.catalog[identity]['_id'] != row['_id']:
                    raise HTTPException(409, 'Room-type identities require reconciliation.')
                self.catalog[identity] = row

    def add(self, booking, check_in, check_out, nights, arrival, departure, metric):
        identity = room_type_identity(booking)
        if identity not in self.rooms:
            self.rooms[identity] = counts()
            self.weekdays[identity] = [0] * 7
            self.daily[identity] = {}
            if len(self.rooms) * self.days > MAX_DAILY_CELLS:
                self.daily_available = False
                self.daily.clear()
        raw = value(booking, 'visitPurpose', 'visit_purpose', None)
        purpose = raw if isinstance(raw, str) and raw in VISIT_PURPOSE_NAMES else None if raw is None else 'unrecognized'
        for bucket in (self.rooms[identity], self.purposes.setdefault(purpose, counts())):
            bucket['eligibleBookings'] += 1
            bucket['arrivals'] += arrival
            bucket['departures'] += departure
            bucket[metric] += nights
            if arrival: bucket['arrivalBookedNights'] += (check_out - check_in).days
        if arrival: self.weekdays[identity][check_in.isoweekday() - 1] += 1
        label = value(booking, 'roomTypeName', 'room_type_name', None)
        if identity and isinstance(label, str) and label.strip():
            self.labels.setdefault(identity, set()).add(label.strip())
        if self.daily_available:
            cells = self.daily[identity]
            if arrival: cells.setdefault(check_in.isoformat(), daily_counts())['arrivals'] += 1
            if departure: cells.setdefault(check_out.isoformat(), daily_counts())['departures'] += 1
            for offset in range(nights):
                cell = (max(check_in, self.start) + timedelta(days=offset)).isoformat()
                cells.setdefault(cell, daily_counts())[metric] += 1

    def render(self, totals):
        rooms = []
        for identity, row in self.rooms.items():
            source = self.catalog.get(identity)
            name = value(source, 'roomName', 'room_name', None) or source.get('name') if source else None
            if identity is None: name, state = 'Unknown / unassigned', 'unassigned'
            elif isinstance(name, str) and name.strip(): name, state = name.strip(), 'resolved'
            else:
                labels = self.labels.get(identity, set())
                name, state = next(iter(labels)) if len(labels) == 1 else 'Unknown room type', 'unresolved'
            days = [{'date': (self.start + timedelta(days=i)).isoformat(),
                     **self.daily.get(identity, {}).get((self.start + timedelta(days=i)).isoformat(), daily_counts())}
                    for i in range(self.days)] if self.daily_available else []
            rooms.append({'key': 'room-type:' + identity if identity else 'unassigned', 'roomTypeId': identity,
                          'name': name, 'roomTypeState': state, **metrics(row),
                          'weekdayArrivals': [{'isoWeekday': i + 1, 'arrivals': count} for i, count in enumerate(self.weekdays[identity])], 'daily': days})
        rooms.sort(key=lambda row: (row['roomTypeId'] is None, -row['eligibleBookings'], row['name'].casefold(), row['key']))
        purposes = [{'key': purpose or 'unassigned', 'visitPurpose': purpose if purpose in VISIT_PURPOSE_NAMES else None,
                     'name': VISIT_PURPOSE_NAMES.get(purpose, 'Not recorded' if purpose is None else 'Unrecognized saved value'),
                     'recordingState': 'not_recorded' if purpose is None else 'unrecognized' if purpose == 'unrecognized' else 'recorded',
                     **metrics(row)} for purpose, row in self.purposes.items()]
        purposes.sort(key=lambda row: (row['recordingState'] != 'recorded', -row['eligibleBookings'], row['key']))
        return {
            'roomTypes': RoomTypeBreakdown(totals=totals, items=rooms, dailyAvailable=self.daily_available,
                dailyUnavailableReason=None if self.daily_available else 'cell_limit',
                basis='Saved room-type identity for the same eligible booking cohort. Catalog names are current; unresolved IDs retain only an unambiguous saved label. Daily commitments and local arrival weekdays are not measured occupancy or historical capacity.').model_dump(),
            'visitPurposes': VisitPurposeBreakdown(totals=totals, items=purposes,
                basis='Explicitly recorded optional visit purpose only, using the same eligible booking cohort. Missing values remain not recorded; unsupported saved values are separate. Guest identity, company, dates, notes and calendar events never infer purpose.').model_dump(),
        }
