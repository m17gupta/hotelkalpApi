from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)


class FloorCreate(StrictModel):
    label: str = Field(min_length=1, max_length=80)
    display_name: str = Field(default='', max_length=120)


class FloorUpdate(StrictModel):
    revision: int = Field(ge=1)
    display_name: str = Field(min_length=1, max_length=120)
    active: bool
    sort_order: int = Field(ge=-10000, le=10000)


class FloorReconcile(StrictModel):
    revision: int = Field(ge=0)


class RoomMetadata(StrictModel):
    room_type_id: str | None = Field(default=None, min_length=1, max_length=100)
    floor_id: str | None = Field(default=None, min_length=1, max_length=100)
    floor: str | None = Field(default=None, max_length=80)
    readiness: Literal['Ready', 'Cleaning', 'Maintenance', 'Unconfirmed'] | None = None

    @model_validator(mode='after')
    def explicit_values(self):
        if not self.model_fields_set or any(getattr(self, k) is None for k in self.model_fields_set):
            raise ValueError('Select at least one metadata field; null cannot clear unrelated data.')
        return self


class RoomRange(StrictModel):
    start: str = Field(min_length=1, max_length=40, pattern=r'^[A-Za-z0-9-]+$')
    count: int = Field(strict=True, ge=1, le=50)
    metadata: RoomMetadata
    numbers: list[str] | None = Field(default=None, min_length=1, max_length=50)
    create_only: bool = False

    @model_validator(mode='after')
    def explicit_numbers(self):
        import re
        if self.numbers is not None:
            labels=[n.strip() for n in self.numbers]
            if any(not re.fullmatch(r'[A-Za-z0-9-]{1,12}',n) for n in labels):
                raise ValueError('Room numbers must use 1–12 letters, digits or hyphens.')
            if len({n.casefold() for n in labels})!=len(labels): raise ValueError('Each room number must be unique.')
            if self.count!=len(labels) or self.start!=labels[0]: raise ValueError('Room number list does not match the requested count.')
            self.numbers=labels
        elif not re.fullmatch(r'[A-Za-z0-9-]*[0-9]+',self.start):
            raise ValueError('A legacy room series must start with a label ending in digits.')
        return self


class RoomRangeSave(RoomRange):
    request_key: str = Field(min_length=8, max_length=100, pattern=r'^[A-Za-z0-9_-]+$')
    preview_hash: str = Field(min_length=64, max_length=64)


class FloorItem(BaseModel):
    id: str
    label: str
    displayName: str
    active: bool
    sortOrder: int
    source: str


class FloorSaved(BaseModel):
    item: FloorItem
    revision: int


class FloorCatalog(BaseModel):
    contractVersion: Literal['hotel.inventory.v1']
    enabled: bool
    revision: int
    items: list[FloorItem]
    legacyLabels: list[str]
    reconciliationRequired: bool


class RangeItem(BaseModel):
    number: str
    action: Literal['create', 'update']
    id: str | None


class RangePreview(BaseModel):
    contractVersion: Literal['hotel.inventory.v1']
    items: list[RangeItem]
    createCount: int
    updateCount: int
    metadata: dict
    previewHash: str


class RangeSaved(RangePreview):
    status: Literal['complete']
    confirmedCount: int


class RangeNotReceived(BaseModel):
    status: Literal['not_received']
    confirmedCount: Literal[0]
