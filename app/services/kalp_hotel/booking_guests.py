"""Business-local guest associations; documents remain attached to customers."""
from fastapi import HTTPException
from app.repositories.kalp_hotel import customers


def require_registration_for_checkin(data: dict):
    if data.get('registration_pending') and str(data.get('status', '')).replace('-', '_') == 'checked_in':
        raise HTTPException(422, 'Complete this room’s guest registration through its group before check-in.')


async def validate_guests(db_name: str, data: dict) -> dict:
    primary = data.get("customer_id")
    companions = data.get("co_guests")
    if not primary and companions is None:
        return data  # Preserve legacy reservations without linked profiles.
    if not primary:
        raise HTTPException(422, "Select a primary guest profile.")
    ids = [str(primary)]
    normalized = []
    adult_count, child_count = 1, 0
    for guest in companions or []:
        identity = guest.get("customerId") or guest.get("customer_id")
        kind = guest.get("kind", "adult")
        if not identity or kind not in {"adult", "child"}:
            raise HTTPException(422, "Each accompanying guest needs a guest profile and adult/child type.")
        ids.append(str(identity))
        normalized.append({"customerId": str(identity), "kind": kind})
        adult_count += kind == "adult"
        child_count += kind == "child"
    if len(set(ids)) != len(ids):
        raise HTTPException(422, "A guest can only appear once in a reservation.")
    records = []
    for identity in ids:
        record = await customers.get_by_id(db_name, identity)
        if not record:
            raise HTTPException(422, "Select guest profiles belonging to this business.")
        records.append(record)
    canonical_ids = [str(record.id) for record in records]
    if len(set(canonical_ids)) != len(canonical_ids):
        raise HTTPException(422, "A guest can only appear once in a reservation.")
    adults, children = data.get("adults", 1), data.get("children", 0)
    if adults < 1 or children < 0 or adult_count > adults or child_count > children:
        raise HTTPException(422, "Linked guests exceed the reservation's adult/child counts.")
    pending = adult_count != adults or child_count != children
    if companions is not None and pending and not data.get('registration_pending'):
        raise HTTPException(422, "Link one guest profile for every adult and child.")
    primary_record = records[0]
    return data | {
        **({'registration_pending':pending} if 'registration_pending' in data else {}),
        "customer_id": canonical_ids[0],
        "guest_name": f"{primary_record.first_name} {primary_record.last_name}".strip(),
        "guest_email": primary_record.email,
        "guest_phone": primary_record.phone or "",
        "co_guests": [guest | {"customerId": canonical_ids[index + 1]} for index, guest in enumerate(normalized)],
    }
