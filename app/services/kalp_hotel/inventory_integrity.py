"""Read-only operational inventory diagnostics; never guesses replacement IDs."""
from app.repositories.kalp_hotel import room_types, rooms


async def inspect(name):
    kinds = {row.id: row for row in await room_types.list_all(name)}
    inventory = await rooms.list_all(name)
    issues = []
    numbers = {}
    for room in inventory:
        number = str(room.room_number).strip()
        numbers.setdefault(number, []).append(room.id)
        if room.room_type_id not in kinds:
            issues.append({'code': 'MISSING_ROOM_TYPE', 'roomId': room.id, 'roomNumber': number, 'roomTypeId': room.room_type_id})
    for number, ids in numbers.items():
        if len(ids) > 1: issues.append({'code': 'DUPLICATE_ROOM_NUMBER', 'roomNumber': number, 'roomIds': ids})
    for kind in kinds.values():
        if kind.default_occupancy is None:
            issues.append({'code': 'NORMAL_OCCUPANCY_UNCONFIGURED', 'roomTypeId': kind.id})
        if not any(room.room_type_id == kind.id and room.is_active and not room.is_test and not room.sample_data for room in inventory):
            issues.append({'code': 'NO_REGISTERED_ACTIVE_ROOMS', 'roomTypeId': kind.id})
    return {'contractVersion': 'hotel.inventory.v1', 'roomCount': len(inventory), 'roomTypeCount': len(kinds),
            'issues': issues, 'mutationsPerformed': False}
