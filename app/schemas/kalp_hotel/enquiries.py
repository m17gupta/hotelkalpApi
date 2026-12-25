from datetime import date
from typing import Annotated, Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator


class EnquiryInput(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    guest_name: str = Field(min_length=2, max_length=120)
    guest_phone: str = Field(min_length=7, max_length=30, pattern=r'^[+\d ()-]+$')
    guest_email: str = Field(default='', max_length=254)
    check_in: date
    check_out: date
    adults: int = Field(default=1, ge=1, le=100)
    children: int = Field(default=0, ge=0, le=100)
    meal_plan_id: str = Field(default='', max_length=100)
    room_type_id: str = Field(default='', max_length=100)
    special_requests: str = Field(default='', max_length=1500)
    request_key: str = Field(min_length=8, max_length=100, pattern=r'^[A-Za-z0-9_-]+$')
    website: str = Field(default='', max_length=200)  # honeypot

    @model_validator(mode='after')
    def valid_stay(self):
        import re
        if not 1 <= (self.check_out-self.check_in).days <= 366:
            raise ValueError('Choose a stay between 1 and 366 nights.')
        if self.guest_email and not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+', self.guest_email):
            raise ValueError('Enter a valid email address.')
        if len(re.sub(r'\D','',self.guest_phone)) < 7:
            raise ValueError('Enter a valid phone number.')
        return self


class RoomPreference(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    room_type_id: str = Field(default='', max_length=100)
    count: int = Field(ge=1, le=30)
    guests_per_room: int | None = Field(default=None, ge=1, le=4)


class StaffEnquiryInput(EnquiryInput):
    adults: int = Field(default=1, ge=1, le=200)
    mode: Literal['single', 'bulk'] = 'single'
    room_count: int = Field(default=1, ge=1, le=30)
    room_preferences: list[RoomPreference] = Field(default_factory=list, max_length=30)
    # Alternative preferences do not allocate rooms or derive the guest count.
    room_type_preferences: list[Annotated[str, Field(min_length=1, max_length=100)]] = Field(default_factory=list, max_length=30)
    sharing_preferences: list[Annotated[int, Field(ge=1, le=4)]] = Field(default_factory=list, max_length=4)
    booking_source_id: str | None = Field(default=None, max_length=100)
    booking_source_detail: str = Field(default='', max_length=500)

    @model_validator(mode='after')
    def valid_room_preferences(self):
        if len(set(self.room_type_preferences)) != len(self.room_type_preferences) or len(set(self.sharing_preferences)) != len(self.sharing_preferences):
            raise ValueError('Choose each preference only once.')
        if self.room_preferences and (self.room_type_preferences or self.sharing_preferences):
            raise ValueError('Use either allocated preferences or alternative preferences.')
        if self.room_type_id and self.room_type_preferences:
            raise ValueError('Use the room preference list for alternative room types.')
        if self.mode == 'single' and (self.room_count != 1 or self.room_preferences):
            raise ValueError('Single enquiries have one optional room preference.')
        if self.mode == 'bulk':
            if self.room_count < 2:
                raise ValueError('Bulk enquiries need at least two rooms.')
            if self.room_type_id:
                raise ValueError('Use the bulk room preferences for a group enquiry.')
            if self.room_preferences and sum(p.count for p in self.room_preferences) != self.room_count:
                raise ValueError('Room preference counts must match the requested room count.')
            keys = [(p.room_type_id, p.guests_per_room) for p in self.room_preferences]
            if len(keys) != len(set(keys)):
                raise ValueError('Combine repeated room preferences into one count.')
            if any(p.guests_per_room for p in self.room_preferences):
                minimum = sum(p.count * (p.guests_per_room or 1) for p in self.room_preferences)
                total = self.adults + self.children
                if total < minimum or (all(p.guests_per_room for p in self.room_preferences) and total != minimum):
                    raise ValueError('Guest count must match the requested room sharing.')
        return self


class EnquiryConversion(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    room_type_id: str = Field(min_length=1, max_length=100)
    room_number: str = Field(default='', max_length=100)
    status: Literal['pending', 'confirmed'] = 'pending'
    booking_source_id: str = Field(min_length=1, max_length=100)
    quote_hash: str = Field(min_length=32, max_length=100)


class EnquiryAllocation(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    room_type_id: str = Field(min_length=1, max_length=100)
    room_number: str = Field(default='', max_length=100)
    adults: int = Field(ge=1, le=100)
    children: int = Field(default=0, ge=0, le=100)


class BulkEnquiryConversion(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    allocations: list[EnquiryAllocation] = Field(min_length=2, max_length=30)
    booking_source_id: str = Field(min_length=1, max_length=100)
    status: Literal['pending', 'confirmed'] = 'pending'
    quote_hash: str | None = Field(default=None, min_length=32, max_length=100)
