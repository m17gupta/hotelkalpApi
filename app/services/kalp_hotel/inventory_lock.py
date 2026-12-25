"""Serialize Hotel inventory decisions across local and deployed API workers."""
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, UTC
from uuid import uuid4
from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError
from app.core.config import get_settings
from app.db.hotel_scope import get_hotel_database as get_runtime_motor_database

@asynccontextmanager
async def inventory_lock(db_name, namespace='hotel', *, property_catalogue=False):
    db=get_runtime_motor_database(get_settings(),database_name=db_name)
    owner=str(uuid4()); now=datetime.now(UTC)
    record={'owner':owner,'expiresAt':now+timedelta(minutes=5)}
    lock=db[f'{namespace}_inventory_locks']
    replaced=await lock.update_one({'_id':'inventory','expiresAt':{'$lt':now}},{'$set':record})
    if not replaced.matched_count:
        try: await lock.insert_one({'_id':'inventory',**record})
        except DuplicateKeyError: raise HTTPException(409,f'{namespace.title()} records are being updated. Refresh and try again.') from None
    try:
        yield
    finally: await lock.delete_one({'_id':'inventory','owner':owner})


def serialized_inventory(function):
    from functools import wraps
    @wraps(function)
    async def wrapped(db_name,*args,**kwargs):
        async with inventory_lock(db_name):
            return await function(db_name,*args,**kwargs)
    return wrapped
