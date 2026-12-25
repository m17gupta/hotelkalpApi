"""Hookup publication control records; business content/media stay canonical elsewhere."""
from sqlalchemy import Boolean, ForeignKey, Index, Integer, JSON, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column
from app.db.base import Base


class Hookup(Base):
    __tablename__ = 'hookups'
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(36), ForeignKey('tenants.id'), unique=True)
    version: Mapped[int] = mapped_column(Integer, default=0)
    draft_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    preview_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    published_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    ever_published: Mapped[bool] = mapped_column(Boolean, default=False)


class HookupRevision(Base):
    __tablename__ = 'hookup_revisions'
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    hookup_id: Mapped[str] = mapped_column(String(36), ForeignKey('hookups.id'), index=True)
    number: Mapped[int] = mapped_column(Integer)
    vertical: Mapped[str] = mapped_column(String(64))
    slug: Mapped[str] = mapped_column(String(80))
    content: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[str] = mapped_column(String(32))
    __table_args__ = (UniqueConstraint('hookup_id', 'number'),)


class HookupSlug(Base):
    __tablename__ = 'hookup_slugs'
    path: Mapped[str] = mapped_column(String(160), primary_key=True)
    hookup_id: Mapped[str] = mapped_column(String(36), ForeignKey('hookups.id'), index=True)
    was_published: Mapped[bool] = mapped_column(Boolean, default=False)


class HookupCommand(Base):
    """Durable idempotency receipt AND transition audit, committed with the pointer."""
    __tablename__ = 'hookup_commands'
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(36), ForeignKey('tenants.id'), index=True)
    hookup_id: Mapped[str] = mapped_column(String(36), ForeignKey('hookups.id'))
    actor_id: Mapped[str] = mapped_column(String(36))
    operation: Mapped[str] = mapped_column(String(16))
    fingerprint: Mapped[str] = mapped_column(String(64))
    from_version: Mapped[int] = mapped_column(Integer)
    to_version: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[str] = mapped_column(String(32))


class HookupEvent(Base):
    __tablename__ = 'hookup_events'
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    hookup_id: Mapped[str] = mapped_column(String(36), ForeignKey('hookups.id'))
    revision_id: Mapped[str] = mapped_column(String(36), ForeignKey('hookup_revisions.id'))
    visit_id: Mapped[str] = mapped_column(String(36))
    kind: Mapped[str] = mapped_column(String(32))
    target: Mapped[str] = mapped_column(String(80), default='')
    source: Mapped[str] = mapped_column(String(24))
    fingerprint: Mapped[str] = mapped_column(String(64))
    occurred_at: Mapped[str] = mapped_column(String(32))
    __table_args__ = (Index('ix_hookup_events_time', 'hookup_id', 'occurred_at'),
                      Index('ix_hookup_events_visit', 'hookup_id', 'visit_id'))


TABLES = [Hookup.__table__, HookupRevision.__table__, HookupSlug.__table__, HookupCommand.__table__, HookupEvent.__table__]
