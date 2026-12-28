from uuid import uuid4

from sqlalchemy import (JSON, BigInteger, CheckConstraint, Column, DateTime,
                        ForeignKey, ForeignKeyConstraint, Index, Integer, String,
                        Text, func)
from sqlalchemy.dialects.postgresql import JSONB

from app.db.base import Base


class Event(Base):
    __tablename__ = "business_events"
    tenant_id = Column(String(36), ForeignKey("tenants.id"), primary_key=True)
    id = Column(String(36), primary_key=True, default=lambda: str(uuid4()))
    title = Column(String(200), nullable=False)
    description = Column(Text, nullable=False)
    event_type = Column(String(100), nullable=False)
    status = Column(String(20), nullable=False)
    timezone = Column(String(80), nullable=False)
    venue = Column(String(300), nullable=False)
    capacity = Column(Integer)
    revision = Column(Integer, nullable=False, default=1)
    updated_by = Column(String(255), nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)
    __table_args__ = (
        CheckConstraint("capacity IS NULL OR capacity > 0"),
        CheckConstraint("status IN ('draft','published','cancelled')"),
        Index("ix_events_recent", "tenant_id", "updated_at", "id"),
    )


class EventChild:
    tenant_id = Column(String(36), primary_key=True)
    event_id = Column(String(36), primary_key=True)
    position = Column(Integer, primary_key=True)


def parent():
    return ForeignKeyConstraint(["tenant_id", "event_id"],
                                ["business_events.tenant_id", "business_events.id"],
                                ondelete="CASCADE")


class EventSession(EventChild, Base):
    __tablename__ = "business_event_sessions"
    label = Column(String(160), nullable=False)
    entry_at = Column(DateTime(timezone=True))
    starts_at = Column(DateTime(timezone=True), nullable=False)
    ends_at = Column(DateTime(timezone=True), nullable=False)
    __table_args__ = (parent(), CheckConstraint("ends_at > starts_at AND (entry_at IS NULL OR entry_at <= starts_at)"),
                      Index("ix_event_schedule", "tenant_id", "starts_at"))


class EventSection(EventChild, Base):
    __tablename__ = "business_event_sections"
    heading = Column(String(150), nullable=False)
    items = Column(JSON().with_variant(JSONB(), "postgresql"), nullable=False)
    __table_args__ = (parent(),)


class EventPass(EventChild, Base):
    __tablename__ = "business_event_passes"
    label = Column(String(100), nullable=False)
    currency = Column(String(3), nullable=False)
    price_minor = Column(BigInteger, nullable=False)
    admits = Column(Integer, nullable=False)
    __table_args__ = (parent(), CheckConstraint("price_minor >= 0 AND admits > 0"))


class EventPreferences(Base):
    __tablename__ = "business_event_preferences"
    tenant_id = Column(String(36), ForeignKey("tenants.id"), primary_key=True)
    revision = Column(Integer, nullable=False)
    venue = Column(String(300), nullable=False)
    timezone = Column(String(80), nullable=False)
    capacity = Column(Integer)
    event_type = Column(String(100), nullable=False)
    description = Column(Text, nullable=False)
    profile_links = Column(JSON, nullable=False, default=list, server_default="[]")
    locks = Column(JSON, nullable=False)
    passes = Column(JSON, nullable=False)
    updated_by = Column(String(255), nullable=False)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)
    __table_args__ = (CheckConstraint("capacity IS NULL OR capacity > 0"),)
