"""Current registration work, shared by dashboard counts and booking drill-downs."""
from datetime import date, datetime
from fastapi import HTTPException

MAX_CANDIDATES = 2000


def stay_day(row, primary, legacy):
    """Reject missing, invalid and conflicting dates instead of guessing."""
    def parse(value):
        if not isinstance(value, str):
            return None
        try:
            return date.fromisoformat(value) if len(value) == 10 else datetime.fromisoformat(value).date()
        except ValueError:
            return None
    present = primary in row
    value = parse(row.get(primary if present else legacy))
    if present and legacy in row and parse(row[legacy]) != value:
        return None
    return value


def actionable_registration(row, today):
    pending = row.get('registrationPending', row.get('registration_pending'))
    if pending is not True or row.get('status') not in {'pending', 'confirmed'}:
        return False
    if 'registrationPending' in row and 'registration_pending' in row and row['registrationPending'] != row['registration_pending']:
        return False
    if row.get('isEnquiry') or row.get('is_enquiry'):
        return False
    start, end = stay_day(row, 'checkIn', 'check_in'), stay_day(row, 'checkOut', 'check_out')
    return bool(start and end and start < end and end > today)


async def registration_attention_ids(db, today, operational):
    # Read only relevant date/status columns, never guest or payment data. The
    # explicit ceiling fails unavailable; it must not produce a partial count.
    query = {**operational, 'status': {'$in': ['pending', 'confirmed']},
             'isEnquiry': {'$ne': True}, 'is_enquiry': {'$ne': True},
             '$and': [
                 {'$or': [{'registrationPending': True}, {'registrationPending': {'$exists': False}, 'registration_pending': True}]},
                 {'$or': [{'checkOut': {'$gte': today.isoformat()}}, {'checkOut': {'$exists': False}, 'check_out': {'$gte': today.isoformat()}}]},
             ]}
    fields = {key: 1 for key in ('registrationPending', 'registration_pending', 'status', 'checkIn', 'check_in', 'checkOut', 'check_out')}
    ids = []
    count = 0
    async for row in db['bookings'].find(query, fields).limit(MAX_CANDIDATES + 1):
        count += 1
        if count > MAX_CANDIDATES:
            raise HTTPException(503, 'Registration attention is unavailable; review the booking list.')
        if actionable_registration(row, today):
            ids.append(row['_id'])
    return ids
