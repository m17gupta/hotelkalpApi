"""Typed room-type defaults and explicit per-room overrides; no legacy inference."""
from math import isfinite
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator


class RoomSize(BaseModel):
    model_config = ConfigDict(extra='forbid')
    value: float = Field(gt=0, le=100000)
    unit: Literal['sq_ft', 'sq_m']


class RoomAttribute(BaseModel):
    model_config = ConfigDict(extra='forbid', populate_by_name=True)
    key: str = Field(pattern=r'^[a-z][a-z0-9_]{0,39}$')
    label: str = Field(min_length=1, max_length=80)
    kind: Literal['text', 'number', 'boolean', 'choice']
    unit: str = Field(default='', max_length=20)
    options: list[str] = Field(default_factory=list, max_length=30)
    default_value: str | float | bool | None = Field(default=None, alias='defaultValue')

    @model_validator(mode='after')
    def valid_definition(self):
        if not self.label.strip():
            raise ValueError('Attribute label is required.')
        if self.kind == 'choice' and (not self.options or len(set(self.options)) != len(self.options) or any(not x.strip() or len(x) > 120 for x in self.options)):
            raise ValueError('Choice attributes require unique, nonempty options.')
        if self.kind != 'choice' and self.options:
            raise ValueError('Only choice attributes have options.')
        if self.unit and self.kind != 'number':
            raise ValueError('Units apply to numeric attributes only.')
        if self.default_value is not None:
            validate_value(self, self.default_value)
        return self


def validate_value(definition, value):
    kind = definition.kind
    valid = ((kind == 'text' and isinstance(value, str) and len(value) <= 500)
             or (kind == 'boolean' and isinstance(value, bool))
             or (kind == 'number' and type(value) in (int, float) and isfinite(value))
             or (kind == 'choice' and isinstance(value, str) and value in definition.options))
    if not valid:
        raise ValueError(f'Invalid value for {definition.label}.')


def validate_attributes(definitions, overrides=None):
    parsed = [RoomAttribute.model_validate(d) for d in definitions]
    if len(parsed) > 30 or len({d.key for d in parsed}) != len(parsed):
        raise ValueError('Use at most 30 attributes with unique keys.')
    by_key = {d.key: d for d in parsed}
    for key, value in (overrides or {}).items():
        if key not in by_key:
            raise ValueError(f'Unknown room attribute: {key}. Clear the override before changing room type.')
        validate_value(by_key[key], value)
    return parsed
