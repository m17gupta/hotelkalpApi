from app.schemas.kalp_hotel.rooms import CreateRoomRequest, UpdateRoomRequest


def test_room_amenities_round_trip_with_canonical_alias():
    payload = CreateRoomRequest.model_validate({
        "roomNumber": "204",
        "roomTypeId": "deluxe",
        "roomTypeName": "Deluxe",
        "amenityIds": ["Wi-Fi (Free)", "Work Desk"],
    })
    assert payload.amenity_ids == ["Wi-Fi (Free)", "Work Desk"]
    assert payload.model_dump(by_alias=True)["amenityIds"] == ["Wi-Fi (Free)", "Work Desk"]


def test_room_amenity_update_is_focused_and_does_not_clear_other_fields():
    payload = UpdateRoomRequest.model_validate({"id": "room-1", "amenityIds": ["Minibar"]})
    assert payload.model_dump(exclude={"id"}, exclude_unset=True) == {"amenity_ids": ["Minibar"]}
