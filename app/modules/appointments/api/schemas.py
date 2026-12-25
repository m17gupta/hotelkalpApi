from datetime import date, datetime
from typing import Literal
from uuid import UUID
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

VERSION = 'business.appointments.v1'


class Strict(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)


class Service(Strict):
    id: str = Field(pattern=r'^[a-z0-9][a-z0-9_-]{0,39}$')
    name: str = Field(min_length=2, max_length=100)
    description: str = Field(default='', max_length=500)
    durationMinutes: int = Field(default=30, ge=5, le=480)
    active: bool = True


class Hours(Strict):
    weekday: int = Field(ge=0, le=6)
    start: str = Field(pattern=r'^([01][0-9]|2[0-3]):[0-5][0-9]$')
    end: str = Field(pattern=r'^([01][0-9]|2[0-3]):[0-5][0-9]$')

    @model_validator(mode='after')
    def valid_range(self):
        if self.start >= self.end:
            raise ValueError('Closing time must be after opening time on the same day.')
        return self


class IntakeField(Strict):
    id: str = Field(pattern=r'^[a-z][a-z0-9_-]{0,39}$')
    label: str = Field(min_length=2, max_length=80)
    required: bool = False
    choices: list[str] = Field(default_factory=list, max_length=20)

    @field_validator('choices')
    @classmethod
    def bounded_choices(cls, values):
        if any(not v or len(v) > 100 for v in values) or len(set(values)) != len(values):
            raise ValueError('Use distinct options of 1–100 characters.')
        return values


class Configuration(Strict):
    publicBooking: bool = False
    confirmation: Literal['request', 'automatic'] = 'request'
    services: list[Service] = Field(default_factory=list, max_length=30)
    hours: list[Hours] = Field(default_factory=list, max_length=7)
    closedDates: list[date] = Field(default_factory=list, max_length=366)
    noticeMinutes: int = Field(default=60, ge=0, le=43200)
    horizonDays: int = Field(default=60, ge=1, le=365)
    intervalMinutes: int = Field(default=15, ge=5, le=120)
    bufferMinutes: int = Field(default=0, ge=0, le=120)
    phoneRequired: bool = False
    fields: list[IntakeField] = Field(default_factory=list, max_length=12)
    emailCustomer: bool = False
    emailOwner: bool = False

    @model_validator(mode='after')
    def valid_configuration(self):
        for values in ([s.id for s in self.services], [h.weekday for h in self.hours], [f.id for f in self.fields], self.closedDates):
            if len(values) != len(set(values)):
                raise ValueError('Services, weekdays, dates and form fields must be unique.')
        if self.publicBooking and (not self.hours or not any(s.active for s in self.services)):
            raise ValueError('Add an active service and opening hours before enabling public booking.')
        return self


class Command(Strict):
    requestKey: UUID
    expectedRevision: int = Field(ge=0)


class SaveSettings(Command):
    config: Configuration


class Book(Command):
    serviceId: str = Field(min_length=1, max_length=40)
    startsAt: datetime
    name: str = Field(min_length=2, max_length=120)
    email: str = Field(min_length=3, max_length=254)
    phone: str = Field(default='', max_length=60)
    answers: dict[str, str] = Field(default_factory=dict, max_length=12)
    consent: bool
    website: str = Field(default='', max_length=200)  # honeypot, never persisted

    @field_validator('email')
    @classmethod
    def email_address(cls, value):
        import re
        if not re.fullmatch(r'[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+', value):
            raise ValueError('Enter a valid email address.')
        return value

    @field_validator('startsAt')
    @classmethod
    def aware_instant(cls, value):
        if value.tzinfo is None:
            raise ValueError('Choose a slot with its timezone.')
        return value


class ChangeStatus(Command):
    status: Literal['confirmed', 'completed', 'cancelled', 'no_show']


class Envelope(Strict):
    contractVersion: Literal['business.appointments.v1'] = VERSION
    businessId: str
    observedAt: str
    data: dict
