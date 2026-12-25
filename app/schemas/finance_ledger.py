from typing import Literal
from pydantic import BaseModel, ConfigDict, Field

class Entry(BaseModel):
    model_config=ConfigDict(extra='forbid',str_strip_whitespace=True)
    kind:Literal['receipt','refund','credit']
    amount_minor:int=Field(gt=0,le=1000000000000,strict=True)
    currency:Literal['INR']='INR'
    mode:Literal['simulation','recorded']
    method:Literal['simulation','cash','bank','other']
    reference:str=Field(min_length=3,max_length=120)
    reason:str=Field(min_length=3,max_length=500)
    request_key:str=Field(pattern=r'^[A-Za-z0-9_-]{8,100}$')
    source_hash:str=Field(min_length=10,max_length=100)
    expected_revision:int=Field(ge=0,strict=True)
