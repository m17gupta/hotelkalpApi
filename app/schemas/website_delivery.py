"""Desired delivery settings; saving these never publishes or moves a card."""
import re
from typing import Literal
from uuid import UUID
from pydantic import BaseModel, ConfigDict, Field, field_validator

RESERVED = {'api', 'admin', 'kalptree', 'login', 'logout', 'assets', 'media', 'robots', 'sitemap'}

def route_segment(value: str) -> str:
    if len(value) > 63 or not re.fullmatch(r'[a-z0-9]+(?:-[a-z0-9]+)*', value) or value in RESERVED:
        raise ValueError('Use a lowercase non-reserved route segment.')
    return value

class WebsiteDeliveryWrite(BaseModel):
    model_config = ConfigDict(extra='forbid')
    expectedRevision: int = Field(ge=0)
    requestId: UUID
    mode: Literal['hub-path', 'platform-subdomain']
    hookupSuffix: str = 'hookup'

    @field_validator('hookupSuffix')
    @classmethod
    def suffix(cls, value: str) -> str:
        return route_segment(value)
