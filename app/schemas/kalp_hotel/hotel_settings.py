from typing import Optional, Literal
from datetime import datetime
from pydantic import BaseModel, Field, field_validator
from zoneinfo import ZoneInfo
from app.schemas.brand_assets import AssetSelection


class HotelConfigurationIssue(BaseModel):
    contractVersion: Literal["hotel.configuration-issue.v1"] = "hotel.configuration-issue.v1"
    code: Literal["HOTEL_TIMEZONE_REQUIRED", "HOTEL_TIMEZONE_INVALID", "HOTEL_PROFILE_UNAVAILABLE", "BUSINESS_PROFILE_TIMEZONE_AUTHORITATIVE"]
    reason: Literal["missing_configuration", "invalid_configuration", "dependency_unavailable", "canonical_setting"]
    field: Literal["localization.timezone"] = "localization.timezone"
    message: str
    nextAction: str


class HotelConfigurationError(BaseModel):
    # Other existing Hotel summary failures (for example receipt reconciliation)
    # retain their textual detail; locale issues have the structured contract.
    detail: HotelConfigurationIssue | str


class UpdateHotelSettingsRequest(BaseModel):
    map_link: str | None = Field(default=None, alias='mapLink', max_length=500)

    @field_validator('map_link')
    @classmethod
    def secure_public_map(cls, value):
        from urllib.parse import urlsplit
        if not value:
            return value
        url = urlsplit(value)
        if url.scheme != 'https' or not url.hostname or url.username or url.password or any(c.isspace() for c in value):
            raise ValueError('Use a public HTTPS map link.')
        return value

    model_config = {'populate_by_name':True}
    logo_assets: AssetSelection | None = Field(default=None,alias='logoAssets')
    timezone: str | None = None

    @field_validator("timezone")
    @classmethod
    def valid_timezone(cls, value):
        if value:
            try: ZoneInfo(value)
            except Exception: raise ValueError("Use an IANA timezone, such as Asia/Kolkata.")
        return value

    cancellation_policy: Optional[str] = None
    child_policy: Optional[str] = None
    pet_policy: Optional[str] = None
    latitude: Optional[str] = None
    longitude: Optional[str] = None
    legal_name: Optional[str] = None
    name: Optional[str] = None
    short_description: Optional[str] = None
    address: Optional[str] = None
    contact_number: Optional[str] = None
    email: Optional[str] = None
    check_in_time: Optional[str] = None
    check_out_time: Optional[str] = None
    star_rating: Optional[int] = None
    logo_url: Optional[str] = None
    city: Optional[str] = None
    country: Optional[str] = None
    website: Optional[str] = None
    phone: Optional[str] = None

    def to_update_dict(self) -> dict:
        """Return only the fields that were explicitly set (non-None)."""
        result = {k: v for k, v in self.model_dump(by_alias=True).items() if v is not None}
        # Explicit timezone clearing must reach the authority check, rather than
        # return success while silently retaining a canonical configured value.
        if "timezone" in self.model_fields_set:
            result["timezone"] = self.timezone or ""
        return result


class HotelSettingsResponse(BaseModel):
    map_link: str = Field(default='', alias='mapLink')
    amenity_ids: list[str] = Field(default_factory=list,alias='amenityIds')
    amenities_revision: int = Field(default=0,alias='amenitiesRevision')
    use_floors: bool = Field(default=False, alias="useFloors")
    timezone: str = ""
    timezoneSource: Literal["business_blueprint_v2", "business_blueprint_legacy", "hotel_settings_legacy", "missing"] = "missing"
    timezoneLegacyConflict: bool = False
    model_config = {"populate_by_name": True}

    cancellation_policy: str = Field(default="", alias="cancellationPolicy")
    child_policy: str = Field(default="", alias="childPolicy")
    pet_policy: str = Field(default="", alias="petPolicy")
    latitude: str = ""
    longitude: str = ""
    id: str = Field(default="")
    legal_name: str = Field(default="", alias="legalName")
    name: str = Field(default="")
    short_description: str = Field(default="", alias="shortDescription")
    address: str = Field(default="")
    contact_number: str = Field(default="", alias="contactNumber")
    email: str = Field(default="")
    check_in_time: str = Field(default="14:00", alias="checkInTime")
    check_out_time: str = Field(default="11:00", alias="checkOutTime")
    star_rating: int = Field(default=3, alias="starRating")
    logo_url: str = Field(default="", alias="logoUrl")
    logo_assets: AssetSelection | None = Field(default=None,alias='logoAssets')
    city: str = Field(default="")
    country: str = Field(default="")
    website: str = Field(default="")
    phone: str = Field(default="")
    created_at: Optional[datetime] = Field(default=None, alias="createdAt")
    updated_at: Optional[datetime] = Field(default=None, alias="updatedAt")
