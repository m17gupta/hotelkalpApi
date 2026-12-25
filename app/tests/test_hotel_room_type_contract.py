from app.models.kalp_hotel.room_types import KalpHotelRoomType
from app.repositories.kalp_hotel.compatibility import storage_fields
from app.schemas.kalp_hotel.room_types import CreateRoomTypeRequest, UpdateRoomTypeRequest


def test_room_type_create_storage_and_response_aliases_round_trip():
    payload = CreateRoomTypeRequest.model_validate({
        "roomName": "Suite",
        "roomCategory": "Suite",
        "bedType": "King",
        "maxOccupancy": 8,
        "basePrice": 3000,
        "currency": "INR",
        "refundable": True,
    })
    stored = storage_fields(KalpHotelRoomType, payload.model_dump())
    expected = {
        "roomName": "Suite",
        "roomCategory": "Suite",
        "bedType": "King",
        "maxOccupancy": 8,
        "basePrice": 3000,
        "currency": "INR",
        "refundable": True,
    }
    assert {key: stored[key] for key in expected} == expected
    response = KalpHotelRoomType(id="rm2", **stored).model_dump(by_alias=True)
    expected_response = {
        "id": "rm2",
        "roomName": "Suite",
        "roomCategory": "Suite",
        "bedType": "King",
        "maxOccupancy": 8,
        "basePrice": 3000,
        "currency": "INR",
        "refundable": True,
    }
    assert {key: response[key] for key in expected_response} == expected_response


def test_room_type_update_is_partial_and_accepts_legacy_python_names():
    payload = UpdateRoomTypeRequest.model_validate({"id": "rm2", "room_name": "Suite Plus", "base_price": 3200})
    changed = payload.model_dump(exclude={"id"}, exclude_unset=True)
    assert changed == {"room_name": "Suite Plus", "base_price": 3200}
    assert storage_fields(KalpHotelRoomType, changed) == {"roomName": "Suite Plus", "basePrice": 3200}


def test_room_type_validation_rejects_invalid_occupancy_and_currency_is_preserved():
    try:
        CreateRoomTypeRequest.model_validate({"roomName": "Broken", "maxOccupancy": 0})
    except ValueError:
        pass
    else:
        raise AssertionError("maxOccupancy below one must be rejected")
    payload = UpdateRoomTypeRequest.model_validate({"id": "rm2", "currency": "USD", "refundable": False})
    assert payload.model_dump(exclude={"id"}, exclude_unset=True) == {"refundable": False, "currency": "USD"}
