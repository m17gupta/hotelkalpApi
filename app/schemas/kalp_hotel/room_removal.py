from typing import Literal
from pydantic import Field
from app.schemas.kalp_hotel.inventory_commands import StrictModel

class RoomRemoval(StrictModel):
    action:Literal['inactive','delete','transfer']
    target_room_id:str|None=Field(default=None,min_length=1,max_length=100)
    preview_hash:str=Field(min_length=64,max_length=64)
    request_key:str=Field(min_length=8,max_length=100,pattern=r'^[A-Za-z0-9_-]+$')
