"""Explicit commands for the connected Hotel workspace, never demo persistence."""
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator
from datetime import datetime
from app.schemas.kalp_hotel.hotel_settings import HotelConfigurationIssue


class HotelMobileSummary(BaseModel):
    # Optional projections remain absent when the role cannot read that area.
    date: str
    timezone: str
    timezoneConfigured: bool
    generatedAt: datetime
    metrics: dict[str, int]
    propertyId: None = None
    occupancy: dict | None = None
    receipts: dict | None = None
    attention: dict | None = None
    configurationIssues: list[HotelConfigurationIssue] = Field(default_factory=list)


class Command(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)


class Versioned(Command):
    revision: int = Field(default=0, ge=0)


class Company(Versioned):
    name: str = Field(min_length=2, max_length=160)
    addressLine1: str = Field(min_length=2, max_length=200)
    addressLine2: str = Field(default='', max_length=200)
    city: str = Field(min_length=1, max_length=100)
    region: str = Field(default='', max_length=100)
    postalCode: str = Field(default='', max_length=30)
    country: str = Field(pattern=r'^[A-Z]{2}$')
    taxId: str = Field(default='', max_length=80)
    email: str = Field(default='', max_length=160)
    phone: str = Field(default='', max_length=40)
    active: bool = True


class GuestPreferences(Command):
    sourceHash: str
    tags: list[Literal['Premium', 'Frequent visitor']] = Field(default_factory=list, max_length=2)
    companyId: str | None = None


class VisitorArrival(Command):
    requestKey: str = Field(min_length=8, max_length=100, pattern=r'^[A-Za-z0-9_-]+$')
    bookingId: str = Field(min_length=1, max_length=100)
    name: str = Field(min_length=2, max_length=100)
    phone: str = Field(min_length=5, max_length=40)
    accompanying: StrictInt = Field(default=0, ge=0, le=30)


class VisitorDeparture(Command):
    expectedRevision: StrictInt = Field(ge=1)


class RoomReadiness(Command):
    sourceHash: str = Field(min_length=64,max_length=64)
    readiness: Literal['Ready','Cleaning','Maintenance','Unconfirmed']


class NotificationRead(Command):
    taskId: str = Field(min_length=1,max_length=100)


class BillTo(Versioned):
    kind: Literal['guest', 'company']
    companyId: str | None = None


class CatalogItem(Versioned):
    name: str = Field(min_length=2, max_length=80)
    kind: Literal['kitchen', 'service']
    unit: str = Field(min_length=1, max_length=24)
    rateMinor: StrictInt = Field(ge=0, le=100000000)
    currency: str = Field(pattern=r'^[A-Z]{3}$')
    description: str = Field(default='', max_length=240)
    active: bool = True


class OrderLine(Command):
    itemId: str = Field(min_length=1, max_length=100)
    quantity: StrictInt = Field(ge=1, le=99)


class ServiceOrder(Command):
    requestKey: str = Field(min_length=8, max_length=100, pattern=r'^[A-Za-z0-9_-]+$')
    bookingId: str = Field(min_length=1, max_length=100)
    lines: list[OrderLine] = Field(min_length=1, max_length=50)
    notes: str = Field(default='', max_length=1000)
    quoteHash: str | None = None


class OrderStatus(Versioned):
    status: Literal['open', 'in_progress', 'done', 'cancelled']


class Receipt(Command):
    requestKey: str = Field(min_length=8, max_length=100, pattern=r'^[A-Za-z0-9_-]+$')
    expectedRevision: int = Field(ge=0)
    sourceHash: str
    amountMinor: StrictInt = Field(gt=0, le=100000000000)
    currency: str = Field(pattern=r'^[A-Z]{3}$')
    method: Literal['cash', 'bank_transfer', 'card', 'upi']
    reference: str = Field(default="", max_length=100)
    note: str = Field(default='', max_length=500)
    received: Literal[True]
    collector: Literal['hotel','agent'] = 'hotel'
    collectorName: str = Field(default='',max_length=100)
    proofId: str | None = Field(default=None,max_length=40)


class FileMetadata(Command):
    label: str = Field(min_length=1, max_length=200)
    purpose: Literal['Photo', 'ID proof', 'Registration', 'Other document']
