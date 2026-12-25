import logging
from contextlib import contextmanager
from typing import Generator
from sqlalchemy.orm import Session
from sqlalchemy import select
from motor.core import AgnosticDatabase
from pymongo.database import Database as MongoDatabase

from app.db.session import get_session_factory
from app.db.models import TenantModel
from app.db.mongo import get_runtime_mongo_database, get_runtime_motor_database
from app.core.config import get_settings

logger = logging.getLogger(__name__)

@contextmanager
def db_session_context() -> Generator[Session, None, None]:
    """
    Context manager for a SQL database session.
    """
    settings = get_settings()
    session_factory = get_session_factory(settings.database_url)
    session = session_factory()
    try:
        yield session
    finally:
        session.close()

async def get_tenant_motor_db(tenant_id: str, db: Session = None) -> AgnosticDatabase | None:
    """
    Resolves a tenant's MongoDB database and returns the motor client database.
    If a database session is not provided, one will be created.
    """
    settings = get_settings()
    
    def resolve_mongo_db_name(session: Session) -> str | None:
        tenant = session.scalar(select(TenantModel).where(TenantModel.id == tenant_id))
        if not tenant:
            # Fallback check if tenant_id is actually the slug
            tenant_by_slug = session.scalar(select(TenantModel).where(TenantModel.slug == tenant_id))
            if tenant_by_slug:
                return tenant_by_slug.mongo_db_name
            return None
        return tenant.mongo_db_name

    if db is not None:
        mongo_db_name = resolve_mongo_db_name(db)
    else:
        with db_session_context() as session:
            mongo_db_name = resolve_mongo_db_name(session)

    if not mongo_db_name:
        logger.error(f"Could not resolve mongo_db_name for tenant ID: {tenant_id}")
        return None

    return get_runtime_motor_database(settings, database_name=mongo_db_name)

def get_tenant_mongo_db(tenant_id: str, db: Session = None) -> MongoDatabase | None:
    """
    Resolves a tenant's MongoDB database and returns the synchronous pymongo database.
    If a database session is not provided, one will be created.
    """
    settings = get_settings()
    
    def resolve_mongo_db_name(session: Session) -> str | None:
        tenant = session.scalar(select(TenantModel).where(TenantModel.id == tenant_id))
        if not tenant:
            # Fallback check if tenant_id is actually the slug
            tenant_by_slug = session.scalar(select(TenantModel).where(TenantModel.slug == tenant_id))
            if tenant_by_slug:
                return tenant_by_slug.mongo_db_name
            return None
        return tenant.mongo_db_name

    if db is not None:
        mongo_db_name = resolve_mongo_db_name(db)
    else:
        with db_session_context() as session:
            mongo_db_name = resolve_mongo_db_name(session)

    if not mongo_db_name:
        logger.error(f"Could not resolve mongo_db_name for tenant ID: {tenant_id}")
        return None

    return get_runtime_mongo_database(settings, database_name=mongo_db_name)
