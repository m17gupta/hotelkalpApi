from __future__ import annotations

from sqlalchemy import inspect

from app.core.config import Settings
from app.db.models import (
    ProvisioningWorkflowModel,
    ScopeInvitationModel,
    ScopeMembershipModel,
    ScopeMembershipRoleModel,
)
from app.db.session import get_engine, schema_bootstrap_enabled


PROVISIONING_TABLES = (
    ScopeInvitationModel.__table__,
    ScopeMembershipModel.__table__,
    ScopeMembershipRoleModel.__table__,
    ProvisioningWorkflowModel.__table__,
)


def migrate_provisioning_schema(settings: Settings) -> None:
    """Idempotently add Checkpoint C tables without changing existing records."""
    if not schema_bootstrap_enabled(settings):
        return
    engine = get_engine(settings.database_url)
    for table in PROVISIONING_TABLES:
        table.create(bind=engine, checkfirst=True)
    
    # Ensure mongo_uri column exists in tenants table and metadata_json in tenant_websites table
    try:
        inspector = inspect(engine)
        columns = [col["name"] for col in inspector.get_columns("tenants")]
        if "mongo_uri" not in columns:
            from sqlalchemy import text
            with engine.begin() as conn:
                conn.execute(text("ALTER TABLE tenants ADD COLUMN mongo_uri TEXT"))
                
        # Only add metadata_json if table exists and does not already have it
        if inspector.has_table("tenant_websites"):
            columns_web = [col["name"] for col in inspector.get_columns("tenant_websites")]
            if "metadata_json" not in columns_web:
                from sqlalchemy import text
                with engine.begin() as conn:
                    # SQLite supports JSON as TEXT or via JSON type depending on version/dialect, TEXT is universal
                    col_type = "TEXT" if engine.dialect.name == "sqlite" else "JSON"
                    conn.execute(text(f"ALTER TABLE tenant_websites ADD COLUMN metadata_json {col_type}"))
    except Exception as exc:
        import logging
        logging.getLogger(__name__).warning("Failed to run tenants/tenant_websites table migrations: %s", exc)



def provisioning_schema_status(settings: Settings) -> dict[str, bool]:
    inspector = inspect(get_engine(settings.database_url))
    return {table.name: inspector.has_table(table.name) for table in PROVISIONING_TABLES}


def rollback_provisioning_application(settings: Settings) -> dict[str, bool]:
    """Application rollback deliberately preserves all provisioning audit tables."""
    return provisioning_schema_status(settings)
