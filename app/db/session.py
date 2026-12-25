from collections.abc import Generator
from functools import lru_cache

from fastapi import Depends
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.schema import CreateSchema
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import Settings, get_settings
from app.db.base import Base
from app.db.schema_registry import auto_create_tables
from app.db.governance_models import GovernanceBase


def _normalize_database_url(database_url: str) -> str:
    if database_url.startswith("postgres://"):
        return "postgresql+psycopg://" + database_url[len("postgres://") :]
    if database_url.startswith("postgresql://") and "://" in database_url and "+psycopg" not in database_url.split("://", 1)[0]:
        return "postgresql+psycopg://" + database_url[len("postgresql://") :]
    return database_url


def _build_engine(database_url: str) -> Engine:
    database_url = _normalize_database_url(database_url)
    engine_kwargs: dict[str, object] = {"future": True}
    
    if database_url.startswith("sqlite"):
        engine_kwargs["connect_args"] = {"check_same_thread": False}
        if database_url.endswith(":memory:"):
            engine_kwargs["poolclass"] = StaticPool
    else:
        # For non-sqlite (PostgreSQL), add pool resilience
        engine_kwargs["pool_pre_ping"] = True
        engine_kwargs["pool_recycle"] = 300  # Recycle connections every 5 minutes to avoid frequent remote reconnection overhead
        engine_kwargs["pool_size"] = 10
        engine_kwargs["max_overflow"] = 15
        engine_kwargs["pool_timeout"] = 30
        engine_kwargs["connect_args"] = {
            "connect_timeout": 30,
            "options": "-c statement_timeout=60000 -c lock_timeout=30000",
            "keepalives": 1,
            "keepalives_idle": 30,
            "keepalives_interval": 10,
            "keepalives_count": 5,
        }

    engine = create_engine(database_url, **engine_kwargs)
    if database_url.startswith("sqlite"):
        engine = engine.execution_options(schema_translate_map={"governance_registry": None})
   
    return engine


_ENGINES: dict[str, Engine] = {}


def get_engine(database_url: str) -> Engine:
    database_url = _normalize_database_url(database_url)
    if database_url not in _ENGINES:
        _ENGINES[database_url] = _build_engine(database_url)
    return _ENGINES[database_url]


@lru_cache
def get_session_factory(database_url: str) -> sessionmaker[Session]:
    return sessionmaker(bind=get_engine(database_url), autoflush=False, autocommit=False)


def schema_bootstrap_enabled(settings: Settings) -> bool:
    auto_create = settings.control_schema_auto_create
    if auto_create is None:
        auto_create = settings.env in {"development", "test", "testing"}
    return auto_create


def init_db(settings: Settings) -> None:
    if not schema_bootstrap_enabled(settings):
        return
    database_url = _normalize_database_url(settings.database_url)
    engine = get_engine(database_url)
    # Production schema changes belong to reviewed migrations. Development and
    # test bootstrap creates only the governed control-plane allowlist; legacy
    # Hotel, Travel, Customer and raw SMTP tables are intentionally excluded.
    Base.metadata.create_all(bind=engine, tables=auto_create_tables())
    if engine.dialect.name == "postgresql":
        with engine.begin() as connection:
            connection.execute(CreateSchema("governance_registry", if_not_exists=True))
    GovernanceBase.metadata.create_all(bind=engine)
    from app.db.migrate_business_allocations import migrate_business_allocation_schema
    migrate_business_allocation_schema(settings)
    from app.db.migrate_platform_vertical_configs import migrate_platform_vertical_configs
    migrate_platform_vertical_configs(settings)


def clear_db_caches() -> None:
    get_session_factory.cache_clear()
    for engine in list(_ENGINES.values()):
        try:
            engine.dispose()
        except Exception:
            pass
    _ENGINES.clear()


def get_db_session(settings: Settings = Depends(get_settings)) -> Generator[Session, None, None]:
    session_factory = get_session_factory(settings.database_url)
    session = session_factory()

    try:
        yield session
    finally:
        session.close()
