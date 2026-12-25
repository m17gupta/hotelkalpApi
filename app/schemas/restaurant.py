"""Shared Restaurant v1 commands; old Hotel identifiers remain compatible."""
from typing import Literal
from pydantic import Field, StrictInt, field_validator, model_validator
from app.schemas.kalp_hotel.mobile_operations import Command, CatalogItem, OrderLine


class Change(Command):
    revision: StrictInt = Field(ge=0)
    requestKey: str = Field(pattern=r'^[A-Za-z0-9_-]{8,100}$')


class ServiceProfile(Change):
    name: str = Field(min_length=2, max_length=80)
    services: list[Literal['table', 'room', 'dine_in', 'takeaway', 'delivery']] = Field(min_length=1, max_length=5)

    @field_validator('services')
    @classmethod
    def distinct_services(cls, services):
        if len(set(services)) != len(services):
            raise ValueError('Select each order type once.')
        return services


class Area(Change):
    location: str | None = Field(default=None, max_length=80)
    name: str = Field(min_length=2, max_length=60)
    active: bool = True


class Table(Change):
    name: str = Field(min_length=1, max_length=40)
    areaId: str = Field(min_length=1, max_length=100)
    seats: StrictInt = Field(ge=1, le=100)
    active: bool = True
    photoId: str | None = Field(default=None, max_length=100)


class TableStatus(Change):
    status: Literal['available', 'reserved', 'occupied', 'unavailable']


class MenuItem(CatalogItem):
    requestKey: str = Field(pattern=r'^[A-Za-z0-9_-]{8,100}$')
    category: str = Field(min_length=1, max_length=60)
    photoId: str | None = Field(default=None, max_length=100)


class MenuImport(Command):
    requestKey: str = Field(pattern=r'^[A-Za-z0-9_-]{8,100}$')
    items: list[MenuItem] = Field(min_length=1, max_length=50)


class RestaurantOrder(Command):
    requestKey: str = Field(pattern=r'^[A-Za-z0-9_-]{8,100}$')
    target: Literal['room', 'table', 'dine_in', 'takeaway', 'delivery']
    source: Literal['direct', 'swiggy', 'zomato', 'other'] = 'direct'
    externalReference: str = Field(default='', max_length=100)
    bookingId: str | None = Field(default=None, max_length=100,
        description='Required for room service; optional for table or dine-in to show the separate Restaurant bill at the selected Hotel stay checkout.')
    tableId: str | None = Field(default=None, max_length=100)
    guest: str = Field(default='', max_length=100)
    phone: str = Field(default='', max_length=40)
    email: str = Field(default='', max_length=200)
    address: str = Field(default='', max_length=400)
    lines: list[OrderLine] = Field(min_length=1, max_length=50)
    notes: str = Field(default='', max_length=1000)
    couponCode: str = Field(default='',max_length=60)
    discountType: Literal['fixed','percent'] = 'fixed'
    discountValue: float = Field(default=0,ge=0,le=1000000000,allow_inf_nan=False)
    discountReason: str = Field(default='',max_length=240)
    quoteHash: str | None = Field(default=None, min_length=64, max_length=64)

    @field_validator('email')
    @classmethod
    def customer_email(cls, value):
        import re
        value = value.strip()
        if value and not re.fullmatch(r'[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+', value):
            raise ValueError('Enter a valid customer email address.')
        return value

    @model_validator(mode='after')
    def valid_target(self):
        if self.discountType=='percent' and self.discountValue>100:raise ValueError('Percentage cannot exceed 100.')
        if abs(self.discountValue*100-round(self.discountValue*100))>0.000001:raise ValueError('Use at most two decimal places for a discount.')
        if self.target == 'room' and not self.bookingId:
            raise ValueError('Room orders require a booking.')
        if self.bookingId and self.target not in {'room', 'table', 'dine_in'}:
            raise ValueError('Only room service or dine-in orders can link to a Hotel stay.')
        if (self.target == 'table') != bool(self.tableId):
            raise ValueError('Table orders require a table; other orders must not carry one.')
        return self
