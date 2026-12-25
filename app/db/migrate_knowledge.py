from __future__ import annotations

from sqlalchemy import inspect, text

from app.core.config import Settings
from app.db.session import get_engine, schema_bootstrap_enabled


KNOWLEDGE_UPDATED_AT_TABLES = (
    "knowledge_sources",
    "knowledge_documents",
    "knowledge_work_items",
    "website_releases",
    "website_installations",
    "website_upgrade_runs",
)


def migrate_knowledge_schema(settings: Settings) -> None:
    """Add columns introduced after the initial knowledge tables were created.

    ``create_all`` creates new tables but deliberately does not mutate existing
    production tables. This small idempotent compatibility migration keeps
    installations made during the V2 foundation work readable without dropping
    or recreating any user data.
    """
    if not schema_bootstrap_enabled(settings):
        return
    engine = get_engine(settings.database_url)
    existing = inspect(engine)
    with engine.begin() as connection:
        for table in KNOWLEDGE_UPDATED_AT_TABLES:
            if not existing.has_table(table):
                continue
            columns = {column["name"] for column in existing.get_columns(table)}
            if "updated_at" in columns:
                continue
            if engine.dialect.name == "postgresql":
                connection.execute(text(f'ALTER TABLE "{table}" ADD COLUMN updated_at TIMESTAMP WITH TIME ZONE'))
                connection.execute(text(f'UPDATE "{table}" SET updated_at = COALESCE(created_at, CURRENT_TIMESTAMP)'))
                connection.execute(text(f'ALTER TABLE "{table}" ALTER COLUMN updated_at SET NOT NULL'))
            else:
                connection.execute(text(f'ALTER TABLE "{table}" ADD COLUMN updated_at DATETIME'))
                connection.execute(text(f'UPDATE "{table}" SET updated_at = COALESCE(created_at, CURRENT_TIMESTAMP)'))
