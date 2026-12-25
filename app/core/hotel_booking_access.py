"""Reservation operators may enter historical stays; customers use public flows."""

BOOKING_DATE_POLICY_VERSION = 'hotel.booking-dates.v1'


def can_create_backdated_bookings(session) -> bool:
    role = getattr(session, 'role_context_role', None) or session.role
    return bool(
        session.user_id
        and session.tenant_id
        and session.tenant_id != 'platform_control'
        and session.tenant_db_name
        and role
        and role not in {'customer', 'guest', 'user', 'platform_staff', 'hotel_housekeeping'}
        and 'hotel.reservations.manage' in (session.permissions or [])
    )
