"""Additive, idempotent business allocation control-plane table."""
from app.db.models import BusinessAllocationModel
from app.db.session import get_engine
from sqlalchemy import inspect, text

def migrate_business_allocation_schema(settings):
    engine=get_engine(settings.database_url)
    BusinessAllocationModel.__table__.create(engine, checkfirst=True)
    columns={column['name'] for column in inspect(engine).get_columns('business_allocations')}
    if 'tags_json' not in columns:
        with engine.begin() as connection:
            connection.execute(text("ALTER TABLE business_allocations ADD COLUMN tags_json JSON"))
            connection.execute(text("UPDATE business_allocations SET tags_json = '[]' WHERE tags_json IS NULL"))
