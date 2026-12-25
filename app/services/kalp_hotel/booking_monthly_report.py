"""Bounded monthly booking commitments and like-for-like prior-year comparisons."""
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import HTTPException

from app.schemas.kalp_hotel.booking_report import BookingMonthlyReport, SourceMetrics
from app.services.kalp_hotel import booking_report, hotel_settings
from app.services.kalp_hotel.booking_dimensions import MAX_DAILY_CELLS

MAX_MONTHLY_DAYS = 732
MAX_MONTHLY_BINS = 25


def next_month(day):
    return date(day.year + (day.month == 12), day.month % 12 + 1, 1)


def month_windows(start, end):
    if not 1 <= (end - start).days <= MAX_MONTHLY_DAYS:
        raise HTTPException(422, 'Choose a monthly reporting period of 1 to 732 days.')
    windows = []
    cursor = start
    while cursor < end:
        # No next-year overflow when the requested interval ends in year 9999.
        boundary = end if cursor.year == 9999 and cursor.month == 12 else min(next_month(cursor), end)
        windows.append((cursor, boundary))
        cursor = boundary
    if len(windows) > MAX_MONTHLY_BINS:
        raise HTTPException(422, 'Choose at most 25 calendar months.')
    return windows


def change(current, previous):
    delta = round(current - previous, 2) if current is not None and previous is not None else None
    return {'current': current, 'previous': previous, 'delta': delta,
            'percentChange': round(delta * 100 / previous, 2) if delta is not None and previous else None}


def prior_window(start, end):
    # Shift the last INCLUDED day, not the exclusive endpoint. Thus Feb 1–28
    # compares the same 28 civil dates even when the earlier year is a leap year.
    try:
        first = start.replace(year=start.year - 1)
        last = (end - timedelta(days=1)).replace(year=(end - timedelta(days=1)).year - 1)
        return first, last + timedelta(days=1)
    except ValueError:
        return None


def summarize_months(bookings, rooms, start, end, groups=(), sources=(), room_types=()):
    windows = month_windows(start, end)
    months = []
    invalid = 0
    for lower, upper in windows:
        report = booking_report.summarize(bookings, rooms, lower, upper, groups, sources, room_types)
        metrics = report['bookingSources']['totals']
        invalid = report['invalidDateRecords']  # Same input set; never sum it across months.
        previous = prior_window(lower, upper)
        comparison = {'available': False, 'reason': 'calendar_day_unmatched' if previous is None else 'prior_coverage_missing',
                      'previousMonth': f'{lower.year - 1:04d}-{lower.month:02d}',
                      'previousStart': previous[0].isoformat() if previous else None,
                      'previousEndExclusive': previous[1].isoformat() if previous else None, 'metrics': None}
        if previous and start <= previous[0] and previous[1] <= end:
            baseline = booking_report.summarize(bookings, rooms, *previous, groups, sources, room_types)['bookingSources']['totals']
            comparison.update(available=True, reason=None,
                              metrics={field: change(metrics[field], baseline[field]) for field in SourceMetrics.model_fields})
        complete = lower.day == 1 and upper.day == 1 and upper.month != lower.month
        months.append({'month': f'{lower.year:04d}-{lower.month:02d}', 'start': lower.isoformat(), 'endExclusive': upper.isoformat(),
                       'days': (upper - lower).days, 'completeMonth': complete, 'metrics': metrics,
                       'bookingSources': report['bookingSources'], 'comparison': comparison,
                       'roomTypes': report['roomTypes'], 'visitPurposes': report['visitPurposes']})
    # Bound the complete monthly payload too, not merely each month's table.
    if sum(len(row['daily']) for month in months for row in month['roomTypes']['items']) > MAX_DAILY_CELLS:
        for month in months:
            month['roomTypes'].update(dailyAvailable=False, dailyUnavailableReason='cell_limit')
            for row in month['roomTypes']['items']: row['daily'] = []
    return {'months': months, 'invalidDateRecords': invalid}


async def read_monthly_report(name, start, end):
    month_windows(start, end)  # Reject invalid ranges before any data/configuration read.
    config = await hotel_settings.get_first(name) or {}
    timezone = config.get('timezone')
    if not timezone:
        raise HTTPException(409, hotel_settings.timezone_issue(
            'HOTEL_TIMEZONE_REQUIRED', 'missing_configuration', 'The business timezone is not configured.',
            'Set the timezone in Business Profile and reload Hotel analytics.'))
    try:
        zone = ZoneInfo(timezone)
    except (ValueError, TypeError, ZoneInfoNotFoundError):
        raise hotel_settings.invalid_timezone() from None
    bookings, rooms, groups, sources, room_types = await booking_report.load_report_data(name)
    generated = datetime.now(UTC)
    result = summarize_months(bookings, rooms, start, end, groups, sources, room_types)
    return BookingMonthlyReport(
        start=start.isoformat(), endExclusive=end.isoformat(), timezone=timezone,
        asOf=generated.astimezone(zone).date().isoformat(), generatedAt=generated.isoformat(),
        basis='Scheduled booking movements and commitments by saved civil stay dates, not createdAt, historical occupancy, revenue or booking pace. Departure day is excluded from room-nights. Monthly eligibleBookings can repeat boundary stays and must not be summed into a unique period count. Average stay uses full booked nights for eligible arrivals. Prior-year comparisons use only identical civil-day coverage already inside the requested range; an unmatched leap day is unavailable. Current source names and current booking state are used; historical state is not reconstructed. Complete bounded reads do not establish that all historical activity was recorded.',
        **result,
    ).model_dump()
