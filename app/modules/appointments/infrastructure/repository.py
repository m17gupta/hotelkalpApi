from datetime import UTC, datetime, timedelta
from hashlib import sha256
import json
from sqlalchemy import and_, func, or_, select, update
from app.modules.appointments.domain.scheduling import fail
from .models import Appointment, AppointmentCommand, AppointmentSettings


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


class Repository:
    def __init__(self, db, tenant_id):
        self.db, self.tenant_id = db, tenant_id

    def settings(self):
        return self.db.get(AppointmentSettings, self.tenant_id, populate_existing=True)

    def lock(self):
        # The same row serializes all slot-changing commands, including cancel.
        # Works on PostgreSQL and SQLite, unlike SQLite's ignored FOR UPDATE.
        result = self.db.execute(update(AppointmentSettings).where(
            AppointmentSettings.tenant_id == self.tenant_id,
        ).values(serial=AppointmentSettings.serial + 1))
        if result.rowcount != 1:
            fail(409, 'Configure Appointments before accepting bookings.')
        return self.settings()

    def replay(self, key, fingerprint):
        row = self.db.get(AppointmentCommand, digest([self.tenant_id, str(key)]))
        if row:
            if row.fingerprint != fingerprint:
                fail(409, 'This command key belongs to different input. Reload before retrying.')
            return {**row.result, 'replayed': True}

    def receipt(self, key, fingerprint, actor, operation, subject, result, now):
        self.db.add(AppointmentCommand(id=digest([self.tenant_id, str(key)]),
            tenant_id=self.tenant_id, actor_id=actor, operation=operation,
            fingerprint=fingerprint, subject_id=subject, result=result, occurred_at=now.isoformat()))

    def appointment(self, identity):
        return self.db.scalar(select(Appointment).where(
            Appointment.tenant_id == self.tenant_id, Appointment.id == identity))

    def busy(self, start, end):
        rows = self.db.execute(select(Appointment.starts_at, Appointment.blocked_until).where(
            Appointment.tenant_id == self.tenant_id,
            Appointment.status.in_(['requested', 'confirmed']),
            Appointment.starts_at < end.isoformat(), Appointment.blocked_until > start.isoformat(),
        ).limit(1001)).all()
        if len(rows) > 1000:
            fail(503, 'Appointment availability needs reconciliation before booking.')
        return [(datetime.fromisoformat(a), datetime.fromisoformat(b)) for a, b in rows]

    def check_rate(self, actor, now):
        count = self.db.scalar(select(func.count()).select_from(AppointmentCommand).where(
            AppointmentCommand.tenant_id == self.tenant_id,
            AppointmentCommand.actor_id == actor,
            AppointmentCommand.operation == 'public-book',
            AppointmentCommand.occurred_at > (now - timedelta(hours=1)).isoformat()))
        if count >= 5:
            fail(429, 'Too many booking requests. Please try later or contact the business.')

    def listing(self, limit, before, upcoming, now):
        query = select(Appointment).where(Appointment.tenant_id == self.tenant_id)
        if upcoming:
            query = query.where(Appointment.starts_at >= now.isoformat(), Appointment.status.in_(['requested', 'confirmed']))
        if before:
            try:
                point, identity = before.split('|', 1)
                datetime.fromisoformat(point)
            except (ValueError, TypeError):
                fail(422, 'Invalid appointment cursor.')
            query = query.where(or_(Appointment.starts_at > point if upcoming else Appointment.starts_at < point,
                and_(Appointment.starts_at == point, Appointment.id > identity if upcoming else Appointment.id < identity)))
        order = (Appointment.starts_at.asc(), Appointment.id.asc()) if upcoming else (Appointment.starts_at.desc(), Appointment.id.desc())
        return list(self.db.scalars(query.order_by(*order).limit(limit + 1)))
