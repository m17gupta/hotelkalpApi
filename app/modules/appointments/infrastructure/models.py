"""Business-scoped appointment reservation aggregate and durable command audit."""
from sqlalchemy import ForeignKey, Index, Integer, JSON, String
from sqlalchemy.orm import Mapped, mapped_column
from app.db.base import Base


class AppointmentSettings(Base):
    __tablename__ = 'appointment_settings'
    tenant_id: Mapped[str] = mapped_column(String(36), ForeignKey('tenants.id'), primary_key=True)
    revision: Mapped[int] = mapped_column(Integer, default=1)
    serial: Mapped[int] = mapped_column(Integer, default=0)
    config: Mapped[dict] = mapped_column(JSON)


class Appointment(Base):
    __tablename__ = 'appointments'
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(36), ForeignKey('tenants.id'))
    revision: Mapped[int] = mapped_column(Integer, default=1)
    service_id: Mapped[str] = mapped_column(String(40))
    service_name: Mapped[str] = mapped_column(String(100))
    starts_at: Mapped[str] = mapped_column(String(32))
    ends_at: Mapped[str] = mapped_column(String(32))
    blocked_until: Mapped[str] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(20))
    customer: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[str] = mapped_column(String(32))
    __table_args__ = (Index('ix_appointments_business_start', 'tenant_id', 'starts_at', 'id'),)


class AppointmentCommand(Base):
    __tablename__ = 'appointment_commands'
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(36), ForeignKey('tenants.id'))
    actor_id: Mapped[str] = mapped_column(String(64))
    operation: Mapped[str] = mapped_column(String(32))
    fingerprint: Mapped[str] = mapped_column(String(64))
    subject_id: Mapped[str] = mapped_column(String(36))
    result: Mapped[dict] = mapped_column(JSON)
    occurred_at: Mapped[str] = mapped_column(String(32))
    __table_args__ = (Index('ix_appointment_commands_abuse', 'tenant_id', 'actor_id', 'occurred_at'),)


TABLES = [AppointmentSettings.__table__, Appointment.__table__, AppointmentCommand.__table__]
