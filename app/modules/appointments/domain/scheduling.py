"""Appointment scheduling invariants. No transport, database or provider imports."""
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo


class AppointmentError(Exception):
    def __init__(self, status, message):
        self.status, self.message = status, message


def fail(status, message):
    raise AppointmentError(status, message)


TRANSITIONS = {
    'requested': {'confirmed', 'cancelled'},
    'confirmed': {'completed', 'cancelled', 'no_show'},
    'completed': set(), 'cancelled': set(), 'no_show': set(),
}


def transition(current, target, starts_at, now):
    if target not in TRANSITIONS.get(current, set()):
        fail(409, 'This appointment cannot move to the selected status.')
    if target in {'completed', 'no_show'} and starts_at > now:
        fail(422, 'A future appointment cannot be completed or marked as a no-show.')


def available_slots(config, service_id, day: date, timezone, busy, now):
    service = next((s for s in config['services'] if s['id'] == service_id and s['active']), None)
    if not service:
        fail(404, 'This appointment service is unavailable.')
    zone = ZoneInfo(timezone)
    today = now.astimezone(zone).date()
    if day < today or day > today + timedelta(days=config['horizonDays']):
        return []
    if day.isoformat() in config['closedDates']:
        return []
    hours = next((h for h in config['hours'] if h['weekday'] == day.weekday()), None)
    if not hours:
        return []
    duration = timedelta(minutes=service['durationMinutes'])
    buffer = timedelta(minutes=config['bufferMinutes'])
    earliest = now + timedelta(minutes=config['noticeMinutes'])
    start = datetime.combine(day, time.fromisoformat(hours['start']))
    end = datetime.combine(day, time.fromisoformat(hours['end']))
    result = []
    while start + duration <= end:
        # Reject nonexistent and ambiguous wall times instead of silently booking
        # the wrong instant around daylight-saving changes.
        local = start.replace(tzinfo=zone)
        utc = local.astimezone(UTC)
        finish = utc + duration
        valid = (utc.astimezone(zone).replace(tzinfo=None) == start and
                 local.utcoffset() == start.replace(tzinfo=zone, fold=1).utcoffset() and
                 finish.astimezone(zone).replace(tzinfo=None) == start + duration)
        if valid and utc >= earliest and not any(utc < b_end and finish + buffer > b_start for b_start, b_end in busy):
            result.append({'startsAt': utc.isoformat(), 'endsAt': finish.isoformat(), 'label': start.strftime('%H:%M')})
        start += timedelta(minutes=config['intervalMinutes'])
    return result


def validate_answers(fields, answers):
    allowed = {f['id']: f for f in fields}
    if set(answers) - set(allowed):
        fail(422, 'The appointment form changed. Reload it before submitting.')
    for key, field in allowed.items():
        value = answers.get(key, '').strip()
        if field['required'] and not value:
            fail(422, f"Complete {field['label']}.")
        if len(value) > 500 or (value and field['choices'] and value not in field['choices']):
            fail(422, f"Review {field['label']}.")
