"""Run explicitly with python -m app.db.migrate_qr on an approved database."""
from sqlalchemy import Column, String, Boolean, Integer, ForeignKey, text
from app.db.base import Base
from app.db.models import TenantModel
from app.db.session import get_db_session
from app.core.config import get_settings


class Card(Base):
    __tablename__ = "business_qr_cards"
    id = Column(String(36), primary_key=True)
    tenant_id = Column(String(36), ForeignKey("tenants.id"), nullable=False, index=True)
    title = Column(String(120), nullable=False)
    details = Column(String(3000), nullable=False)
    active = Column(Boolean, nullable=False)
    analytics = Column(Boolean, nullable=False)
    requests = Column(Integer, nullable=False, default=0)
    version = Column(Integer, nullable=False, default=1)


def ensure_tables(db):
    connection = db.connection()
    if connection.dialect.name == "postgresql":
        connection.execute(text("SELECT pg_advisory_xact_lock(17017, 42001)"))
    Card.__table__.create(connection, checkfirst=True)


def migrate(db):
    ensure_tables(db)
    db.commit()


if __name__ == "__main__":
    sessions = get_db_session(get_settings())
    try:
        migrate(next(sessions))
    finally:
        sessions.close()
