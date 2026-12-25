"""Platform-owned UI wording. No tenant or customer content belongs in these tables."""
from sqlalchemy import Index, Integer, JSON, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column
from app.db.base import Base


class InterfaceCatalog(Base):
    __tablename__ = "interface_catalogs"
    base_version: Mapped[str] = mapped_column(String(64), primary_key=True)
    revision: Mapped[int] = mapped_column(Integer, default=0)
    published_revision: Mapped[int] = mapped_column(Integer, default=0)
    draft: Mapped[dict] = mapped_column(JSON, default=dict)
    published: Mapped[dict] = mapped_column(JSON, default=dict)


class InterfaceCatalogRevision(Base):
    """Immutable revision, command receipt and audit in the same SQL transaction."""
    __tablename__ = "interface_catalog_revisions"
    command_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    base_version: Mapped[str] = mapped_column(String(64), index=True)
    revision: Mapped[int] = mapped_column(Integer)
    actor_id: Mapped[str] = mapped_column(String(64))
    operation: Mapped[str] = mapped_column(String(12))
    fingerprint: Mapped[str] = mapped_column(String(64))
    reason: Mapped[str] = mapped_column(String(500))
    occurred_at: Mapped[str] = mapped_column(String(32))
    result: Mapped[dict] = mapped_column(JSON)
    __table_args__ = (
        UniqueConstraint("base_version", "revision", name="uq_interface_catalog_revision"),
        Index("ix_interface_catalog_actor_time", "actor_id", "occurred_at"),
    )


TABLES = (InterfaceCatalog.__table__, InterfaceCatalogRevision.__table__)
