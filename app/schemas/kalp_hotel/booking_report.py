"""Typed additive analytics; legacy booking report fields remain unfiltered."""
from typing import Literal
from datetime import date
from pydantic import BaseModel, ConfigDict, Field, model_validator
from app.schemas.kalp_hotel.visit_purpose import VisitPurpose


class SourceMetrics(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    eligibleBookings: int = Field(ge=0)
    arrivals: int = Field(ge=0)
    departures: int = Field(ge=0)
    committedRoomNights: int = Field(ge=0)
    pendingRoomNights: int = Field(ge=0)
    arrivalBookedNights: int = Field(ge=0)
    averageStayNights: float | None = Field(ge=0, description='Full booked nights / eligible arrivals, rounded to 2 decimals; null for no arrivals.')


class BookingSourceRow(SourceMetrics):
    key: str
    sourceId: str | None
    name: str
    sourceState: Literal['active', 'archived', 'unresolved', 'unassigned']


class BookingSourceBreakdown(BaseModel):
    contractVersion: Literal['hotel.booking-sources.v1'] = 'hotel.booking-sources.v1'
    basis: str
    totals: SourceMetrics
    items: list[BookingSourceRow] = Field(max_length=10001)

    @model_validator(mode='after')
    def reconcile(self):
        if len({row.key for row in self.items}) != len(self.items):
            raise ValueError('Booking-source rows must have unique stable keys.')
        for field in SourceMetrics.model_fields:
            if field != 'averageStayNights' and sum(getattr(row, field) for row in self.items) != getattr(self.totals, field):
                raise ValueError('Booking-source counts must reconcile.')
        for row in [self.totals, *self.items]:
            expected = round(row.arrivalBookedNights / row.arrivals, 2) if row.arrivals else None
            if row.averageStayNights != expected:
                raise ValueError('Average stay must use the arrival cohort.')
        return self


class WeekdayArrival(BaseModel):
    isoWeekday: int = Field(ge=1, le=7)
    arrivals: int = Field(ge=0)


class WeekdayArrivals(BaseModel):
    contractVersion: Literal['hotel.weekday-arrivals.v1'] = 'hotel.weekday-arrivals.v1'
    basis: str
    totalArrivals: int = Field(ge=0)
    items: list[WeekdayArrival] = Field(min_length=7, max_length=7)

    @model_validator(mode='after')
    def reconcile(self):
        if [row.isoWeekday for row in self.items] != list(range(1, 8)) or sum(row.arrivals for row in self.items) != self.totalArrivals:
            raise ValueError('Weekday arrivals must cover and reconcile all seven ISO weekdays.')
        return self


class OccasionAnalytics(BaseModel):
    available: Literal[False] = False
    reason: Literal['not_recorded'] = 'not_recorded'
    basis: str


class BookingReportAnalytics(BaseModel):
    # Documentation of additive fields, without filtering the existing report.
    model_config = ConfigDict(extra='allow')
    bookingSources: BookingSourceBreakdown
    weekdayArrivals: WeekdayArrivals
    occasions: OccasionAnalytics


class BookingReportDay(BaseModel):
    date: str
    committedRoomNights: int = Field(ge=0)
    pendingRoomNights: int = Field(ge=0)
    arrivals: int = Field(ge=0)
    departures: int = Field(ge=0)


class RoomTypeMetrics(SourceMetrics):
    key: str
    roomTypeId: str | None
    name: str
    roomTypeState: Literal['resolved', 'unresolved', 'unassigned']
    weekdayArrivals: list[WeekdayArrival] = Field(min_length=7, max_length=7)
    daily: list[BookingReportDay] = Field(max_length=186)


def reconcile_dimension(totals, items):
    if len({row.key for row in items}) != len(items):
        raise ValueError('Breakdown identities must be unique.')
    for field in SourceMetrics.model_fields:
        if field != 'averageStayNights' and sum(getattr(row, field) for row in items) != getattr(totals, field):
            raise ValueError('Breakdown counts must reconcile.')
    for row in [totals, *items]:
        expected = round(row.arrivalBookedNights / row.arrivals, 2) if row.arrivals else None
        if row.averageStayNights != expected: raise ValueError('Breakdown average must use its arrival cohort.')


class RoomTypeBreakdown(BaseModel):
    contractVersion: Literal['hotel.booking-room-types.v1'] = 'hotel.booking-room-types.v1'
    basis: str
    totals: SourceMetrics
    dailyAvailable: bool
    dailyUnavailableReason: Literal['cell_limit'] | None
    maxDailyCells: Literal[10000] = 10000
    items: list[RoomTypeMetrics] = Field(max_length=10001)

    @model_validator(mode='after')
    def reconcile(self):
        reconcile_dimension(self.totals, self.items)
        if self.dailyAvailable != (self.dailyUnavailableReason is None):
            raise ValueError('Daily availability must match its reason.')
        if sum(len(row.daily) for row in self.items) > self.maxDailyCells:
            raise ValueError('Room-type daily cells exceed the bounded contract.')
        dates = [cell.date for cell in self.items[0].daily] if self.items else []
        if self.dailyAvailable and (not dates or any((date.fromisoformat(b) - date.fromisoformat(a)).days != 1 for a, b in zip(dates, dates[1:]))):
            raise ValueError('Available room-type patterns require complete ordered dates.')
        for row in self.items:
            if [cell.isoWeekday for cell in row.weekdayArrivals] != list(range(1, 8)) or sum(cell.arrivals for cell in row.weekdayArrivals) != row.arrivals:
                raise ValueError('Room-type weekday arrivals must reconcile.')
            if not self.dailyAvailable and row.daily:
                raise ValueError('Unavailable daily patterns must not return partial cells.')
            if self.dailyAvailable:
                if [cell.date for cell in row.daily] != dates:
                    raise ValueError('Room-type daily patterns must share complete date coverage.')
                for field in ('arrivals', 'departures', 'committedRoomNights', 'pendingRoomNights'):
                    if sum(getattr(cell, field) for cell in row.daily) != getattr(row, field):
                        raise ValueError('Room-type daily counts must reconcile.')
        return self


class VisitPurposeMetrics(SourceMetrics):
    key: str
    visitPurpose: VisitPurpose | None
    name: str
    recordingState: Literal['recorded', 'not_recorded', 'unrecognized']


class VisitPurposeBreakdown(BaseModel):
    contractVersion: Literal['hotel.booking-visit-purposes.v1'] = 'hotel.booking-visit-purposes.v1'
    basis: str
    totals: SourceMetrics
    items: list[VisitPurposeMetrics] = Field(max_length=9)

    @model_validator(mode='after')
    def reconcile(self):
        reconcile_dimension(self.totals, self.items)
        return self


class BookingReportResponse(BookingReportAnalytics):
    daily: list[BookingReportDay] = Field(min_length=1, max_length=186)
    roomTypes: RoomTypeBreakdown | None = Field(default=None, exclude_if=lambda value: value is None)
    visitPurposes: VisitPurposeBreakdown | None = Field(default=None, exclude_if=lambda value: value is None)

    @model_validator(mode='after')
    def dimensions_match(self):
        if any(dimension and dimension.totals != self.bookingSources.totals for dimension in (self.roomTypes, self.visitPurposes)):
            raise ValueError('Report dimensions must reconcile with booking sources.')
        return self


class MetricChange(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    current: int | float | None
    previous: int | float | None
    delta: int | float | None
    percentChange: float | None

    @model_validator(mode='after')
    def reconcile(self):
        delta = round(self.current - self.previous, 2) if self.current is not None and self.previous is not None else None
        percent = round(delta * 100 / self.previous, 2) if delta is not None and self.previous else None
        if self.delta != delta or self.percentChange != percent:
            raise ValueError('Comparison changes must reconcile with current and previous values.')
        return self


class MonthlyMetricChanges(BaseModel):
    model_config = ConfigDict(extra='forbid')
    eligibleBookings: MetricChange
    arrivals: MetricChange
    departures: MetricChange
    committedRoomNights: MetricChange
    pendingRoomNights: MetricChange
    arrivalBookedNights: MetricChange
    averageStayNights: MetricChange


class MonthlyComparison(BaseModel):
    model_config = ConfigDict(extra='forbid')
    available: bool
    reason: Literal['prior_coverage_missing', 'calendar_day_unmatched'] | None
    previousMonth: str
    previousStart: str | None
    previousEndExclusive: str | None
    metrics: MonthlyMetricChanges | None

    @model_validator(mode='after')
    def availability(self):
        if self.available:
            if self.reason is not None or self.metrics is None or not self.previousStart or not self.previousEndExclusive:
                raise ValueError('Available comparisons require prior coverage and metrics.')
        elif self.reason is None or self.metrics is not None:
            raise ValueError('Unavailable comparisons cannot supply numeric changes.')
        return self


class BookingReportMonth(BaseModel):
    model_config = ConfigDict(extra='forbid')
    month: str = Field(pattern=r'^\d{4}-\d{2}$')
    start: str
    endExclusive: str
    days: int = Field(ge=1, le=31)
    completeMonth: bool
    metrics: SourceMetrics
    bookingSources: BookingSourceBreakdown
    comparison: MonthlyComparison
    roomTypes: RoomTypeBreakdown | None = Field(default=None, exclude_if=lambda value: value is None)
    visitPurposes: VisitPurposeBreakdown | None = Field(default=None, exclude_if=lambda value: value is None)

    @model_validator(mode='after')
    def reconcile(self):
        if self.metrics != self.bookingSources.totals:
            raise ValueError('Monthly metrics must reconcile with booking-source totals.')
        if any(dimension and dimension.totals != self.metrics for dimension in (self.roomTypes, self.visitPurposes)):
            raise ValueError('Monthly dimensions must reconcile with its metrics.')
        lower, upper = date.fromisoformat(self.start), date.fromisoformat(self.endExclusive)
        if (upper - lower).days != self.days or f'{lower.year:04d}-{lower.month:02d}' != self.month:
            raise ValueError('Monthly coverage must match its dates.')
        if self.comparison.available and any(getattr(self.comparison.metrics, field).current != getattr(self.metrics, field)
                                             for field in SourceMetrics.model_fields):
            raise ValueError('Comparison current values must match this month.')
        return self


class BookingMonthlyReport(BaseModel):
    model_config = ConfigDict(extra='forbid')
    contractVersion: Literal['hotel.booking-monthly.v1'] = 'hotel.booking-monthly.v1'
    start: str
    endExclusive: str
    timezone: str
    asOf: str
    generatedAt: str
    basis: str
    invalidDateRecords: int = Field(ge=0)
    months: list[BookingReportMonth] = Field(min_length=1, max_length=25)

    @model_validator(mode='after')
    def coverage(self):
        lower, upper = date.fromisoformat(self.start), date.fromisoformat(self.endExclusive)
        if not 1 <= (upper - lower).days <= 732:
            raise ValueError('Monthly reports support 1 to 732 days.')
        if self.months[0].start != self.start or self.months[-1].endExclusive != self.endExclusive:
            raise ValueError('Monthly bins must cover the full requested interval.')
        if len({row.month for row in self.months}) != len(self.months) or any(
            before.endExclusive != after.start for before, after in zip(self.months, self.months[1:])
        ):
            raise ValueError('Monthly bins must be unique and contiguous.')
        return self
