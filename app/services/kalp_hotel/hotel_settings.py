from app.repositories.kalp_hotel import hotel_settings as repo
from app.core.config import get_settings
from app.db.hotel_scope import get_hotel_database
from app.services.brand_assets import business_document
from app.services.business_profile import validate_timezone
from app.schemas.kalp_hotel.hotel_settings import HotelConfigurationIssue
from fastapi import HTTPException
from pymongo.errors import PyMongoError
from sqlalchemy.exc import SQLAlchemyError


def timezone_issue(code, reason, message, next_action):
    return HotelConfigurationIssue(code=code, reason=reason, message=message, nextAction=next_action).model_dump()


def invalid_timezone():
    return HTTPException(409, timezone_issue(
        "HOTEL_TIMEZONE_INVALID", "invalid_configuration", "The saved business timezone is invalid.",
        "Choose a valid IANA timezone in Business Profile and reload Hotel.",
    ))


async def canonical_timezone(db_name):
    try:
        document = await business_document(get_hotel_database(get_settings(), database_name=db_name))
    except (PyMongoError, SQLAlchemyError):
        raise HTTPException(503, timezone_issue(
            "HOTEL_PROFILE_UNAVAILABLE", "dependency_unavailable",
            "Business settings could not be loaded. The saved timezone could not be confirmed.",
            "Reload Business Profile to check the saved state before trying again.",
        )) from None
    source = document if "localization" in document else document.get("payload") or {}
    if not isinstance(source, dict):
        raise invalid_timezone()
    localization = source.get("localization")
    if localization is None:
        localization = {}
    if not isinstance(localization, dict):
        raise invalid_timezone()
    present = "timezone" in localization
    raw = localization.get("timezone")
    value = "" if raw is None else raw
    if not isinstance(value, str):
        raise invalid_timezone()
    if value:
        try:
            validate_timezone(value)
        except ValueError:
            raise invalid_timezone() from None
    origin = "business_blueprint_v2" if document.get("tenant") else "business_blueprint_legacy"
    return present, value, origin


async def validate_logo(db_name, data):
    if data.get('logoAssets') is not None or data.get('logo_assets') is not None:
        from app.schemas.brand_assets import AssetSelection
        from app.services.brand_assets import validate_selection
        from app.services.kalp_hotel.invoices import database
        value = data['logoAssets'] if data.get('logoAssets') is not None else data['logo_assets']
        await validate_selection(database(db_name),AssetSelection.model_validate(value))


async def get_first(db_name: str) -> dict | None:
    """Project the saved business timezone without copying it into Hotel storage.

    A Hotel is its registered business. Blueprint localization therefore wins
    over the historical Hotel profile, including an explicitly cleared value.
    An absent field retains the old saved timezone for compatibility. The shared
    document resolver validates the Blueprint against the registered tenant.
    """
    try:
        item = await repo.get_first(db_name)
    except PyMongoError:
        raise HTTPException(503, timezone_issue(
            "HOTEL_PROFILE_UNAVAILABLE", "dependency_unavailable",
            "Hotel settings could not be loaded. The saved settings could not be confirmed.",
            "Reload Hotel settings to check the saved state before trying again.",
        )) from None
    present, timezone, origin = await canonical_timezone(db_name)
    result = item.model_dump(by_alias=True) if item else {}
    legacy_timezone = result.get("timezone") or ""
    if present:
        result.update(timezone=timezone, timezoneSource=origin,
                      timezoneLegacyConflict=bool(legacy_timezone and legacy_timezone != timezone))
    elif result:
        result.update(timezoneSource="hotel_settings_legacy" if legacy_timezone else "missing", timezoneLegacyConflict=False)
    return result or None


async def create(db_name: str, data: dict) -> dict:
    return await upsert(db_name, data)


async def delete(db_name: str) -> dict:
    success = await repo.delete(db_name)
    return {"deleted": success}


async def upsert(db_name: str, data: dict) -> dict:
    data = dict(data)
    # The response depends on this projection. Detect known configuration/read
    # failures before mutating even when only unrelated Hotel fields were sent.
    present, timezone, _ = await canonical_timezone(db_name)
    if "timezone" in data:
        if present:
            if data["timezone"] != timezone:
                raise HTTPException(409, timezone_issue(
                    "BUSINESS_PROFILE_TIMEZONE_AUTHORITATIVE", "canonical_setting",
                    "Business Profile owns this timezone. No Hotel settings were changed.",
                    "Edit the timezone in Business Profile, then reload Hotel settings.",
                ))
            # An old client's unchanged value is accepted without duplicating the
            # canonical fact. Other explicitly supplied Hotel fields still save.
            data.pop("timezone")
            if not data:
                return await get_first(db_name)
    await validate_logo(db_name,data)
    await repo.upsert(db_name, data)
    return await get_first(db_name)
