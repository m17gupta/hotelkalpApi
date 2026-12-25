from __future__ import annotations

from sqlalchemy import inspect

from app.core.config import Settings
from app.db.models import (
    EmailConnectionCredentialModel,
    EmailConnectionModel,
    EmailConnectionVerificationModel,
    EmailDispatchModel,
    EmailDispatchAttemptModel,
    EmailDeliveryReceiptModel,
    EmailSuppressionModel,
    EmailAudienceMemberModel,
    EmailAutomationRuleModel,
    EmailAutomationRevisionModel,
    EmailAutomationObservationModel,
    EmailReplayRequestModel,
)
from app.db.session import get_engine, schema_bootstrap_enabled


EMAIL_TABLES = (
    EmailConnectionModel.__table__,
    EmailConnectionCredentialModel.__table__,
    EmailConnectionVerificationModel.__table__,
    EmailDispatchModel.__table__,
    EmailDispatchAttemptModel.__table__,
    EmailDeliveryReceiptModel.__table__,
    EmailSuppressionModel.__table__,
    EmailAudienceMemberModel.__table__,
    EmailAutomationRuleModel.__table__,
    EmailAutomationRevisionModel.__table__,
    EmailAutomationObservationModel.__table__,
    EmailReplayRequestModel.__table__,
)


def migrate_email_schema(settings: Settings) -> None:
    """Idempotently add the governed email connection foundation."""
    if not schema_bootstrap_enabled(settings):
        return
    engine = get_engine(settings.database_url)
    for table in EMAIL_TABLES:
        table.create(bind=engine, checkfirst=True)


def email_schema_status(settings: Settings) -> dict[str, bool]:
    inspector = inspect(get_engine(settings.database_url))
    return {table.name: inspector.has_table(table.name) for table in EMAIL_TABLES}


def rollback_email_application(settings: Settings) -> dict[str, bool]:
    """Application rollback preserves credential rotation and audit evidence."""
    return email_schema_status(settings)
