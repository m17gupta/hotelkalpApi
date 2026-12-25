from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, StrictInt


class StrictDisplay(BaseModel):
    model_config = ConfigDict(extra='forbid')


class RestaurantCharge(StrictDisplay):
    sourceId: str = Field(min_length=1)
    invoiceId: str | None
    invoiceIssued: bool
    invoiceReady: bool
    chargeMinor: StrictInt = Field(ge=0)
    receivedMinor: StrictInt = Field(ge=0)
    balanceMinor: StrictInt = Field(ge=0)


class RestaurantDisplay(StrictDisplay):
    available: Literal[True]
    currency: str = Field(pattern=r'^[A-Z]{3}$')
    orderCount: StrictInt = Field(ge=0)
    invoiceCount: StrictInt = Field(ge=0)
    chargeMinor: StrictInt = Field(ge=0)
    receivedMinor: StrictInt = Field(ge=0)
    balanceMinor: StrictInt = Field(ge=0)
    items: list[RestaurantCharge] = Field(max_length=200)
    basis: Literal['separate_restaurant_liabilities']


class UnavailableRestaurantDisplay(StrictDisplay):
    available: Literal[False]


class BookingFinanceDisplay(StrictDisplay):
    contractVersion: Literal['hotel.booking-finance-display.v1']
    available: Literal[True]
    paymentMethods: list[Literal['cash', 'bank_transfer', 'card', 'upi', 'other']] = Field(max_length=5)
    hasUnknownPaymentMethod: bool
    paymentMethodBasis: Literal['recorded_receipts']
    restaurant: RestaurantDisplay | UnavailableRestaurantDisplay
